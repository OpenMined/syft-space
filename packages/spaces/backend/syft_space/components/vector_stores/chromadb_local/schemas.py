"""Configuration schema for the ChromaDB local vector store."""

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from syft_space.components.embeddings.registry import (
    DEFAULT_EMBEDDING_MODEL,
    EMBEDDING_MODELS,
    LEGACY_CHUNK_TOKENIZER,
    LEGACY_CHUNK_TOKENS,
    LEGACY_EMBEDDING_MODEL,
    EmbeddingModelSpec,
    get_embedding_model,
)
from syft_space.components.shared.config_flags import Section, Visibility, cfg_flags
from syft_space.config import app_settings

# Index settings shape the stored chunks and vectors: an edit is held as
# pending until a re-ingest. Search settings, hybrid search included, apply
# to the next query.
INDEX_SECTION = Section.INDEX.value
SEARCH_SECTION = Section.SEARCH.value

# What Chroma uses for an HNSW collection's ef_search when none is set.
CHROMA_DEFAULT_EF_SEARCH = 100

HybridMode = Literal["off", "bm25", "sparse"]
# The k of Cormack et al.'s reciprocal rank fusion.
DEFAULT_RRF_K = 60
DEFAULT_LEXICAL_WEIGHT = 1.0

EmbeddingModelName = Literal[tuple(EMBEDDING_MODELS)]  # type: ignore[valid-type]


def _model_choices() -> list[dict[str, Any]]:
    return [
        {
            "value": spec.name,
            "label": spec.label,
            "dimension": spec.dimension,
            "maxChunkSize": spec.max_chunk_tokens,
            "defaultChunkSize": spec.default_chunk_tokens,
        }
        for spec in EMBEDDING_MODELS.values()
    ]


def default_http_port() -> int:
    """Default ChromaDB port (``SYFT_CHROMADB_HTTP_PORT``)."""
    return app_settings.chromadb_http_port


