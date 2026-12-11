"""The built-in models: the ones the service ships, tests and stands behind.

Any other downloadable model still runs when it is named, with a warning.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BuiltInModel:
    id: str  # the exact hub id
    dimension: int
    # As ``ModelInfo.max_tokens``: the most tokens one text may have.
    max_tokens: int
    multilingual: bool
    size_mb: int  # the weights on disk, rounded
    license: str  # the SPDX id from the model's hub page


BUILT_IN: tuple[BuiltInModel, ...] = (
    BuiltInModel(
        id="sentence-transformers/all-MiniLM-L6-v2",
        dimension=384,
        max_tokens=253,
        multilingual=False,
        size_mb=87,
        license="apache-2.0",
    ),
    BuiltInModel(
        id="intfloat/multilingual-e5-small",
        dimension=384,
        max_tokens=506,
        multilingual=True,
        size_mb=470,
        license="mit",
    ),
)


def built_in(model_id: str) -> BuiltInModel | None:
    """The built-in model with exactly this id, or None."""
    return next((model for model in BUILT_IN if model.id == model_id), None)
