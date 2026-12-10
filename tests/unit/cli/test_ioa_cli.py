from __future__ import annotations

from typer.testing import CliRunner

from aide.cli.cmd.ioa import ioa_app


def test_ioa_cli_serve_points_to_external_service(capfd) -> None:
    result = CliRunner().invoke(ioa_app, ["serve"])

    assert result.exit_code == 1
    assert "Go IOA server" in capfd.readouterr().out
