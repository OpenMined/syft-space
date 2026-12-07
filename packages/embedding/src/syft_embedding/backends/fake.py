"""A backend without a model: the same text always gets the same vector.

For tests of the service and of its callers. The vectors carry no meaning.
"""

from __future__ import annotations

import hashlib
import math

from syft_embedding.backend import (
    Backend,
    EmbedResult,
    InputTooLongError,
    InputType,
    ModelInfo,
    TokenizerInfo,
)

DEFAULT_MODEL = "fake-embedding"
DEFAULT_DIMENSION = 8
DEFAULT_MAX_TOKENS = 512
_CHARS_PER_TOKEN = 4


def count_tokens(text: str) -> int:
    """The heuristic count: one token per four characters, at least one."""
    return max(1, len(text) // _CHARS_PER_TOKEN)


class FakeBackend(Backend):
    def __init__(
        self,
        model: str | None = None,
        dimension: int | None = None,
        max_tokens: int | None = None,
    ) -> None:
        self._info = ModelInfo(
            id=model or DEFAULT_MODEL,
            dimension=dimension or DEFAULT_DIMENSION,
            max_tokens=max_tokens or DEFAULT_MAX_TOKENS,
            tokenizer=TokenizerInfo(kind="heuristic", id="chars-div-4"),
        )

    async def load(self) -> None:
        return None

    async def close(self) -> None:
        return None

    @property
    def info(self) -> ModelInfo:
        return self._info

    async def embed(
        self, texts: list[str], input_type: InputType, truncate: bool = False
    ) -> EmbedResult:
        limit = self._info.max_tokens
        if truncate:
            texts = [text[: limit * _CHARS_PER_TOKEN] for text in texts]
        counts = [count_tokens(text) for text in texts]
        for index, tokens in enumerate(counts):
            if tokens > limit:
                raise InputTooLongError(index, tokens, limit)
        vectors = [self._vector(text, input_type) for text in texts]
        return EmbedResult(vectors=vectors, prompt_tokens=sum(counts))

    def _vector(self, text: str, input_type: InputType) -> list[float]:
        # The input type is part of the hash, so a query and a document with
        # the same text differ, as they do for models that tell them apart.
        seed = f"{input_type.value}:{text}".encode()
        values: list[float] = []
        counter = 0
        while len(values) < self._info.dimension:
            digest = hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
            values.extend(byte / 255.0 - 0.5 for byte in digest)
            counter += 1
        values = values[: self._info.dimension]
        norm = math.sqrt(sum(value * value for value in values)) or 1.0
        return [value / norm for value in values]
