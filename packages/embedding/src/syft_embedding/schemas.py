"""The wire shapes: OpenAI's embeddings contract, with our fields on top."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from syft_embedding.backend import InputType, ModelInfo
from syft_embedding.catalog import BUILT_IN
from syft_embedding.input_rules import resolve_prefixes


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
    query_prefix: str
    document_prefix: str

    @classmethod
    def of(cls, info: ModelInfo) -> ModelOut:
        return cls(
            id=info.id,
            dimension=info.dimension,
            max_tokens=info.max_tokens,
            tokenizer=TokenizerOut(
                kind=info.tokenizer.kind,
                id=info.tokenizer.id,
                files=list(info.tokenizer.files),
            ),
            query_prefix=info.query_prefix,
            document_prefix=info.document_prefix,
        )


class InfoResponse(BaseModel):
    object: Literal["list"] = "list"
    data: list[ModelOut]


class BuiltInModelOut(BaseModel):
    object: Literal["model"] = "model"
    id: str
    dimension: int
    max_tokens: int
    multilingual: bool
    size_mb: int
    license: str
    query_prefix: str
    document_prefix: str


class CatalogResponse(BaseModel):
    object: Literal["list"] = "list"
    data: list[BuiltInModelOut]

    @classmethod
    def built_in(cls) -> CatalogResponse:
        """The built-in models, whichever one this instance serves."""
        data = []
        for model in BUILT_IN:
            prefixes = resolve_prefixes(model.id, {})
            data.append(
                BuiltInModelOut(
                    id=model.id,
                    dimension=model.dimension,
                    max_tokens=model.max_tokens,
                    multilingual=model.multilingual,
                    size_mb=model.size_mb,
                    license=model.license,
                    query_prefix=prefixes[InputType.QUERY],
                    document_prefix=prefixes[InputType.DOCUMENT],
                )
            )
        return cls(data=data)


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
