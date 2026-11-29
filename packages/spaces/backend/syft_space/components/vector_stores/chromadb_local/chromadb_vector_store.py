"""ChromaDB local vector store implementation.

Owns chunking, embedding, and chroma I/O for a single collection.
Composed by ``LocalFileChromaDBDatasetType`` in ``dataset_types/``,
which provides the source half of the binding.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from functools import lru_cache
from types import ModuleType
from typing import Any, Final

from loguru import logger
from pydantic import ValidationError

from syft_space.components.chunking import (
    ChunkingSpec,
    DocumentChunker,
    build_image_urls,
)
from syft_space.components.embeddings.embedder import get_embedder
from syft_space.components.embeddings.registry import (
    LEGACY_EMBEDDING_MODEL,
    EmbeddingModelSpec,
    get_embedding_model,
)
from syft_space.components.embeddings.sparse import SparseWeights
from syft_space.components.shared import client_cache
from syft_space.components.shared.domain_types import (
    HealthcheckResponse,
    HealthcheckStatus,
)
from syft_space.components.shared.filter_types import (
    WIRE_OPERATORS,
    FieldFilterSpec,
    specs_for,
)
from syft_space.components.shared.ingest_types import IngestContext, IngestRequest
from syft_space.components.shared.metadata_types import (
    DatasetMetadata,
    MetadataField,
    MetadataFields,
    MetadataType,
)
from syft_space.components.shared.search_types import (
    SearchContext,
    SearchedDocument,
    SearchParameters,
    SearchResult,
)
from syft_space.components.shared.utils import ConfigSchemaGenerator
from syft_space.components.vector_stores.chromadb_local import (
    hybrid,
    lexical_sync,
)
from syft_space.components.vector_stores.chromadb_local.content_fingerprint import (
    CONTENT_SCHEME_KEY,
    CONTENT_SHA256_KEY,
    FINGERPRINT_SCHEME,
    document_fingerprint,
    header_lifted,
)
from syft_space.components.vector_stores.chromadb_local.external_provisioner import (
    ExternalChromaDBProvisioner,
)
from syft_space.components.vector_stores.chromadb_local.filters import build_where
from syft_space.components.vector_stores.chromadb_local.lexical_index import (
    ChunkRow,
    LexicalIndex,
)
from syft_space.components.vector_stores.chromadb_local.list_migration import (
    migrate_collection,
)
from syft_space.components.vector_stores.chromadb_local.provisioner import (
    LocalChromaDBProvisioner,
)
from syft_space.components.vector_stores.chromadb_local.schemas import (
    ChromaDBLocalVectorStoreConfiguration,
)
from syft_space.components.vector_stores.interfaces import BaseVectorStoreProvisioner
from syft_space.config import app_settings

try:
    from chromadb.errors import NotFoundError as _ChromaNotFoundError
except ImportError:
    _ChromaNotFoundError = None


def _import_chromadb() -> ModuleType:
    try:
        import chromadb

        return chromadb
    except ImportError as e:
        raise ImportError("chromadb required") from e


@lru_cache
def _chromadb_available() -> bool:
    try:
        _import_chromadb()
        return True
    except ImportError:
        return False


# Collection metadata keys recording the model a collection was embedded
# with. A collection created before they existed has neither: it was
# embedded with LEGACY_EMBEDDING_MODEL.
MODEL_KEY: Final = "syft_embedding_model"
DIMENSION_KEY: Final = "syft_embedding_dimension"


class EmbeddingModelMismatch(ValueError):
    """The collection was embedded with a different model than the dataset's."""


