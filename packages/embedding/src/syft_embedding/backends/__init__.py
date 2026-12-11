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
    if settings.backend is BackendKind.LOCAL:
        # Imported here: the local backend pulls in PyTorch.
        from syft_embedding.backends.local import LocalBackend

        return LocalBackend(settings)
    raise NotImplementedError(
        f"the {settings.backend.value!r} backend is not built yet; "
        "use the local or the fake backend"
    )
