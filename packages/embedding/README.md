# Syft Embedding Service

The service a Syft Space calls to turn text into vectors. One instance serves
one model, chosen at start.

It is a service in its own right: its own `pyproject.toml`, and it talks to the
Space over HTTP only. It must never import `syft_space`.

## Run

Every command runs from `packages/embedding/`.

```bash
uv sync
SYFT_EMBEDDING_BACKEND=fake uv run syft-embedding
```

Only the `fake` backend exists so far. It returns the same vector for the same
text without loading a model, and is meant for tests. The `local` and `remote`
backends are not built yet.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `SYFT_EMBEDDING_BACKEND` | `local` | `local`, `remote` or `fake` |
| `SYFT_EMBEDDING_MODEL` | the backend's default | The model this instance serves |
| `SYFT_EMBEDDING_MAX_TOKENS` | the model's value | Longest input, in tokens |
| `SYFT_EMBEDDING_DIMENSIONS` | the model's value | Vector size |
| `SYFT_EMBEDDING_HOST` | `127.0.0.1` | Address to listen on |
| `SYFT_EMBEDDING_PORT` | `8090` | Port to listen on |

## API

| Endpoint | What it does |
|---|---|
| `POST /v1/embeddings` | OpenAI's request and response, plus `input_type` (`query` or `document`, default `document`). `model` is required and must be the model this instance serves. |
| `GET /info` | The served models: id, dimension, max tokens and tokenizer. A list with one entry. |
| `GET /health` | `200` once the model is loaded; `503` while it loads or if loading failed. |

Errors use OpenAI's shape: `{"error": {"message", "type", "param", "code"}}`.

| Code | Status | When |
|---|---|---|
| `model_not_found` | 404 | `model` is not the one served here |
| `invalid_input` | 400 | No texts, an empty text, or more than 2,048 texts |
| `context_length_exceeded` | 400 | A text has more tokens than the model takes |
| `invalid_request` | 400 | The body does not match the request shape |
| `model_not_ready` | 503 | The model is still loading, or failed to load |

## Layout

| File | Holds |
|---|---|
| `backend.py` | The `Backend` port every backend implements |
| `backends/` | The backends, and `build_backend`, which picks one from the settings |
| `service.py` | The core: loading state and the checks on each request |
| `api.py`, `schemas.py` | The HTTP API |
| `config.py` | The settings |

## Code quality

```bash
uv run ruff check src tests
uv run ruff format src tests
uv run mypy src tests
uv run pytest
```
