"""Checking a target: can the benchmark reach the index, the node and the models.

The ``doctor`` command for one target, in machine form, so the settings form
can name a broken road at once rather than an hour into a run.

The three roads are reported apart: to the index past the Space API (internal
network or ``docker exec``), to the node over HTTP with a token, to the models
through the perimeter. A single "reachable" flag would hide the missing one.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from loguru import logger

from syft_benchmark.config import (
    ARM_LETTER,
    ExternalCallBlocked,
    Settings,
    SpaceConfig,
    get_settings,
)
from syft_benchmark.generation.rotation import WindowCount, window_count
from syft_benchmark.llm import (
    LLMError,
    check_model_available,
    check_perimeter,
    configured_providers,
)
from syft_benchmark.llm.roles import exa_refusal, panel_refusal
from syft_benchmark.retrieval.archive_search import collection_model
from syft_benchmark.runs.endpoint import endpoint_mode
from syft_benchmark.runs.execute import blocker_code
from syft_benchmark.sources import ChromaClient, ChromaError, load_documents


class IndexUnreachable(RuntimeError):
    """The target's index could not be read."""


@dataclass(slots=True)
class Check:
    """What could be found out about a target without starting a measurement."""

    target: str
    corpus: bool = False
    transport: str = ""
    collection: str = ""
    # What is in the index at all. Needed for exactly the "wrong collection"
    # case: the owner is not obliged to know what the Space called the
    # collection after its dataset, and offering a choice is cheaper than
    # making them guess.
    available: list[str] = field(default_factory=list)
    chunks: int = 0
    usable: int = 0
    documents: int = 0
    endpoint: bool = False
    response_type: str = ""
    # An arm that is not measurable on this node, and why — as a code. Not a
    # settings error but a property of the node. A code, not a sentence: a
    # foreign UI displays it, in its own language.
    blocked_arms: dict[str, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """A measurement of this target is possible in full."""
        return self.corpus and self.endpoint and not self.problems


def check(
    space: SpaceConfig, settings: Settings | None = None, *, collection: str = ""
) -> Check:
    """Walk both roads to the target and report what was found.

    Exceptions are not let out: an unreachable node is an answer to the check's
    question, not a failure of the check.
    """
    conf = settings or get_settings()
    out = Check(target=space.key)

    name = collection or space.collection or space.key
    try:
        client = ChromaClient(space, conf)
        collection_id = client.collection_id(name)
        # The transport is chosen at the very first call, not earlier: before
        # that the client does not yet know whether the index port is published.
        out.transport = client.transport or ""
        if collection_id is None:
            out.available = [str(c.get("name")) for c in client.collections()]
            out.problems.append(
                f"the index has no collection {name!r} "
                f"(available: {', '.join(out.available) or '—'})"
            )
        else:
            out.corpus = True
            out.collection = name
            out.chunks = client.count(collection_id)
            documents = load_documents(client, collection_id)
            out.documents = len(documents)
            out.usable = sum(len(d.chunks) for d in documents)
            if not out.usable:
                out.problems.append(
                    "there are no usable chunks — nothing to build questions from"
                )
    except ChromaError as exc:
        out.problems.append(f"the index is unreachable: {exc}")
    except Exception as exc:  # noqa: BLE001 - the owner needs the whole reason
        out.problems.append(f"index: {exc}")

    try:
        mode = endpoint_mode(space)
    except Exception as exc:  # noqa: BLE001 - the node may simply have been down
        out.problems.append(f"node: {exc}")
        mode = ""
    if mode:
        out.endpoint = True
        out.response_type = mode
        for arm in conf.arms:
            code = blocker_code(arm, mode, conf.context_source, conf)
            if code:
                out.blocked_arms[ARM_LETTER.get(arm.value, arm.value)] = code
    elif not out.problems:
        out.problems.append("the node mode was not read — arm compatibility is unknown")

    # The perimeter, for the same reason as the index: it is one of the things
    # that will stop a measurement, and pressing "check" is a cheaper way to
    # find that out than an hour into a run.
    # A search engine that needs a key nobody set fails every searching call.
    missing_key = exa_refusal(conf)
    if missing_key:
        out.problems.append(missing_key)
    tested_in_panel = panel_refusal(conf)
    if tested_in_panel:
        out.problems.append(tested_in_panel)
    try:
        check_perimeter(conf)
    except ExternalCallBlocked as exc:
        out.problems.append(str(exc))
    else:
        # Only when the perimeter allows it: asking a blocked address would add
        # a timeout to a refusal already explained.
        out.problems.extend(_unreachable_models(conf))

    return out


def articles_in_window(space: SpaceConfig, settings: Settings) -> WindowCount:
    """How many articles the time window holds, by the rule generation uses.

    Counts only; no text leaves this function. A missing collection counts as
    empty.

    Raises:
        IndexUnreachable: The index cannot be reached
    """
    try:
        client = ChromaClient(space, settings)
        collection_id = client.collection_id(space.collection or space.key)
        documents = load_documents(client, collection_id) if collection_id else []
    except ChromaError as exc:
        raise IndexUnreachable(str(exc)) from exc
    return window_count({doc.doc_id: doc.dated_at for doc in documents}, settings)


def embedding_model(space: SpaceConfig, settings: Settings) -> str | None:
    """The model the target's collection was embedded with, from the
    collection's metadata (no chunk is read); None when it cannot be read.
    Never raises: a launch does not fail for its record."""
    try:
        collections = ChromaClient(space, settings).collections()
    except Exception as exc:  # noqa: BLE001 - an unreadable index is "unknown"
        logger.warning(f"{space.key}: the embedding model was not read: {exc}")
        return None
    return collection_model(collections, space.collection or space.key)


def resolve_documents(
    space: SpaceConfig, settings: Settings, paths: list[str]
) -> dict[str, str]:
    """Each of ``paths`` (Space container paths) the node's index holds -> its
    document id. Ids only; a missing collection holds none.

    Raises:
        ChromaError: the index cannot be reached
    """
    client = ChromaClient(space, settings)
    collection_id = client.collection_id(space.collection or space.key)
    if collection_id is None:
        return {}
    return client.doc_ids_by_path(collection_id, paths)


def _unreachable_models(conf: Settings) -> list[str]:
    """Every configured model a role cannot actually get an answer from.

    One check per distinct address and name. On an external provider each is a
    one-token request — the only way to ask someone else's API whether it will
    accept a name, and far cheaper than the run it precedes.
    """
    problems: list[str] = []
    seen: set[tuple[str, str]] = set()
    for provider in configured_providers(conf):
        mark = (provider.url, provider.model)
        if mark in seen:
            continue
        seen.add(mark)
        try:
            check_model_available(provider=provider, settings=conf)
        except ExternalCallBlocked:
            # Already reported by the perimeter check, in its own words.
            continue
        except LLMError as exc:
            problems.append(f"{provider.role} {provider.model!r}: {exc}")
        except Exception as exc:  # noqa: BLE001 - the owner needs the whole reason
            problems.append(f"{provider.role} {provider.model!r}: {exc}")
    return problems
