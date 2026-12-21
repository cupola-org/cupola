"""Oracle execution integration tests."""

from __future__ import annotations

import textwrap
from pathlib import Path

from evaluator.oracles.execution import run_oracle
from models import OracleFailureMode, OracleStatus

TASK_TOML = """\
id = "fixture_task"

[goal]
claim = "Integration test fixture."
outputs = "Oracle checks pass."
variation = "None."

[paper]
url = "https://example.com/paper.pdf"
sha256 = "2717c4619708f534915e7b567feaa6a1001e1a5f782268e47e7dabdefb380de4"
title = "Example Paper"

[run]
id = "fixture_task"

[run.instructions]
path = "README.md"

[run.runtime]
mode = "local"

[oracle]
expected_score = 4
placeholder = false
"""

ORACLE_ENV_SETUP = """\
from __future__ import annotations

from evaluator.oracles.bases import TaskOracleEnvSetupBase


class OracleEnvSetup(TaskOracleEnvSetupBase):
    def requirements(self):
        return []
"""

ORACLE_ARTIFACT_BUILD = """\
from __future__ import annotations

from evaluator.oracles.bases import TaskOracleArtifactBuildBase


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
    def requirements(self):
        return {artifact_build_requirements}
"""

ORACLE_BENCHMARK_PREP = """\
from __future__ import annotations

from evaluator.oracles.bases import TaskOracleBenchmarkPrepBase


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
    def requirements(self):
        return []
"""

ORACLE_EXPERIMENT_RUNS = """\
from __future__ import annotations

from evaluator.oracles.bases import TaskOracleExperimentRunsBase


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
    def requirements(self):
        return []
"""


def write_task(
	root: Path,
	*,
	artifact_build_requirements: str = "[]",
) -> Path:
	task_dir = root / "fixture_task"
	task_dir.mkdir()

	(task_dir / "task.toml").write_text(TASK_TOML, encoding="utf-8")

	artifact_dir = task_dir / "artifact"
	artifact_dir.mkdir()
	(artifact_dir / "README.md").write_text("# fixture\n", encoding="utf-8")

	(task_dir / "refs").mkdir()

	oracle_dir = task_dir / "oracles"
	oracle_dir.mkdir()
	(oracle_dir / "__init__.py").write_text("", encoding="utf-8")
	(oracle_dir / "env_setup.py").write_text(textwrap.dedent(ORACLE_ENV_SETUP), encoding="utf-8")
	(oracle_dir / "artifact_build.py").write_text(
		textwrap.dedent(
			ORACLE_ARTIFACT_BUILD.format(artifact_build_requirements=artifact_build_requirements)
		),
		encoding="utf-8",
	)
	(oracle_dir / "benchmark_prep.py").write_text(
		textwrap.dedent(ORACLE_BENCHMARK_PREP), encoding="utf-8"
	)
	(oracle_dir / "experiment_runs.py").write_text(
		textwrap.dedent(ORACLE_EXPERIMENT_RUNS), encoding="utf-8"
	)

	return task_dir


def run_task(
	task_dir: Path,
	tmp_path: Path,
	failure_mode: OracleFailureMode = OracleFailureMode.CONTINUE,
):
	workspace = tmp_path / "workspace"
	workspace.mkdir(exist_ok=True)

	output = tmp_path / "output"
	output.mkdir(exist_ok=True)

	return run_oracle(
		task_dir,
		runtime_result=None,
		output_dir=output,
		workspace_dir=workspace,
		failure_mode=failure_mode,
	)


def test_all_oracle_classes_pass(tmp_path: Path) -> None:
	task_dir = write_task(tmp_path)

	result = run_task(task_dir, tmp_path)

	assert result.status == OracleStatus.SUCCESS
	assert result.score == 4
	assert len(result.phases) == 4
	assert all(phase.status == OracleStatus.SUCCESS for phase in result.phases)


def test_command_check_honors_workspace_and_runtime_cwd(tmp_path: Path) -> None:
	task_dir = write_task(
		tmp_path,
		artifact_build_requirements="""[
            self.command_check(
                name="workspace_cwd",
                cmd=("pwd",),
                cwd=self.workspace_path("workspace-nested"),
                timeout_seconds=10,
                signature="workspace-nested",
            ),
            self.command_check(
                name="runtime_cwd",
                cmd=("pwd",),
                cwd=self.runtime_path("runtime-nested"),
                timeout_seconds=10,
                signature="runtime-nested",
            ),
        ]""",
	)
	(tmp_path / "workspace" / "workspace-nested").mkdir(parents=True)
	(tmp_path / "workspace" / "runtime-nested").mkdir()

	result = run_task(task_dir, tmp_path)

	assert result.status == OracleStatus.SUCCESS
	assert result.score == 4


def test_failed_oracle_class_marks_result_error(tmp_path: Path) -> None:
	task_dir = write_task(
		tmp_path,
		artifact_build_requirements="""[
            self.path_check(
                name=\"missing_file\",
                path=self.workspace_path(\"missing.txt\"),
                kind=\"file\",
            )
        ]""",
	)

	result = run_task(task_dir, tmp_path, OracleFailureMode.FAIL_FAST)

	assert result.status == OracleStatus.ERROR
	assert result.score == 1, [
		{
			"phase": phase.phase,
			"status": phase.status,
			"summary": phase.summary,
			"error": phase.error,
		}
		for phase in result.phases
	]

	assert result.phases[0].status == OracleStatus.SUCCESS


def test_continue_mode_runs_remaining_oracle_classes(tmp_path: Path) -> None:
	task_dir = write_task(
		tmp_path,
		artifact_build_requirements="""[
            self.path_check(
                name=\"missing_file\",
                path=self.workspace_path(\"missing.txt\"),
                kind=\"file\",
            )
        ]""",
	)

	result = run_task(task_dir, tmp_path)

	assert result.status == OracleStatus.ERROR
	assert result.score == 3
	assert len(result.phases) == 4
	assert result.phases[0].status == OracleStatus.SUCCESS
	assert result.phases[1].status == OracleStatus.ERROR
	assert result.phases[2].status == OracleStatus.SUCCESS
	assert result.phases[3].status == OracleStatus.SUCCESS
	assert result.error == "oracle failed phases: artifact_build"


def test_oracle_result_written_to_disk(tmp_path: Path) -> None:
	task_dir = write_task(tmp_path)
	output_dir = tmp_path / "output"
	workspace = tmp_path / "workspace"
	output_dir.mkdir()
	workspace.mkdir()

	run_oracle(task_dir, runtime_result=None, output_dir=output_dir, workspace_dir=workspace)

	assert (output_dir / "oracle_result.json").is_file()
