"""The HTTP API against backends that need no model."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from syft_embedding.api import create_app
from syft_embedding.backend import Backend
from syft_embedding.backends.fake import FakeBackend
from syft_embedding.config import BackendKind, Settings
from syft_embedding.service import MAX_INPUTS, EmbeddingService

MODEL = "fake-embedding"


def _on_server_loop(client: TestClient, call: Callable[[], object]) -> None:
    """Run ``call`` on the loop the app runs on."""
    assert client.portal is not None
    client.portal.call(call)


def _wait_loaded(client: TestClient) -> None:
    service: EmbeddingService = client.app.state.service  # type: ignore[attr-defined]
    _on_server_loop(client, service.wait_loaded)


@contextmanager
def _serving(backend: Backend, wait: bool = True) -> Iterator[TestClient]:
    with TestClient(create_app(Settings(), backend=backend)) as client:
        if wait:
            _wait_loaded(client)
        yield client


@pytest.fixture
def client() -> Iterator[TestClient]:
    with _serving(FakeBackend()) as client:
        yield client


class _SlowBackend(FakeBackend):
    """Stays loading until the test lets it go."""

    def __init__(self) -> None:
        super().__init__()
        self.release: asyncio.Event | None = None

    async def load(self) -> None:
        self.release = asyncio.Event()
        await self.release.wait()


class _BrokenBackend(FakeBackend):
    async def load(self) -> None:
        raise RuntimeError("weights are missing")


def test_health_is_ready_once_the_model_is_loaded(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


def test_info_lists_the_one_served_model(client: TestClient) -> None:
    response = client.get("/info")
    assert response.status_code == 200
    assert response.json() == {
        "object": "list",
        "data": [
            {
                "object": "model",
                "id": MODEL,
                "dimension": 8,
                "max_tokens": 512,
                "tokenizer": {"kind": "heuristic", "id": "chars-div-4", "files": []},
                "query_prefix": "",
                "document_prefix": "",
            }
        ],
    }


def test_catalog_lists_the_built_in_models(client: TestClient) -> None:
    response = client.get("/catalog")
    assert response.status_code == 200
    body = response.json()
    assert [model["id"] for model in body["data"]] == [
        "sentence-transformers/all-MiniLM-L6-v2",
        "intfloat/multilingual-e5-small",
    ]
    assert body["data"][1] == {
        "object": "model",
        "id": "intfloat/multilingual-e5-small",
        "dimension": 384,
        "max_tokens": 506,
        "multilingual": True,
        "size_mb": 470,
        "license": "mit",
        "query_prefix": "query: ",
        "document_prefix": "passage: ",
    }


def test_embeddings_answers_in_the_openai_shape(client: TestClient) -> None:
    response = client.post(
        "/v1/embeddings", json={"model": MODEL, "input": ["first", "second text"]}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["object"] == "list"
    assert body["model"] == MODEL
    assert [item["index"] for item in body["data"]] == [0, 1]
    assert all(item["object"] == "embedding" for item in body["data"])
    assert all(len(item["embedding"]) == 8 for item in body["data"])
    assert body["usage"] == {"prompt_tokens": 3, "total_tokens": 3}


def test_a_single_string_is_one_input(client: TestClient) -> None:
    response = client.post("/v1/embeddings", json={"model": MODEL, "input": "hello"})
    assert response.status_code == 200
    assert len(response.json()["data"]) == 1


def test_the_same_text_gets_the_same_vector(client: TestClient) -> None:
    request = {"model": MODEL, "input": "hello"}
    first = client.post("/v1/embeddings", json=request).json()
    second = client.post("/v1/embeddings", json=request).json()
    assert first["data"][0]["embedding"] == second["data"][0]["embedding"]


def test_input_type_defaults_to_document_and_changes_the_vector(
    client: TestClient,
) -> None:
    def vector(**extra: str) -> list[float]:
        request = {"model": MODEL, "input": "hello", **extra}
        body = client.post("/v1/embeddings", json=request).json()
        embedding: list[float] = body["data"][0]["embedding"]
        return embedding

    assert vector() == vector(input_type="document")
    assert vector(input_type="query") != vector(input_type="document")


def test_unknown_openai_fields_are_ignored(client: TestClient) -> None:
    response = client.post(
        "/v1/embeddings", json={"model": MODEL, "input": "hello", "user": "someone"}
    )
    assert response.status_code == 200


def test_a_model_not_served_here_is_rejected(client: TestClient) -> None:
    response = client.post(
        "/v1/embeddings", json={"model": "another-model", "input": "hello"}
    )
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "model_not_found"
    assert error["param"] == "model"
    assert "another-model" in error["message"]
    assert MODEL in error["message"]


@pytest.mark.parametrize(
    "bad_input",
    [[], "", ["fine", ""], ["x"] * (MAX_INPUTS + 1)],
    ids=["no texts", "empty string", "empty item", "too many"],
)
def test_input_that_cannot_be_embedded_is_rejected(
    client: TestClient, bad_input: str | list[str]
) -> None:
    response = client.post("/v1/embeddings", json={"model": MODEL, "input": bad_input})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_input"


def test_over_long_input_is_rejected_not_truncated() -> None:
    with _serving(FakeBackend(max_tokens=4)) as client:
        response = client.post(
            "/v1/embeddings", json={"model": MODEL, "input": ["ok", "x" * 40]}
        )
        assert response.status_code == 400
        error = response.json()["error"]
        assert error["code"] == "context_length_exceeded"
        assert "input 1" in error["message"]


def test_truncate_cuts_over_long_input_instead_of_rejecting() -> None:
    with _serving(FakeBackend(max_tokens=4)) as client:
        response = client.post(
            "/v1/embeddings",
            json={"model": MODEL, "input": ["ok", "x" * 40], "truncate": True},
        )
        assert response.status_code == 200
        assert response.json()["usage"]["prompt_tokens"] == 1 + 4


class _FileBackend(FakeBackend):
    """A fake that has one tokenizer file to serve."""

    def __init__(self, path: Path) -> None:
        super().__init__()
        self._path = path

    def tokenizer_file(self, name: str) -> Path | None:
        return self._path if name == self._path.name else None


def test_a_tokenizer_file_is_served_by_name(tmp_path: Path) -> None:
    path = tmp_path / "tokenizer.json"
    path.write_text('{"version": "1.0"}')
    with _serving(_FileBackend(path)) as client:
        response = client.get("/tokenizer/tokenizer.json", params={"model": MODEL})
        assert response.status_code == 200
        assert response.json() == {"version": "1.0"}

        missing = client.get("/tokenizer/vocab.txt")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "tokenizer_file_not_found"

        other = client.get("/tokenizer/tokenizer.json", params={"model": "other"})
        assert other.status_code == 404
        assert other.json()["error"]["code"] == "model_not_found"


@pytest.mark.parametrize(
    "body",
    [{"input": "hello"}, {"model": MODEL}, {"model": MODEL, "input": [1, 2]}],
    ids=["no model", "no input", "token ids"],
)
def test_a_malformed_request_gets_the_error_shape(
    client: TestClient, body: dict[str, object]
) -> None:
    response = client.post("/v1/embeddings", json=body)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_nothing_is_served_while_the_model_loads() -> None:
    backend = _SlowBackend()
    with _serving(backend, wait=False) as client:
        health = client.get("/health")
        assert health.status_code == 503
        assert health.json() == {"status": "loading"}
        # The catalog is static, so it does not wait for the model.
        assert client.get("/catalog").status_code == 200

        for response in (
            client.get("/info"),
            client.post("/v1/embeddings", json={"model": MODEL, "input": "hello"}),
        ):
            assert response.status_code == 503
            assert response.json()["error"]["code"] == "model_not_ready"

        assert backend.release is not None
        _on_server_loop(client, backend.release.set)
        _wait_loaded(client)
        assert client.get("/health").status_code == 200


def test_a_failed_load_is_reported_by_health() -> None:
    with _serving(_BrokenBackend()) as client:
        health = client.get("/health")
        assert health.status_code == 503
        assert health.json() == {
            "status": "failed",
            "error": "RuntimeError: weights are missing",
        }
        response = client.post(
            "/v1/embeddings", json={"model": MODEL, "input": "hello"}
        )
        assert response.status_code == 503


def test_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYFT_EMBEDDING_BACKEND", "fake")
    monkeypatch.setenv("SYFT_EMBEDDING_MODEL", "my-model")
    monkeypatch.setenv("SYFT_EMBEDDING_DIMENSIONS", "4")
    monkeypatch.setenv("SYFT_EMBEDDING_MAX_TOKENS", "32")
    settings = Settings()
    assert settings.backend is BackendKind.FAKE

    with TestClient(create_app(settings)) as client:
        _wait_loaded(client)
        model = client.get("/info").json()["data"][0]
        assert (model["id"], model["dimension"], model["max_tokens"]) == (
            "my-model",
            4,
            32,
        )


def test_the_default_backend_is_local(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SYFT_EMBEDDING_BACKEND", raising=False)
    assert Settings().backend is BackendKind.LOCAL


def test_an_empty_variable_counts_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYFT_EMBEDDING_DEVICE", "")
    monkeypatch.setenv("SYFT_EMBEDDING_MODEL", "")
    monkeypatch.setenv("SYFT_EMBEDDING_QUERY_PREFIX", "")
    settings = Settings()
    assert settings.device == "cpu"
    assert settings.model is None
    # An empty prefix is a choice: no prefix.
    assert settings.query_prefix == ""
