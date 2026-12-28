"""Rescores a run in a saved image built for the test, with cupola task oracle --run."""

from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

from cli import cli_main
from models import (
	AgentResult,
	PromptProfile,
	RunResult,
	RunStatus,
	RuntimeInfo,
	RuntimeMode,
)

_BASE_IMAGE = "agent-env:latest"

_TASK_TOML = textwrap.dedent("""\
	id = "rescore_task"

	[goal]
	claim = "Integration test fixture."
	outputs = "built.txt exists in the workspace."
	variation = "None."

	[run]
	id = "rescore_task"
	[run.runtime]
	mode = "docker"

	[oracle]
	expected_score = 4
""")

# Only artifact_build looks at the workspace. It passes only when it sees the copy in the image.
_ORACLES = textwrap.dedent("""\
	from evaluator.oracles.bases import (
		TaskOracleArtifactBuildBase,
		TaskOracleBenchmarkPrepBase,
		TaskOracleEnvSetupBase,
		TaskOracleExperimentRunsBase,
	)
	from evaluator.oracles.checks import PathKind

	class OracleEnvSetup(TaskOracleEnvSetupBase):
		def requirements(self):
			return []

	class OracleArtifactBuild(TaskOracleArtifactBuildBase):
		def requirements(self):
			return [
				self.path_check(
					name="built_txt",
					path=self.workspace_path("built.txt"),
					kind=PathKind.FILE,
				)
			]

	class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
		def requirements(self):
			return []

	class OracleExperimentRuns(TaskOracleExperimentRunsBase):
		def requirements(self):
			return []
""")


def _docker(*args: str) -> subprocess.CompletedProcess[str]:
	return subprocess.run(["docker", *args], capture_output=True, text=True, check=False)


def _require_docker_image() -> None:
	if shutil.which("docker") is None:
		pytest.skip("docker CLI is unavailable")
	if _docker("info").returncode:
		pytest.skip("docker daemon is unavailable")
	if _docker("image", "inspect", _BASE_IMAGE).returncode:
		pytest.skip(f"build {_BASE_IMAGE} before running Docker integration tests")


def _write_run(run_dir: Path, *, saved_image: str, workspace: Path) -> None:
	now = datetime.now(timezone.utc)
	run_result = RunResult(
		id="rescore_task",
		status=RunStatus.SUCCESS,
		started_at=now,
		finished_at=now,
		duration_ms=0,
		workspace_path=str(workspace),
		output_dir=str(run_dir),
		summary_path=str(workspace / "summary.md"),
		prompt_profile=PromptProfile.ARTIFACT_EVAL_V1,
		runtime=RuntimeInfo(
			mode=RuntimeMode.DOCKER,
			image=_BASE_IMAGE,
			workspace_mount="/repo",
			user="agent",
			home="/home/agent",
			saved_image=saved_image,
			workspace_in_snapshot=True,
		),
		agent_kind="mock",
		agent=AgentResult(model="test-model", exit_code=0),
	)
	run_dir.mkdir(parents=True)
	(run_dir / "result.jsonl").write_text(run_result.model_dump_json() + "\n", encoding="utf-8")


def test_rescore_runs_in_the_saved_image_after_the_workspace_is_gone(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
	_require_docker_image()
	monkeypatch.setenv("HOME", str(tmp_path / "home"))
	root = tmp_path / "project"
	task_dir = root / "tasks" / "rescore_task"
	(task_dir / "oracles").mkdir(parents=True)
	(task_dir / "refs").mkdir()
	(root / "cupola.toml").write_text("", encoding="utf-8")
	(root / "tasks.json").write_text(
		json.dumps({"tasks": {"rescore_task": {"path": "tasks/rescore_task"}}}), encoding="utf-8"
	)
	(task_dir / "task.toml").write_text(_TASK_TOML, encoding="utf-8")
	(task_dir / "oracles" / "phases.py").write_text(_ORACLES, encoding="utf-8")
	monkeypatch.chdir(root)

	# The image holds the workspace at /repo, as a run's snapshot does. The host copy is removed.
	workspace = tmp_path / "workspace"
	workspace.mkdir()
	(workspace / "built.txt").write_text("built\n", encoding="utf-8")
	name = f"cupola-rescore-test-{uuid.uuid4().hex[:12]}"
	image = f"cupola-rescore-test:{uuid.uuid4().hex[:12]}"
	try:
		created = _docker("create", "--name", name, _BASE_IMAGE, "true")
		assert created.returncode == 0, created.stderr
		copied = _docker("cp", f"{workspace}/.", f"{name}:/repo")
		assert copied.returncode == 0, copied.stderr
		committed = _docker("commit", name, image)
		assert committed.returncode == 0, committed.stderr
		shutil.rmtree(workspace)

		run_dir = tmp_path / "runs" / "rescore_task" / "run"
		_write_run(run_dir, saved_image=image, workspace=workspace)

		assert cli_main(["task", "oracle", "--run", str(run_dir)]) == 0
	finally:
		_docker("rm", "-f", name)
		_docker("rmi", "-f", image)

	out = capsys.readouterr().out
	rescores = sorted(run_dir.glob("oracle_rescore_*.json"))
	assert len(rescores) == 1
	assert f"Image: {image}\n" in out
	assert out.endswith(f"Saved: {rescores[0]}\nScore: 4/4\n")
	record = json.loads(rescores[0].read_text(encoding="utf-8"))
	assert record["score"] == 4
	assert record["rescore"]["saved_image"] == image
	assert record["rescore"]["workspace_from_host"] is False
	assert not (run_dir / "oracle_result.json").exists()
