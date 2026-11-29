"""The content fingerprint the Space writes at ingest and the file check reads.

It must equal the benchmark's ``text_fingerprint`` over the same chunks: the
shared vectors in ``tests/fixtures/content_fingerprint_vectors.json`` were
computed by the benchmark and the same file is checked there.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from syft_space.components.vector_stores.chromadb_local.chromadb_vector_store import (
    ChromaDBLocalVectorStore,
)
from syft_space.components.vector_stores.chromadb_local.content_fingerprint import (
    CONTENT_SCHEME_KEY,
    CONTENT_SHA256_KEY,
    FINGERPRINT_SCHEME,
    chunks_fingerprint,
    document_fingerprint,
    header_lifted,
)

FIXTURE = Path(__file__).parent / "fixtures" / "content_fingerprint_vectors.json"
BENCHMARK_FIXTURE = (
    Path(__file__).parents[3]
    / "benchmark"
    / "tests"
    / "fixtures"
    / "content_fingerprint_vectors.json"
)
VECTORS = json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_the_fixture_names_the_scheme_the_space_writes() -> None:
    assert VECTORS["scheme"] == FINGERPRINT_SCHEME


@pytest.mark.skipif(
    not BENCHMARK_FIXTURE.exists(), reason="the benchmark package is not alongside"
)
def test_the_fixture_is_the_benchmarks_copy() -> None:
    assert FIXTURE.read_bytes() == BENCHMARK_FIXTURE.read_bytes()


@pytest.mark.parametrize(
    "vector", VECTORS["vectors"], ids=[v["name"] for v in VECTORS["vectors"]]
)
def test_stored_chunks_hash_like_the_benchmark(vector: dict) -> None:
    chunks = [
        (c["text"], {"chunk_index": i, **c["metadata"]})
        for i, c in enumerate(vector["chunks"])
    ]
    assert chunks_fingerprint(chunks) == vector["expected"]


@pytest.mark.parametrize(
    "vector",
    [
        v
        for v in VECTORS["vectors"]
        if all("chunk_index" not in c["metadata"] for c in v["chunks"])
    ],
    ids=lambda v: v["name"],
)
def test_ingest_time_fingerprint_hashes_like_the_benchmark(vector: dict) -> None:
    texts = [c["text"] for c in vector["chunks"]]
    lifted = header_lifted(vector["chunks"][0]["metadata"])
    assert document_fingerprint(texts, lifted=lifted) == vector["expected"]


class _Collection:
    def __init__(self) -> None:
        self.metadatas: list[dict] = []

    async def delete(self, where):
        pass

    async def add(self, ids, documents, embeddings, metadatas):
        self.metadatas.extend(metadatas)


def _chunk(text: str) -> dict:
    return {
        "doc_id": "doc",
        "text": text,
        "embedding_text": text,
        "file_name": "a.md",
        "file_type": "md",
        "file_size": 1,
        "page_numbers": [],
        "headings": [],
        "picture_ids": [],
    }


async def _ingest(texts: list[str], source_metadata: dict) -> list[dict]:
    store = ChromaDBLocalVectorStore.__new__(ChromaDBLocalVectorStore)
    store.config = SimpleNamespace(collection_name="t", hybrid_mode="off")
    store._generate_embeddings = lambda batch: [[0.0] for _ in batch]
    collection = _Collection()
    await store._store_chunks(collection, [_chunk(t) for t in texts], source_metadata)
    return collection.metadatas


async def test_every_chunk_carries_the_document_fingerprint() -> None:
    texts = ['title: "Lighthouse"\n---\nThe council voted.', "Repairs start in April."]

    metadatas = await _ingest(texts, {})

    expected = document_fingerprint(texts, lifted=False)
    assert [m[CONTENT_SHA256_KEY] for m in metadatas] == [expected, expected]
    assert {m[CONTENT_SCHEME_KEY] for m in metadatas} == {FINGERPRINT_SCHEME}
    assert expected == document_fingerprint(
        ["The council voted.", "Repairs start in April."], lifted=True
    )


async def test_a_lifted_header_keeps_chunk_zero_whole() -> None:
    texts = ["title: not a header here\nThe council voted."]

    (meta,) = await _ingest(texts, {"doc_title": "Lighthouse"})

    assert meta[CONTENT_SHA256_KEY] == document_fingerprint(texts, lifted=True)
    assert meta[CONTENT_SHA256_KEY] != document_fingerprint(texts, lifted=False)


def test_the_fingerprint_keys_never_leave_the_space() -> None:
    from syft_space.components.vector_stores.chromadb_local.chromadb_vector_store import (
        ChromaDBMetadataFields,
    )

    hidden = {f.name for f in ChromaDBMetadataFields.fields if f.hidden}
    assert {CONTENT_SHA256_KEY, CONTENT_SCHEME_KEY} <= hidden
