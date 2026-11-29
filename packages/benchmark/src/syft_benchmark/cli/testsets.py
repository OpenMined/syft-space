"""Test sets: frozen questions with gold for measuring retrieval."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy.orm import Session

from syft_benchmark.config import PairStatus, env_settings
from syft_benchmark.db.models import TestSet
from syft_benchmark.db.session import session_scope
from syft_benchmark.retrieval import testset

testset_app = typer.Typer(help="Test sets: frozen questions with gold, for retrieval")


def _day(value: str | None, *, end: bool = False) -> datetime | None:
    """A date as the moment it starts in UTC; ``end`` — the next day's start."""
    if not value:
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError as exc:
        raise typer.BadParameter(f"{value!r} is not a date (YYYY-MM-DD)") from exc
    start = datetime.combine(day, time(), tzinfo=UTC)
    return start + timedelta(days=1) if end else start


def _ids(values: list[str] | None, path: Path | None) -> list[str]:
    ids = [value.strip() for value in values or [] if value.strip()]
    if path is not None:
        ids += [line.strip() for line in path.read_text("utf-8").splitlines()]
    return [
        value for value in dict.fromkeys(ids) if value and not value.startswith("#")
    ]


def _echo_set(row: TestSet) -> None:
    counts = row.counts
    levels = counts.get("gold", {})
    typer.echo(
        f"{row.name} v{row.version}  {row.id}  items {row.item_count} "
        f"(control {counts.get('control', 0)}; gold full {levels.get('full', 0)}, "
        f"derived {levels.get('derived', 0)}, article only "
        f"{levels.get('article_only', 0)})  corpus {row.corpus or '-'}  "
        f"{row.created_at:%Y-%m-%d %H:%M} UTC"
    )


def _fail(exc: Exception) -> typer.Exit:
    typer.secho(str(exc), fg=typer.colors.RED)
    return typer.Exit(code=1)


@testset_app.command("create")
def create(
    name: Annotated[str, typer.Argument(help="The set's name")],
    target: Annotated[str, typer.Option(help="Questions of this target")] = "",
    job: Annotated[
        list[str] | None,
        typer.Option(help="Questions written by this job; repeatable"),
    ] = None,
    status: Annotated[
        list[PairStatus] | None,
        typer.Option(help="Pair statuses to take; repeatable (default: active)"),
    ] = None,
    kind: Annotated[
        list[str] | None, typer.Option(help="Question kinds to take; repeatable")
    ] = None,
    created_from: Annotated[
        str | None, typer.Option("--from", help="Pairs created on or after, YYYY-MM-DD")
    ] = None,
    created_to: Annotated[
        str | None, typer.Option("--to", help="Pairs created on or before, YYYY-MM-DD")
    ] = None,
    exclude: Annotated[
        list[str] | None, typer.Option(help="A pair id to leave out; repeatable")
    ] = None,
    exclude_file: Annotated[
        Path | None,
        typer.Option(help="Pair ids to leave out, one per line; # starts a comment"),
    ] = None,
    derive_evidence: Annotated[
        bool,
        typer.Option(
            help="For questions without stored gold: masking and MCQ answer "
            "sentences found verbatim in the stored chunk text"
        ),
    ] = False,
    version: Annotated[
        int | None, typer.Option(help="Omitted — one past the name's latest")
    ] = None,
    corpus: Annotated[
        str, typer.Option(help="Omitted — the collections the questions came from")
    ] = "",
    notes: Annotated[str, typer.Option(help="Free text kept with the set")] = "",
) -> None:
    """Freeze questions from any run into a new test set."""
    selection = testset.Selection(
        target=target,
        jobs=list(job or []),
        statuses=[value.value for value in status or [PairStatus.ACTIVE]],
        kinds=list(kind or []),
        created_from=_day(created_from),
        created_to=_day(created_to, end=True),
        exclude=_ids(exclude, exclude_file),
        derive_evidence=derive_evidence,
    )
    with session_scope(env_settings()) as session:
        try:
            row = testset.create(
                session, name, selection, version=version, corpus=corpus, notes=notes
            )
        except (testset.Refused, testset.Conflict) as exc:
            raise _fail(exc) from exc
        session.flush()
        session.refresh(row)
        _echo_set(row)
        counts = row.counts
        typer.echo(
            f"selected {counts['selected']}, excluded {counts['excluded']}, "
            f"repeats {counts['duplicates']}, without an article "
            f"{counts['no_article']}"
        )
        typer.echo(f"by kind: {json.dumps(counts['by_kind'], ensure_ascii=False)}")


@testset_app.command("list")
def list_sets() -> None:
    """Every test set."""
    with session_scope(env_settings()) as session:
        rows = testset.all_sets(session)
        if not rows:
            typer.secho("no test sets", dim=True)
        for row in rows:
            _echo_set(row)


def _find(session: Session, ref: str) -> TestSet:
    """A set by id, or by ``name`` (latest version) or ``name@version``."""
    row = session.get(TestSet, ref)
    if row is not None:
        return row
    name, _, version = ref.rpartition("@") if "@" in ref else (ref, "", "")
    matches = [r for r in testset.all_sets(session) if r.name == name]
    if version:
        matches = [r for r in matches if str(r.version) == version]
    if not matches:
        typer.secho(f"no test set {ref}", fg=typer.colors.RED)
        raise typer.Exit(code=1)
    return matches[-1]


SetRef = Annotated[
    str, typer.Argument(help="Id, name (latest version) or name@version")
]


@testset_app.command("export")
def export(
    ref: SetRef,
    out: Annotated[Path, typer.Option(help="The JSON file to write")],
) -> None:
    """Write a set to JSON, to import on another installation.

    The file holds question texts and corpus passages: handle it like the
    database (docs/privacy.md).
    """
    with session_scope(env_settings()) as session:
        document = testset.export_set(session, _find(session, ref))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(document, ensure_ascii=False, indent=1), "utf-8")
    typer.echo(f"written: {out} ({len(document['items'])} items)")


@testset_app.command("import")
def import_cmd(
    path: Annotated[Path, typer.Argument(help="A file the export command wrote")],
    name: Annotated[str, typer.Option(help="Omitted — the exported name")] = "",
    version: Annotated[
        int | None, typer.Option(help="Omitted — the exported version")
    ] = None,
) -> None:
    """Store an exported set."""
    document = json.loads(path.read_text("utf-8"))
    with session_scope(env_settings()) as session:
        try:
            row, created = testset.import_set(
                session, document, name=name, version=version
            )
        except (testset.Refused, testset.Conflict) as exc:
            raise _fail(exc) from exc
        session.flush()
        session.refresh(row)
        if not created:
            typer.secho("already here:", dim=True)
        _echo_set(row)


@testset_app.command("delete")
def delete(ref: SetRef) -> None:
    """Delete a set nothing refers to."""
    with session_scope(env_settings()) as session:
        row = _find(session, ref)
        label = f"{row.name} v{row.version}"
        try:
            testset.delete(session, row)
        except testset.Conflict as exc:
            raise _fail(exc) from exc
    typer.secho(f"deleted {label}", fg=typer.colors.GREEN)
