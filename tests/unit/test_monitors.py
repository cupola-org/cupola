"""Tests of the interface the task runner drives every monitor through, and of which monitors a run's
options turn on.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from cli import _build_parser, _run_options
from runtime.agents import AgentConfig, AgentDefinition
from runtime.monitors import base
from runtime.monitors.cush.monitor import ShellMonitor
from runtime.monitors.ebpf.monitor import FileEventsMonitor
from runtime.monitors.workspace.monitor import WorkspaceMonitor
from runtime.task_runner import _TaskRunner
from runtime.workspace import SNAPSHOTS_DIRNAME, TOOL_HOOKS_DIRNAME


def test_agent_setups_combine_what_each_monitor_adds() -> None:
	socket = base.AgentSetup(socket_mount=(Path("/tmp/mon-1"), "/run/cmd"), shell_path="/x/bash")
	hooks = base.AgentSetup(
		tool_hooks_mount=(Path("/tmp/hooks"), "/run/hooks"), tool_hook_settings="s"
	)

	combined = base.AgentSetup().combine(socket).combine(hooks)

	assert combined == base.AgentSetup(
		socket_mount=(Path("/tmp/mon-1"), "/run/cmd"),
		tool_hooks_mount=(Path("/tmp/hooks"), "/run/hooks"),
		shell_path="/x/bash",
		tool_hook_settings="s",
	)


def test_two_monitors_cannot_set_the_same_part_of_the_agent_setup() -> None:
	with pytest.raises(ValueError, match="shell_path"):
		base.AgentSetup(shell_path="/a").combine(base.AgentSetup(shell_path="/b"))


def test_a_monitor_must_define_its_prepare_and_capture_steps() -> None:
	class Quiet(base.Monitor):
		name = "quiet monitor"

		def start(self, runtime: object) -> None:
			pass

		def verify(self, runtime: object) -> None:
			pass

		def stop(self) -> list[str]:
			return []

		def abort(self) -> None:
			pass

		def report(self, info: object) -> object:
			return info

	with pytest.raises(TypeError, match="capture.*prepare"):
		Quiet()  # type: ignore[abstract]


def test_a_monitor_must_define_its_whole_lifecycle() -> None:
	class StartOnly(base.Monitor):
		name = "partial monitor"

		def start(self, runtime: object) -> None:
			pass

	with pytest.raises(TypeError):
		StartOnly()  # type: ignore[abstract]


def _runner(tmp_path: Path, command: str, *flags: str) -> _TaskRunner:
	"""A runner past workspace setup, with the options the CLI gives task <command>."""
	args = ["task", command, "demo", "--agent", "claude", "--model", "m", *flags]
	runner = _TaskRunner(
		SimpleNamespace(settings=SimpleNamespace(command_socket_root=tmp_path / "sockets")),
		tmp_path / "demo",
		options=_run_options(_build_parser().parse_args(args)),
		save_path=None,
		on_output_dir=None,
	)
	runner.task = SimpleNamespace(id="demo")
	runner.task_runs_root = tmp_path / "runs"
	runner.workspace_root = tmp_path / "ae_workspace_demo" / "workspace"
	runner.workspace = runner.workspace_root / "repo"
	runner.paths = SimpleNamespace(infra_log_path=tmp_path / "infra.log")
	runner.agent_definition = AgentDefinition(
		name="claude", directory=tmp_path, config=AgentConfig()
	)
	return runner


def test_an_unmonitored_run_has_no_monitors(tmp_path: Path) -> None:
	assert _runner(tmp_path, "run")._select_monitors() == []


@pytest.mark.parametrize(("command", "flags"), [("monitor", ()), ("run", ("--trajectory-audit",))])
def test_command_monitoring_turns_on_shell_monitor_then_file_events_then_workspace(
	tmp_path: Path, command: str, flags: tuple[str, ...]
) -> None:
	shell_monitor, file_events, workspace = _runner(tmp_path, command, *flags)._select_monitors()

	assert isinstance(shell_monitor, ShellMonitor) and isinstance(file_events, FileEventsMonitor)
	assert isinstance(workspace, WorkspaceMonitor)
	# One monitor directory per run, keyed by a token, shared by all monitors.
	assert shell_monitor.trace_dir.parent == (tmp_path / "runs" / "demo" / "monitor").resolve()
	assert file_events.trace_dir == workspace.trace_dir == shell_monitor.trace_dir
	assert workspace.workspace == shell_monitor.broker.workspace_dir
	assert (
		shell_monitor.broker.workspace_dir == tmp_path / "ae_workspace_demo" / "workspace" / "repo"
	)
	assert shell_monitor.broker.workdir_snapshots is None
	assert file_events.mode == "filtered"
	assert file_events.build_log == tmp_path / "infra.log"


@pytest.mark.parametrize("mode", ["all", "off"])
def test_the_file_events_mode_reaches_the_file_events_monitor(tmp_path: Path, mode: str) -> None:
	# With off it records nothing and reports itself disabled.
	_shell_monitor, file_events, _workspace = _runner(
		tmp_path, "monitor", "--file-events", mode
	)._select_monitors()

	assert isinstance(file_events, FileEventsMonitor) and file_events.mode == mode


def test_workdir_snapshots_are_a_feature_of_the_shell_monitor(tmp_path: Path) -> None:
	runner = _runner(tmp_path, "monitor", "--workdir-snapshots", "--socket-dir", "/tmp/s")
	shell_monitor, _file_events, _workspace = runner._select_monitors()

	assert isinstance(shell_monitor, ShellMonitor)
	target = shell_monitor.broker.workdir_snapshots
	assert target is not None and target.subvolume == runner.workspace_root
	assert target.snapshot_dir == tmp_path / "ae_workspace_demo" / SNAPSHOTS_DIRNAME
	assert shell_monitor.tool_hooks_dir == tmp_path / "ae_workspace_demo" / TOOL_HOOKS_DIRNAME
	assert shell_monitor.agent is runner.agent_definition
	assert shell_monitor.broker._socket_root == Path("/tmp/s")
