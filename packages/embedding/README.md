# Syft Embedding Service

The service a Syft Space calls to turn text into vectors. One instance serves
one model, chosen at start.

It is a service in its own right: its own `pyproject.toml`, and it talks to the
Space over HTTP only. It must never import `syft_space`.

## Run

Every command runs from `packages/embedding/`.

```bash
uv sync --extra local
uv run syft-embedding serve
```

With no settings this loads `sentence-transformers/all-MiniLM-L6-v2` and
listens on `127.0.0.1:8090`. The model is downloaded on the first start and
cached.

## The command

| Command | What it does |
|---|---|
| `syft-embedding serve` | Runs the service |
| `syft-embedding info` | Loads the model without serving it and prints what `GET /info` would |
| `syft-embedding catalog` | Prints the built-in models |

Every setting is a flag and an environment variable: `--max-tokens` is
`SYFT_EMBEDDING_MAX_TOKENS`. A flag wins over a variable. `--help` on a
command lists its flags.

```bash
uv run syft-embedding serve --model intfloat/multilingual-e5-small --port 8091
uv run syft-embedding info --model intfloat/multilingual-e5-small
```

## Backends

| Backend | What it does | Needs |
|---|---|---|
| `local` | Runs a model inside the service with `sentence-transformers` on PyTorch | the `local` extra |
| `remote` | Calls a hosted or self-hosted model | not built yet |
| `fake` | Returns the same vector for the same text, without a model. For tests. | nothing |

## Built-in models

The models the service is tested with. `GET /catalog` returns this list.

| Model | Dimension | Max tokens | Multilingual | Size | License |
|---|---|---|---|---|---|
| `sentence-transformers/all-MiniLM-L6-v2` | 384 | 253 | no | 87 MB | Apache 2.0 |
| `intfloat/multilingual-e5-small` | 384 | 506 | yes | 470 MB | MIT |

Any other model `sentence-transformers` can load still runs when it is named.
The service logs a warning at start, because that model is not tested here.

To add a built-in model, add it to `catalog.py`; a test loads each entry and
compares its dimension and max tokens with the model.

## Query and document prefixes

Some models expect a text in front of each input, and a different one for a
query than for a document. The service adds it from the request's
`input_type`, so a caller never writes a prefix. It takes the prefix from the
first of these that applies:

1. `SYFT_EMBEDDING_QUERY_PREFIX` and `SYFT_EMBEDDING_DOCUMENT_PREFIX`. An empty
   value means no prefix.
2. The table in `input_rules.py`, for models that need a prefix their own
   config does not declare. It matches by exact model id.
3. The model's own prompts (`query`, and `document` or `passage`).

| Models in the table | Query | Document |
|---|---|---|
| `intfloat/multilingual-e5-*`, `intfloat/e5-*`, `intfloat/e5-*-v2` (small, base, large) | `query: ` | `passage: ` |
| `BAAI/bge-*-en-v1.5` (small, base, large) | `Represent this sentence for searching relevant passages: ` | none |
| `nomic-ai/nomic-embed-text-v1`, `-v1.5` | `search_query: ` | `search_document: ` |

`GET /info` reports the two prefixes in use.

## Settings

Each variable is also a flag of `serve` and `info`; `info` has no host or port.

| Variable | Default | Meaning |
|---|---|---|
| `SYFT_EMBEDDING_BACKEND` | `local` | `local`, `remote` or `fake` |
| `SYFT_EMBEDDING_MODEL` | the backend's default | The model this instance serves |
| `SYFT_EMBEDDING_MAX_TOKENS` | the model's value | Lowers the model's token limit |
| `SYFT_EMBEDDING_DIMENSIONS` | the model's value | Vector size, for models that can shorten their vectors |
| `SYFT_EMBEDDING_REVISION` | latest | `local`: a hub commit, to pin the exact weights |
| `SYFT_EMBEDDING_DEVICE` | `cpu` | `local`: `cpu`, `cuda` or `mps` |
| `SYFT_EMBEDDING_CACHE_DIR` | the hub's cache | `local`: where downloaded models are kept |
| `SYFT_EMBEDDING_TRUST_REMOTE_CODE` | `false` | `local`: allow a model that ships its own code |
| `SYFT_EMBEDDING_QUERY_PREFIX` | see above | Text put in front of a query |
| `SYFT_EMBEDDING_DOCUMENT_PREFIX` | see above | Text put in front of a document |
| `SYFT_EMBEDDING_HOST` | `127.0.0.1` | Address to listen on |
| `SYFT_EMBEDDING_PORT` | `8090` | Port to listen on |

## API

| Endpoint | What it does |
|---|---|
| `POST /v1/embeddings` | OpenAI's request and response, plus `input_type` (`query` or `document`, default `document`) and `truncate` (default `false`). `model` is required and must be the model this instance serves. |
| `GET /info` | The served models: id, dimension, max tokens, tokenizer, and the query and document prefix in use. A list with one entry. |
| `GET /catalog` | The built-in models, whichever one this instance serves. Answers while the model loads. |
| `GET /tokenizer/{name}` | One of the tokenizer files `/info` lists, so a caller can count tokens itself. |
| `GET /health` | `200` once the model is loaded; `503` while it loads or if loading failed. |

`max_tokens` in `/info` is the most tokens one text may have, counted with the
reported tokenizer and without special tokens. The special tokens and the
prefix the model adds are already taken off. A longer text is rejected, or cut
at the limit when the request sets `truncate`.

Errors use OpenAI's shape: `{"error": {"message", "type", "param", "code"}}`.

| Code | Status | When |
|---|---|---|
| `model_not_found` | 404 | `model` is not the one served here |
| `invalid_input` | 400 | No texts, an empty text, or more than 2,048 texts |
| `context_length_exceeded` | 400 | A text has more tokens than the model takes |
| `invalid_request` | 400 | The body does not match the request shape |
| `tokenizer_file_not_found` | 404 | The served model has no tokenizer file of that name |
| `model_not_ready` | 503 | The model is still loading, or failed to load |

## Layout

| File | Holds |
|---|---|
| `backend.py` | The `Backend` port every backend implements |
| `backends/` | The backends, and `build_backend`, which picks one from the settings |
| `catalog.py` | The built-in models |
| `input_rules.py` | Which prefix a model gets for a query and a document |
| `service.py` | The core: loading state and the checks on each request |
| `api.py`, `schemas.py` | The HTTP API |
| `config.py` | The settings |
| `cli.py` | The `syft-embedding` command; its flags are generated from the settings |

## Code quality

```bash
uv run ruff check src tests
uv run ruff format src tests
uv run mypy src tests
uv run pytest
```

The tests that load real models download weights, so they run only when asked
for:

```bash
SYFT_EMBEDDING_TEST_MODELS=1 uv run --extra local pytest tests/test_local_models.py
```
