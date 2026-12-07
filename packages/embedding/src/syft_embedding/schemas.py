"""The wire shapes: OpenAI's embeddings contract, with our fields on top."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from syft_embedding.backend import InputType


class EmbeddingRequest(BaseModel):
    # OpenAI clients send fields we do not use (user, dimensions, ...).
    model_config = ConfigDict(extra="ignore")

    model: str
    input: str | list[str]
    encoding_format: Literal["float"] = "float"
    # Ours: whether the texts are searched for or searched in.
    input_type: InputType = InputType.DOCUMENT
    # Ours: cut an over-long text at the model's limit instead of rejecting it.
    truncate: bool = False


class EmbeddingItem(BaseModel):
    object: Literal["embedding"] = "embedding"
    index: int
    embedding: list[float]


class Usage(BaseModel):
    prompt_tokens: int
    total_tokens: int


class EmbeddingResponse(BaseModel):
    object: Literal["list"] = "list"
    data: list[EmbeddingItem]
    model: str
    usage: Usage


class TokenizerOut(BaseModel):
    kind: str
    id: str
    files: list[str]


class ModelOut(BaseModel):
    object: Literal["model"] = "model"
    id: str
    dimension: int
    max_tokens: int
    tokenizer: TokenizerOut


class InfoResponse(BaseModel):
    object: Literal["list"] = "list"
    data: list[ModelOut]


class HealthResponse(BaseModel):
    status: Literal["ready", "loading", "failed"]
    error: str | None = None


class ErrorBody(BaseModel):
    message: str
    type: str
    param: str | None = None
    code: str | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody
