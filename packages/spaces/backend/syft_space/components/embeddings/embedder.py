"""Embeddings from a Hugging Face checkpoint, shaped by its registry entry.

Runs on CPU torch (already installed with docling). Models load lazily and
stay loaded for the process, one per name, so datasets built with different
models share a process without reloading each other's.
"""

from __future__ import annotations

import gc
import threading
from collections import OrderedDict
from typing import Any

from loguru import logger

from syft_space.components.embeddings import sparse as sparse_module
from syft_space.components.embeddings.hf_imports import ensure_transformers
from syft_space.components.embeddings.registry import (
    EmbeddingModelSpec,
    Pooling,
)
from syft_space.components.embeddings.sparse import SparseWeights
from syft_space.config import app_settings

_BATCH_SIZE = 16


def load_hf(loader: Any, model_name: str, **kwargs: Any) -> Any:
    """Load from the local HF cache, else download; never sends a token.

    The repos are public: an expired token would only turn a cache hit into
    a 401 (see the chunker's prose tokenizer).
    """
    try:
        return loader.from_pretrained(
            model_name, token=False, local_files_only=True, **kwargs
        )
    except Exception:
        logger.info(f"{model_name} not in the local HF cache; downloading it.")
    return loader.from_pretrained(model_name, token=False, **kwargs)


class TransformerEmbedder:
    """Pooled (and, per the card, L2-normalised) vectors from one model.

    Callers add the model's query / passage prefixes; see ``embed_queries``
    and ``embed_passages``.
    """

    def __init__(self, spec: EmbeddingModelSpec) -> None:
        try:
            import torch

            ensure_transformers()
            from transformers import AutoModel, AutoTokenizer
        except ImportError as e:
            raise ImportError("torch and transformers required for embeddings") from e

        self.spec = spec
        self._torch = torch
        kwargs = spec.hf_options()
        self._tokenizer = load_hf(AutoTokenizer, spec.name, **kwargs)
        # Some checkpoints are stored in float16 (gte), which is slow on CPU.
        self._model = load_hf(
            AutoModel, spec.name, dtype=torch.float32, **kwargs
        ).eval()
        self._head: Any = None
        self._head_lock = threading.Lock()

    def embed_queries(self, texts: list[str]) -> list[list[float]]:
        return self([self.spec.query_prefix + t for t in texts])

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return self([self.spec.passage_prefix + t for t in texts])

    def __call__(self, texts: list[str]) -> list[list[float]]:
        return self.encode(texts)[0]

    def encode(
        self, texts: list[str], *, sparse: bool = False
    ) -> tuple[list[list[float]], list[SparseWeights] | None]:
        """Dense vectors and, when asked and the model has the head, the
        lexical weights of each text from the same forward pass."""
        torch = self._torch
        head = self._sparse_head() if sparse else None
        vectors: list[list[float]] = []
        weights: list[SparseWeights] = []
        for start in range(0, len(texts), _BATCH_SIZE):
            batch = self._tokenizer(
                texts[start : start + _BATCH_SIZE],
                max_length=self.spec.max_tokens,
                padding=True,
                truncation=True,
                return_tensors="pt",
            )
            with torch.inference_mode():
                hidden = self._model(**batch).last_hidden_state
            pooled = self._pool(hidden, batch["attention_mask"])
            if self.spec.normalize:
                pooled = torch.nn.functional.normalize(pooled, p=2, dim=1)
            vectors.extend(pooled.tolist())
            if head is not None:
                weights.extend(
                    sparse_module.token_weights(
                        head,
                        hidden,
                        batch["input_ids"],
                        batch["attention_mask"],
                        self._special_ids(),
                    )
                )
        return vectors, (weights if head is not None else None)

    def _sparse_head(self) -> Any:
        if not self.spec.sparse:
            raise ValueError(f"{self.spec.name} has no lexical weights")
        with self._head_lock:
            if self._head is None:
                self._head = sparse_module.load_head(
                    self.spec.name, self._model.config.hidden_size
                )
        return self._head

    def _special_ids(self) -> set[int]:
        tokenizer = self._tokenizer
        ids = (
            getattr(tokenizer, name, None)
            for name in ("cls_token_id", "eos_token_id", "pad_token_id", "unk_token_id")
        )
        return {int(i) for i in ids if i is not None}

    def _pool(self, hidden: Any, attention_mask: Any) -> Any:
        if self.spec.pooling is Pooling.CLS:
            return hidden[:, 0]
        mask = attention_mask.unsqueeze(-1).to(hidden.dtype)
        return (hidden * mask).sum(dim=1) / mask.sum(dim=1).clamp(min=1e-9)


# Most recently used last.
_embedders: OrderedDict[str, TransformerEmbedder] = OrderedDict()
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def get_embedder(spec: EmbeddingModelSpec) -> TransformerEmbedder:
    """The process-wide embedder for ``spec``, loaded on first use.

    A lock per model: loading one model does not hold up a dataset that
    embeds with another. With ``embedding_models_in_memory`` set, the least
    recently used model is dropped before another loads, so a Space with
    datasets on many models fits its memory.
    """
    with _locks_guard:
        embedder = _embedders.get(spec.name)
        if embedder is not None:
            _embedders.move_to_end(spec.name)
            return embedder
        lock = _locks.setdefault(spec.name, threading.Lock())
    with lock:
        with _locks_guard:
            embedder = _embedders.get(spec.name)
        if embedder is None:
            _evict_for_one_more()
            embedder = TransformerEmbedder(spec)
            with _locks_guard:
                _embedders[spec.name] = embedder
    return embedder


def _evict_for_one_more() -> None:
    limit = app_settings.embedding_models_in_memory
    if limit <= 0:
        return
    with _locks_guard:
        while len(_embedders) >= limit:
            name, _ = _embedders.popitem(last=False)
            logger.info(f"Unloading embedding model {name} to make room")
    gc.collect()
