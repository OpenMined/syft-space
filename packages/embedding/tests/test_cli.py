"""The ``syft-embedding`` command."""

from __future__ import annotations

import json
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from syft_embedding import cli
from syft_embedding.config import Settings

runner = CliRunner()


def _flags(command: str) -> set[str]:
    group: Any = typer.main.get_command(cli.app)
    return {
        param.name
        for param in group.commands[command].params
        if param.name is not None and param.name != "help"
    }


def test_serve_has_one_flag_per_setting() -> None:
    assert _flags("serve") == set(Settings.model_fields)


def test_info_has_every_flag_but_the_servers() -> None:
    assert _flags("info") == set(Settings.model_fields) - {"host", "port"}


def test_catalog_prints_the_built_in_models() -> None:
    result = runner.invoke(cli.app, ["catalog"])
    assert result.exit_code == 0
    assert [model["id"] for model in json.loads(result.stdout)["data"]] == [
        "sentence-transformers/all-MiniLM-L6-v2",
        "intfloat/multilingual-e5-small",
    ]


def test_info_describes_the_model_without_serving_it() -> None:
    result = runner.invoke(
        cli.app, ["info", "--backend", "fake", "--model", "m", "--dimensions", "4"]
    )
    assert result.exit_code == 0
    body = json.loads(result.stdout)
    assert (body["id"], body["dimension"]) == ("m", 4)


def test_a_flag_wins_over_a_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYFT_EMBEDDING_BACKEND", "fake")
    monkeypatch.setenv("SYFT_EMBEDDING_MODEL", "from-variable")
    monkeypatch.setenv("SYFT_EMBEDDING_DIMENSIONS", "4")
    result = runner.invoke(cli.app, ["info", "--model", "from-flag"])
    assert result.exit_code == 0
    body = json.loads(result.stdout)
    # The flag for the model, the variables for the rest.
    assert (body["id"], body["dimension"]) == ("from-flag", 4)


def test_an_empty_prefix_flag_means_no_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **kwargs: seen.update(kwargs))
    monkeypatch.setattr(
        cli, "create_app", lambda settings: seen.update(settings=settings)
    )
    result = runner.invoke(
        cli.app,
        ["serve", "--backend", "fake", "--query-prefix", "", "--port", "9001"],
    )
    assert result.exit_code == 0
    settings = seen["settings"]
    assert (settings.query_prefix, settings.document_prefix) == ("", None)
    assert (seen["host"], seen["port"]) == ("127.0.0.1", 9001)


def test_a_bad_value_is_reported_without_a_traceback() -> None:
    result = runner.invoke(cli.app, ["info", "--backend", "fake", "--max-tokens", "0"])
    assert result.exit_code == 2
    assert "max_tokens: Input should be greater than 0" in result.output


def test_a_model_that_cannot_load_is_reported() -> None:
    result = runner.invoke(cli.app, ["info", "--backend", "remote"])
    assert result.exit_code == 1
    assert "could not be loaded" in result.output
