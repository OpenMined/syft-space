"""The core: holds the backend, tracks its loading, and guards each request."""

from __future__ import annotations

import asyncio
from enum import StrEnum
from pathlib import Path

from loguru import logger

from syft_embedding.backend import Backend, EmbedResult, InputType, ModelInfo

# The most texts one request may carry, as in the OpenAI API.
MAX_INPUTS = 2048


class ServiceState(StrEnum):
    LOADING = "loading"
    READY = "ready"
    FAILED = "failed"


class NotReadyError(Exception):
    """The model is still loading, or its loading failed."""


class ModelNotServedError(Exception):
    """The request names a model this instance does not serve."""

    def __init__(self, requested: str, served: str) -> None:
        super().__init__(
            f"model {requested!r} is not served here; this instance serves {served!r}"
        )
        self.requested = requested
        self.served = served


class InvalidInputError(Exception):
    """The request's texts cannot be embedded as sent."""


class EmbeddingService:
    """One backend, one model. Loading runs in the background after ``start``."""

    def __init__(self, backend: Backend) -> None:
        self._backend = backend
        self._state = ServiceState.LOADING
        self._error: str | None = None
        self._load_task: asyncio.Task[None] | None = None

    @property
    def state(self) -> ServiceState:
        return self._state

    @property
    def error(self) -> str | None:
        """Why loading failed, when ``state`` is ``FAILED``."""
        return self._error

    def start(self) -> None:
        """Begin loading the model; ``state`` tells when it is done."""
        self._load_task = asyncio.create_task(self._load())

    async def wait_loaded(self) -> None:
        """Return once loading has ended, well or badly."""
        if self._load_task is not None:
            await self._load_task

    async def stop(self) -> None:
        if self._load_task is not None and not self._load_task.done():
            self._load_task.cancel()
            await asyncio.gather(self._load_task, return_exceptions=True)
        await self._backend.close()

    async def _load(self) -> None:
        try:
            await self._backend.load()
        except Exception as exc:  # any failure leaves us not ready
            self._error = f"{type(exc).__name__}: {exc}"
            self._state = ServiceState.FAILED
            logger.exception("embedding model failed to load")
            return
        self._state = ServiceState.READY
        info = self._backend.info
        logger.info(
            "embedding model ready: {} ({} dimensions, {} tokens)",
            info.id,
            info.dimension,
            info.max_tokens,
        )

    def models(self) -> list[ModelInfo]:
        """The models served here: one for now, a list so more can follow."""
        self._require_ready()
        return [self._backend.info]

    def tokenizer_file(self, name: str, model: str | None = None) -> Path | None:
        """A tokenizer file of the served model, or None if it has no such file."""
        self._require_ready()
        self._require_served(model)
        return self._backend.tokenizer_file(name)

    async def embed(
        self,
        model: str,
        texts: list[str],
        input_type: InputType,
        truncate: bool = False,
    ) -> EmbedResult:
        self._require_ready()
        self._require_served(model)
        if not texts:
            raise InvalidInputError("input is empty")
        if len(texts) > MAX_INPUTS:
            raise InvalidInputError(
                f"input has {len(texts)} texts; at most {MAX_INPUTS} per request"
            )
        for index, text in enumerate(texts):
            if not text:
                raise InvalidInputError(f"input {index} is an empty string")
        return await self._backend.embed(texts, input_type, truncate)

    def _require_served(self, model: str | None) -> None:
        served = self._backend.info.id
        if model is not None and model != served:
            raise ModelNotServedError(model, served)

    def _require_ready(self) -> None:
        if self._state is ServiceState.LOADING:
            raise NotReadyError("the model is still loading")
        if self._state is ServiceState.FAILED:
            raise NotReadyError(f"the model failed to load: {self._error}")
