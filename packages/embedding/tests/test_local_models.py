"""The local backend with real models.

These download weights, so they run only when asked for:
``SYFT_EMBEDDING_TEST_MODELS=1 uv run pytest tests/test_local_models.py``.
"""

from __future__ import annotations

import asyncio
import math
import os

import pytest
from loguru import logger

from syft_embedding.backend import InputTooLongError, InputType
from syft_embedding.backends.local import LocalBackend
from syft_embedding.catalog import BUILT_IN, BuiltInModel
from syft_embedding.config import BackendKind, Settings

pytestmark = pytest.mark.skipif(
    os.environ.get("SYFT_EMBEDDING_TEST_MODELS") != "1",
    reason="set SYFT_EMBEDDING_TEST_MODELS=1 to download and run real models",
)

MINILM = "sentence-transformers/all-MiniLM-L6-v2"
E5 = "intfloat/multilingual-e5-small"


def _loaded(model: str, **settings: object) -> LocalBackend:
    backend = LocalBackend(
        Settings(backend=BackendKind.LOCAL, model=model, device="cpu", **settings)  # type: ignore[arg-type]
    )
    asyncio.run(backend.load())
    return backend


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / math.sqrt(sum(x * x for x in a) * sum(y * y for y in b))


@pytest.mark.parametrize("listed", BUILT_IN, ids=lambda model: model.id)
def test_a_built_in_model_is_what_the_catalog_says(listed: BuiltInModel) -> None:
    warnings: list[str] = []
    sink = logger.add(warnings.append, level="WARNING")
    try:
        info = _loaded(listed.id).info
    finally:
        logger.remove(sink)
    assert (info.dimension, info.max_tokens) == (listed.dimension, listed.max_tokens)
    assert not warnings


def test_a_model_outside_the_catalog_runs_with_a_warning() -> None:
    warnings: list[str] = []
    sink = logger.add(warnings.append, level="WARNING")
    try:
        backend = _loaded("sentence-transformers/paraphrase-MiniLM-L3-v2")
    finally:
        logger.remove(sink)
    assert any("not a built-in model" in line for line in warnings)
    result = asyncio.run(backend.embed(["hello"], InputType.QUERY))
    assert len(result.vectors[0]) == backend.info.dimension == 384


def test_minilm_reports_what_it_is() -> None:
    backend = _loaded(MINILM)
    info = backend.info
    assert (info.id, info.dimension) == (MINILM, 384)
    # 256-token window, less [CLS], [SEP] and the margin.
    assert info.max_tokens == 256 - 2 - 1
    assert info.tokenizer.kind == "huggingface"
    assert "tokenizer.json" in info.tokenizer.files
    path = backend.tokenizer_file("tokenizer.json")
    assert path is not None and path.stat().st_size > 0
    assert backend.tokenizer_file("../secrets") is None


def test_e5_applies_the_query_and_passage_prefixes() -> None:
    backend = _loaded(E5)
    info = backend.info
    assert (info.dimension, info.max_tokens) == (384, 512 - 2 - 3 - 1)
    assert (info.query_prefix, info.document_prefix) == ("query: ", "passage: ")

    text = "Um das Passwort zurückzusetzen, öffnen Sie die Einstellungen."
    as_document = asyncio.run(backend.embed([text], InputType.DOCUMENT)).vectors[0]
    as_query = asyncio.run(backend.embed([text], InputType.QUERY)).vectors[0]
    # The two prefixes give close but different vectors for the same text.
    assert 0.9 < _cosine(as_document, as_query) < 0.9999

    # The document vector is what the bare model gives for "passage: " + text.
    from sentence_transformers import SentenceTransformer

    bare = SentenceTransformer(E5, device="cpu")
    expected = bare.encode(["passage: " + text]).tolist()[0]
    assert _cosine(as_document, expected) > 0.99999


def test_a_text_inside_the_reported_limit_is_never_rejected() -> None:
    backend = _loaded(E5)
    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(E5)
    words = "passwort einstellungen sicherheit konto öffnen wählen " * 200
    ids = tokenizer(words, add_special_tokens=False)["input_ids"]
    fits = str(tokenizer.decode(ids[: backend.info.max_tokens - 2]))
    assert len(tokenizer.tokenize(fits)) <= backend.info.max_tokens
    for input_type in InputType:
        result = asyncio.run(backend.embed([fits], input_type))
        assert len(result.vectors[0]) == 384


def test_an_over_long_text_is_rejected_unless_truncate_is_set() -> None:
    backend = _loaded(MINILM)
    long_text = "the quick brown fox jumps over the lazy dog " * 100

    with pytest.raises(InputTooLongError) as raised:
        asyncio.run(backend.embed(["short", long_text], InputType.DOCUMENT))
    assert raised.value.index == 1
    assert raised.value.max_tokens == backend.info.max_tokens

    result = asyncio.run(
        backend.embed(["short", long_text], InputType.DOCUMENT, truncate=True)
    )
    assert len(result.vectors) == 2
    assert result.prompt_tokens == 3 + 256


def test_max_tokens_setting_lowers_the_limit() -> None:
    backend = _loaded(MINILM, max_tokens=64)
    assert backend.info.max_tokens == 64 - 2 - 1
