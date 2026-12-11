"""``python -m syft_embedding``: the ``syft-embedding`` command."""

from __future__ import annotations

from syft_embedding.cli import app


def main() -> None:
    app()


if __name__ == "__main__":
    main()
