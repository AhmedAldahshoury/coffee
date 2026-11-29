from datetime import datetime
from uuid import UUID

import typer

from coffee_backend.cli.db import get_cli_db_session
from coffee_backend.schemas.brew import BrewCreate
from coffee_backend.services.brew_service import BrewService

app = typer.Typer(help="Brew commands")


@app.command("add")
def add_brew(
    user_id: UUID = typer.Option(..., "--user-id", help="Owner user id"),
    method: str = typer.Option(..., "--method", help="Brew method, e.g. aeropress"),
    brewed_at: str = typer.Option(..., "--brewed-at", help="ISO timestamp"),
    parameters_json: str = typer.Option(
        ..., "--parameters-json", help="JSON object of brew parameters"
    ),
    score: float | None = typer.Option(None, "--score", help="Optional brew score"),
    status: str = typer.Option("ok", "--status", help="Brew status: ok or failed"),
    comments: str = typer.Option("", "--comments", help="Optional comments"),
    variant_id: str | None = typer.Option(None, "--variant-id", help="Explicit method variant"),
    profile_version: int | None = typer.Option(
        None, "--profile-version", min=1, help="Recipe profile version for canonical parameters"
    ),
) -> None:
    import json

    payload = BrewCreate(
        method=method,
        variant_id=variant_id,
        profile_version=profile_version,
        brewed_at=datetime.fromisoformat(brewed_at),
        parameters=json.loads(parameters_json),
        score=score,
        status=status,
        comments=comments or None,
    )
    with get_cli_db_session() as db:
        brew = BrewService(db).create_brew(user_id, payload)
        typer.echo(f"Created brew {brew.id}")


@app.command("list")
def list_brews(user_id: UUID = typer.Option(..., "--user-id", help="Owner user id")) -> None:
    with get_cli_db_session() as db:
        brews, _ = BrewService(db).list_brews(user_id)
        for brew in brews:
            typer.echo(f"{brew.id} {brew.method} score={brew.score}")


@app.command("show")
def show_brew(
    user_id: UUID = typer.Option(..., "--user-id", help="Owner user id"),
    brew_id: UUID = typer.Option(..., "--brew-id", help="Brew id"),
) -> None:
    with get_cli_db_session() as db:
        brew = BrewService(db).get_brew(user_id, brew_id)
        typer.echo(f"{brew.id} {brew.parameters}")
