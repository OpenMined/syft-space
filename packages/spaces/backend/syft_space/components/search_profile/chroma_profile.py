"""The Chroma half of the search profile: index settings as the collection
holds them, and the corpus."""

from __future__ import annotations

from typing import Any

from syft_space.components.search_profile import chroma_corpus
from syft_space.components.search_profile.schemas import (
    ChunkingProfile,
    CorpusProfile,
    IndexProfile,
)
from syft_space.components.vector_stores.chromadb_local.chromadb_vector_store import (
    MODEL_KEY,
    ChromaDBLocalVectorStore,
)

try:
    from chromadb.errors import NotFoundError as _ChromaNotFoundError
except ImportError:
    _ChromaNotFoundError = None


async def open_collection(store: ChromaDBLocalVectorStore) -> Any | None:
    """The dataset's collection; None before its first ingest."""
    client = await store.get_client()
    try:
        return await client.get_collection(name=store.collection_name)
    except Exception as e:
        if (
            _ChromaNotFoundError is not None and isinstance(e, _ChromaNotFoundError)
        ) or "does not exist" in str(e):
            return None
        raise


async def chroma_profile(
    store: ChromaDBLocalVectorStore,
) -> tuple[IndexProfile, CorpusProfile, int | None]:
    config = store.config
    collection = await open_collection(store)
    hnsw = config.hnsw_configuration()
    collection_model: str | None = None
    collection_dimension: int | None = None
    docs: list[chroma_corpus.StoredDocument] = []
    if collection is not None:
        hnsw = dict((collection.configuration_json or {}).get("hnsw") or hnsw)
        collection_model = (collection.metadata or {}).get(MODEL_KEY)
        try:
            dimension = collection.get_model().dimension
            collection_dimension = dimension if isinstance(dimension, int) else None
        except Exception:
            collection_dimension = None
        docs = await chroma_corpus.corpus_documents(collection)
    stored_ef_search = hnsw.pop("ef_search", None)
    # A dataset with an ef_search setting has it applied to the collection
    # before each query, so the setting is what searches run with.
    configured = getattr(config, "ef_search", None)
    ef_search = configured if isinstance(configured, int) else stored_ef_search
    index = IndexProfile(
        embedding_model=store.model.name,
        embedding_dimension=store.model.dimension,
        legacy=config.is_legacy,
        collection_model=collection_model,
        collection_dimension=collection_dimension,
        chunking=ChunkingProfile(
            tokenizer=config.chunk_tokenizer,
            chunk_size=config.chunk_tokens,
            chunk_overlap=config.chunk_overlap,
        ),
        hnsw=hnsw,
    )
    corpus = CorpusProfile(
        documents=len(docs),
        chunks=sum(doc.chunks for doc in docs),
        fingerprint=chroma_corpus.corpus_fingerprint(docs),
        fingerprint_scheme=chroma_corpus.CORPUS_FINGERPRINT_SCHEME,
        content_fingerprints=chroma_corpus.fingerprint_sources(docs),  # type: ignore[arg-type]
    )
    return index, corpus, ef_search
