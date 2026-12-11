"""The ``syft-embedding`` command.

Every setting is a flag here and a ``SYFT_EMBEDDING_*`` variable; a flag wins.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from types import NoneType
from typing import Annotated, Any, get_args

import typer
import uvicorn
from pydantic import ValidationError

from syft_embedding.api import create_app
from syft_embedding.backends import build_backend
from syft_embedding.config import Settings
from syft_embedding.schemas import CatalogResponse, ModelOut

app = typer.Typer(
    help="The embedding service a Syft Space talks to over HTTP.",
    no_args_is_help=True,
    add_completion=False,
)

_ENV_PREFIX = str(Settings.model_config.get("env_prefix", ""))
_SERVER_ONLY = frozenset({"host", "port"})


def _settings_flags(
    exclude: frozenset[str] = frozenset(),
) -> Callable[[Callable[[Settings], None]], Callable[..., None]]:
    """Give a command one flag per setting; the command gets the ``Settings``."""

    def decorate(command: Callable[[Settings], None]) -> Callable[..., None]:
        def wrapper(**flags: Any) -> None:
            # A flag left out is None, so the variable or the default applies.
            given = {name: value for name, value in flags.items() if value is not None}
            try:
                settings = Settings(**given)
            except ValidationError as error:
                for problem in error.errors():
                    where = ".".join(str(part) for part in problem["loc"])
                    typer.echo(f"{where}: {problem['msg']}", err=True)
                raise typer.Exit(2) from error
            command(settings)

        parameters = []
        for name, field in Settings.model_fields.items():
            if name in exclude:
                continue
            # ``str | None`` becomes ``str``: every flag is optional anyway.
            kinds = [k for k in get_args(field.annotation) if k is not NoneType]
            kind: Any = kinds[0] if kinds else field.annotation
            option = typer.Option(
                help=f"{field.description} (env: {_ENV_PREFIX}{name.upper()})",
                show_default=False,
            )
            parameters.append(
                inspect.Parameter(
                    name,
                    inspect.Parameter.KEYWORD_ONLY,
                    default=None,
                    annotation=Annotated[kind | None, option],
                )
            )
        # Typer builds the flags from the signature, so it is made from Settings.
        wrapper.__signature__ = inspect.Signature(parameters)  # type: ignore[attr-defined]
        wrapper.__annotations__ = {p.name: p.annotation for p in parameters}
        wrapper.__name__ = command.__name__
        wrapper.__doc__ = command.__doc__
        return wrapper

    return decorate


@app.command()
@_settings_flags()
def serve(settings: Settings) -> None:
    """Run the service."""
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port)


@app.command()
@_settings_flags(exclude=_SERVER_ONLY)
def info(settings: Settings) -> None:
    """Load the model without serving it and print what GET /info would."""

    async def describe() -> ModelOut:
        backend = build_backend(settings)
        await backend.load()
        try:
            return ModelOut.of(backend.info)
        finally:
            await backend.close()

    try:
        model = asyncio.run(describe())
    except Exception as error:
        typer.echo(f"the model could not be loaded: {error}", err=True)
        raise typer.Exit(1) from error
    typer.echo(model.model_dump_json(indent=2))


@app.command()
def catalog() -> None:
    """Print the built-in models."""
    typer.echo(CatalogResponse.built_in().model_dump_json(indent=2))
