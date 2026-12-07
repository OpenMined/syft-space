"""The service's settings, read from ``SYFT_EMBEDDING_*`` environment variables."""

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

    backend: BackendKind = BackendKind.LOCAL
    # None means the backend's own default model.
    model: str | None = None
    # None means the model's own values.
    max_tokens: int | None = Field(default=None, gt=0)
    dimensions: int | None = Field(default=None, gt=0)

    # The local backend: where the model comes from and where it runs.
    revision: str | None = None  # a hub commit, to pin the exact weights
    device: str | None = None  # e.g. "cpu", "cuda", "mps"; None picks the best
    cache_dir: str | None = None
    trust_remote_code: bool = False
    # What the model expects in front of a query or a document. None means the
    # model's own setting, then the service's table of known models.
    query_prefix: str | None = None
    document_prefix: str | None = None

    @field_validator("model", "revision", "device", "cache_dir", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        # An empty variable (``SYFT_EMBEDDING_DEVICE=``) means "not set". The
        # prefixes are left out: an empty prefix says "none", which is a value.
        return None if value == "" else value

    host: str = "127.0.0.1"
    port: int = Field(default=8090, gt=0, lt=65536)
