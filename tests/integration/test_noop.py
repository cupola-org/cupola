"""Runs cupola task noop --all on the mock task in Docker, with the real pipeline and monitors.

Skipped unless the agent image is built.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from cli import cli_main

_FIXTURE = Path(__file__).parent / "mock-task" / "fixture"
_IMAGE = "agent-env:latest"


def _require_docker_image() -> None:
	if shutil.which("docker") is None:
		pytest.skip("docker CLI is unavailable")
	if subprocess.run(["docker", "info"], capture_output=True, text=True, check=False).returncode:
		pytest.skip("docker daemon is unavailable")
	if subprocess.run(
		["docker", "image", "inspect", _IMAGE], capture_output=True, text=True, check=False
	).returncode:
		pytest.skip(f"build {_IMAGE} before running Docker integration tests")


def test_noop_all_scores_the_mock_task_in_docker(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
	_require_docker_image()
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	task_toml = project / "bundles" / "mock_apt_task" / "task.toml"
	task_toml.write_text(
		task_toml.read_text(encoding="utf-8").replace(
			'mode = "local"\ntimeout_ms', f'mode = "docker"\nimage = "{_IMAGE}"\ntimeout_ms'
		),
		encoding="utf-8",
	)
	monkeypatch.setenv("CUPOLA_EPHEMERAL_WORKSPACE_ROOT", str(tmp_path / "workspaces"))
	monkeypatch.setenv("HOME", str(tmp_path / "home"))
	monkeypatch.chdir(project)

	assert cli_main(["task", "noop", "--all"]) == 0

	out = capsys.readouterr().out
	assert "                task  ev  ab  bp  er  total\n" in out
	assert "       mock_apt_task   1   1   1   1      4\n" in out
	csv_path = Path(out.rstrip().rsplit("Summary: ", 1)[1])
	assert csv_path.parent.parent == tmp_path / "home" / ".cache" / "cupola" / "noop"
	assert sorted(path.name for path in (project / "task-runs").iterdir()) == ["mock_apt_task"]
	assert csv_path.read_text(encoding="utf-8").splitlines()[1] == "mock_apt_task,1,1,1,1,4"

	run_dir = Path(out.split("Output: ", 1)[1].splitlines()[0])
	metadata = json.loads((run_dir / "run_metadata.json").read_text(encoding="utf-8"))
	assert metadata["agent"] == "noop"
	assert metadata["monitors"]
	result = json.loads((run_dir / "result.jsonl").read_text(encoding="utf-8"))
	assert result["agent"]["exit_code"] == 0
	assert result["runtime"]["saved_image_deleted"] is True
	assert not Path(result["workspace_path"]).exists()
