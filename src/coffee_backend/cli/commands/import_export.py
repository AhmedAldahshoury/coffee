from pathlib import Path
from typing import Annotated
from uuid import UUID

import typer

from coffee_backend.cli.db import get_cli_db_session
from coffee_backend.core.exceptions import APIError
from coffee_backend.schemas.import_export import CSVImportRequest
from coffee_backend.services.aeropress_journal import import_journal
from coffee_backend.services.import_export_service import ImportExportService

app = typer.Typer(help="Import commands")
export_app = typer.Typer(help="Export commands")


@app.command("aeropress-journal")
def aeropress_journal(
    host_email: str,
    data: Path,
    map_taster: Annotated[
        list[str] | None, typer.Option("--map", help="Column=account email")
    ] = None,
    score_fix: Annotated[list[str] | None, typer.Option(help="CSV record:Column=score")] = None,
    apply: Annotated[bool, typer.Option(help="Save the import. Defaults to preview only.")] = False,
) -> None:
    """Import the Inverted AeroPress spreadsheet with one score column per person."""
    mappings: dict[str, str] = {}
    fixes: dict[tuple[int, str], str] = {}
    try:
        for item in map_taster or []:
            column, address = item.split("=", 1)
            if column in mappings:
                raise ValueError(f"Duplicate mapping for {column}")
            mappings[column] = address
        for item in score_fix or []:
            location, value = item.split("=", 1)
            record, column = location.split(":", 1)
            key = (int(record), column)
            if key in fixes:
                raise ValueError(f"Duplicate score correction for {location}")
            fixes[key] = value
        with get_cli_db_session() as db:
            journal, eligible, created = import_journal(
                db, host_email, data, mappings, fixes, apply=apply
            )
    except (ValueError, OSError, APIError) as exc:
        typer.echo(exc.detail if isinstance(exc, APIError) else str(exc), err=True)
        raise typer.Exit(1) from exc
    failed = sum(row.failed for row in journal.brews)
    ratings = sum(len(row.scores) for row in journal.brews)
    guests = [name for name in journal.tasters if name not in mappings]
    typer.echo(
        f"{len(journal.brews)} brews ({failed} failed), {ratings} ratings, "
        f"{journal.placeholders} unfinished rows skipped."
    )
    typer.echo(f"{eligible} scored recipes fit the current Optuna profile.")
    if guests:
        typer.echo("Unmapped columns: " + ", ".join(guests))
    typer.echo(f"New brews saved: {created}" if apply else "Preview only. Add --apply to save.")


@app.command("csv")
def import_csv(
    user_id: UUID,
    data: str,
    method: str | None = None,
    meta: str | None = None,
    variant_id: str | None = None,
) -> None:
    with get_cli_db_session() as db:
        result = ImportExportService(db).import_csv(
            user_id,
            CSVImportRequest(method=method, variant_id=variant_id, data_path=data, meta_path=meta),
        )
        typer.echo(f"Imported={result.imported} skipped={result.skipped}")
        for error in result.errors:
            typer.echo(f"Row {error.row} ({error.code}) — {error.detail}", err=True)


@export_app.command("csv")
def export_csv(user_id: UUID, out: str) -> None:
    with get_cli_db_session() as db:
        result = ImportExportService(db).export_csv(user_id, out)
        typer.echo("\n".join(result.output_files))
