"""The backends, and the one place that picks between them."""

from __future__ import annotations

from syft_embedding.backend import Backend
from syft_embedding.backends.fake import FakeBackend
from syft_embedding.config import BackendKind, Settings


def build_backend(settings: Settings) -> Backend:
    """The backend ``settings.backend`` names, not yet loaded."""
    if settings.backend is BackendKind.FAKE:
        return FakeBackend(
            model=settings.model,
            dimension=settings.dimensions,
            max_tokens=settings.max_tokens,
        )
    raise NotImplementedError(
        f"the {settings.backend.value!r} backend is not built yet; "
        "set SYFT_EMBEDDING_BACKEND=fake"
    )
