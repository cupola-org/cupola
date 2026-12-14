from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from identity_names import identifying_names_in

from cli import _build_parser, _run_options, cli_main
from config import AppState, resolve_settings
from models import (
	AgentResult,
	CommandMonitorInfo,
	OracleResult,
	OracleStatus,
	RunOptions,
	RuntimeInfo,
	RuntimeMode,
	TaskStatus,
)
from project_config import load_project_config
from runtime.monitors.cush.recorder import REAL_SHELL_PATH
from runtime.task_runner import _TaskRunner, run_task

_FIXTURE = Path(__file__).parent / "mock-task" / "fixture"


@pytest.fixture(autouse=True)
def _mock_agent_key(monkeypatch: pytest.MonkeyPatch) -> None:
	# The fixture project ships agents/mock_agent, which declares this key.
	monkeypatch.setenv("MOCK_API_KEY", "test-key")


def test_unknown_agent_fails_before_preparing_the_task(tmp_path: Path) -> None:
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	state = load_project_config(project)
	context = AppState(project_state=state, settings=resolve_settings(state))

	with pytest.raises(ValueError, match="unknown agent 'nope'"):
		run_task(
			context,
			project / "bundles" / "mock_apt_task",
			options=RunOptions(agent_type="nope", model_name="m", allow_unsafe_local=True),
			save_path=tmp_path / "output",
		)
	assert not (tmp_path / "output").exists()


@pytest.mark.parametrize("command", ["run", "monitor"])
def test_cli_reports_an_unknown_agent_in_one_line(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
	command: str,
) -> None:
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	monkeypatch.chdir(project)

	args = ["task", command, "bundles/mock_apt_task", "--agent", "nope", "--model", "m"]
	assert cli_main([*args, "--save-path", str(tmp_path / "output")]) == 2

	err = capsys.readouterr().err
	assert err.startswith("error: unknown agent 'nope'; available: ")
	assert "mock_agent" in err
	assert err.count("\n") == 1
	assert not (tmp_path / "output").exists()


