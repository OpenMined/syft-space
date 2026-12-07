"""The backend that runs a model inside the service, with sentence-transformers.

Needs the ``local`` extra, which brings PyTorch.
"""

from __future__ import annotations

import asyncio
import re
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from syft_embedding.backend import (
    Backend,
    EmbedResult,
    InputTooLongError,
    InputType,
    ModelInfo,
    TokenizerInfo,
)
from syft_embedding.config import Settings

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer

DEFAULT_MODEL = "sentence-transformers/all-MiniLM-L6-v2"

# Models that need a prefix their hub config does not carry.
_KNOWN_PREFIXES: tuple[tuple[re.Pattern[str], dict[InputType, str]], ...] = (
    (
        re.compile(r"^intfloat/(multilingual-)?e5-(small|base|large)(-v2)?$"),
        {InputType.QUERY: "query: ", InputType.DOCUMENT: "passage: "},
    ),
)

# The names a model's own config may use for each input type.
_PROMPT_NAMES: dict[InputType, tuple[str, ...]] = {
    InputType.QUERY: ("query",),
    InputType.DOCUMENT: ("document", "passage"),
}


def resolve_prefixes(
    model_id: str,
    model_prompts: dict[str, str],
    query_override: str | None = None,
    document_override: str | None = None,
) -> dict[InputType, str]:
    """The text put in front of each input type; an empty string for none.

    The settings win, then the model's own prompts, then the table of known
    models.
    """
    known: dict[InputType, str] = {}
    for pattern, prefixes in _KNOWN_PREFIXES:
        if pattern.match(model_id):
            known = prefixes
            break

    overrides = {
        InputType.QUERY: query_override,
        InputType.DOCUMENT: document_override,
    }
    resolved: dict[InputType, str] = {}
    for input_type in InputType:
        override = overrides[input_type]
        if override is not None:
            resolved[input_type] = override
            continue
        own = next(
            (
                model_prompts[name]
                for name in _PROMPT_NAMES[input_type]
                if model_prompts.get(name)
            ),
            None,
        )
        resolved[input_type] = own if own is not None else known.get(input_type, "")
    return resolved


class LocalBackend(Backend):
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._model_id = settings.model or DEFAULT_MODEL
        self._model: SentenceTransformer | None = None
        self._info: ModelInfo | None = None
        self._prefixes: dict[InputType, str] = {}
        # Tokens of one input the model takes, special tokens and prefix included.
        self._window = 0
        self._special_tokens = 0
        self._tokenizer_dir: tempfile.TemporaryDirectory[str] | None = None
        self._tokenizer_files: dict[str, Path] = {}
        # One encode at a time: PyTorch already uses every core for one.
        self._encode_lock = asyncio.Lock()

    async def load(self) -> None:
        await asyncio.to_thread(self._load)

    def _load(self) -> None:
        from sentence_transformers import SentenceTransformer

        settings = self._settings
        model = SentenceTransformer(
            self._model_id,
            device=settings.device,
            cache_folder=settings.cache_dir,
            trust_remote_code=settings.trust_remote_code,
            revision=settings.revision,
            truncate_dim=settings.dimensions,
        )
        window = model.max_seq_length
        if window is None:
            raise RuntimeError(f"{self._model_id} does not report its token limit")
        if settings.max_tokens is not None:
            window = min(settings.max_tokens, window)
            model.max_seq_length = window

        tokenizer: Any = model.tokenizer
        self._prefixes = resolve_prefixes(
            self._model_id,
            {name: text for name, text in model.prompts.items() if text},
            settings.query_prefix,
            settings.document_prefix,
        )
        self._window = window
        self._special_tokens = int(tokenizer.num_special_tokens_to_add(pair=False))
        prefix_tokens = max(
            len(tokenizer.tokenize(prefix)) for prefix in self._prefixes.values()
        )

        self._tokenizer_dir = tempfile.TemporaryDirectory(prefix="syft-embedding-tok-")
        tokenizer.save_pretrained(self._tokenizer_dir.name)
        self._tokenizer_files = {
            path.name: path
            for path in sorted(Path(self._tokenizer_dir.name).iterdir())
            if path.is_file()
        }

        dimension = model.get_embedding_dimension()
        if dimension is None:
            raise RuntimeError(f"{self._model_id} does not report its vector size")
        self._info = ModelInfo(
            id=self._model_id,
            dimension=int(dimension),
            # One token of margin: a prefix can merge with the text's first token.
            max_tokens=self._window - self._special_tokens - prefix_tokens - 1,
            tokenizer=TokenizerInfo(
                kind="huggingface",
                id=self._model_id,
                files=tuple(self._tokenizer_files),
            ),
        )
        self._model = model

    async def close(self) -> None:
        self._model = None
        if self._tokenizer_dir is not None:
            self._tokenizer_dir.cleanup()
            self._tokenizer_dir = None
        self._tokenizer_files = {}

    @property
    def info(self) -> ModelInfo:
        if self._info is None:
            raise RuntimeError("the model is not loaded")
        return self._info

    def tokenizer_file(self, name: str) -> Path | None:
        return self._tokenizer_files.get(name)

    async def embed(
        self, texts: list[str], input_type: InputType, truncate: bool = False
    ) -> EmbedResult:
        async with self._encode_lock:
            return await asyncio.to_thread(self._embed, texts, input_type, truncate)

    def _embed(
        self, texts: list[str], input_type: InputType, truncate: bool
    ) -> EmbedResult:
        model = self._model
        if model is None:
            raise RuntimeError("the model is not loaded")
        prefix = self._prefixes[input_type]
        tokenizer: Any = model.tokenizer

        # Counted as the model will see them: prefix and special tokens included.
        encoded = tokenizer(
            [prefix + text for text in texts],
            add_special_tokens=True,
            truncation=False,
            verbose=False,
        )
        counts = [len(ids) for ids in encoded["input_ids"]]
        if not truncate:
            for index, tokens in enumerate(counts):
                if tokens > self._window:
                    overhead = self._window - self.info.max_tokens
                    raise InputTooLongError(
                        index, tokens - overhead, self.info.max_tokens
                    )

        # The model cuts at its window itself, which is what ``truncate`` asks for.
        vectors = model.encode(
            texts,
            prompt=prefix or None,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        return EmbedResult(
            vectors=vectors.tolist(),
            prompt_tokens=sum(min(tokens, self._window) for tokens in counts),
        )
