"""The service's settings, read from ``SYFT_EMBEDDING_*`` environment variables."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field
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

    host: str = "127.0.0.1"
    port: int = Field(default=8090, gt=0, lt=65536)
