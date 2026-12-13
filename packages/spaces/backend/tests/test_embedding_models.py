"""The embedding-model registry and the embedder it parametrises.

No model is downloaded: the embedder tests stand in a tiny tokenizer and a
model that returns fixed hidden states, so pooling, normalisation and
prefixes are checked by arithmetic. The one test that reads a real tokenizer
runs only when it is already in the local HF cache.
"""

from __future__ import annotations

import math
from collections import OrderedDict
from typing import Any

import pytest
import torch

from syft_space.components.embeddings import embedder as embedder_module
from syft_space.components.embeddings.embedder import (
    TransformerEmbedder,
    get_embedder,
    load_hf,
)
from syft_space.components.embeddings.registry import (
    BASE_CHUNK_TOKENS,
    DEFAULT_EMBEDDING_MODEL,
    EMBEDDING_MODELS,
    LEGACY_EMBEDDING_MODEL,
    SPECIAL_TOKENS,
    EmbeddingModelSpec,
    Pooling,
    get_embedding_model,
)

E5_LARGE = "intfloat/multilingual-e5-large"
E5_SMALL = "intfloat/multilingual-e5-small"
MINILM = "sentence-transformers/all-MiniLM-L6-v2"
PARAPHRASE = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
GTE = "Alibaba-NLP/gte-multilingual-base"
BGE_M3 = "BAAI/bge-m3"


# ============== registry ==============


class TestRegistry:
    def test_holds_the_experiment_models_with_their_vector_sizes(self):
        assert {name: spec.dimension for name, spec in EMBEDDING_MODELS.items()} == {
            MINILM: 384,
            PARAPHRASE: 384,
            E5_SMALL: 384,
            GTE: 768,
            E5_LARGE: 1024,
            BGE_M3: 1024,
        }

    @pytest.mark.parametrize(
        ("name", "pooling"),
        [
            (MINILM, Pooling.MEAN),
            (PARAPHRASE, Pooling.MEAN),
            (E5_SMALL, Pooling.MEAN),
            (E5_LARGE, Pooling.MEAN),
            (GTE, Pooling.CLS),
            (BGE_M3, Pooling.CLS),
        ],
    )
    def test_pooling_follows_the_model_card(self, name, pooling):
        assert get_embedding_model(name).pooling is pooling

    def test_only_e5_models_carry_prefixes(self):
        prefixed = {
            name
            for name, spec in EMBEDDING_MODELS.items()
            if spec.query_prefix or spec.passage_prefix
        }
        assert prefixed == {E5_SMALL, E5_LARGE}
        for name in prefixed:
            spec = get_embedding_model(name)
            assert (spec.query_prefix, spec.passage_prefix) == ("query: ", "passage: ")

    def test_gte_is_pinned_to_its_native_transformers_commit(self):
        """The model's own code before that commit does not run on transformers 5."""
        assert get_embedding_model(GTE).hf_options() == {
            "revision": "6dde5e2ebcac02a5459a3cf310346901fa1dc8ff",
        }
        assert get_embedding_model(E5_LARGE).hf_options() == {}

    def test_new_datasets_take_bge_m3_and_old_ones_keep_e5_large(self):
        assert DEFAULT_EMBEDDING_MODEL == BGE_M3
        assert get_embedding_model(DEFAULT_EMBEDDING_MODEL).sparse
        assert LEGACY_EMBEDDING_MODEL == E5_LARGE

    def test_an_unknown_name_is_refused_with_the_choices(self):
        with pytest.raises(ValueError, match="multilingual-e5-large"):
            get_embedding_model("acme/embedder")

    def test_a_chunk_leaves_room_for_special_tokens_and_the_prefix(self):
        e5 = get_embedding_model(E5_LARGE)
        assert e5.max_chunk_tokens == 512 - SPECIAL_TOKENS - 2
        assert get_embedding_model(MINILM).max_chunk_tokens == 256 - SPECIAL_TOKENS

    @pytest.mark.parametrize("name", list(EMBEDDING_MODELS))
    def test_default_chunk_is_the_base_size_or_what_fits(self, name):
        spec = get_embedding_model(name)
        assert spec.default_chunk_tokens == min(
            BASE_CHUNK_TOKENS, spec.max_chunk_tokens
        )
        assert spec.default_chunk_tokens <= spec.max_chunk_tokens

    def test_e5_passage_prefix_costs_what_the_registry_reserves(self):
        try:
            from transformers import AutoTokenizer

            tokenizer = AutoTokenizer.from_pretrained(
                E5_LARGE, token=False, local_files_only=True
            )
        except Exception:
            pytest.skip("multilingual-e5-large tokenizer is not cached locally")
        spec = get_embedding_model(E5_LARGE)
        assert len(tokenizer.tokenize(spec.passage_prefix)) == (
            spec.passage_prefix_tokens
        )


# ============== embedder ==============


_HIDDEN = torch.tensor(
    [
        # Two texts, three positions, two dims; the second text is padded.
        [[3.0, 4.0], [1.0, 0.0], [5.0, 0.0]],
        [[0.0, 2.0], [0.0, 4.0], [100.0, 100.0]],
    ]
)
_MASK = torch.tensor([[1, 1, 1], [1, 1, 0]])


