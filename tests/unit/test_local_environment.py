"""Local runs and local oracle checks leave out Cupola's own virtual environment."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from evaluator.oracles.oracle_checks_runtime import (
	LocalRuntimeCheckExecutor,
	read_check_env_var,
	run_check_process_capture,
)
from runtime.agent_runner import _agent_env
from runtime.agents import AgentDefinition, load_agent_dir
from runtime.backend import LocalRuntime, host_process_env


@pytest.fixture
def cupola_venv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
	"""Makes the test look like Cupola started with uv run from a virtual environment."""
	venv = tmp_path / "venv"
	(venv / "bin").mkdir(parents=True)
	monkeypatch.setattr(sys, "prefix", str(venv))
	monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "base"))
	monkeypatch.setenv("PATH", os.pathsep.join([str(venv / "bin"), "/usr/local/bin", "/usr/bin"]))
	monkeypatch.setenv("VIRTUAL_ENV", str(venv))
	monkeypatch.setenv("UV_RUN_RECURSION_DEPTH", "1")
	monkeypatch.setenv("UV", "/usr/local/bin/uv")
	return venv


def _agent(tmp_path: Path) -> AgentDefinition:
	agent_dir = tmp_path / "agents" / "probe"
	agent_dir.mkdir(parents=True)
	(agent_dir / "agent.sh").write_text("true\n", encoding="utf-8")
	return load_agent_dir(agent_dir)


def test_host_env_drops_the_virtual_environment(cupola_venv: Path) -> None:
	env = host_process_env()

	assert env["PATH"] == os.pathsep.join(["/usr/local/bin", "/usr/bin"])
	assert "VIRTUAL_ENV" not in env
	assert "UV_RUN_RECURSION_DEPTH" not in env
	assert "UV" not in env


def test_host_env_keeps_path_outside_a_virtual_environment(
	cupola_venv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setattr(sys, "base_prefix", sys.prefix)

	assert host_process_env()["PATH"].split(os.pathsep)[0] == str(cupola_venv / "bin")


def test_local_runtime_processes_get_the_cleaned_environment(
	cupola_venv: Path, tmp_path: Path
) -> None:
	runtime = LocalRuntime(workspace=str(tmp_path))
	result = runtime.run_process(["sh", "-c", 'printf %s "$PATH ${VIRTUAL_ENV-unset}"'])

	assert result.stdout == f"{os.pathsep.join(['/usr/local/bin', '/usr/bin'])} unset"
	assert runtime.read_env_var("VIRTUAL_ENV") is None
	assert runtime.read_env_var("VIRTUAL_ENV", env={"VIRTUAL_ENV": "/x"}) == "/x"


def test_local_agent_path_leaves_out_the_virtual_environment(
	cupola_venv: Path, tmp_path: Path
) -> None:
	env = _agent_env(
		_agent(tmp_path),
		model="model-test",
		runtime_home="/home/agent",
		runtime_support_dir="/run/agent",
		include_host_runtime=True,
	)

	assert str(cupola_venv / "bin") not in env["PATH"].split(os.pathsep)


def test_local_oracle_checks_get_the_cleaned_environment(cupola_venv: Path, tmp_path: Path) -> None:
	command = 'printf %s "$PATH ${VIRTUAL_ENV-unset}"'
	expected = f"{os.pathsep.join(['/usr/local/bin', '/usr/bin'])} unset"
	executor = LocalRuntimeCheckExecutor(default_cwd=tmp_path)

	from_executor = executor.run_process_capture(
		cmd=command, cwd=None, env=None, timeout_seconds=10, use_shell=True
	)
	without_executor = run_check_process_capture(
		cmd=command, cwd=None, env=None, timeout_seconds=10, use_shell=True
	)

	assert from_executor.stdout == expected
	assert without_executor.stdout == expected
	assert executor.read_env_var("VIRTUAL_ENV") is None
	assert read_check_env_var("VIRTUAL_ENV", executor=None) is None