def test_project_agent_runs_without_code_changes(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	"""An agent added as agents/<name>/ in the project runs end to end."""
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	agent_dir = project / "agents" / "echo_agent"
	agent_dir.mkdir(parents=True)
	(agent_dir / "agent.toml").write_text(
		'description = "test agent"\nrequires = ["bash"]\n', encoding="utf-8"
	)
	(agent_dir / "agent.sh").write_text(
		'echo "model=$AGENT_MODEL"\n',
		encoding="utf-8",
	)
	state = load_project_config(project)
	context = AppState(project_state=state, settings=resolve_settings(state))
	output_dir = tmp_path / "output"

	result = run_task(
		context,
		project / "bundles" / "mock_apt_task",
		options=RunOptions(agent_type="echo_agent", model_name="m1", allow_unsafe_local=True),
		save_path=output_dir,
	)

	assert result.runtime_result.agent_kind == "echo_agent"
	assert result.runtime_result.agent.exit_code == 0
	assert result.runtime_result.trace_format == "raw"
	assert "model=m1" in (output_dir / "runner_output.log").read_text(encoding="utf-8")


def test_missing_agent_cli_fails_setup_before_the_agent_starts(tmp_path: Path) -> None:
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	agent_dir = project / "agents" / "needs_cli"
	agent_dir.mkdir(parents=True)
	(agent_dir / "agent.toml").write_text('requires = ["run-no-such-cli"]\n', encoding="utf-8")
	(agent_dir / "agent.sh").write_text("echo started\n", encoding="utf-8")
	state = load_project_config(project)
	context = AppState(project_state=state, settings=resolve_settings(state))
	output_dir = tmp_path / "output"

	result = run_task(
		context,
		project / "bundles" / "mock_apt_task",
		options=RunOptions(agent_type="needs_cli", model_name="m1", allow_unsafe_local=True),
		save_path=output_dir,
	)

	error = result.runtime_result.error or ""
	assert "requires run-no-such-cli, which is not installed" in error
	assert "requires run-no-such-cli" in (output_dir / "infra.log").read_text(encoding="utf-8")
	# The check fails during setup, so the agent step never begins. Its start and finish timestamps
	# were never recorded, and agent.sh never ran.
	assert result.runtime_result.finished_at == result.runtime_result.started_at
	runner_log = output_dir / "runner_output.log"
	assert not runner_log.exists() or "started" not in runner_log.read_text(encoding="utf-8")


def test_trajectory_audit_failure_is_advisory(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
	runner = object.__new__(_TaskRunner)
	runner.options = RunOptions(trajectory_audit=True)
	runner.monitor_info = CommandMonitorInfo(
		run_token="t0", trace_path=str(tmp_path / "commands.jsonl")
	)
	runner.output_dir = tmp_path
	runner.task_context = "do the task"
	runner.oracle_result = OracleResult(status=OracleStatus.SUCCESS, score=4)
	runner.paths = SimpleNamespace(infra_log_path=tmp_path / "infra.log")

	class FailingAuditService:
		def __init__(self, _judge: object) -> None:
			pass

		def audit_jsonl(self, *_args: object, **_kwargs: object) -> None:
			raise RuntimeError("judge unavailable")

	monkeypatch.setattr("runtime.task_runner.OpenAIResponsesJudge", object)
	monkeypatch.setattr("runtime.task_runner.AuditService", FailingAuditService)

	runner.run_trajectory_audit()

	assert runner.oracle_result.score == 4
	assert "trajectory audit failed" in caplog.text
	assert "judge unavailable" in (tmp_path / "infra.log").read_text(encoding="utf-8")


def test_task_runner_executes_agent_then_oracle(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	state = load_project_config(project)
	context = AppState(project_state=state, settings=resolve_settings(state))
	output_dir = tmp_path / "output"
	events: list[str] = []
	runtime_paths: dict[str, str] = {}
	clock = {"now": datetime(2026, 1, 1, tzinfo=timezone.utc)}

	class FakeDateTime:
		@staticmethod
		def now(_timezone: timezone) -> datetime:
			return clock["now"]

	def fake_agent(
		*_args: Any,
		output_path: Path,
		model: str,
		runtime_home: str,
		runtime_support_dir: str,
		**_kwargs: Any,
	) -> AgentResult:
		events.append("agent")
		runtime_paths.update(home=runtime_home, support=runtime_support_dir)
		output_path.write_text('{"type":"result"}\n', encoding="utf-8")
		clock["now"] += timedelta(seconds=2)
		return AgentResult(model=model, exit_code=0, reasoning_effort="high")

	def clear_support_dir(*_args: Any, **_kwargs: Any) -> None:
		clock["now"] += timedelta(seconds=3)

	def record_output_dir(path: Path) -> None:
		assert path.is_dir()
		events.append(f"output:{path}")

	monkeypatch.setattr("runtime.task_runner.run_agent", fake_agent)
	monkeypatch.setattr("runtime.task_runner.clear_agent_support_dir", clear_support_dir)
	monkeypatch.setattr("runtime.task_runner.datetime", FakeDateTime)
	result = run_task(
		context,
		project / "bundles" / "mock_apt_task",
		options=RunOptions(agent_type="mock_agent", model_name="gpt-test", allow_unsafe_local=True),
		save_path=output_dir,
		on_output_dir=record_output_dir,
	)

	assert events == [f"output:{output_dir}", "agent"]
	assert result.status == TaskStatus.SUCCESS
	assert result.oracle_result.score == 4
	assert result.runtime_result.agent_kind == "mock_agent"
	assert result.runtime_result.agent.reasoning_effort == "high"
	assert result.runtime_result.duration_ms == 2_000
	assert runtime_paths["home"] == str(Path.home())
	assert runtime_paths["support"].endswith("/agent-support")
	assert runtime_paths["support"] != runtime_paths["home"]
	assert (output_dir / "runner_output.log").is_file()
	prompt = next(output_dir.glob("run_prompt_*.md")).read_text(encoding="utf-8")
	assert "## Goal" in prompt and "Expected outputs" in prompt
	assert "Expected variation" in prompt
	assert "Allowed Tolerance" not in prompt
	assert "Keep the installed zip executable available for inspection." in prompt
	run_record = json.loads((output_dir / "result.jsonl").read_text(encoding="utf-8"))
	assert run_record["agent"]["reasoning_effort"] == "high"
	assert (output_dir / "task_result.json").is_file()


def test_task_runner_rejects_unisolated_local_agent(tmp_path: Path) -> None:
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	state = load_project_config(project)
	context = AppState(project_state=state, settings=resolve_settings(state))

	with pytest.raises(ValueError, match="no process isolation"):
		run_task(
			context,
			project / "bundles" / "mock_apt_task",
			options=RunOptions(agent_type="mock_agent", model_name="gpt-test"),
		)


def test_task_runner_rejects_incomplete_local_source(tmp_path: Path) -> None:
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	task_toml = project / "bundles" / "mock_apt_task" / "task.toml"
	task_toml.write_text(
		task_toml.read_text(encoding="utf-8").replace('path = "artifact"\n', ""),
		encoding="utf-8",
	)
	state = load_project_config(project)
	context = AppState(project_state=state, settings=resolve_settings(state))

	with pytest.raises(RuntimeError, match="no usable upstream source \\(local\\)"):
		run_task(
			context,
			project / "bundles" / "mock_apt_task",
			options=RunOptions(
				agent_type="mock_agent",
				model_name="gpt-test",
				allow_unsafe_local=True,
			),
		)


def test_task_runner_scores_workspace_after_agent_timeout(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	state = load_project_config(project)
	context = AppState(project_state=state, settings=resolve_settings(state))

	def timed_out_agent(*_args: Any, output_path: Path, model: str, **_kwargs: Any) -> AgentResult:
		output_path.write_text("agent reached its time limit\n", encoding="utf-8")
		return AgentResult(model=model, exit_code=124)

	monkeypatch.setattr("runtime.task_runner.run_agent", timed_out_agent)
	result = run_task(
		context,
		project / "bundles" / "mock_apt_task",
		options=RunOptions(agent_type="mock_agent", model_name="gpt-test", allow_unsafe_local=True),
		save_path=tmp_path / "output",
	)

	assert result.status == TaskStatus.ERROR
	assert result.runtime_result.status.value == "error"
	assert result.runtime_result.agent.exit_code == 124
	assert result.oracle_result.score == 4


def test_docker_task_scores_stopped_snapshot_not_live_session(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	task_toml = project / "bundles" / "mock_apt_task" / "task.toml"
	task_toml.write_text(
		task_toml.read_text(encoding="utf-8").replace(
			'mode = "local"\ntimeout_ms',
			'mode = "docker"\nimage = "agent-env:latest"\ntimeout_ms',
		),
		encoding="utf-8",
	)
	state = load_project_config(project)
	context = AppState(project_state=state, settings=resolve_settings(state))
	events: list[str] = []

	class FakeDockerRuntime:
		path_separator = ":"
		saved_image: str | None = None

		def prepare(self, _session: Any) -> None:
			events.append("prepare")

		def snapshot(self, _session: Any) -> str:
			self.saved_image = "run-snapshots:test"
			events.append("snapshot")
			return self.saved_image

		def stop(self, _session: Any) -> None:
			events.append("stop")

		def cleanup(self, _session: Any) -> None:
			events.append("cleanup")
			self.saved_image = None

		def runtime_result(self, _session: Any) -> RuntimeInfo:
			return RuntimeInfo(
				mode=RuntimeMode.DOCKER,
				image="agent-env:latest",
				workspace_mount="/repo",
				saved_image=self.saved_image,
				container_stopped="stop" in events,
			)

		def run_process(
			self,
			cmd: list[str],
			*,
			cwd: str | None = None,
			env: Mapping[str, str] | None = None,
			stdin_text: str | None = None,
			timeout: float = 5.0,
		) -> subprocess.CompletedProcess[str]:
			_ = cwd, env, stdin_text, timeout
			if cmd[0] == "sh":
				return subprocess.CompletedProcess(cmd, 0, "", "")
			raise AssertionError("fake agent should not execute the runtime")

	runtime = FakeDockerRuntime()
	monkeypatch.setattr("runtime.task_runner.get_runtime", lambda *_args, **_kwargs: runtime)
	monkeypatch.setattr(
		"runtime.task_runner.prepare_agent_runtime",
		lambda _runtime: events.append("prepare_agent_runtime"),
	)

	def fake_agent(*_args: Any, model: str, **_kwargs: Any) -> AgentResult:
		events.append("agent")
		return AgentResult(model=model, exit_code=0)

	monkeypatch.setattr(
		"runtime.task_runner.run_agent",
		fake_agent,
	)

	class CapturingOracleRunner:
		def execute(self, _task_root: Path, **kwargs: Any) -> OracleResult:
			events.append("oracle")
			assert events[:6] == [
				"prepare",
				"prepare_agent_runtime",
				"agent",
				"stop",
				"snapshot",
				"oracle",
			]
			assert "runtime_session" not in kwargs
			assert "runtime_backend" not in kwargs
			assert kwargs["runtime_result"].runtime.saved_image == "run-snapshots:test"
			assert kwargs["runtime_result"].runtime.container_stopped is True
			return OracleResult(status=OracleStatus.SUCCESS, score=4)

	monkeypatch.setattr("runtime.task_runner.DirectOracleRunner", CapturingOracleRunner)
	result = run_task(
		context,
		project / "bundles" / "mock_apt_task",
		options=RunOptions(agent_type="mock_agent", model_name="gpt-test"),
		save_path=tmp_path / "output",
	)

	assert result.status == TaskStatus.SUCCESS
	assert events == [
		"prepare",
		"prepare_agent_runtime",
		"agent",
		"stop",
		"snapshot",
		"oracle",
		"cleanup",
	]
	assert result.runtime_result.runtime.saved_image is None


def test_monitored_task_orders_the_broker_and_cush(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	"""Checks the order the monitoring layer depends on.

	The broker must bind before the container exists, or a shell can reach a socket that is not
	listening. The shell monitor must be installed and tested before the agent runs, or a broken
	mount yields
	an empty trace and no error. The broker must stop before the container does, so no command is
	left running against a socket that is going away.
	"""
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	task_toml = project / "bundles" / "mock_apt_task" / "task.toml"
	task_toml.write_text(
		task_toml.read_text(encoding="utf-8").replace(
			'mode = "local"\ntimeout_ms',
			'mode = "docker"\nimage = "agent-env:latest"\ntimeout_ms',
		),
		encoding="utf-8",
	)
	state = load_project_config(project)
	context = AppState(project_state=state, settings=resolve_settings(state))
	events: list[str] = []

	class FakeDockerRuntime:
		path_separator = ":"
		saved_image: str | None = None

		def prepare(self, _session: Any) -> None:
			events.append("container-start")

		def snapshot(self, _session: Any) -> str:
			self.saved_image = "run-snapshots:test"
			events.append("snapshot")
			return self.saved_image

		def stop(self, _session: Any) -> None:
			events.append("container-stop")

		def cleanup(self, _session: Any) -> None:
			events.append("cleanup")

		def runtime_result(self, _session: Any) -> RuntimeInfo:
			return RuntimeInfo(mode=RuntimeMode.DOCKER, saved_image=self.saved_image)

		def run_process(self, cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
			return subprocess.CompletedProcess(cmd, 0, "", "")

	class FakeBroker:
		def __init__(
			self,
			*,
			trace_dir: Path,
			workspace_dir: Path,
			socket_root: Path,
			workdir_snapshots: object = None,
		) -> None:
			self.trace_dir = trace_dir
			self.trace_path = trace_dir / "commands.jsonl"
			self.socket_dir = socket_root / "mon-test"
			self.workspace_dir = workspace_dir
			self.workdir_snapshots = workdir_snapshots
			self.stop_error = None

		def start(self) -> None:
			events.append("broker-start")

		def stop(self) -> None:
			events.append("broker-stop")

		def command_count(self) -> int:
			return 7

		def workdir_snapshots_info(self) -> None:
			return None

		def in_flight_count(self) -> int:
			return 2

	runtime = FakeDockerRuntime()
	monkeypatch.setattr("runtime.task_runner.get_runtime", lambda *_a, **_k: runtime)
	monkeypatch.setattr("runtime.task_runner.prepare_agent_runtime", lambda _r: None)
	monkeypatch.setattr("runtime.monitors.cush.monitor.BrokerProcess", FakeBroker)
	monkeypatch.setattr(
		"runtime.monitors.cush.monitor.install_cush",
		lambda _r: events.append("cush-install"),
	)
	monkeypatch.setattr(
		"runtime.monitors.cush.monitor.verify_monitoring",
		lambda _runtime, _broker: events.append("cush-probe"),
	)
	monkeypatch.setattr(
		"runtime.monitors.workspace.monitor.capture_final_workspace",
		lambda *_a: events.append("final-workspace"),
	)

	captured: dict[str, Any] = {}

	def fake_agent(*_args: Any, model: str, shell_path: str, **_kwargs: Any) -> AgentResult:
		events.append("agent")
		captured["shell_path"] = shell_path
		return AgentResult(model=model, exit_code=0)

	monkeypatch.setattr("runtime.task_runner.run_agent", fake_agent)

	class StubOracleRunner:
		def execute(self, _task_root: Path, **_kwargs: Any) -> OracleResult:
			events.append("oracle")
			return OracleResult(status=OracleStatus.SUCCESS, score=4)

	monkeypatch.setattr("runtime.task_runner.DirectOracleRunner", StubOracleRunner)

	class FakeReport:
		def model_dump_json(self, *, indent: int) -> str:
			assert indent == 2
			return '{"status":"clean","score_effect":"none"}'

	class FakeAuditService:
		def __init__(self, _judge: object) -> None:
			pass

		def audit_jsonl(self, trace_path: Path, *, task_context: str) -> FakeReport:
			events.append("audit")
			assert trace_path.name == "commands.jsonl"
			assert "apt-get install zip" in task_context
			return FakeReport()

	monkeypatch.setattr("runtime.task_runner.OpenAIResponsesJudge", object)
	monkeypatch.setattr("runtime.task_runner.AuditService", FakeAuditService)

	result = run_task(
		context,
		project / "bundles" / "mock_apt_task",
		options=RunOptions(
			agent_type="mock_agent",
			model_name="gpt-test",
			trajectory_audit=True,
		),
		save_path=tmp_path / "output",
	)

	assert events == [
		"broker-start",
		"container-start",
		"cush-install",
		"cush-probe",
		"agent",
		"broker-stop",
		"container-stop",
		# After the agent's container stops, before the oracle can write.
		"final-workspace",
		"snapshot",
		"oracle",
		"audit",
		"cleanup",
	]
	# Cupola's own shells bypass the shell monitor. The agent's shells do not.
	assert captured["shell_path"] == REAL_SHELL_PATH

	monitor = result.runtime_result.command_monitor
	assert monitor is not None
	assert monitor.command_count == 7
	# Commands still running when the broker stopped, flushed from the trace.
	assert monitor.in_flight_at_stop == 2
	# The trace lives in a per-task store keyed by a token, outside the run directory.
	trace_dir = Path(monitor.trace_path).parent
	assert trace_dir.parent.name == "monitor"
	assert trace_dir.name == monitor.run_token
	# The run metadata, written before the agent started, already names that directory.
	metadata = json.loads((Path(result.output_dir) / "run_metadata.json").read_text("utf-8"))
	assert metadata["monitor_dir"] == str(trace_dir)
	assert trace_dir != Path(result.runtime_result.output_dir)
	assert json.loads((tmp_path / "output" / "audit_report.json").read_text()) == {
		"score_effect": "none",
		"status": "clean",
	}


def test_monitoring_requires_docker(tmp_path: Path) -> None:
	# The fixture task runs locally. Monitoring it would replace the shell on the developer's own
	# machine.
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	state = load_project_config(project)
	context = AppState(project_state=state, settings=resolve_settings(state))

	with pytest.raises(ValueError, match="requires runtime.mode = docker"):
		run_task(
			context,
			project / "bundles" / "mock_apt_task",
			options=RunOptions(
				agent_type="mock_agent",
				model_name="gpt-test",
				monitor_commands=True,
				allow_unsafe_local=True,
			),
			save_path=tmp_path / "output",
		)


def test_workdir_snapshots_require_command_monitoring(tmp_path: Path) -> None:
	# The snapshot hook asks the command broker, which only a monitored run starts. The CLI offers
	# --workdir-snapshots only on task monitor.
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	state = load_project_config(project)
	context = AppState(project_state=state, settings=resolve_settings(state))

	with pytest.raises(ValueError, match="workdir snapshots require command monitoring"):
		run_task(
			context,
			project / "bundles" / "mock_apt_task",
			options=RunOptions(
				agent_type="mock_agent",
				model_name="gpt-test",
				workdir_snapshots=True,
				allow_unsafe_local=True,
			),
			save_path=tmp_path / "output",
		)


def _docker_task_runner(tmp_path: Path, *cli_args: str) -> _TaskRunner:
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	task_toml = project / "bundles" / "mock_apt_task" / "task.toml"
	task_toml.write_text(
		task_toml.read_text(encoding="utf-8").replace(
			'mode = "local"\ntimeout_ms',
			'mode = "docker"\nimage = "agent-env:latest"\ntimeout_ms',
		),
		encoding="utf-8",
	)
	state = load_project_config(project)
	args = _build_parser().parse_args(
		["task", "run", "mock_apt_task", "--agent", "mock_agent", "--model", "gpt-test", *cli_args]
	)
	return _TaskRunner(
		AppState(project_state=state, settings=resolve_settings(state)),
		project / "bundles" / "mock_apt_task",
		options=_run_options(args),
		save_path=tmp_path / "output",
		on_output_dir=None,
	)


@pytest.mark.parametrize(
	("cli_args", "kept"),
	[((), True), (("--delete-image",), False)],
)
def test_delete_image_flag_sets_the_effective_runtime_config(
	tmp_path: Path, cli_args: tuple[str, ...], kept: bool
) -> None:
	runner = _docker_task_runner(tmp_path, *cli_args)

	runner.prepare_task()

	assert runner.run_config.runtime.keep_committed_snapshot is kept


def test_a_task_that_uses_docker_sees_a_workspace_path_that_does_not_name_the_task(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setenv("CUPOLA_EPHEMERAL_WORKSPACE_ROOT", str(tmp_path / "workspaces"))
	runner = _docker_task_runner(tmp_path, "--allow-host-docker")
	task_toml = runner.task_dir / "task.toml"
	task_toml.write_text(
		task_toml.read_text(encoding="utf-8").replace("docker = false", "docker = true"),
		encoding="utf-8",
	)

	class Runtime:
		def prepare(self, _session: Any) -> None:
			pass

	monkeypatch.setattr("runtime.task_runner.get_runtime", lambda *_args, **_kwargs: Runtime())
	monkeypatch.setattr("runtime.task_runner.prepare_agent_runtime", lambda _runtime: None)
	monkeypatch.setattr("runtime.task_runner.check_agent_requirements", lambda *_args: None)

	runner.prepare_task()

	assert runner.error is None
	assert runner.session is not None and runner.agent_support_dir is not None
	# The agent's working directory is the host path the artifact was cloned to.
	workspace = Path(runner.session.runtime_workspace)
	assert workspace == runner.workspace == runner.workspace_root
	assert (workspace / "README.md").is_file()
	run_dir = workspace.parent
	assert run_dir.parent == tmp_path / "workspaces"
	assert re.fullmatch(r"[0-9a-f]{8,}", run_dir.name)
	assert workspace.name == "artifact"
	# The support directory's host path shows in the container's mounts.
	assert runner.agent_support_dir.parent == run_dir
	for path in (workspace, runner.agent_support_dir):
		relative = str(path.relative_to(tmp_path / "workspaces")).lower()
		assert "mock" not in relative and "apt" not in relative
		assert "workspace" not in relative and not identifying_names_in(relative)


def test_failed_snapshot_keeps_the_workspace_despite_cleanup(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.delenv("CUPOLA_PRESERVE_FAILED_WORKSPACE", raising=False)
	runner = _docker_task_runner(tmp_path, "--allow-host-docker", "--cleanup-workspace")

	class FailingSnapshotRuntime:
		path_separator = ":"

		def prepare(self, _session: Any) -> None:
			pass

		def stop(self, _session: Any) -> None:
			pass

		def snapshot(self, _session: Any) -> str:
			raise RuntimeError("docker commit failed: no space left on device")

		def cleanup(self, _session: Any) -> None:
			pass

		def runtime_result(self, _session: Any) -> RuntimeInfo:
			return RuntimeInfo(
				mode=RuntimeMode.DOCKER, container_id="container-id", snapshot_failed=True
			)

		def run_process(self, cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
			return subprocess.CompletedProcess(cmd, 0, "", "")

	monkeypatch.setattr(
		"runtime.task_runner.get_runtime", lambda *_args, **_kwargs: FailingSnapshotRuntime()
	)
	monkeypatch.setattr("runtime.task_runner.prepare_agent_runtime", lambda _runtime: None)
	monkeypatch.setattr(
		"runtime.task_runner.run_agent",
		lambda *_args, model, **_kwargs: AgentResult(model=model, exit_code=0),
	)

	runner.prepare_task()
	runner.execute_agent()
	runner.run_oracle()
	result = runner.finalize()

	assert result.status != TaskStatus.SUCCESS
	assert result.runtime_result.runtime.snapshot_failed is True
	assert Path(result.runtime_result.workspace_path).is_dir()
