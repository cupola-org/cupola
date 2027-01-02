from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli import cli_main
from evaluator.registry import list_tasks
from project_config import load_project_config


def _make_task(path: Path) -> None:
	path.mkdir(parents=True)
	(path / "task.toml").write_text('id = "x"\n', encoding="utf-8")


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
	"""Builds a workspace with registered, unregistered and missing tasks, and enters it."""
	monkeypatch.setenv("HOME", str(tmp_path / "home"))
	root = tmp_path / "ws"
	root.mkdir()
	(root / "cupola.toml").write_text("", encoding="utf-8")
	(root / "tasks.json").write_text(
		json.dumps(
			{
				"tasks_dir": "aebench",
				"tasks": {
					"zeta": {"path": "aebench/zeta"},
					"moved": {"path": "elsewhere/moved"},
					"gone": {"path": "aebench/gone"},
				},
			}
		),
		encoding="utf-8",
	)
	_make_task(root / "aebench" / "zeta")
	_make_task(root / "aebench" / "alpha")
	_make_task(root / "elsewhere" / "moved")
	(root / "aebench" / "notes").mkdir()
	monkeypatch.chdir(root)
	return root.resolve()


def test_list_tasks_marks_registration_and_sorts_by_id(workspace: Path) -> None:
	listings = list_tasks(load_project_config(workspace))

	assert [(item.task_id, item.status, item.path) for item in listings] == [
		("alpha", "unregistered", workspace / "aebench" / "alpha"),
		("gone", "missing", workspace / "aebench" / "gone"),
		("moved", "registered", workspace / "elsewhere" / "moved"),
		("zeta", "registered", workspace / "aebench" / "zeta"),
	]


def test_task_list_prints_one_line_per_task(
	workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
	assert cli_main(["task", "list"]) == 0

	lines = capsys.readouterr().out.splitlines()
	assert [line.split() for line in lines] == [
		["alpha", "unregistered", "aebench/alpha"],
		["gone", "missing", "aebench/gone"],
		["moved", "registered", "elsewhere/moved"],
		["zeta", "registered", "aebench/zeta"],
	]


def test_task_list_validate_marks_invalid_tasks(
	workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
	# The tasks hold only task.toml, so each one is invalid.
	assert cli_main(["task", "list", "--validate"]) == 1

	lines = capsys.readouterr().out.splitlines()
	assert [line.split()[2] for line in lines] == ["invalid"] * 4
