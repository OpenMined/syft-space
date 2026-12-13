"""Base for bindings whose vector store is the embedded ChromaDB.

Holds what the ChromaDB-backed bindings share: the store class, the
``collectionName`` default, the index settings written in at creation and
on an edit, and the prefixed collection name. A concrete binding adds its source, name, icon
and description.
"""

from __future__ import annotations

import uuid
from typing import Any, ClassVar

from syft_space.components.dataset_types.interfaces import IngestableDatasetType
from syft_space.components.embeddings.registry import (
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_SPARSE_HYBRID_MODE,
    EMBEDDING_MODELS,
)
from syft_space.components.vector_stores.chromadb_local.chromadb_vector_store import (
    ChromaDBLocalVectorStore,
)


class ChromaDBLocalBinding(IngestableDatasetType):
    """A source paired with the embedded ChromaDB vector store."""

    VECTOR_STORE_CLS: ClassVar[type[ChromaDBLocalVectorStore]] = (
        ChromaDBLocalVectorStore
    )

    @classmethod
    async def validate_configuration(
        cls, configuration: dict[str, Any], *, previous: dict[str, Any] | None = None
    ) -> None:
        """Generate a ``collectionName`` if missing, then validate per axis.

        On create, index settings left out are written in as resolved now, so
        a later change of default never moves an existing dataset; so is the
        hybrid mode: ``sparse`` for a model with sparse weights. An edit
        that clears the chunk size pins the model's default the same way. A
        dataset stored without a model predates the settings and resolves to
        the legacy model and chunking, so nothing is pinned for it.
        """
        if not configuration.get("collectionName") and not configuration.get(
            "collection_name"
        ):
            configuration["collectionName"] = uuid.uuid4().hex
        creating = previous is None
        if creating and _missing(configuration, "embeddingModel", "embedding_model"):
            configuration["embeddingModel"] = DEFAULT_EMBEDDING_MODEL
        if creating and _missing(configuration, "hybridMode", "hybrid_mode"):
            model = configuration.get("embeddingModel") or configuration.get(
                "embedding_model"
            )
            spec = EMBEDDING_MODELS.get(str(model))
            if spec is not None and spec.sparse:
                configuration["hybridMode"] = DEFAULT_SPARSE_HYBRID_MODE
        await super().validate_configuration(configuration, previous=previous)
        if not _missing(configuration, "embeddingModel", "embedding_model"):
            cls._pin_chunking(configuration)

    @classmethod
    def _pin_chunking(cls, configuration: dict[str, Any]) -> None:
        if _missing(configuration, "chunkSize", "chunk_size"):
            _, store_cfg = cls.split_config(configuration)
            resolved = cls.VECTOR_STORE_CLS.CONFIG_MODEL.model_validate(store_cfg)
            configuration["chunkSize"] = resolved.chunk_tokens
        if _missing(configuration, "chunkOverlap", "chunk_overlap"):
            configuration["chunkOverlap"] = 0

    @property
    def collection_name(self) -> str:
        """The (prefixed) collection name from the vector store."""
        return self.vector_store.collection_name


def _missing(configuration: dict[str, Any], printed: str, name: str) -> bool:
    return configuration.get(printed) is None and configuration.get(name) is None


__all__ = ["ChromaDBLocalBinding"]
