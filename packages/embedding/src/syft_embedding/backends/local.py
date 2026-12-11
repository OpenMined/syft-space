"""The backend that runs a model inside the service, with sentence-transformers.

Needs the ``local`` extra, which brings PyTorch.
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from syft_embedding.backend import (
    Backend,
    EmbedResult,
    InputTooLongError,
    InputType,
    ModelInfo,
    TokenizerInfo,
)
from syft_embedding.catalog import built_in
from syft_embedding.config import Settings
from syft_embedding.input_rules import resolve_prefixes

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer

DEFAULT_MODEL = "sentence-transformers/all-MiniLM-L6-v2"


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
        if built_in(self._model_id) is None:
            logger.warning(
                "{} is not a built-in model; it runs untested", self._model_id
            )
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
            query_prefix=self._prefixes[InputType.QUERY],
            document_prefix=self._prefixes[InputType.DOCUMENT],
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
