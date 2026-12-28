from __future__ import annotations

import re

import pytest

from cli import cli_main

UNAVAILABLE = [
	pytest.param(["run"], "benchmark runner is unavailable in this checkout", id="run"),
	pytest.param(
		["task", "export"], "task export is unavailable in this checkout", id="task-export"
	),
	pytest.param(
		["task", "summarize"], "task summarize is unavailable in this checkout", id="task-summarize"
	),
	pytest.param(
		["runtime", "run"], "runtime run is unavailable in this checkout", id="runtime-run"
	),
]
JUNK = [[], ["--output", "x", "foo"], ["foo", "--input-file", "y", "--skip-incompatible"]]


@pytest.mark.parametrize("junk", JUNK, ids=["bare", "options-first", "positional-first"])
@pytest.mark.parametrize(("command", "message"), UNAVAILABLE)
def test_unavailable_command_reports_message_for_any_args(
	command: list[str], message: str, junk: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
	assert cli_main([*command, *junk]) == 1

	captured = capsys.readouterr()
	assert captured.err.strip() == message
	assert "usage:" not in captured.err
	assert captured.out == ""


@pytest.mark.parametrize(
	("parent", "name"),
	[([], "run"), ([], "runtime"), (["task"], "export"), (["task"], "summarize")],
)
def test_unavailable_command_is_hidden_from_help(
	parent: list[str], name: str, capsys: pytest.CaptureFixture[str]
) -> None:
	with pytest.raises(SystemExit) as exc:
		cli_main([*parent, "--help"])

	assert exc.value.code == 0
	out = capsys.readouterr().out
	assert not any(line.split()[:1] == [name] for line in out.splitlines())
	choices = re.findall(r"\{([a-z,-]+)\}", out)
	assert choices
	assert all(name not in group.split(",") for group in choices)


def test_bare_runtime_reports_message(capsys: pytest.CaptureFixture[str]) -> None:
	assert cli_main(["runtime"]) == 1

	assert capsys.readouterr().err.strip() == "runtime is unavailable in this checkout"


def test_available_command_still_rejects_unknown_args(capsys: pytest.CaptureFixture[str]) -> None:
	with pytest.raises(SystemExit) as exc:
		cli_main(["task", "validate", "some_task", "--bogus"])

	assert exc.value.code == 2
	assert "unrecognized arguments: --bogus" in capsys.readouterr().err
