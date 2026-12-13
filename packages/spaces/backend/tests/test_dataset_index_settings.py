"""Per-dataset index settings of the ChromaDB-backed types: embedding model,
chunking and HNSW build parameters, chosen at creation. Editing them later is
covered in ``test_dataset_settings_edit``.

Covers the configuration shape and its defaults, the chunker following the
dataset's model, overlap, the collection remembering its model, and a
mismatch surfacing as ``search_error`` rather than an empty result.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from syft_space.components.chunking import chunker as chunker_module
from syft_space.components.chunking import docling_local
from syft_space.components.chunking.chunker import (
    ChunkingSpec,
    DocumentChunker,
    _apply_overlap,
    _build_hybrid_chunker,
    _tail,
    default_chunking,
)
from syft_space.components.dataset_types import register_builtin_types
from syft_space.components.dataset_types.local_file_chromadb import (
    LocalFileChromaDBDatasetType,
)
from syft_space.components.dataset_types.registry import DATASET_TYPE_REGISTRY
from syft_space.components.datasets.handlers import DatasetHandler
from syft_space.components.datasets.provisioner_state_repository import (
    ProvisionerStateRepository,
)
from syft_space.components.datasets.repository import DatasetRepository
from syft_space.components.datasets.schemas import CreateDatasetRequest
from syft_space.components.datasets.selection_repository import (
    DatasetSelectionRepository,
)
from syft_space.components.embeddings.registry import get_embedding_model
from syft_space.components.shared.ingest_types import (
    IngestContext,
    IngestFile,
    IngestRequest,
)
from syft_space.components.shared.search_types import SearchContext, SearchResult
from syft_space.components.vector_stores.chromadb_local import (
    chromadb_vector_store as store_module,
)
from syft_space.components.vector_stores.chromadb_local.chromadb_vector_store import (
    DIMENSION_KEY,
    MODEL_KEY,
    ChromaDBLocalVectorStore,
    EmbeddingModelMismatch,
    check_collection_model,
)
from syft_space.components.vector_stores.chromadb_local.schemas import (
    ChromaDBLocalVectorStoreConfiguration,
)
from tests.components.endpoints.test_response_type_flow import (
    TENANT_ID,
    _make_endpoint,
    _make_handler,
    _make_request,
)

E5_LARGE = "intfloat/multilingual-e5-large"
E5_SMALL = "intfloat/multilingual-e5-small"
MINILM = "sentence-transformers/all-MiniLM-L6-v2"
PARAPHRASE = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
GTE = "Alibaba-NLP/gte-multilingual-base"
BGE_M3 = "BAAI/bge-m3"


def _config(**fields: Any) -> ChromaDBLocalVectorStoreConfiguration:
    return ChromaDBLocalVectorStoreConfiguration.model_validate(
        {"collectionName": "docs", **fields}
    )


# ============== configuration shape and defaults ==============


class TestConfiguration:
    def test_a_dataset_from_before_the_settings_resolves_to_the_legacy_model(self):
        config = _config()
        assert config.embedding_model is None
        assert config.model_spec.name == E5_LARGE
        assert config.chunk_tokens == 256
        assert config.chunk_tokenizer == MINILM
        assert config.chunk_overlap == 0
        assert config.hnsw_configuration() == {"space": "cosine"}

    def test_the_default_chunk_follows_a_smaller_model_window(self):
        assert _config(embeddingModel=PARAPHRASE).chunk_tokens == 126

    def test_hnsw_build_parameters_reach_the_chroma_configuration(self):
        config = _config(hnswConstructionEf=200, hnswMaxNeighbors=32)
        assert config.hnsw_configuration() == {
            "space": "cosine",
            "ef_construction": 200,
            "max_neighbors": 32,
        }

    def test_an_unknown_model_is_refused(self):
        with pytest.raises(ValueError, match="embeddingModel"):
            _config(embeddingModel="acme/embedder")

    def test_a_chunk_larger_than_the_model_window_is_refused(self):
        with pytest.raises(ValueError, match="exceeds"):
            _config(embeddingModel=MINILM, chunkSize=300)

    def test_a_chunk_up_to_the_window_is_accepted(self):
        spec = get_embedding_model(E5_LARGE)
        assert _config(chunkSize=spec.max_chunk_tokens).chunk_tokens == 508

    def test_overlap_above_half_the_chunk_is_refused(self):
        with pytest.raises(ValueError, match="at most half"):
            _config(chunkSize=128, chunkOverlap=65)

    @pytest.mark.parametrize(
        "field", ["chunkSize", "chunkOverlap", "hnswConstructionEf", "hnswMaxNeighbors"]
    )
    def test_out_of_range_numbers_are_refused(self, field):
        with pytest.raises(ValueError):
            _config(**{field: -1})

    def test_the_schema_offers_the_models_with_their_sizes(self):
        prop = ChromaDBLocalVectorStore.configuration_schema()["properties"][
            "embeddingModel"
        ]
        assert prop["section"] == "index"
        assert prop["unsetMeans"] == E5_LARGE
        assert prop["createDefault"] == BGE_M3
        assert prop["unsetChunking"] == {
            "tokenizer": MINILM,
            "chunkSize": 256,
            "chunkOverlap": 0,
        }
        sizes = {m["value"]: m["dimension"] for m in prop["models"]}
        assert sizes[GTE] == 768
        assert prop["editable"] is True

    def test_hnsw_fields_are_advanced(self):
        properties = ChromaDBLocalVectorStore.configuration_schema()["properties"]
        assert properties["hnswConstructionEf"]["advanced"] is True
        assert properties["hnswMaxNeighbors"]["advanced"] is True
        assert "advanced" not in properties["chunkSize"]


class TestChunkingOfAStore:
    def test_a_legacy_dataset_keeps_the_original_chunking(self):
        store = ChromaDBLocalVectorStore({"collectionName": "docs"})
        assert store.model.name == E5_LARGE
        assert store._document_chunker.spec == ChunkingSpec(MINILM, 256, 0)

    def test_a_new_dataset_chunks_with_its_models_tokenizer(self):
        store = ChromaDBLocalVectorStore(
            {"collectionName": "docs", "embeddingModel": E5_LARGE, "chunkSize": 256}
        )
        assert store._document_chunker.spec == ChunkingSpec(E5_LARGE, 256, 0)

    def test_a_new_dataset_on_minilm_gets_what_fits_its_window(self):
        store = ChromaDBLocalVectorStore(
            {"collectionName": "docs", "embeddingModel": MINILM}
        )
        assert store._document_chunker.spec == ChunkingSpec(MINILM, 254, 0)


class TestCreation:
    async def test_create_writes_the_resolved_settings_into_the_row(self):
        configuration: dict[str, Any] = {}
        await LocalFileChromaDBDatasetType.validate_configuration(configuration)
        assert configuration["embeddingModel"] == BGE_M3
        assert configuration["chunkSize"] == 256
        assert configuration["chunkOverlap"] == 0
        assert configuration["hybridMode"] == "sparse"
        assert "hnswConstructionEf" not in configuration

    async def test_a_model_without_sparse_weights_is_created_without_hybrid(self):
        configuration: dict[str, Any] = {"embeddingModel": E5_LARGE}
        await LocalFileChromaDBDatasetType.validate_configuration(configuration)
        assert "hybridMode" not in configuration

    async def test_a_chosen_hybrid_mode_is_kept(self):
        configuration: dict[str, Any] = {"embeddingModel": BGE_M3, "hybridMode": "off"}
        await LocalFileChromaDBDatasetType.validate_configuration(configuration)
        assert configuration["hybridMode"] == "off"

    async def test_the_default_chunk_is_pinned_for_the_chosen_model(self):
        configuration: dict[str, Any] = {"embeddingModel": MINILM}
        await LocalFileChromaDBDatasetType.validate_configuration(configuration)
        assert configuration["chunkSize"] == 254

    async def test_given_settings_are_kept(self):
        configuration: dict[str, Any] = {
            "embeddingModel": E5_SMALL,
            "chunkSize": 128,
            "chunkOverlap": 32,
        }
        await LocalFileChromaDBDatasetType.validate_configuration(configuration)
        assert configuration["chunkSize"] == 128
        assert configuration["chunkOverlap"] == 32

    async def test_an_edit_does_not_pin_anything(self):
        stored = {"collectionName": "docs"}
        configuration = dict(stored)
        await LocalFileChromaDBDatasetType.validate_configuration(
            configuration, previous=stored
        )
        assert configuration == stored

    async def test_an_edit_does_not_turn_the_hybrid_on(self):
        stored = {"collectionName": "docs", "embeddingModel": BGE_M3}
        configuration = dict(stored)
        await LocalFileChromaDBDatasetType.validate_configuration(
            configuration, previous=stored
        )
        assert "hybridMode" not in configuration


# ============== API validation ==============


@pytest.fixture(scope="module", autouse=True)
def builtin_types():
    if not DATASET_TYPE_REGISTRY.is_dataset_type_registered("local_file"):
        register_builtin_types(DATASET_TYPE_REGISTRY)
    return DATASET_TYPE_REGISTRY


@pytest.fixture
async def dataset_repository(main_db) -> DatasetRepository:
    return DatasetRepository(main_db)


@pytest.fixture
async def handler(main_db, endpoint_repository, dataset_repository):
    return DatasetHandler(
        DATASET_TYPE_REGISTRY,
        dataset_repository,
        ProvisionerStateRepository(main_db),
        endpoint_repository=endpoint_repository,
        selection_repository=DatasetSelectionRepository(main_db),
    )


class TestApi:
    @pytest.mark.parametrize(
        "configuration",
        [
            {"embeddingModel": "acme/embedder"},
            {"embeddingModel": MINILM, "chunkSize": 512},
            {"chunkSize": 100, "chunkOverlap": 80},
        ],
    )
    async def test_create_refuses_bad_index_settings(
        self, handler, dataset_repository, tenant, configuration
    ):
        request = CreateDatasetRequest(
            name="docs", dtype="local_file", configuration=configuration
        )
        with pytest.raises(HTTPException) as exc:
            await handler.create_dataset(request, tenant)
        assert exc.value.status_code == 400
        assert await dataset_repository.get_by_name("docs", tenant.id) is None


# ============== chunker follows the model ==============


class _StubTokenizerLoader:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def from_pretrained(self, **kwargs: Any):
        self.calls.append(kwargs)
        raise OSError("offline")


@pytest.fixture
def tokenizer_loads(monkeypatch) -> _StubTokenizerLoader:
    from docling_core.transforms.chunker.tokenizer import huggingface

    stub = _StubTokenizerLoader()
    monkeypatch.setattr(huggingface, "HuggingFaceTokenizer", stub)
    return stub


class TestChunker:
    def test_the_default_spec_is_the_default_model_at_the_base_size(self):
        assert default_chunking() == ChunkingSpec(BGE_M3, 256, 0)

    def test_a_spec_for_a_model_takes_its_default_chunk(self):
        assert ChunkingSpec.for_model(PARAPHRASE).chunk_tokens == 126

    def test_overlap_comes_out_of_the_chunk_size(self):
        assert ChunkingSpec(E5_LARGE, 256, 64).split_tokens == 192

    @pytest.mark.parametrize("model", [MINILM, E5_SMALL, GTE])
    def test_prose_is_measured_in_the_datasets_model_tokens(
        self, tokenizer_loads, model
    ):
        spec = ChunkingSpec.for_model(model, chunk_tokens=128, overlap_tokens=28)
        _build_hybrid_chunker(heuristic=False, spec=spec)
        assert {c["model_name"] for c in tokenizer_loads.calls} == {model}
        assert {c["max_tokens"] for c in tokenizer_loads.calls} == {100}

    def test_a_pinned_revision_reaches_the_tokenizer(self, tokenizer_loads):
        _build_hybrid_chunker(heuristic=False, spec=ChunkingSpec.for_model(GTE))
        _build_hybrid_chunker(heuristic=False, spec=ChunkingSpec.for_model(E5_SMALL))
        revisions = [c.get("revision") for c in tokenizer_loads.calls]
        assert revisions[:2] == [get_embedding_model(GTE).revision] * 2
        assert revisions[2:] == [None, None]

    def test_tabular_chunks_use_the_heuristic_at_the_same_size(self, tokenizer_loads):
        spec = ChunkingSpec.for_model(E5_SMALL, chunk_tokens=128)
        chunker = _build_hybrid_chunker(heuristic=True, spec=spec)
        assert tokenizer_loads.calls == []
        assert chunker.tokenizer.get_max_tokens() == 128

    def test_chunkers_are_cached_per_spec(self, monkeypatch):
        built: list[tuple[bool, ChunkingSpec]] = []

        def fake_build(heuristic, spec):
            built.append((heuristic, spec))
            return object()

        monkeypatch.setattr(chunker_module, "_build_hybrid_chunker", fake_build)
        monkeypatch.setattr(DocumentChunker, "_chunkers", {})
        small = ChunkingSpec.for_model(E5_SMALL)
        large = ChunkingSpec.for_model(E5_LARGE)

        a = DocumentChunker(small)._get_chunker(tabular=False)
        b = DocumentChunker(small)._get_chunker(tabular=False)
        DocumentChunker(large)._get_chunker(tabular=False)
        DocumentChunker(small)._get_chunker(tabular=True)

        assert a is b
        assert built == [(False, small), (False, large), (True, small)]

    def test_the_backend_is_handed_the_spec(self, tmp_path, monkeypatch):
        seen: list[ChunkingSpec | None] = []

        class Backend:
            def convert_to_chunks(
                self, file, images_dir, doc_id, get_chunker, chunking=None
            ):
                seen.append(chunking)
                return []

        monkeypatch.setattr(DocumentChunker, "_backend", Backend())
        monkeypatch.setattr(chunker_module, "PAGE_IMAGES_BASE_DIR", tmp_path)
        source = tmp_path / "a.docx"
        source.write_bytes(b"x")
        spec = ChunkingSpec.for_model(MINILM)

        DocumentChunker(spec).parse_document(
            IngestFile(external_id="a", path=source, filename="a.docx", file_size=1),
            "col",
        )

        assert seen == [spec]

    def test_the_pdf_worker_is_told_the_spec(self, tmp_path, monkeypatch):
        commands: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            commands.append(cmd)
            return SimpleNamespace(returncode=1, stderr="")

        monkeypatch.setattr(docling_local.subprocess, "run", fake_run)
        spec = ChunkingSpec(E5_SMALL, 200, 40)
        file = IngestFile(
            external_id="a", path=tmp_path / "a.pdf", filename="a.pdf", file_size=1
        )

        docling_local.LocalDoclingBackend._run_page_subprocess(
            tmp_path / "a.pdf", 1, 1, tmp_path, "doc", file, spec
        )

        assert commands[0][-3:] == [E5_SMALL, "200", "40"]


class _WordTokenizer:
    """A fast-tokenizer stand-in: one token per whitespace-separated word."""

    is_fast = True

    def __call__(self, text, add_special_tokens, return_offsets_mapping):
        offsets, start = [], 0
        for word in text.split():
            start = text.index(word, start)
            offsets.append((start, start + len(word)))
            start += len(word)
        return {"offset_mapping": offsets}


def _chunk(text: str, headings: str = "") -> dict[str, Any]:
    embedding_text = f"{headings}\n{text}" if headings else text
    return {"text": text, "embedding_text": embedding_text}


class TestOverlap:
    def test_tail_cuts_on_a_token_boundary(self):
        assert _tail("one two three four", 2, _WordTokenizer()) == "three four"

    def test_tail_of_a_short_text_is_all_of_it(self):
        assert _tail("one two", 5, _WordTokenizer()) == "one two"

    def test_tail_without_a_tokenizer_uses_four_chars_per_token(self):
        assert _tail("abcdefghijkl", 2, None) == "efghijkl"

    def test_each_chunk_after_the_first_starts_with_the_previous_tail(self):
        chunks = [_chunk("a b c d"), _chunk("e f g h", "Title"), _chunk("i j")]

        _apply_overlap(chunks, 2, _WordTokenizer())

        assert [c["text"] for c in chunks] == ["a b c d", "c d\ne f g h", "g h\ni j"]
        assert chunks[1]["embedding_text"] == "Title\nc d\ne f g h"

    def test_zero_overlap_changes_nothing(self):
        chunks = [_chunk("a b"), _chunk("c d")]
        _apply_overlap(chunks, 0, _WordTokenizer())
        assert [c["text"] for c in chunks] == ["a b", "c d"]


# ============== the collection remembers its model ==============


class _Collection:
    def __init__(self, metadata: dict | None = None, dimension: int | None = None):
        self.name = "Collection_docs"
        self.metadata = metadata
        self._dimension = dimension
        self.queried = False

    def get_model(self):
        return SimpleNamespace(dimension=self._dimension)

    async def query(self, **kwargs):
        self.queried = True
        return {"ids": [[]], "distances": [[]], "documents": [[]], "metadatas": [[]]}

    async def delete(self, where):
        pass

    async def add(self, **kwargs):
        pass


class _Client:
    def __init__(self, collection: _Collection) -> None:
        self.collection = collection
        self.created: list[dict[str, Any]] = []

    async def get_collection(self, name):
        return self.collection

    async def get_or_create_collection(self, name, configuration, metadata):
        self.created.append(
            {"name": name, "configuration": configuration, "metadata": metadata}
        )
        return self.collection


def _store(
    monkeypatch, collection: _Collection, **fields: Any
) -> tuple[ChromaDBLocalVectorStore, _Client, list[list[str]]]:
    monkeypatch.setattr(store_module, "_chromadb_available", lambda: True)
    store = ChromaDBLocalVectorStore({"collectionName": "docs", **fields})
    client = _Client(collection)
    embedded: list[list[str]] = []

    def embed(texts):
        embedded.append(texts)
        return [[0.0] for _ in texts]

    store._generate_embeddings = embed

    async def get_client():
        return client

    store.get_client = get_client
    return store, client, embedded


_LEGACY = {}
_SMALL = {MODEL_KEY: E5_SMALL, DIMENSION_KEY: 384}


class TestCollectionModel:
    def test_a_collection_without_a_stored_model_is_the_legacy_model(self):
        check_collection_model(_Collection(None, 1024), get_embedding_model(E5_LARGE))

    def test_a_legacy_collection_refuses_another_model(self):
        with pytest.raises(EmbeddingModelMismatch, match="multilingual-e5-large"):
            check_collection_model(_Collection(_LEGACY), get_embedding_model(E5_SMALL))

    def test_a_stored_model_must_match(self):
        with pytest.raises(EmbeddingModelMismatch) as exc:
            check_collection_model(_Collection(_SMALL), get_embedding_model(E5_LARGE))
        assert E5_SMALL in str(exc.value)
        assert E5_LARGE in str(exc.value)

    def test_a_legacy_collection_of_another_size_is_caught(self):
        with pytest.raises(EmbeddingModelMismatch, match="384-dim"):
            check_collection_model(
                _Collection(None, 384), get_embedding_model(E5_LARGE)
            )

    def test_an_empty_collection_has_no_size_yet(self):
        check_collection_model(_Collection(_SMALL, None), get_embedding_model(E5_SMALL))

    async def test_a_new_collection_records_the_model_and_hnsw_settings(
        self, monkeypatch
    ):
        store, client, _ = _store(
            monkeypatch,
            _Collection(_SMALL),
            embeddingModel=E5_SMALL,
            hnswConstructionEf=200,
        )
        await store.ingest(_ingest_ctx(), IngestRequest(files=[]))
        assert client.created == [
            {
                "name": "Collection_docs",
                "configuration": {"hnsw": {"space": "cosine", "ef_construction": 200}},
                "metadata": {MODEL_KEY: E5_SMALL, DIMENSION_KEY: 384},
            }
        ]

    async def test_ingest_into_a_collection_of_another_model_is_refused(
        self, monkeypatch
    ):
        store, _, _ = _store(monkeypatch, _Collection(_SMALL), embeddingModel=MINILM)
        with pytest.raises(EmbeddingModelMismatch):
            await store.ingest(_ingest_ctx(), IngestRequest(files=[]))

    async def test_search_with_another_model_is_an_error_not_an_empty_result(
        self, monkeypatch
    ):
        collection = _Collection(_SMALL)
        store, _, embedded = _store(monkeypatch, collection, embeddingModel=E5_LARGE)

        result = await store.search(_search_ctx(), "q")

        assert result.documents == []
        assert (
            "embedded with intfloat/multilingual-e5-small" in result.metadata["error"]
        )
        assert embedded == []
        assert not collection.queried

    async def test_search_on_a_legacy_dataset_and_collection_runs(self, monkeypatch):
        collection = _Collection(None, 1024)
        store, _, embedded = _store(monkeypatch, collection)

        result = await store.search(_search_ctx(), "q")

        assert "error" not in result.metadata
        assert embedded == [["query: q"]]
        assert collection.queried

    async def test_queries_get_the_models_prefix_or_none(self, monkeypatch):
        store, _, embedded = _store(
            monkeypatch, _Collection({MODEL_KEY: MINILM}), embeddingModel=MINILM
        )
        await store.search(_search_ctx(), "q")
        assert embedded == [["q"]]

    async def test_passages_get_the_models_prefix(self, monkeypatch):
        store, _, embedded = _store(
            monkeypatch, _Collection(_SMALL), embeddingModel=E5_SMALL
        )
        chunk = {
            "doc_id": "d",
            "text": "t",
            "embedding_text": "e",
            "file_name": "f",
            "file_type": ".md",
            "file_size": 1,
            "page_numbers": [],
            "headings": [],
            "picture_ids": [],
        }
        await store._store_chunks(_Collection(_SMALL), [chunk])
        assert embedded == [["passage: e"]]

    async def test_a_mismatch_reaches_the_query_response_as_search_error(self):
        message = str(_mismatch())
        handler, dataset_instance, _ = _make_handler(_make_endpoint("raw"))
        dataset_instance.search = AsyncMock(
            return_value=SearchResult(
                documents=[], metadata={"count": 0, "error": message}
            )
        )

        response = await handler.query_endpoint(
            "ep", _make_request(), SimpleNamespace(id=TENANT_ID)
        )

        assert response.search_error == message


def _mismatch() -> EmbeddingModelMismatch:
    try:
        check_collection_model(_Collection(_SMALL), get_embedding_model(E5_LARGE))
    except EmbeddingModelMismatch as e:
        return e
    raise AssertionError("no mismatch")


def _ingest_ctx() -> IngestContext:
    return IngestContext(
        sender="system@openmined.org",
        dataset_id="00000000-0000-0000-0000-000000000001",
    )


def _search_ctx() -> SearchContext:
    return SearchContext(
        sender="a@b.c", dataset_id="00000000-0000-0000-0000-000000000001"
    )
