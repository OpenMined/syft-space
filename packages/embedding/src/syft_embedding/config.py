"""The service's settings.

Each one is a ``SYFT_EMBEDDING_*`` environment variable and a flag of the
``syft-embedding`` command; the flags are generated from this class.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class BackendKind(StrEnum):
    """Which backend produces the vectors."""

    LOCAL = "local"  # a model loaded inside the service
    REMOTE = "remote"  # a hosted or self-hosted model, called over the network
    FAKE = "fake"  # deterministic vectors without a model, for tests


class Settings(BaseSettings):
    """One service instance serves one model, chosen here at start."""

    model_config = SettingsConfigDict(env_prefix="SYFT_EMBEDDING_", extra="ignore")

    backend: BackendKind = Field(
        default=BackendKind.LOCAL, description="Which backend produces the vectors."
    )
    model: str | None = Field(
        default=None, description="The model to serve. Unset: the backend's default."
    )
    max_tokens: int | None = Field(
        default=None,
        gt=0,
        description="Lower the model's token limit. Unset: the model's own.",
    )
    dimensions: int | None = Field(
        default=None,
        gt=0,
        description="Shorten the vectors. Unset: the model's own size.",
    )

    # The local backend: where the model comes from and where it runs.
    revision: str | None = Field(
        default=None, description="A hub commit, to pin the exact weights."
    )
    device: str = Field(
        default="cpu", description='Where the model runs: "cpu", "cuda" or "mps".'
    )
    cache_dir: str | None = Field(
        default=None, description="Where downloaded models are kept."
    )
    trust_remote_code: bool = Field(
        default=False, description="Let the model run code from its hub repository."
    )
    query_prefix: str | None = Field(
        default=None,
        description='Text put in front of a query; "" for none. Unset: by model.',
    )
    document_prefix: str | None = Field(
        default=None,
        description='Text put in front of a document; "" for none. Unset: by model.',
    )

    host: str = Field(default="127.0.0.1", description="The address to listen on.")
    port: int = Field(
        default=8090, gt=0, lt=65536, description="The port to listen on."
    )

    @field_validator("model", "revision", "cache_dir", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        # An empty variable (``SYFT_EMBEDDING_MODEL=``) means "not set". The
        # prefixes are left out: an empty prefix says "none", which is a value.
        return None if value == "" else value

    @field_validator("device", mode="before")
    @classmethod
    def _empty_is_default(cls, value: object) -> object:
        return cls.model_fields["device"].default if value == "" else value
