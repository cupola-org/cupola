"""Tests for run.prepare.remove, the workspace paths Cupola deletes before the agent starts."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from constants import RUN_METADATA_BASENAME
from evaluator.authoring.task_spec import task_spec_to_toml
from models import (
	AgentResult,
	CommandMonitorInfo,
	PrepareConfig,
	PromptProfile,
	RunResult,
	RunStatus,
	RuntimeInfo,
	RuntimeMode,
	TaskManifest,
)
from runtime.monitors.workspace.monitor import WorkspaceMonitor
from runtime.reporting import write_run_report
from runtime.task_runner import _TaskRunner
from runtime.workspace import remove_prepared_paths
from runtime.workspace_capture import (
	FINAL_FILES_BASENAME,
	TRACKED_FILES_BASENAME,
	TRACKED_FILES_DIFF_BASENAME,
	capture_final_workspace,
	check_tracked_files,
	write_tracked_files,
)


def _git(repo: Path, *args: str) -> None:
	subprocess.run(
		["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
		capture_output=True,
		check=True,
	)


def _repo(tmp_path: Path) -> Path:
	repo = tmp_path / "workspace"
	(repo / "out").mkdir(parents=True)
	(repo / "run.py").write_text("print(1)\n", encoding="utf-8")
	(repo / "out" / "a.csv").write_text("x\n1\n", encoding="utf-8")
	(repo / "out" / "b.csv").write_text("x\n2\n", encoding="utf-8")
	(repo / "kept.csv").write_text("x\n3\n", encoding="utf-8")
	_git(repo, "init", "-q")
	_git(repo, "add", ".")
	_git(repo, "commit", "-q", "-m", "artifact")
	return repo


@pytest.mark.parametrize("path", ["/etc/passwd", "../outside", "out/../../x", ".git/config", ""])
def test_prepare_config_rejects_paths_outside_the_workspace(path: str) -> None:
	with pytest.raises(ValidationError, match="run.prepare.remove"):
		PrepareConfig(remove=[path])


def test_prepare_config_normalizes_paths() -> None:
	assert PrepareConfig(remove=[" ./out/a.csv ", "out/"]).remove == ["out/a.csv", "out"]


def test_task_spec_writes_the_prepare_table_only_when_set() -> None:
	payload: dict[str, Any] = {
		"id": "t",
		"goal": {"claim": "c", "outputs": "o", "variation": "v"},
		"run": {"id": "t", "runtime": {"mode": "local"}},
		"paper": {"url": "https://example.com/p.pdf", "sha256": "0" * 64},
	}
	assert "[run.prepare]" not in task_spec_to_toml(TaskManifest.model_validate(payload))

	payload["run"]["prepare"] = {"remove": ["out/a.csv"]}
	toml = task_spec_to_toml(TaskManifest.model_validate(payload))

	assert '[run.prepare]\nremove = ["out/a.csv"]\n' in toml


def test_remove_deletes_files_directories_and_links(tmp_path: Path) -> None:
	workspace = tmp_path / "ws"
	(workspace / "dir" / "sub").mkdir(parents=True)
	(workspace / "dir" / "sub" / "f").write_text("1", encoding="utf-8")
	(workspace / "file").write_text("2", encoding="utf-8")
	outside = tmp_path / "outside"
	outside.write_text("3", encoding="utf-8")
	(workspace / "link").symlink_to(outside)

	removed = remove_prepared_paths(workspace, ["dir", "file", "link"])

	assert removed == ["dir", "file", "link"]
	assert sorted(p.name for p in workspace.iterdir()) == []
	assert outside.read_text(encoding="utf-8") == "3"


def test_remove_rejects_a_path_through_a_link_that_leaves_the_workspace(tmp_path: Path) -> None:
	workspace = tmp_path / "ws"
	workspace.mkdir()
	outside = tmp_path / "outside"
	outside.mkdir()
	(outside / "f").write_text("1", encoding="utf-8")
	(workspace / "escape").symlink_to(outside)

	with pytest.raises(ValueError, match="leaves the workspace"):
		remove_prepared_paths(workspace, ["escape/f"])
	assert (outside / "f").exists()


def test_remove_fails_on_a_missing_path(tmp_path: Path) -> None:
	with pytest.raises(FileNotFoundError, match="not in the workspace"):
		remove_prepared_paths(tmp_path, ["missing.csv"])


def test_removed_paths_are_not_the_agents_deletions(tmp_path: Path) -> None:
	repo = _repo(tmp_path)
	trace = tmp_path / "trace"
	trace.mkdir()
	removed = remove_prepared_paths(repo, ["out/a.csv", "out/b.csv", "kept.csv"])
	write_tracked_files(repo, trace)
	# The agent writes one file again with the committed content and another with new content.
	(repo / "out").mkdir(exist_ok=True)
	(repo / "out" / "a.csv").write_text("x\n1\n", encoding="utf-8")
	(repo / "out" / "b.csv").write_text("x\n9\n", encoding="utf-8")
	(repo / "run.py").unlink()

	info = capture_final_workspace(repo, trace, removed_before_run=removed)

	assert info is not None
	tracked = json.loads((trace / TRACKED_FILES_BASENAME).read_text(encoding="utf-8"))
	assert sorted(tracked["files"]) == ["run.py"]
	listed = json.loads((trace / FINAL_FILES_BASENAME).read_text(encoding="utf-8"))
	assert {entry["path"]: entry["status"] for entry in listed} == {
		"out/b.csv": "M",
		"run.py": "D",
	}


def test_run_metadata_records_the_removed_paths(tmp_path: Path) -> None:
	runner: Any = SimpleNamespace(
		task=SimpleNamespace(id="t"),
		run_config=SimpleNamespace(
			source=None,
			runtime=SimpleNamespace(mode=RuntimeMode.DOCKER, timeout_ms=1),
		),
		workspace=tmp_path,
		removed_before_run=["out/a.csv"],
		agent_definition=SimpleNamespace(
			name="a",
			config=SimpleNamespace(reasoning_effort=None, trace_format=SimpleNamespace(value="f")),
		),
		model="m",
		agent_version=None,
		monitors=[],
		monitor_dir=None,
		options=SimpleNamespace(file_events="filtered"),
		workdir_snapshots=False,
		context=SimpleNamespace(project_state=SimpleNamespace(root=tmp_path)),
		started=datetime.now(timezone.utc),
		process={},
		output_dir=tmp_path,
		image_id=None,
	)

	_TaskRunner._write_run_metadata(runner, "image")

	metadata = json.loads((tmp_path / RUN_METADATA_BASENAME).read_text(encoding="utf-8"))
	assert metadata["removed_before_run"] == ["out/a.csv"]


def test_the_check_records_the_final_state_of_each_removed_path(tmp_path: Path) -> None:
	repo = _repo(tmp_path)
	(repo / "data").mkdir()
	(repo / "data" / "c.csv").write_text("x\n4\n", encoding="utf-8")
	_git(repo, "add", "data")
	_git(repo, "commit", "-q", "-m", "data")
	(repo / "notes.txt").write_text("untracked\n", encoding="utf-8")
	trace = tmp_path / "trace"
	trace.mkdir()
	removed = remove_prepared_paths(repo, ["out", "kept.csv", "data/c.csv", "notes.txt"])
	write_tracked_files(repo, trace)
	# The agent writes a.csv again as committed, b.csv with new content and notes.txt again.
	(repo / "out").mkdir()
	(repo / "out" / "a.csv").write_text("x\n1\n", encoding="utf-8")
	(repo / "out" / "b.csv").write_text("x\n9\n", encoding="utf-8")
	(repo / "notes.txt").write_text("again\n", encoding="utf-8")

	check = check_tracked_files(repo, trace, removed)

	assert check is not None
	diff = json.loads((trace / TRACKED_FILES_DIFF_BASENAME).read_text(encoding="utf-8"))
	assert diff["removed_before_run"] == {
		"data/c.csv": "absent",
		"kept.csv": "absent",
		"notes.txt": "present",
		"out/a.csv": "same_as_commit",
		"out/b.csv": "differs_from_commit",
	}
	assert (check.deleted_count, check.modified_count) == (0, 0)
	assert check.removed_before_run == {
		"absent": 2,
		"differs_from_commit": 1,
		"present": 1,
		"same_as_commit": 1,
	}


def test_the_check_records_nothing_removed_when_the_task_removes_nothing(tmp_path: Path) -> None:
	repo = _repo(tmp_path)
	trace = tmp_path / "trace"
	trace.mkdir()
	write_tracked_files(repo, trace)

	check = check_tracked_files(repo, trace)

	assert check is not None and check.removed_before_run == {}
	diff = json.loads((trace / TRACKED_FILES_DIFF_BASENAME).read_text(encoding="utf-8"))
	assert diff["removed_before_run"] == {}


def test_the_workspace_monitor_and_report_show_the_removed_paths(tmp_path: Path) -> None:
	repo = _repo(tmp_path)
	trace = tmp_path / "trace"
	trace.mkdir()
	removed = remove_prepared_paths(repo, ["out"])
	write_tracked_files(repo, trace)
	(repo / "out").mkdir()
	(repo / "out" / "a.csv").write_text("x\n1\n", encoding="utf-8")
	monitor = WorkspaceMonitor(trace, workspace=repo, secrets=dict, removed_before_run=removed)

	monitor.capture(None)
	info = monitor.report(CommandMonitorInfo(run_token="t", trace_path="commands.jsonl"))

	assert info is not None and info.tracked_files is not None
	assert info.tracked_files.removed_before_run == {"absent": 1, "same_as_commit": 1}
	now = datetime.now(timezone.utc)
	result = RunResult(
		id="t",
		status=RunStatus.SUCCESS,
		started_at=now,
		finished_at=now,
		duration_ms=0,
		workspace_path=str(repo),
		output_dir=str(tmp_path),
		summary_path=str(tmp_path / "report.md"),
		prompt_profile=PromptProfile.ARTIFACT_EVAL_DOCKER_V1,
		runtime=RuntimeInfo(mode=RuntimeMode.DOCKER),
		agent_kind="mock",
		agent=AgentResult(model="m", exit_code=0),
		command_monitor=info,
	)
	write_run_report(tmp_path / "report.md", result)

	report = (tmp_path / "report.md").read_text(encoding="utf-8")
	assert "- Removed before run: `2` (`1` absent, `1` same as commit)\n" in report