class _FakeTokenizer:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, texts, **kwargs):
        self.calls.append({"texts": list(texts), **kwargs})
        n = len(texts)
        return {"input_ids": torch.zeros(n, 3), "attention_mask": _MASK[:n]}


class _FakeModel:
    def eval(self):
        return self

    def __call__(self, input_ids, attention_mask):
        n = input_ids.shape[0]
        return type("Out", (), {"last_hidden_state": _HIDDEN[:n]})()


class _Loads(list):
    tokenizer: _FakeTokenizer


@pytest.fixture
def loads(monkeypatch) -> _Loads:
    """Every ``load_hf`` call; tokenizer and model are the fakes above."""
    calls = _Loads()
    tokenizer = _FakeTokenizer()

    def fake_load(loader, model_name, **kwargs):
        calls.append({"loader": loader.__name__, "name": model_name, **kwargs})
        return tokenizer if "Tokenizer" in loader.__name__ else _FakeModel()

    monkeypatch.setattr(embedder_module, "load_hf", fake_load)
    calls.tokenizer = tokenizer
    return calls


def _spec(**overrides) -> EmbeddingModelSpec:
    fields = {
        "name": "test/model",
        "label": "test",
        "dimension": 2,
        "pooling": Pooling.MEAN,
        "max_tokens": 64,
        "normalize": False,
    }
    return EmbeddingModelSpec(**{**fields, **overrides})


class TestEmbedder:
    def test_mean_pooling_ignores_padding(self, loads):
        vectors = TransformerEmbedder(_spec())(["a", "b"])
        assert vectors[0] == pytest.approx([3.0, 4.0 / 3.0])
        assert vectors[1] == pytest.approx([0.0, 3.0])

    def test_cls_pooling_takes_the_first_position(self, loads):
        vectors = TransformerEmbedder(_spec(pooling=Pooling.CLS))(["a", "b"])
        assert vectors == [[3.0, 4.0], [0.0, 2.0]]

    def test_normalised_vectors_have_unit_length(self, loads):
        vectors = TransformerEmbedder(_spec(pooling=Pooling.CLS, normalize=True))(["a"])
        assert vectors[0] == pytest.approx([0.6, 0.8])
        assert math.hypot(*vectors[0]) == pytest.approx(1.0)

    def test_queries_and_passages_get_their_prefixes(self, loads):
        embedder = TransformerEmbedder(
            _spec(query_prefix="query: ", passage_prefix="passage: ")
        )
        embedder.embed_queries(["who"])
        embedder.embed_passages(["text"])
        texts = [call["texts"] for call in loads.tokenizer.calls]
        assert texts == [["query: who"], ["passage: text"]]

    def test_no_prefix_means_the_text_as_is(self, loads):
        embedder = TransformerEmbedder(_spec())
        embedder.embed_queries(["who"])
        assert loads.tokenizer.calls[0]["texts"] == ["who"]

    def test_inputs_are_truncated_at_the_model_window(self, loads):
        TransformerEmbedder(_spec(max_tokens=77))(["a"])
        call = loads.tokenizer.calls[0]
        assert call["max_length"] == 77
        assert call["truncation"] is True

    def test_a_pinned_revision_reaches_both_loads(self, loads):
        TransformerEmbedder(_spec())
        TransformerEmbedder(_spec(revision="abc"))
        assert [c.get("revision") for c in loads] == [None, None, "abc", "abc"]

    def test_the_model_loads_in_float32(self, loads):
        TransformerEmbedder(_spec())
        assert loads[1]["dtype"] is torch.float32


class TestEmbedderCache:
    @pytest.fixture(autouse=True)
    def _empty_cache(self, monkeypatch):
        built: list[str] = []

        class Recording:
            def __init__(self, spec):
                built.append(spec.name)

        monkeypatch.setattr(embedder_module, "TransformerEmbedder", Recording)
        monkeypatch.setattr(embedder_module, "_embedders", OrderedDict())
        self.built = built

    def test_one_load_per_model_name(self):
        first = get_embedder(get_embedding_model(E5_SMALL))
        again = get_embedder(get_embedding_model(E5_SMALL))
        other = get_embedder(get_embedding_model(MINILM))
        assert first is again
        assert other is not first
        assert self.built == [E5_SMALL, MINILM]

    def test_nothing_loads_until_first_use(self):
        assert self.built == []


class _Loader:
    __name__ = "Loader"

    def __init__(self, fail_local: bool) -> None:
        self.fail_local = fail_local
        self.calls: list[dict[str, Any]] = []

    def from_pretrained(self, name, **kwargs):
        self.calls.append(kwargs)
        if kwargs.get("local_files_only") and self.fail_local:
            raise OSError("not cached")
        return name


class TestLoadHf:
    def test_cache_hit_never_downloads(self):
        loader = _Loader(fail_local=False)
        load_hf(loader, "m")
        assert [c.get("local_files_only") for c in loader.calls] == [True]

    def test_cache_miss_downloads_without_a_token(self):
        loader = _Loader(fail_local=True)
        load_hf(loader, "m", revision="abc")
        assert [c.get("local_files_only") for c in loader.calls] == [True, None]
        assert all(c["token"] is False for c in loader.calls)
        assert all(c["revision"] == "abc" for c in loader.calls)
