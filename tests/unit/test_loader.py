"""Task bundle loading and validation tests."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from evaluator.loader import TaskBundleError, load_task_spec


def _write(path: Path, content: str) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(textwrap.dedent(content), encoding="utf-8")


_MINIMAL_TOML = """\
	id = "test_task"

	[goal]
	claim = "Verify the artifact builds correctly."
	outputs = "The binary exists and runs."
	variation = "None."

	[run]
	id = "test_task"
	[run.runtime]
	mode = "local"

	[oracle]
	phases = ["env_setup"]
"""

_ORACLE_STUB = """\
	from evaluator.oracles.bases import TaskOracleEnvSetupBase
	class OracleEnvSetup(TaskOracleEnvSetupBase):
		def requirements(self): return []
"""


def _setup_valid_task(task_dir: Path, task_toml: str = _MINIMAL_TOML) -> None:
	_write(task_dir / "task.toml", task_toml)
	(task_dir / "refs").mkdir(exist_ok=True)
	oracle_dir = task_dir / "oracles"
	oracle_dir.mkdir(exist_ok=True)
	_write(oracle_dir / "env_setup.py", _ORACLE_STUB)
	_write(task_dir / "artifact" / "README.md", "# test artifact\n")


def test_load_valid_bundle(tmp_path: Path) -> None:
	task_dir = tmp_path / "test_task"
	task_dir.mkdir()
	_setup_valid_task(task_dir)
	spec = load_task_spec(task_dir)
	assert spec.id == "test_task"


def test_task_toml_id_field(tmp_path: Path) -> None:
	task_dir = tmp_path / "test_task"
	task_dir.mkdir()
	_setup_valid_task(task_dir)
	spec = load_task_spec(task_dir)
	assert spec.id == "test_task"


def test_goal_fields_parsed(tmp_path: Path) -> None:
	task_dir = tmp_path / "test_task"
	task_dir.mkdir()
	_setup_valid_task(task_dir)
	spec = load_task_spec(task_dir)
	assert spec.goal.claim == "Verify the artifact builds correctly."
	assert spec.goal.outputs == "The binary exists and runs."
	assert spec.goal.variation == "None."


def test_oracle_phases_field_parsed(tmp_path: Path) -> None:
	task_dir = tmp_path / "test_task"
	task_dir.mkdir()
	_setup_valid_task(task_dir)
	spec = load_task_spec(task_dir)
	assert spec.oracle.expected_score == 4
	assert not hasattr(spec.oracle, "failure_mode")


def test_legacy_oracle_failure_mode_ignored(tmp_path: Path) -> None:
	task_dir = tmp_path / "test_task"
	task_dir.mkdir()
	_setup_valid_task(task_dir, _MINIMAL_TOML + '\tfailure_mode = "fail_fast"\n')
	spec = load_task_spec(task_dir)
	assert not hasattr(spec.oracle, "failure_mode")


def test_runtime_mode_parsed(tmp_path: Path) -> None:
	task_dir = tmp_path / "test_task"
	task_dir.mkdir()
	_setup_valid_task(task_dir)
	spec = load_task_spec(task_dir)
	assert spec.run.runtime.mode.value == "local"


def test_required_evidence_parsed_from_instructions(tmp_path: Path) -> None:
	task_dir = tmp_path / "test_task"
	task_dir.mkdir()
	_setup_valid_task(
		task_dir,
		"""\
		id = "test_task"

		[goal]
		claim = "Verify the artifact builds correctly."
		outputs = "The binary exists and runs."
		variation = "None."

		[run]
		id = "test_task"

		[run.instructions]
		path = "README.md"
		required_evidence = [
		  " Save stdout to table.txt ",
		  "Keep logs under logs/",
		  "",
		]

		[run.runtime]
		mode = "local"

		[oracle]
		phases = ["env_setup"]
		""",
	)

	spec = load_task_spec(task_dir)

	assert spec.run.instructions.required_evidence == [
		"Save stdout to table.txt",
		"Keep logs under logs/",
	]


def test_nonexistent_dir_raises(tmp_path: Path) -> None:
	with pytest.raises(TaskBundleError, match="does not exist"):
		load_task_spec(tmp_path / "does_not_exist")


def test_missing_task_toml_raises(tmp_path: Path) -> None:
	task_dir = tmp_path / "no_toml"
	task_dir.mkdir()
	(task_dir / "refs").mkdir()
	oracle_dir = task_dir / "oracles"
	oracle_dir.mkdir()
	_write(oracle_dir / "env_setup.py", _ORACLE_STUB)

	with pytest.raises(TaskBundleError, match="task.toml not found"):
		load_task_spec(task_dir)


def test_missing_refs_dir_is_allowed(tmp_path: Path) -> None:
	task_dir = tmp_path / "no_refs"
	task_dir.mkdir()
	_write(task_dir / "task.toml", _MINIMAL_TOML)
	oracle_dir = task_dir / "oracles"
	oracle_dir.mkdir()
	_write(oracle_dir / "env_setup.py", _ORACLE_STUB)

	task = load_task_spec(task_dir)

	assert task.id


def test_missing_oracle_dir_raises(tmp_path: Path) -> None:
	task_dir = tmp_path / "no_oracle"
	task_dir.mkdir()
	_write(task_dir / "task.toml", _MINIMAL_TOML)
	(task_dir / "refs").mkdir()

	with pytest.raises(TaskBundleError, match="oracle"):
		load_task_spec(task_dir)


def test_empty_oracle_dir_raises(tmp_path: Path) -> None:
	task_dir = tmp_path / "empty_oracle"
	task_dir.mkdir()
	_write(task_dir / "task.toml", _MINIMAL_TOML)
	(task_dir / "refs").mkdir()
	(task_dir / "oracles").mkdir()
	with pytest.raises(TaskBundleError, match="no Python files"):
		load_task_spec(task_dir)


def test_singular_oracle_dir_rejected(tmp_path: Path) -> None:
	task_dir = tmp_path / "singular_task"
	task_dir.mkdir()
	_write(task_dir / "task.toml", _MINIMAL_TOML)
	(task_dir / "refs").mkdir()
	singular_dir = task_dir / "oracle"
	singular_dir.mkdir()
	_write(singular_dir / "env_setup.py", _ORACLE_STUB)
	_write(task_dir / "artifact" / "README.md", "# test\n")

	with pytest.raises(TaskBundleError, match="oracles"):
		load_task_spec(task_dir)
