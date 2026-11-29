from uuid import UUID

import typer

from coffee_backend.cli.db import get_cli_db_session
from coffee_backend.schemas.import_export import CSVImportRequest
from coffee_backend.services.import_export_service import ImportExportService

app = typer.Typer(help="Import commands")
export_app = typer.Typer(help="Export commands")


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