def check_collection_model(collection: Any, spec: EmbeddingModelSpec) -> None:
    """Refuse a collection embedded with another model than ``spec``.

    Reads the model the collection recorded at creation, else the legacy
    model; also compares the vector size Chroma recorded on the first write,
    so a legacy collection built with something else is caught too.

    Raises:
        EmbeddingModelMismatch: with both models named.
    """
    metadata = getattr(collection, "metadata", None) or {}
    name = getattr(collection, "name", "")
    stored = metadata.get(MODEL_KEY) or LEGACY_EMBEDDING_MODEL
    if stored != spec.name:
        raise EmbeddingModelMismatch(
            f"Collection {name} was embedded with {stored}; "
            f"the dataset uses {spec.name}. Re-ingest the dataset."
        )
    dimension = _stored_dimension(collection)
    if dimension is not None and dimension != spec.dimension:
        raise EmbeddingModelMismatch(
            f"Collection {name} holds {dimension}-dim vectors; "
            f"{spec.name} makes {spec.dimension}-dim ones. Re-ingest the dataset."
        )


def _stored_dimension(collection: Any) -> int | None:
    """The vector size Chroma recorded on the first write; None before it."""
    try:
        dimension = collection.get_model().dimension
    except Exception:
        return None
    return dimension if isinstance(dimension, int) else None


# ChromaDB rejects a single add() larger than its max batch size (~5461).
# A large file (e.g. a CSV chunked per row) easily exceeds it, so writes are
# split into batches comfortably under that ceiling.
_ADD_BATCH_SIZE = 5000


def _resolve_provisioner_cls() -> type[BaseVectorStoreProvisioner]:
    """Resolve the provisioner from ``SYFT_CHROMADB_PROVISION``.

    Local mode manages a ``chroma run`` subprocess; external mode only
    ensures the space's database exists and tracks server health.
    """
    if app_settings.chromadb_provision:
        return LocalChromaDBProvisioner
    return ExternalChromaDBProvisioner


def _chroma_scalars(metadata: dict[str, Any]) -> dict[str, Any]:
    """Coerce source metadata into the values ChromaDB accepts.

    ChromaDB stores str/int/float/bool and non-empty lists of them; None
    and empty lists are dropped. A datetime becomes both an ISO string and
    a ``{key}_ts`` epoch int — metadata filtering compares numbers, so the
    int is what makes a date range queryable.
    """
    scalars: dict[str, Any] = {}
    for key, value in metadata.items():
        if value is None:
            continue
        if isinstance(value, datetime):
            aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
            scalars[key] = aware.astimezone(timezone.utc).isoformat()
            scalars[f"{key}_ts"] = int(aware.timestamp())
        elif isinstance(value, str | int | float | bool):
            scalars[key] = value
        elif isinstance(value, list | tuple | set):
            items = _chroma_list(value)
            if items:
                scalars[key] = items
        else:
            scalars[key] = str(value)
    return scalars


def _chroma_list(value: list | tuple | set) -> list[str | int | float]:
    """A list ChromaDB accepts: None dropped, anything exotic stringified."""
    return [
        v if isinstance(v, str | int | float) and not isinstance(v, bool) else str(v)
        for v in value
        if v is not None
    ]


