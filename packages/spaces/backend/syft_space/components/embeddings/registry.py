"""The embedding models a ChromaDB-backed dataset may be built with.

Each entry restates the model card: vector size, how token states pool into
one vector, the prefixes the model was trained with, and its token window.
The embedder and the chunker both read it, so a dataset's chunks are sized in
the tokens of the model that embeds them.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final


class Pooling(StrEnum):
    MEAN = "mean"
    CLS = "cls"


# [CLS]/<s> and [SEP]/</s>: added by the tokenizer to every input.
SPECIAL_TOKENS: Final = 2

# Chunk size before per-dataset settings existed; still the default.
BASE_CHUNK_TOKENS: Final = 256


@dataclass(frozen=True)
class EmbeddingModelSpec:
    name: str
    label: str
    dimension: int
    pooling: Pooling
    max_tokens: int
    normalize: bool = True
    query_prefix: str = ""
    passage_prefix: str = ""
    # Tokens the passage prefix costs, so a chunk plus prefix fits the window.
    passage_prefix_tokens: int = 0
    # The checkpoint ships a head that turns token states into lexical
    # weights (bge-m3's ``sparse_linear.pt``); see ``embeddings.sparse``.
    sparse: bool = False
    # A pinned Hub commit; None — the repo's latest. A repo that changes
    # under the same name can stop loading with the installed transformers.
    revision: str | None = None

    def hf_options(self) -> dict[str, Any]:
        """What ``from_pretrained`` needs beyond the name."""
        return {"revision": self.revision} if self.revision else {}

    @property
    def max_chunk_tokens(self) -> int:
        """The largest chunk that is embedded without truncation."""
        return self.max_tokens - SPECIAL_TOKENS - self.passage_prefix_tokens

    @property
    def default_chunk_tokens(self) -> int:
        return min(BASE_CHUNK_TOKENS, self.max_chunk_tokens)


_E5_PREFIXES = {
    "query_prefix": "query: ",
    "passage_prefix": "passage: ",
    "passage_prefix_tokens": 2,
}

EMBEDDING_MODELS: Final[dict[str, EmbeddingModelSpec]] = {
    spec.name: spec
    for spec in (
        EmbeddingModelSpec(
            name="sentence-transformers/all-MiniLM-L6-v2",
            label="all-MiniLM-L6-v2 (English)",
            dimension=384,
            pooling=Pooling.MEAN,
            max_tokens=256,
        ),
        EmbeddingModelSpec(
            name="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
            label="paraphrase-multilingual-MiniLM-L12-v2",
            dimension=384,
            pooling=Pooling.MEAN,
            max_tokens=128,
            normalize=False,
        ),
        EmbeddingModelSpec(
            name="intfloat/multilingual-e5-small",
            label="multilingual-e5-small",
            dimension=384,
            pooling=Pooling.MEAN,
            max_tokens=512,
            **_E5_PREFIXES,
        ),
        EmbeddingModelSpec(
            name="Alibaba-NLP/gte-multilingual-base",
            label="gte-multilingual-base",
            dimension=768,
            pooling=Pooling.CLS,
            max_tokens=8192,
            # The first commit for transformers' native Gte (>= 5.23); the
            # model's own code before it does not run on transformers 5.
            revision="6dde5e2ebcac02a5459a3cf310346901fa1dc8ff",
        ),
        EmbeddingModelSpec(
            name="intfloat/multilingual-e5-large",
            label="multilingual-e5-large",
            dimension=1024,
            pooling=Pooling.MEAN,
            max_tokens=512,
            **_E5_PREFIXES,
        ),
        EmbeddingModelSpec(
            name="BAAI/bge-m3",
            label="bge-m3 (dense)",
            dimension=1024,
            pooling=Pooling.CLS,
            max_tokens=8192,
            sparse=True,
        ),
    )
}

# The search-quality study: bge-m3 with its sparse weights in the hybrid
# and 256-token chunks retrieved best across the measured publishers.
DEFAULT_EMBEDDING_MODEL: Final = "BAAI/bge-m3"
# What a new dataset searches with when its model has sparse weights;
# written in at creation like the model (``ChromaDBLocalBinding``).
DEFAULT_SPARSE_HYBRID_MODE: Final = "sparse"

# What a collection without a stored model was embedded with: the one model
# the store used before the model became a dataset setting. Not the same
# constant as the default, which may change; this one may not.
LEGACY_EMBEDDING_MODEL: Final = "intfloat/multilingual-e5-large"


# How a dataset from before the settings is chunked: the chunker's original
# tokenizer and size. Its collection holds such chunks, so new items get the
# same, whatever model embeds them.
LEGACY_CHUNK_TOKENIZER: Final = "sentence-transformers/all-MiniLM-L6-v2"
LEGACY_CHUNK_TOKENS: Final = 256


def get_embedding_model(name: str) -> EmbeddingModelSpec:
    try:
        return EMBEDDING_MODELS[name]
    except KeyError:
        raise ValueError(
            f"Unknown embedding model {name!r}; choose one of: "
            + ", ".join(EMBEDDING_MODELS)
        ) from None
