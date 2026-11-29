"""Loaded embedding models are capped, least recently used first out."""

from __future__ import annotations

from collections import OrderedDict

import pytest

from syft_space.components.embeddings import embedder
from syft_space.components.embeddings.registry import EMBEDDING_MODELS
from syft_space.config import app_settings

A, B, C = list(EMBEDDING_MODELS.values())[:3]


class _Loaded:
    def __init__(self, spec: object) -> None:
        self.spec = spec


@pytest.fixture
def cache(monkeypatch: pytest.MonkeyPatch) -> OrderedDict[str, object]:
    fresh: OrderedDict[str, object] = OrderedDict()
    monkeypatch.setattr(embedder, "_embedders", fresh)
    monkeypatch.setattr(embedder, "TransformerEmbedder", _Loaded)
    return fresh


def test_no_limit_keeps_every_model(
    cache: OrderedDict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_settings, "embedding_models_in_memory", 0)
    for spec in (A, B, C):
        embedder.get_embedder(spec)
    assert list(cache) == [A.name, B.name, C.name]


def test_the_least_recently_used_model_is_unloaded(
    cache: OrderedDict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_settings, "embedding_models_in_memory", 2)
    first = embedder.get_embedder(A)
    embedder.get_embedder(B)
    assert embedder.get_embedder(A) is first

    embedder.get_embedder(C)

    assert list(cache) == [A.name, C.name]
