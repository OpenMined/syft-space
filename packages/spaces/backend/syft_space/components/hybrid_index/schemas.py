"""Word index status API schema."""

from typing import Literal

from pydantic import BaseModel, Field


class HybridIndexStatus(BaseModel):
    mode: Literal["off", "bm25", "sparse"]
    bm25: Literal["ready", "building", "missing", "stale"] = Field(
        ...,
        description="The FTS5 word index: missing or stale ones are built from "
        "the stored chunks by the next hybrid search or the build route",
    )
    chunks: int = Field(..., description="Chunks in the word index")
    sparse_supported: bool = Field(
        ..., description="The dataset's model has lexical weights (bge-m3)"
    )
    sparse_chunks: int = Field(..., description="Chunks with lexical weights")
    sparse_ready: bool = Field(
        ...,
        description="Every chunk has lexical weights; weights come from ingest, "
        "so chunks indexed before need a re-ingest",
    )
