"""Tests for command-line interface."""

from typer.testing import CliRunner

from agent.cli import app

runner = CliRunner()


def test_cli_version():
    # Proves: CLI version command exits with code 0 and prints renewal-auditor 0.1.0.
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.output.strip() == "renewal-auditor 0.1.0"
