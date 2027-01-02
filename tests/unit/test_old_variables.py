"""Variables named for the old framework are ignored, and Cupola names the variables to set."""

from __future__ import annotations

import pytest

from cli import cli_main
from config import old_variable_warnings


def test_each_old_variable_is_named_with_the_one_to_set_instead() -> None:
	environ = {"AEBENCH_BTRFS_WORKSPACE_ROOT": "/mnt", "CUPOLA_LOG_LEVEL": "debug", "AEBENCHX": "y"}

	assert old_variable_warnings(environ) == [
		"AEBENCH_BTRFS_WORKSPACE_ROOT is ignored since the rename to Cupola;"
		" set CUPOLA_BTRFS_WORKSPACE_ROOT instead."
	]


def test_the_cli_warns_without_printing_the_value(
	monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
	monkeypatch.setenv("AEBENCH_CLAUDE_OAUTH_TOKEN_FILE", "/secret/token-path")

	assert cli_main([]) == 0

	err = capsys.readouterr().err
	assert "AEBENCH_CLAUDE_OAUTH_TOKEN_FILE is ignored" in err
	assert "set CUPOLA_CLAUDE_OAUTH_TOKEN_FILE instead" in err
	assert "/secret/token-path" not in err