class ChromaDBMetadataFields(MetadataFields):
    """Keys this store writes at ingest and adds at search time.

    Chunk pointers, neighbour text, picture ids and the source's external id
    (the on-disk path for local files) stay inside the space.
    """

    fields = (
        MetadataField(name="doc_id", type=MetadataType.STRING),
        MetadataField(name="file_name", type=MetadataType.STRING),
        MetadataField(name="file_type", hidden=True, type=MetadataType.STRING),
        MetadataField(name="file_size", hidden=True, type=MetadataType.NUMBER),
        MetadataField(name="page_numbers", type=MetadataType.NUMBER_LIST),
        # Chunk position, heading text and links: returned with results,
        # never offered as filters.
        MetadataField(name="chunk_index", type=MetadataType.NUMBER, filterable=False),
        MetadataField(name="headings", type=MetadataType.STRING_LIST, filterable=False),
        MetadataField(
            name="image_urls", type=MetadataType.STRING_LIST, filterable=False
        ),
        MetadataField(name="external_id", hidden=True, type=MetadataType.STRING),
        MetadataField(name="prev_chunk_id", hidden=True, type=MetadataType.STRING),
        MetadataField(name="next_chunk_id", hidden=True, type=MetadataType.STRING),
        MetadataField(name="picture_ids", hidden=True, type=MetadataType.STRING_LIST),
        MetadataField(name="prev_context", hidden=True, type=MetadataType.STRING),
        MetadataField(name="next_context", hidden=True, type=MetadataType.STRING),
        MetadataField(name=CONTENT_SHA256_KEY, hidden=True, type=MetadataType.STRING),
        MetadataField(name=CONTENT_SCHEME_KEY, hidden=True, type=MetadataType.STRING),
        # Hybrid search only: where the chunk ranked in each branch.
        *(
            MetadataField(name=name, type=MetadataType.NUMBER, filterable=False)
            for name in hybrid.RESULT_KEYS
        ),
    )

    def derived(self, source: MetadataFields) -> tuple[MetadataField, ...]:
        # _chroma_scalars writes an epoch-int ``{key}_ts`` beside every
        # datetime value.
        return tuple(
            MetadataField(name=f"{f.name}_ts", type=MetadataType.NUMBER)
            for f in source.declared()
            if not f.hidden and f.type is MetadataType.DATETIME
        )


