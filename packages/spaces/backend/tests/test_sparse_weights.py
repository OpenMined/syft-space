"""bge-m3 lexical weights from the embedder, with a stand-in model and head:
nothing is downloaded."""

from __future__ import annotations

import pytest
import torch

from syft_space.components.embeddings import embedder as embedder_module
from syft_space.components.embeddings import sparse as sparse_module
from syft_space.components.embeddings.embedder import TransformerEmbedder
from syft_space.components.embeddings.registry import (
    EmbeddingModelSpec,
    Pooling,
    get_embedding_model,
)
from syft_space.components.embeddings.sparse import lexical_score, token_weights

CLS, PAD, EOS = 0, 1, 2
# One text: <s> 7 9 7 </s> <pad>; the hidden state's first dim is the weight.
_IDS = torch.tensor([[CLS, 7, 9, 7, EOS, PAD]])
_MASK = torch.tensor([[1, 1, 1, 1, 1, 0]])
_HIDDEN = torch.tensor(
    [[[5.0, 0.0], [0.5, 1.0], [-2.0, 1.0], [0.8, 0.0], [3.0, 0.0], [9.0, 0.0]]]
)


def _head() -> torch.nn.Linear:
    head = torch.nn.Linear(2, 1)
    with torch.no_grad():
        head.weight.copy_(torch.tensor([[1.0, 0.0]]))
        head.bias.zero_()
    return head


def test_weights_are_relu_max_over_positions_without_special_tokens():
    weights = token_weights(_head(), _HIDDEN, _IDS, _MASK, {CLS, PAD, EOS})
    # Token 7 at 0.5 and 0.8 keeps 0.8; token 9 is negative, dropped.
    assert weights == [{7: pytest.approx(0.8)}]


def test_lexical_score_sums_products_of_shared_tokens():
    assert lexical_score({1: 0.5, 2: 2.0}, {2: 0.25, 3: 9.0}) == pytest.approx(0.5)


class _Tokenizer:
    cls_token_id, pad_token_id, eos_token_id, unk_token_id = CLS, PAD, EOS, 3

    def __call__(self, texts, **kwargs):
        return {"input_ids": _IDS, "attention_mask": _MASK}


class _Model:
    config = type("Config", (), {"hidden_size": 2})()

    def eval(self):
        return self

    def __call__(self, input_ids, attention_mask):
        return type("Out", (), {"last_hidden_state": _HIDDEN})()


@pytest.fixture
def fake_m3(monkeypatch):
    monkeypatch.setattr(
        embedder_module,
        "load_hf",
        lambda loader, name, **kw: (
            _Tokenizer() if "Tokenizer" in loader.__name__ else _Model()
        ),
    )
    loaded: list[tuple[str, int]] = []

    def load_head(name, hidden_size):
        loaded.append((name, hidden_size))
        return _head()

    monkeypatch.setattr(sparse_module, "load_head", load_head)
    return loaded


def _spec(sparse: bool) -> EmbeddingModelSpec:
    return EmbeddingModelSpec(
        name="test/m3",
        label="m3",
        dimension=2,
        pooling=Pooling.CLS,
        max_tokens=16,
        sparse=sparse,
    )


def test_encode_returns_dense_and_sparse_from_one_pass(fake_m3):
    embedder = TransformerEmbedder(_spec(sparse=True))
    vectors, weights = embedder.encode(["x"], sparse=True)
    assert vectors == [[1.0, 0.0]]
    assert weights == [{7: pytest.approx(0.8)}]
    assert embedder.encode(["x"])[1] is None
    embedder.encode(["x"], sparse=True)
    assert fake_m3 == [("test/m3", 2)]


def test_a_model_without_the_head_refuses_sparse(fake_m3):
    with pytest.raises(ValueError, match="no lexical weights"):
        TransformerEmbedder(_spec(sparse=False)).encode(["x"], sparse=True)


def test_only_bge_m3_has_lexical_weights():
    assert get_embedding_model("BAAI/bge-m3").sparse
    assert not get_embedding_model("intfloat/multilingual-e5-large").sparse
