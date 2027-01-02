from __future__ import annotations

from pathlib import Path

import pytest

from evaluator.oracles.execution import run_oracle
from models import OracleCheckStatus, OracleStatus

_TASK_TOML = """\
id = "fixture_task"

[goal]
claim = "Fixture."
outputs = "Oracle checks pass."
variation = "None."

[paper]
url = "https://example.com/paper.pdf"
sha256 = "2717c4619708f534915e7b567feaa6a1001e1a5f782268e47e7dabdefb380de4"

[run]
id = "fixture_task"

[run.instructions]
path = "README.md"

[run.runtime]
mode = "local"

[upstream]
artifact_mode = "{mode}"
"""

_PHASE = """\
from evaluator.oracles.bases import {base}
from evaluator.oracles.reporting import Check, CheckResult


class Phase({base}):
    def requirements(self):
        {body}
"""

_ARTIFACT_CHECK = (
	'return [Check(name="artifact", fn=lambda _e: CheckResult.success(str(self.artifact_path())))]'
)

_PHASES = {
	"env_setup": "TaskOracleEnvSetupBase",
	"artifact_build": "TaskOracleArtifactBuildBase",
	"benchmark_prep": "TaskOracleBenchmarkPrepBase",
	"experiment_runs": "TaskOracleExperimentRunsBase",
}


def _write_task(root: Path, mode: str) -> Path:
	task_dir = root / "fixture_task"
	(task_dir / "oracles").mkdir(parents=True)
	(task_dir / "artifact").mkdir()
	(task_dir / "artifact" / "README.md").write_text("# fixture\n", encoding="utf-8")
	(task_dir / "task.toml").write_text(_TASK_TOML.format(mode=mode), encoding="utf-8")
	(task_dir / "oracles" / "__init__.py").write_text("", encoding="utf-8")
	for name, base in _PHASES.items():
		body = _ARTIFACT_CHECK if name == "env_setup" else "return []"
		source = _PHASE.format(base=base, body=body)
		(task_dir / "oracles" / f"{name}.py").write_text(source, encoding="utf-8")
	return task_dir


@pytest.mark.parametrize(
	("mode", "status"),
	[("local", OracleCheckStatus.PASSED), ("upstream", OracleCheckStatus.FAILED)],
)
def test_run_oracle_passes_artifact_mode_to_artifact_path(
	tmp_path: Path, mode: str, status: OracleCheckStatus
) -> None:
	task_dir = _write_task(tmp_path, mode)
	(tmp_path / "workspace").mkdir()

	result = run_oracle(
		task_dir,
		runtime_result=None,
		output_dir=tmp_path / "output",
		workspace_dir=tmp_path / "workspace",
	)

	env_setup = result.phases[0]
	assert env_setup.status == (
		OracleStatus.SUCCESS if status == OracleCheckStatus.PASSED else OracleStatus.ERROR
	)
	assert [check.status for check in env_setup.checks] == [status]
	if status == OracleCheckStatus.FAILED:
		assert "workspace_path()" in env_setup.checks[0].message
	else:
		assert env_setup.checks[0].message == str((task_dir / "artifact").resolve())