class ChromaDBLocalVectorStore:
    """ChromaDB vector store.

    Connects to the server configured via ``SYFT_CHROMADB_*`` settings —
    by default a process-local ``chroma run`` subprocess, or an
    externally managed server when ``SYFT_CHROMADB_PROVISION=false``.
    Owns one collection per dataset.
    """

    NAME = "chromadb_local"
    PROVISIONER_CLS = _resolve_provisioner_cls()
    METADATA_FIELDS = ChromaDBMetadataFields
    # Every wire operator has a ``where`` translation on ChromaDB >= 1.5.
    FILTER_OPERATORS = WIRE_OPERATORS
    CONFIG_MODEL = ChromaDBLocalVectorStoreConfiguration

    # Replaced per instance from the configuration; a store without one is
    # a dataset from before the setting.
    model: EmbeddingModelSpec = get_embedding_model(LEGACY_EMBEDDING_MODEL)

    def __init__(self, config: dict[str, Any]) -> None:
        """Initialize ChromaDB local vector store.

        Args:
            config: Vector store configuration (``collection_name``,
                ``http_port`` and the index settings).
        """
        self.raw_config = config
        self.config = ChromaDBLocalVectorStoreConfiguration.model_validate(config)
        self.model = self.config.model_spec

        self._document_chunker = DocumentChunker(
            ChunkingSpec(
                model=self.config.chunk_tokenizer,
                chunk_tokens=self.config.chunk_tokens,
                overlap_tokens=self.config.chunk_overlap,
            )
        )

    @classmethod
    def name(cls) -> str:
        """Get the name of the vector store."""
        return cls.NAME

    @classmethod
    def type(cls) -> str:
        """Get the type identifier of the vector store."""
        return cls.NAME.lower()

    @classmethod
    def description(cls) -> str:
        """Get the description of the vector store."""
        return cls.__doc__ or ""

    @classmethod
    def icon(cls) -> str:
        """Get the icon for the vector store."""
        return "🎨"

    @classmethod
    def host(cls) -> str:
        """Get the host of the ChromaDB server."""
        return app_settings.chromadb_host

    @classmethod
    def configuration_schema(cls) -> dict[str, Any]:
        """Return the vector store's narrow configuration schema."""
        return ChromaDBLocalVectorStoreConfiguration.model_json_schema(
            schema_generator=ConfigSchemaGenerator
        )

    @classmethod
    async def validate_configuration(cls, configuration: dict[str, Any]) -> None:
        """Validate the vector store configuration.

        Raises:
            ValueError: If configuration is invalid.
        """
        try:
            config = ChromaDBLocalVectorStoreConfiguration.model_validate(configuration)
        except ValidationError as e:
            raise ValueError(f"Invalid configuration: {e}") from e
        # Checked here, not in the model: the stored configuration keeps the
        # applied model while a pending one waits for its re-ingest.
        if config.hybrid_mode == "sparse" and not config.model_spec.sparse:
            raise ValueError(
                "hybridMode 'sparse' needs a model with lexical weights "
                f"(BAAI/bge-m3); the dataset uses {config.model_spec.name}"
            )

    @classmethod
    def enabled(cls) -> bool:
        """Whether chromadb is importable."""
        return _chromadb_available()

    @classmethod
    def connection_fields(cls) -> list[str]:
        """Configuration fields shared across all collections."""
        return ["httpPort"]

    @property
    def collection_name(self) -> str:
        """Get the (prefixed) name of the ChromaDB collection."""
        return f"Collection_{self.config.collection_name}"

    @classmethod
    def client_key_for(cls, config: dict[str, Any]) -> tuple:
        """Keyed by ``connection_fields`` (the port); host, ssl and database
        come from settings and are fixed for the process."""
        return client_cache.key_from(
            cls.CONFIG_MODEL.model_validate(config), cls.connection_fields()
        )

    def client_key(self) -> tuple:
        return client_cache.key_from(self.config, self.connection_fields())

    async def get_client(self) -> chromadb.AsyncClientAPI:  # noqa: F821
        """The shared ChromaDB async client for this store's connection."""
        # AsyncHttpClient holds nothing to close.
        return await client_cache.get_client(
            self.NAME, self.client_key(), connect=self._connect
        )

    async def _connect(self) -> chromadb.AsyncClientAPI:  # noqa: F821
        chromadb = _import_chromadb()
        return await chromadb.AsyncHttpClient(
            host=self.host(),
            port=self.config.http_port,
            ssl=app_settings.chromadb_ssl,
            database=app_settings.chromadb_database,
        )

    def _generate_embeddings(self, texts: list[str]) -> list:
        """Embed already-prefixed texts with the dataset's model.

        Runs in the thread pool, which keeps model loading off the event loop.
        """
        return get_embedder(self.model)(texts)

    def _encode_passages(
        self, texts: list[str]
    ) -> tuple[list, list[SparseWeights] | None]:
        """Vectors, plus lexical weights from the same pass when the model
        has them."""
        if self.model.sparse:
            return get_embedder(self.model).encode(texts, sparse=True)
        return self._generate_embeddings(texts), None

    def _encode_query(
        self, query: str, sparse: bool
    ) -> tuple[list, SparseWeights | None]:
        text = self.model.query_prefix + query
        if sparse:
            vectors, weights = get_embedder(self.model).encode([text], sparse=True)
            return vectors, (weights or [{}])[0]
        return self._generate_embeddings([text]), None

    @property
    def lexical_index(self) -> LexicalIndex:
        return LexicalIndex(self.collection_name)

    async def _open_collection(self, client: Any) -> Any:
        """The dataset's collection, refused if embedded with another model.

        Created on first ingest with the dataset's model and HNSW settings;
        an existing collection keeps what it was created with (Chroma ignores
        both arguments then).
        """
        collection = await client.get_or_create_collection(
            name=self.collection_name,
            configuration={"hnsw": self.config.hnsw_configuration()},
            metadata={
                MODEL_KEY: self.model.name,
                DIMENSION_KEY: self.model.dimension,
            },
        )
        check_collection_model(collection, self.model)
        return collection

    async def ingest(self, ctx: IngestContext, request: IngestRequest) -> None:
        """Ingest files into the collection as embedded chunks.

        Each file is parsed into multiple chunks via the shared
        ``DocumentChunker``; each chunk is stored as a separate vector
        with metadata linking back to the source document and page
        numbers.
        """
        if not _chromadb_available():
            raise ImportError("ChromaDB is required for ingestion")

        client = await self.get_client()
        collection = await self._open_collection(client)

        for file in request.files:
            chunks = await asyncio.to_thread(
                self._document_chunker.parse_document,
                file,
                self.collection_name,
            )
            await self._store_chunks(
                collection,
                chunks,
                {**file.metadata, "external_id": file.external_id},
            )

    async def _store_chunks(
        self, collection, chunks: list[dict], source_metadata: dict | None = None
    ) -> None:
        """Embed and store chunks with neighbor references in ChromaDB.

        Each chunk gets prev/next pointers so the search method can
        fetch surrounding context in a single batch call, plus whatever the
        source recorded about the item — publication date, author, link —
        which search returns to the caller alongside the text.
        """

        # Early return if no chunks to store.
        if not chunks:
            return

        # Get the document ID and number of chunks.
        doc_id = chunks[0]["doc_id"]
        num_chunks = len(chunks)
        chunk_ids = [f"{doc_id}_{i}" for i in range(num_chunks)]

        # Embed all chunks in one call.
        embeddings, sparse = await asyncio.to_thread(
            self._encode_passages,
            [self.model.passage_prefix + chunk["embedding_text"] for chunk in chunks],
        )

        # Source metadata first: the structural keys below must win a clash.
        # List keys go through _chroma_scalars too: arrays, empty ones dropped.
        extra = _chroma_scalars(source_metadata or {})
        content_sha256 = document_fingerprint(
            [chunk["text"] for chunk in chunks], lifted=header_lifted(extra)
        )
        metadatas = [
            {
                **extra,
                "doc_id": doc_id,
                CONTENT_SHA256_KEY: content_sha256,
                CONTENT_SCHEME_KEY: FINGERPRINT_SCHEME,
                "chunk_index": i,
                "prev_chunk_id": chunk_ids[i - 1] if i > 0 else "",
                "next_chunk_id": chunk_ids[i + 1] if i < num_chunks - 1 else "",
                "file_name": chunk["file_name"],
                "file_type": chunk["file_type"] or "",
                "file_size": chunk["file_size"],
                **_chroma_scalars(
                    {
                        "page_numbers": chunk["page_numbers"],
                        "headings": chunk["headings"],
                        "picture_ids": chunk["picture_ids"],
                    }
                ),
            }
            for i, chunk in enumerate(chunks)
        ]

        documents = [chunk["text"] for chunk in chunks]
        index = self.lexical_index
        async with lexical_sync.collection_lock(self.collection_name):
            lexical = await lexical_sync.prepare(index, collection)

            # Drop any previous version first: doc_id is derived from the item's
            # external_id, so without this an edited item would be indexed twice.
            await collection.delete(where={"doc_id": doc_id})

            # Write in batches under ChromaDB's max add() size (see _ADD_BATCH_SIZE).
            for start in range(0, num_chunks, _ADD_BATCH_SIZE):
                end = start + _ADD_BATCH_SIZE
                await collection.add(
                    ids=chunk_ids[start:end],
                    documents=documents[start:end],
                    embeddings=embeddings[start:end],
                    metadatas=metadatas[start:end],
                )

            if lexical:
                await lexical_sync.write_documents(
                    index,
                    [doc_id],
                    [
                        ChunkRow(
                            chunk_id=chunk_id,
                            doc_id=doc_id,
                            text=text,
                            sparse=sparse[i] if sparse is not None else None,
                        )
                        for i, (chunk_id, text) in enumerate(
                            zip(chunk_ids, documents, strict=True)
                        )
                    ],
                )

    def _process_query_results(
        self,
        results: dict,
        dataset_id: str,
        similarity_threshold: float,
        limit: int,
    ) -> tuple[list[SearchedDocument], set[str]]:
        """Convert raw ChromaDB query results into SearchedDocuments.

        Applies the similarity threshold and builds image URLs. Results arrive
        nearest-first, so the survivors are the top ``limit`` or fewer.

        Returns:
            Tuple of (matched documents, set of matched chunk IDs).
        """
        documents: list[SearchedDocument] = []
        matched_ids: set[str] = set()

        if not results["ids"] or not results["ids"][0]:
            return documents, matched_ids

        for i, doc_id in enumerate(results["ids"][0]):
            if len(documents) >= limit:
                break
            distance = results["distances"][0][i] if results["distances"] else 0.0
            # ChromaDB cosine distance: 0 = identical, 2 = opposite.
            similarity_score = 1.0 - (distance / 2.0)

            if similarity_score <= similarity_threshold:
                continue

            matched_ids.add(doc_id)
            content = results["documents"][0][i] if results["documents"] else ""
            metadata = results["metadatas"][0][i] if results["metadatas"] else {}

            metadata["image_urls"] = build_image_urls(
                dataset_id,
                metadata.get("doc_id", ""),
                metadata.get("picture_ids") or [],
            )

            documents.append(
                SearchedDocument(
                    document_id=doc_id,
                    content=content,
                    metadata=metadata,
                    similarity_score=similarity_score,
                )
            )

        return documents, matched_ids

    @staticmethod
    async def _enrich_with_neighbor_context(
        collection,
        documents: list[SearchedDocument],
        matched_ids: set[str],
    ) -> None:
        """Fetch prev/next chunk text and attach to each matched document.

        Skips neighbors already in the matched set.
        """
        neighbor_ids: set[str] = set()
        for doc in documents:
            for key in ("prev_chunk_id", "next_chunk_id"):
                nid = doc.metadata.get(key, "")
                if nid and nid not in matched_ids:
                    neighbor_ids.add(nid)

        neighbor_map: dict[str, str] = {}
        if neighbor_ids:
            neighbors = await collection.get(
                ids=list(neighbor_ids),
                include=["documents"],
            )
            if neighbors["ids"]:
                for nid, ndoc in zip(
                    neighbors["ids"], neighbors["documents"] or [], strict=False
                ):
                    neighbor_map[nid] = ndoc or ""

        for doc in documents:
            doc.metadata["prev_context"] = neighbor_map.get(
                doc.metadata.get("prev_chunk_id", ""), ""
            )
            doc.metadata["next_context"] = neighbor_map.get(
                doc.metadata.get("next_chunk_id", ""), ""
            )

    async def _apply_search_settings(self, collection: Any) -> None:
        """Bring the collection's ef_search to the dataset's before querying.

        Chroma keeps ef_search in the collection, so an edit takes effect on
        the next search without a re-ingest. A collection whose configuration
        cannot be read is left alone; a failed update is logged, not raised:
        the search still runs, with the value the collection has.
        """
        hnsw = (getattr(collection, "configuration_json", None) or {}).get("hnsw")
        if not isinstance(hnsw, dict) or hnsw.get("ef_search") == self.config.ef_search:
            return
        try:
            await collection.modify(
                configuration={"hnsw": {"ef_search": self.config.ef_search}}
            )
        except Exception as e:
            logger.warning(
                f"Could not set ef_search={self.config.ef_search} on collection "
                f"{self.collection_name}: {type(e).__name__}: {e}"
            )

    async def search(
        self, ctx: SearchContext, query: str, params: SearchParameters | None = None
    ) -> SearchResult:
        """Search the collection for matching chunks."""
        if not _chromadb_available():
            raise ImportError("ChromaDB is required for search")

        if params is None:
            params = SearchParameters()

        try:
            client = await self.get_client()

            try:
                collection = await client.get_collection(name=self.collection_name)
            except Exception as e:
                logger.warning(
                    f"ChromaDB search: collection {self.collection_name} not found "
                    f"(dataset {ctx.dataset_id}): {e}"
                )
                return SearchResult(
                    documents=[],
                    metadata={"count": 0, "error": "Collection not found"},
                )

            try:
                check_collection_model(collection, self.model)
            except EmbeddingModelMismatch as e:
                logger.error(
                    f"ChromaDB search refused on collection {self.collection_name} "
                    f"(dataset {ctx.dataset_id}): {e}"
                )
                return SearchResult(
                    documents=[], metadata={"count": 0, "error": str(e)}
                )

            await self._apply_search_settings(collection)

            mode = self.config.hybrid_mode
            query_embedding, query_sparse = await asyncio.to_thread(
                self._encode_query, query, mode == "sparse" and self.model.sparse
            )
            if mode != "off":
                return await hybrid.search(
                    self, collection, ctx, query, params, query_embedding, query_sparse
                )

            results = await collection.query(
                query_embeddings=query_embedding,
                n_results=params.limit,
                where=build_where(params.filters) if params.filters else None,
                include=["documents", "metadatas", "distances"],
            )

            documents, matched_ids = self._process_query_results(
                results, ctx.dataset_id, params.similarity_threshold, params.limit
            )

            if documents:
                await self._enrich_with_neighbor_context(
                    collection, documents, matched_ids
                )

            return SearchResult(documents=documents, metadata={"count": len(documents)})

        except Exception as e:
            # The query handler returns the error as ``search_error``.
            logger.opt(exception=e).error(
                f"ChromaDB search failed on collection {self.collection_name} "
                f"(dataset {ctx.dataset_id}): {type(e).__name__}: {e}"
            )
            return SearchResult(
                documents=[],
                metadata={"count": 0, "error": f"{type(e).__name__}: {e}"},
            )

    async def healthcheck(self) -> HealthcheckResponse:
        """Check if the ChromaDB server is reachable."""
        heartbeat = None

        if not _chromadb_available():
            return HealthcheckResponse(
                status=HealthcheckStatus.UNHEALTHY,
                message="ChromaDB dependencies not installed",
            )

        try:
            client = await self.get_client()
            heartbeat = await client.heartbeat()

            if heartbeat:
                return HealthcheckResponse(
                    status=HealthcheckStatus.HEALTHY,
                    message="ChromaDB is healthy",
                )
        except Exception as e:
            return HealthcheckResponse(
                status=HealthcheckStatus.UNHEALTHY,
                message=f"ChromaDB is unhealthy: {str(e)}",
            )

        return HealthcheckResponse(
            status=HealthcheckStatus.UNHEALTHY,
            message="ChromaDB is unhealthy",
        )

    async def filter_schema(
        self, metadata: DatasetMetadata
    ) -> dict[str, FieldFilterSpec]:
        """Every typed public field, with the operators its type allows."""
        return specs_for(metadata.filter_candidates(), self.FILTER_OPERATORS)

    async def migrate_list_fields(self, metadata: DatasetMetadata) -> int:
        """Rewrite comma-joined list fields of older chunks as arrays, once.

        Returns the number of chunks changed; 0 when the collection is
        missing or already migrated.
        """
        if not _chromadb_available():
            return 0
        client = await self.get_client()
        try:
            collection = await client.get_collection(name=self.collection_name)
        except Exception:
            return 0
        list_fields = {
            f.name: f.type
            for f in metadata.declared
            if f.type in (MetadataType.STRING_LIST, MetadataType.NUMBER_LIST)
        }
        return await migrate_collection(collection, list_fields)

    async def delete(self, ctx: IngestContext) -> None:
        """Delete the entire collection and its page images.

        Since each dataset owns its own collection, deletion drops the
        full collection rather than filtering by dataset_id.
        """
        if not _chromadb_available():
            raise ImportError("ChromaDB is required for deletion")

        client = await self.get_client()

        try:
            await client.delete_collection(name=self.collection_name)
        except Exception as e:
            if _ChromaNotFoundError and isinstance(e, _ChromaNotFoundError):
                logger.info(
                    f"Collection '{self.collection_name}' does not exist, "
                    "skipping deletion"
                )
            else:
                raise ValueError(f"Error deleting collection: {str(e)}") from e

        await asyncio.to_thread(
            self._document_chunker.purge_page_images,
            self.collection_name,
        )
        await lexical_sync.drop(self.collection_name)
