"""The ``Backend`` port: what the core needs from anything that embeds text."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class InputType(StrEnum):
    """Whether a text is searched for or searched in.

    Some models embed the two differently; each backend translates this into
    what its model needs.
    """

    QUERY = "query"
    DOCUMENT = "document"


@dataclass(frozen=True)
class TokenizerInfo:
    """The tokenizer a caller should count with to stay inside ``max_tokens``."""

    kind: str  # e.g. "huggingface", "tiktoken", "heuristic"
    id: str
    # The tokenizer's files this service serves, by name; empty when it has none.
    files: tuple[str, ...] = ()


@dataclass(frozen=True)
class ModelInfo:
    """What a served model is, as ``GET /info`` reports it."""

    id: str
    dimension: int
    # The most tokens one text may have, counted with ``tokenizer`` and without
    # special tokens. What the model adds itself is already taken off.
    max_tokens: int
    tokenizer: TokenizerInfo
    # What the service puts in front of a query and a document; "" for nothing.
    query_prefix: str = ""
    document_prefix: str = ""


@dataclass(frozen=True)
class EmbedResult:
    """One vector per input text, in input order."""

    vectors: list[list[float]]
    prompt_tokens: int


class InputTooLongError(Exception):
    """A text has more tokens than the model takes."""

    def __init__(self, index: int, tokens: int, max_tokens: int) -> None:
        super().__init__(
            f"input {index} has {tokens} tokens; the model takes {max_tokens}"
        )
        self.index = index
        self.tokens = tokens
        self.max_tokens = max_tokens


class Backend(ABC):
    """One embedding model. ``info`` and ``embed`` are valid after ``load``."""

    @abstractmethod
    async def load(self) -> None:
        """Make the model ready; may take long and may raise."""

    @abstractmethod
    async def close(self) -> None:
        """Release what ``load`` took."""

    @property
    @abstractmethod
    def info(self) -> ModelInfo:
        """The model this backend serves."""

    @abstractmethod
    async def embed(
        self, texts: list[str], input_type: InputType, truncate: bool = False
    ) -> EmbedResult:
        """Embed ``texts``, one vector each.

        An over-long text raises ``InputTooLongError``, or is cut at the
        model's limit when ``truncate`` is set.
        """

    def tokenizer_file(self, name: str) -> Path | None:
        """The path of one of ``info.tokenizer.files``, or None."""
        return None
