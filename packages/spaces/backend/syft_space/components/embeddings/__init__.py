"""Embedding models for the ChromaDB-backed dataset types.

``registry`` is import-light (no torch); ``embedder`` loads models.
"""

from syft_space.components.embeddings.registry import (
    DEFAULT_EMBEDDING_MODEL,
    EMBEDDING_MODELS,
    LEGACY_CHUNK_TOKENIZER,
    LEGACY_CHUNK_TOKENS,
    LEGACY_EMBEDDING_MODEL,
    EmbeddingModelSpec,
    Pooling,
    get_embedding_model,
)

__all__ = [
    "DEFAULT_EMBEDDING_MODEL",
    "EMBEDDING_MODELS",
    "LEGACY_CHUNK_TOKENIZER",
    "LEGACY_CHUNK_TOKENS",
    "LEGACY_EMBEDDING_MODEL",
    "EmbeddingModelSpec",
    "Pooling",
    "get_embedding_model",
]
