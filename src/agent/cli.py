"""Command-line interface for Renewal Auditor."""

import typer

app = typer.Typer(no_args_is_help=True)


@app.callback()
def main() -> None:
    """Renewal Auditor CLI entry point."""
    pass


@app.command()
def version() -> None:
    """Print the package version string."""
    typer.echo("renewal-auditor 0.1.0")
