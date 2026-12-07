"""The HTTP API over the core."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response

from syft_embedding.backend import Backend, InputTooLongError
from syft_embedding.backends import build_backend
from syft_embedding.config import Settings
from syft_embedding.schemas import (
    EmbeddingItem,
    EmbeddingRequest,
    EmbeddingResponse,
    ErrorBody,
    ErrorResponse,
    HealthResponse,
    InfoResponse,
    ModelOut,
    TokenizerOut,
    Usage,
)
from syft_embedding.service import (
    EmbeddingService,
    InvalidInputError,
    ModelNotServedError,
    NotReadyError,
    ServiceState,
)


def _error(
    status: int,
    message: str,
    type_: str,
    code: str,
    param: str | None = None,
) -> JSONResponse:
    body = ErrorResponse(
        error=ErrorBody(message=message, type=type_, param=param, code=code)
    )
    return JSONResponse(status_code=status, content=body.model_dump())


def create_app(
    settings: Settings | None = None, backend: Backend | None = None
) -> FastAPI:
    """The service's app. ``backend`` overrides the one the settings name."""
    settings = settings or Settings()
    service = EmbeddingService(backend or build_backend(settings))

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # Loading runs in the background, so /health answers while it lasts.
        service.start()
        yield
        await service.stop()

    app = FastAPI(title="Syft Embedding Service", lifespan=lifespan)
    app.state.service = service

    @app.exception_handler(NotReadyError)
    async def _not_ready(_: Request, exc: NotReadyError) -> JSONResponse:
        return _error(503, str(exc), "service_unavailable", "model_not_ready")

    @app.exception_handler(ModelNotServedError)
    async def _not_served(_: Request, exc: ModelNotServedError) -> JSONResponse:
        return _error(
            404, str(exc), "invalid_request_error", "model_not_found", "model"
        )

    @app.exception_handler(InvalidInputError)
    async def _invalid(_: Request, exc: InvalidInputError) -> JSONResponse:
        return _error(400, str(exc), "invalid_request_error", "invalid_input", "input")

    @app.exception_handler(InputTooLongError)
    async def _too_long(_: Request, exc: InputTooLongError) -> JSONResponse:
        return _error(
            400,
            str(exc),
            "invalid_request_error",
            "context_length_exceeded",
            "input",
        )

    @app.exception_handler(RequestValidationError)
    async def _malformed(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0]
        param = ".".join(str(part) for part in first["loc"] if part != "body")
        return _error(
            400,
            f"{param}: {first['msg']}" if param else str(first["msg"]),
            "invalid_request_error",
            "invalid_request",
            param or None,
        )

    @app.post("/v1/embeddings", response_model=EmbeddingResponse)
    async def embeddings(request: EmbeddingRequest) -> EmbeddingResponse:
        texts = [request.input] if isinstance(request.input, str) else request.input
        result = await service.embed(
            request.model, texts, request.input_type, request.truncate
        )
        return EmbeddingResponse(
            data=[
                EmbeddingItem(index=index, embedding=vector)
                for index, vector in enumerate(result.vectors)
            ],
            model=request.model,
            usage=Usage(
                prompt_tokens=result.prompt_tokens,
                total_tokens=result.prompt_tokens,
            ),
        )

    @app.get("/info", response_model=InfoResponse)
    async def info() -> InfoResponse:
        return InfoResponse(
            data=[
                ModelOut(
                    id=model.id,
                    dimension=model.dimension,
                    max_tokens=model.max_tokens,
                    tokenizer=TokenizerOut(
                        kind=model.tokenizer.kind,
                        id=model.tokenizer.id,
                        files=list(model.tokenizer.files),
                    ),
                )
                for model in service.models()
            ]
        )

    @app.get("/tokenizer/{name}")
    async def tokenizer_file(name: str, model: str | None = None) -> Response:
        # ``name`` is looked up among the files /info lists, never used as a path.
        path = service.tokenizer_file(name, model)
        if path is None:
            return _error(
                404,
                f"the served model has no tokenizer file {name!r}",
                "invalid_request_error",
                "tokenizer_file_not_found",
                "name",
            )
        return FileResponse(path, filename=name)

    @app.get("/health", response_model=HealthResponse)
    async def health() -> JSONResponse:
        # 200 only once the model is loaded; a caller can wait on the status code.
        ready = service.state is ServiceState.READY
        body = HealthResponse(status=service.state.value, error=service.error)
        return JSONResponse(
            status_code=200 if ready else 503,
            content=body.model_dump(exclude_none=True),
        )

    return app
