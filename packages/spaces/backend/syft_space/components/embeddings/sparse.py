"""bge-m3's lexical (sparse) weights.

Follows FlagEmbedding's ``BGEM3`` model (BAAI/FlagEmbedding, the M3 encoder's
``_sparse_embedding`` and ``_process_token_weights``): the model repo ships
``sparse_linear.pt``, the state dict of a ``Linear(hidden_size, 1)``. Each
token's last hidden state goes through it and a ReLU; special tokens are
dropped and a token that occurs more than once keeps its largest weight. A
query matches a passage by the sum, over the tokens both hold, of the product
of their weights (``compute_lexical_matching_score``).

The weights come from the same forward pass as the dense vector, so storing
them costs no extra model call.
"""

from __future__ import annotations

from typing import Any, Final

from loguru import logger

SparseWeights = dict[int, float]

SPARSE_HEAD_FILE: Final = "sparse_linear.pt"


def download_head(model_name: str) -> str:
    """The head's local path: the HF cache, else a download; never sends a token."""
    from huggingface_hub import hf_hub_download

    try:
        return hf_hub_download(
            model_name, SPARSE_HEAD_FILE, token=False, local_files_only=True
        )
    except Exception:
        logger.info(f"{model_name}/{SPARSE_HEAD_FILE} not in the local HF cache.")
    return hf_hub_download(model_name, SPARSE_HEAD_FILE, token=False)


def load_head(model_name: str, hidden_size: int) -> Any:
    """The ``Linear(hidden_size, 1)`` that scores tokens, in eval mode."""
    import torch

    head = torch.nn.Linear(hidden_size, 1)
    state = torch.load(download_head(model_name), map_location="cpu", weights_only=True)
    head.load_state_dict(state)
    return head.eval()


def token_weights(
    head: Any,
    hidden: Any,
    input_ids: Any,
    attention_mask: Any,
    skip_ids: set[int],
) -> list[SparseWeights]:
    """Per text, token id -> weight: ReLU of the head, max over positions."""
    import torch

    with torch.inference_mode():
        weights = torch.relu(head(hidden.float())).squeeze(-1)
    result: list[SparseWeights] = []
    for row_weights, row_ids, row_mask in zip(
        weights.tolist(), input_ids.tolist(), attention_mask.tolist(), strict=True
    ):
        lexical: SparseWeights = {}
        for weight, token, keep in zip(row_weights, row_ids, row_mask, strict=True):
            token = int(token)
            if not keep or weight <= 0 or token in skip_ids:
                continue
            if weight > lexical.get(token, 0.0):
                lexical[token] = float(weight)
        result.append(lexical)
    return result


def lexical_score(query: SparseWeights, passage: SparseWeights) -> float:
    """Sum over shared tokens of the product of weights."""
    return sum(
        weight * passage[token] for token, weight in query.items() if token in passage
    )
