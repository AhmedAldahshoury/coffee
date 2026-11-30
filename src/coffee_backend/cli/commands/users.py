import typer

from coffee_backend.cli.db import get_cli_db_session
from coffee_backend.core.exceptions import APIError
from coffee_backend.schemas.user import UserCreate
from coffee_backend.services.account_admin import AccountAdminService
from coffee_backend.services.user_service import UserService

app = typer.Typer(help="User commands")


@app.command("create")
def create_user(
    email: str = typer.Option(..., "--email", help="User email"),
    password: str = typer.Option(..., "--password", help="User password"),
    name: str = typer.Option("", "--name", help="Optional display name"),
) -> None:
    with get_cli_db_session() as db:
        user = UserService(db).create_user(
            UserCreate(email=email, password=password, name=name or None)
        )
        typer.echo(f"Created user {user.id} ({user.email})")


@app.command("list")
def list_users() -> None:
    with get_cli_db_session() as db:
        for user in UserService(db).list_users():
            typer.echo(f"{user.id} {user.email} {user.name or ''}")


@app.command("make-admin")
def make_admin(email: str) -> None:
    """Grant administrator access to an existing account."""
    with get_cli_db_session() as db:
        try:
            user = AccountAdminService(db).promote(email)
        except APIError as exc:
            typer.echo(exc.detail, err=True)
            raise typer.Exit(1) from exc
        typer.echo(f"{user.email} is an active administrator.")