class ChromaDBLocalVectorStoreConfiguration(BaseModel):
    """Configuration for the ChromaDB local vector store.

    Narrow vector-store-only config (no source-axis fields); the binding
    composes it with the source's. ``http_port`` is overlaid from the
    shared provisioner, so it is internal: stored, never shown.
    """

    collection_name: str = Field(
        ...,
        alias="collectionName",
        description="Name of the ChromaDB collection (alphanumeric and underscores only)",
    )
    http_port: int = Field(
        default_factory=default_http_port,
        alias="httpPort",
        description="ChromaDB server HTTP port",
        json_schema_extra=cfg_flags(visibility=Visibility.INTERNAL),
    )

    embedding_model: EmbeddingModelName | None = Field(
        default=None,
        alias="embeddingModel",
        title="Embedding model",
        description="Model that embeds chunks and queries; sets the vector size",
        json_schema_extra=cfg_flags(
            editable=True,
            section=INDEX_SECTION,
            models=_model_choices(),
            unsetMeans=LEGACY_EMBEDDING_MODEL,
            unsetChunking={
                "tokenizer": LEGACY_CHUNK_TOKENIZER,
                "chunkSize": LEGACY_CHUNK_TOKENS,
                "chunkOverlap": 0,
            },
            createDefault=DEFAULT_EMBEDDING_MODEL,
        ),
    )
    chunk_size: int | None = Field(
        default=None,
        alias="chunkSize",
        ge=16,
        title="Chunk size",
        description="Chunk length in the model's tokens, overlap included",
        json_schema_extra=cfg_flags(editable=True, section=INDEX_SECTION),
    )
    chunk_overlap: int = Field(
        default=0,
        alias="chunkOverlap",
        ge=0,
        title="Overlap",
        description="Tokens each chunk repeats from the one before it",
        json_schema_extra=cfg_flags(editable=True, section=INDEX_SECTION),
    )
    hnsw_construction_ef: int | None = Field(
        default=None,
        alias="hnswConstructionEf",
        ge=4,
        le=2000,
        title="HNSW construction ef",
        description="Candidates kept while building the graph; unset uses Chroma's default (100)",
        json_schema_extra=cfg_flags(
            editable=True, section=INDEX_SECTION, advanced=True
        ),
    )
    hnsw_max_neighbors: int | None = Field(
        default=None,
        alias="hnswMaxNeighbors",
        ge=2,
        le=256,
        title="HNSW max neighbors (M)",
        description="Links per node in the graph; unset uses Chroma's default (16)",
        json_schema_extra=cfg_flags(
            editable=True, section=INDEX_SECTION, advanced=True
        ),
    )
    hnsw_search_ef: int | None = Field(
        default=None,
        alias="hnswSearchEf",
        ge=1,
        le=10000,
        title="HNSW search ef",
        description=(
            "Candidates examined per query: higher finds more of the true "
            "nearest chunks, slower; unset uses Chroma's default (100)"
        ),
        json_schema_extra=cfg_flags(editable=True, section=SEARCH_SECTION),
    )
    hybrid_mode: HybridMode = Field(
        default="off",
        alias="hybridMode",
        title="Hybrid search",
        description=(
            "Fuses vector results with a word match by reciprocal rank: bm25 "
            "(any model) or sparse (bge-m3's lexical weights)"
        ),
        json_schema_extra=cfg_flags(
            editable=True,
            section=SEARCH_SECTION,
            sparseModels=[n for n, s in EMBEDDING_MODELS.items() if s.sparse],
        ),
    )
    rrf_k: int | None = Field(
        default=None,
        alias="rrfK",
        ge=1,
        le=1000,
        title="RRF k",
        description=(
            "Rank constant of the fusion: higher flattens the gap between "
            f"top and lower ranks; unset uses {DEFAULT_RRF_K}"
        ),
        json_schema_extra=cfg_flags(
            editable=True, section=SEARCH_SECTION, advanced=True
        ),
    )
    hybrid_lexical_weight: float | None = Field(
        default=None,
        alias="hybridLexicalWeight",
        ge=0,
        le=10,
        title="Word match weight",
        description=(
            "Weight of the word match against the vector's 1 in the fusion; "
            "unset uses 1"
        ),
        json_schema_extra=cfg_flags(
            editable=True, section=SEARCH_SECTION, advanced=True
        ),
    )

    model_config = {"populate_by_name": True}

    @model_validator(mode="after")
    def validate_chunking(self) -> "ChromaDBLocalVectorStoreConfiguration":
        """Chunk plus overlap must fit the model's window, overlap within half."""
        spec = self.model_spec
        if self.chunk_size is not None and self.chunk_size > spec.max_chunk_tokens:
            raise ValueError(
                f"chunkSize {self.chunk_size} exceeds what {spec.name} embeds "
                f"without truncation ({spec.max_chunk_tokens} tokens)"
            )
        if self.chunk_overlap > self.chunk_tokens // 2:
            raise ValueError(
                f"chunkOverlap {self.chunk_overlap} must be at most half the "
                f"chunk size ({self.chunk_tokens // 2})"
            )
        return self

    @property
    def is_legacy(self) -> bool:
        """Created before the index settings existed: none stored."""
        return self.embedding_model is None

    @property
    def model_spec(self) -> EmbeddingModelSpec:
        return get_embedding_model(self.embedding_model or LEGACY_EMBEDDING_MODEL)

    @property
    def chunk_tokenizer(self) -> str:
        """The model whose tokenizer sizes chunks: the embedding model's own,
        or the original chunker's for a legacy dataset."""
        return LEGACY_CHUNK_TOKENIZER if self.is_legacy else self.model_spec.name

    @property
    def chunk_tokens(self) -> int:
        if self.chunk_size:
            return self.chunk_size
        if self.is_legacy:
            return LEGACY_CHUNK_TOKENS
        return self.model_spec.default_chunk_tokens

    def hnsw_configuration(self) -> dict[str, Any]:
        """Chroma's ``configuration["hnsw"]`` for a new collection."""
        hnsw: dict[str, Any] = {"space": "cosine"}
        if self.hnsw_construction_ef is not None:
            hnsw["ef_construction"] = self.hnsw_construction_ef
        if self.hnsw_max_neighbors is not None:
            hnsw["max_neighbors"] = self.hnsw_max_neighbors
        if self.hnsw_search_ef is not None:
            hnsw["ef_search"] = self.hnsw_search_ef
        return hnsw

    @property
    def ef_search(self) -> int:
        """The ef_search the collection should run queries with."""
        return self.hnsw_search_ef or CHROMA_DEFAULT_EF_SEARCH

    @property
    def effective_rrf_k(self) -> int:
        return self.rrf_k or DEFAULT_RRF_K

    @property
    def lexical_weight(self) -> float:
        if self.hybrid_lexical_weight is None:
            return DEFAULT_LEXICAL_WEIGHT
        return self.hybrid_lexical_weight

    def hybrid_profile(self) -> dict[str, Any]:
        """``{mode, rrf_k, weights}`` as searches run; only the mode when off."""
        if self.hybrid_mode == "off":
            return {"mode": "off"}
        return {
            "mode": self.hybrid_mode,
            "rrf_k": self.effective_rrf_k,
            "weights": {"vector": 1.0, "lexical": self.lexical_weight},
        }

    @field_validator("collection_name")
    @classmethod
    def validate_collection_name(cls, v: str) -> str:
        """Validate collection name contains only allowed characters."""
        if not re.match(r"^[a-zA-Z0-9_]+$", v):
            raise ValueError(
                "collection_name can only contain letters, numbers, and underscores"
            )
        return v
