"""Search profile and file check API schemas."""

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

# Names per file check; the benchmark client batches under it.
MAX_CHECKED_FILES = 2000

FingerprintSource = Literal["stored", "computed"]


class DatasetRef(BaseModel):
    id: UUID
    name: str
    type: str = Field(..., description="The dataset type (dtype)")
    vector_store: str


class ChunkingProfile(BaseModel):
    tokenizer: str = Field(..., description="The model whose tokenizer sizes chunks")
    chunk_size: int = Field(..., description="Tokens per chunk, overlap included")
    chunk_overlap: int


class IndexProfile(BaseModel):
    """How the dataset's chunks were cut and embedded, as resolved."""

    embedding_model: str
    embedding_dimension: int
    legacy: bool = Field(
        ..., description="Created before index settings existed; legacy defaults"
    )
    collection_model: str | None = Field(
        default=None,
        description="The model the collection recorded at creation; null for a "
        "legacy collection or none yet",
    )
    collection_dimension: int | None = Field(
        default=None, description="The vector size Chroma recorded on first write"
    )
    chunking: ChunkingProfile
    hnsw: dict[str, Any] = Field(
        default_factory=dict,
        description="HNSW build parameters: the collection's own configuration, "
        "else the dataset's settings",
    )


class SearchProfile(BaseModel):
    """Search-time settings. A query's ``limit`` and ``similarity_threshold``
    override the defaults."""

    top_k_default: int
    similarity_threshold_default: float
    ef_search: int | None = None
    hybrid: dict[str, Any] | None = Field(
        default=None,
        description="{mode, rrf_k, weights} as searches run; only the mode when "
        "off; null for a store this Space does not search",
    )
    dataset_settings: dict[str, Any] = Field(
        default_factory=dict,
        description="The dataset's search-section settings, as configured",
    )


class CorpusProfile(BaseModel):
    documents: int
    chunks: int
    fingerprint: str
    fingerprint_scheme: str
    content_fingerprints: Literal["stored", "computed", "mixed", "none"] = Field(
        ...,
        description="Whether the per-document fingerprints were read from chunk "
        "metadata, computed from chunk texts, or both",
    )


class SearchProfileResponse(BaseModel):
    endpoint: str
    response_type: str = Field(
        description="raw, summary or both; a summary endpoint returns no references"
    )
    dataset: DatasetRef
    space_version: str
    index: IndexProfile | None = Field(
        default=None, description="Null for a store this Space does not index"
    )
    search: SearchProfile
    filterable_fields: list[str] | None
    pending_index_settings: dict[str, Any] | None = Field(
        default=None,
        description="Index settings saved but not applied until a re-ingest; "
        "the profile describes the applied ones",
    )
    corpus: CorpusProfile | None = None
    hybrid_index: dict[str, Any] | None = Field(
        default=None,
        description="The word index hybrid search reads: while it is not ready "
        "a hybrid search runs vector-only. Not in the fingerprint",
    )
    fingerprint: str = Field(
        ..., description="sha256 of the canonical JSON of the comparable fields"
    )
    settings_fingerprint: str = Field(
        ..., description="The same without the corpus: equal settings, any corpus"
    )
    fingerprint_fields: list[str]


class FileCheckRequest(BaseModel):
    files: list[str] = Field(
        ...,
        min_length=1,
        max_length=MAX_CHECKED_FILES,
        description="File names or absolute paths",
    )


class CheckedDocument(BaseModel):
    doc_id: str
    file_name: str
    absolute_path: str
    chunks: int
    content_sha256: str
    fingerprint_source: FingerprintSource


class CheckedFile(BaseModel):
    file: str
    present: bool
    chunks: int | None = Field(
        default=None, description="Of the one matching document; null otherwise"
    )
    content_sha256: str | None = Field(
        default=None, description="Of the one matching document; null otherwise"
    )
    documents: list[CheckedDocument] = Field(
        default_factory=list,
        description="Every matching document; more than one when a name is ambiguous",
    )


class FileCheckResponse(BaseModel):
    endpoint: str
    dataset_id: UUID
    scheme: str
    files: list[CheckedFile]
