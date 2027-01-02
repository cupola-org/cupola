"""Oracle runtime infrastructure integration tests."""

from __future__ import annotations

import textwrap
from datetime import datetime, timezone
from pathlib import Path

import pytest

from models import (
	AgentResult,
	Goal,
	OracleConfig,
	OracleFailureMode,
	OracleStatus,
	PaperConfig,
	PromptProfile,
	RunConfig,
	RunResult,
	RunStatus,
	RuntimeConfig,
	RuntimeInfo,
	RuntimeMode,
	TaskManifest,
)
from runtime.oracle_runner import DirectOracleRunner, SubprocessOracleRunner

_ENV_SETUP = textwrap.dedent("""	from evaluator.oracles.bases import TaskOracleEnvSetupBase

	class OracleEnvSetup(TaskOracleEnvSetupBase):
		def requirements(self):
			return []
""")

_ARTIFACT_BUILD = textwrap.dedent("""\
	from evaluator.oracles.bases import TaskOracleArtifactBuildBase
	from evaluator.oracles.checks import PathKind

	class OracleArtifactBuild(TaskOracleArtifactBuildBase):
		def requirements(self):
			built_txt = self.workspace_path("built.txt")
			return [
				self.path_check(
					name="built_txt",
					path=built_txt,
					kind=PathKind.FILE,
				)
			]
""")

_BENCHMARK_PREP = textwrap.dedent("""	from evaluator.oracles.bases import TaskOracleBenchmarkPrepBase

	class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
		def requirements(self):
			return []
""")

_EXPERIMENT_RUNS = textwrap.dedent("""	from evaluator.oracles.bases import TaskOracleExperimentRunsBase

	class OracleExperimentRuns(TaskOracleExperimentRunsBase):
		def requirements(self):
			return []
""")


