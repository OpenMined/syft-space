"""``python -m syft_embedding``: run the service with the environment's settings."""

from __future__ import annotations

import uvicorn

from syft_embedding.api import create_app
from syft_embedding.config import Settings


def main() -> None:
    settings = Settings()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
