"""Reading the verdicts back: the audit export."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from syft_benchmark.cli.common import resolve_nodes
from syft_benchmark.report import export_audit


def audit(
    space: Annotated[str, typer.Argument(help="The Space key")],
    out: Annotated[
        Path, typer.Option(help="Export file; .md — to read, otherwise JSON Lines")
    ] = Path("reports/audit.jsonl"),
    judge: Annotated[
        str | None, typer.Option(help="Keep the verdicts of one judge")
    ] = None,
    job: Annotated[
        str | None,
        typer.Option(help="Keep the records of one launch — its id from the history"),
    ] = None,
    no_context: Annotated[
        bool,
        typer.Option(
            "--no-context",
            help="Strip the chunk texts and the prompts — a verdict cannot be "
            "checked against such an export",
        ),
    ] = False,
) -> None:
    """Export the measurement's raw records for inspection.

    Metrics are shares over a judge model's verdicts, and they cannot be
    checked against the shares themselves. The export hands out the raw
    material: the question, the reference answer, the answers of every arm side
    by side, the prompts they were obtained with, and each judge's reasoning.

    --job checks one measurement instead of the node's whole history. Settings
    change between launches, and an export that mixed two of them would lay
    answers obtained at different thresholds side by side under one heading.
    """
    _, target = resolve_nodes([space])[0]
    outcome = export_audit(
        target.key, out, judge=judge, include_context=not no_context, job=job
    )

    typer.echo(
        f"questions {outcome.questions}, answers {outcome.answers} "
        f"(arms {', '.join(outcome.arms) or '-'}; "
        f"judges {', '.join(outcome.judges) or '-'})"
    )
    typer.echo(f"with prompts {outcome.with_prompts} of {outcome.answers}")
    if outcome.answers and not outcome.with_prompts:
        typer.secho(
            "not a single record holds a prompt: the run went with "
            "BENCH_AUDIT_LOG=false or before the log existed. They cannot be "
            "reconstructed after the fact — a prompt depends on the settings of "
            "the moment; such verdicts can only be rechecked by a new run",
            fg=typer.colors.YELLOW,
        )
    typer.echo(f"written: {outcome.path}")
    if not no_context:
        typer.secho(
            "WARNING: the export holds corpus text — reference answers quote the "
            "source, and arm C's prompt carries the retrieved chunks whole. "
            "Handle the file as you would the corpus itself.",
            fg=typer.colors.YELLOW,
        )