_FIXTURE_ORACLE = textwrap.dedent("""\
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
			built_txt = self.workspace_path("built.txt")
			return [
				self.path_check(
					name="built_txt",
					path=built_txt,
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


def _make_task_spec(id: str = "fixture_task") -> TaskManifest:
	return TaskManifest(
		id=id,
		goal=Goal(
			claim="Integration test fixture.",
			outputs="built.txt exists in workspace.",
			variation="None.",
		),
		run=RunConfig(id=id, runtime=RuntimeConfig(mode=RuntimeMode.LOCAL)),
		paper=PaperConfig(
			url="https://example.com/paper.pdf",
			sha256="2717c4619708f534915e7b567feaa6a1001e1a5f782268e47e7dabdefb380de4",
			title="Example Paper",
		),
		oracle=OracleConfig(expected_score=4),
	)


def _make_run_result(id: str, workspace_path: str) -> RunResult:
	now = datetime.now(timezone.utc)
	return RunResult(
		id=id,
		status=RunStatus.SUCCESS,
		started_at=now,
		finished_at=now,
		duration_ms=0,
		workspace_path=workspace_path,
		output_dir="/tmp",
		summary_path="/tmp/summary.txt",
		prompt_profile=PromptProfile.ARTIFACT_EVAL_V1,
		runtime=RuntimeInfo(mode=RuntimeMode.LOCAL),
		agent_kind="mock",
		agent=AgentResult(model="test-model", exit_code=0),
	)


@pytest.fixture()
def fixture_task_dir(tmp_path: Path) -> Path:
	task_dir = tmp_path / "fixture_task"
	task_dir.mkdir()
	(task_dir / "refs").mkdir()
	oracle_dir = task_dir / "oracles"
	oracle_dir.mkdir()
	(oracle_dir / "env_setup.py").write_text(_ENV_SETUP, encoding="utf-8")
	(oracle_dir / "artifact_build.py").write_text(_ARTIFACT_BUILD, encoding="utf-8")
	(oracle_dir / "benchmark_prep.py").write_text(_BENCHMARK_PREP, encoding="utf-8")
	(oracle_dir / "experiment_runs.py").write_text(_EXPERIMENT_RUNS, encoding="utf-8")
	return task_dir


@pytest.fixture()
def valid_workspace(tmp_path: Path) -> Path:
	workspace = tmp_path / "workspace"
	workspace.mkdir()
	(workspace / "built.txt").write_text("build output\n", encoding="utf-8")
	return workspace


@pytest.fixture()
def empty_workspace(tmp_path: Path) -> Path:
	workspace = tmp_path / "empty_workspace"
	workspace.mkdir()
	return workspace


@pytest.mark.sanity
def test_direct_oracle_runner_passes_on_valid_workspace(
	fixture_task_dir: Path, valid_workspace: Path, tmp_path: Path
) -> None:
	output_dir = tmp_path / "output_direct_pass"
	spec = _make_task_spec()
	runtime_result = _make_run_result("fixture_task", str(valid_workspace))

	result = DirectOracleRunner().execute(
		fixture_task_dir,
		runtime_result=runtime_result,
		output_dir=output_dir,
		task=spec,
	)

	assert result.status == OracleStatus.SUCCESS
	assert result.score == 4


@pytest.mark.sanity
def test_direct_oracle_runner_fails_on_empty_workspace(
	fixture_task_dir: Path, empty_workspace: Path, tmp_path: Path
) -> None:
	output_dir = tmp_path / "output_direct_fail"
	spec = _make_task_spec()
	runtime_result = _make_run_result("fixture_task", str(empty_workspace))

	result = DirectOracleRunner().execute(
		fixture_task_dir,
		runtime_result=runtime_result,
		output_dir=output_dir,
		task=spec,
	)

	assert result.status == OracleStatus.ERROR
	assert result.score == 3


@pytest.mark.sanity
def test_oracle_result_written_to_disk(
	fixture_task_dir: Path, valid_workspace: Path, tmp_path: Path
) -> None:
	output_dir = tmp_path / "output_disk_check"
	spec = _make_task_spec()
	runtime_result = _make_run_result("fixture_task", str(valid_workspace))

	DirectOracleRunner().execute(
		fixture_task_dir,
		runtime_result=runtime_result,
		output_dir=output_dir,
		task=spec,
	)

	assert (output_dir / "oracle_result.json").is_file()


@pytest.mark.sanity
def test_direct_runner_phase_list_populated(
	fixture_task_dir: Path, valid_workspace: Path, tmp_path: Path
) -> None:
	output_dir = tmp_path / "output_phases"
	spec = _make_task_spec()
	runtime_result = _make_run_result("fixture_task", str(valid_workspace))

	result = DirectOracleRunner().execute(
		fixture_task_dir,
		runtime_result=runtime_result,
		output_dir=output_dir,
		task=spec,
	)

	assert len(result.phases) == 4
	assert result.phases[0].status == OracleStatus.SUCCESS


@pytest.fixture()
def fixture_task_dir_with_toml(fixture_task_dir: Path) -> Path:
	toml_content = textwrap.dedent("""\
		id = "fixture_task"

		[goal]
		claim = "Integration test fixture."
		outputs = "built.txt exists in workspace."
		variation = "None."

		[run]
		id = "fixture_task"
		[run.runtime]
		mode = "local"

		[oracle]
		expected_score = 4
	""")
	(fixture_task_dir / "task.toml").write_text(toml_content, encoding="utf-8")
	(fixture_task_dir / "artifact").mkdir(exist_ok=True)
	(fixture_task_dir / "artifact" / "README.md").write_text("# fixture\n", encoding="utf-8")
	return fixture_task_dir


@pytest.mark.sanity
def test_subprocess_oracle_runner_matches_direct(
	fixture_task_dir_with_toml: Path, valid_workspace: Path, tmp_path: Path
) -> None:
	runtime_result = _make_run_result("fixture_task", str(valid_workspace))
	spec = _make_task_spec()
	output_dir = tmp_path / "output_subprocess"
	output_dir.mkdir()
	workspace = tmp_path / "workspace"
	workspace.mkdir(exist_ok=True)

	result = SubprocessOracleRunner().execute(
		fixture_task_dir_with_toml,
		runtime_result=runtime_result,
		output_dir=output_dir,
		task=spec,
	)

	assert result.status == OracleStatus.SUCCESS
	assert result.score == 4


@pytest.mark.sanity
def test_subprocess_oracle_runner_honors_fail_fast(
	fixture_task_dir_with_toml: Path, empty_workspace: Path, tmp_path: Path
) -> None:
	result = SubprocessOracleRunner().execute(
		fixture_task_dir_with_toml,
		runtime_result=_make_run_result("fixture_task", str(empty_workspace)),
		output_dir=tmp_path / "output_subprocess_fail_fast",
		failure_mode=OracleFailureMode.FAIL_FAST,
	)

	assert result.status == OracleStatus.ERROR
	assert result.score == 1
	assert [phase.status for phase in result.phases] == [
		OracleStatus.SUCCESS,
		OracleStatus.ERROR,
		OracleStatus.PENDING,
		OracleStatus.PENDING,
	]
