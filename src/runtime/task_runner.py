"""Prepare one task, run an agent harness, then run its oracle."""

from __future__ import annotations

import json
import logging
import os
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import traceback
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

from config import AppState
from constants import (
	HOST_DOCKER_BEFORE_BASENAME,
	HOST_DOCKER_LEFTOVERS_BASENAME,
	RUN_METADATA_BASENAME,
)
from evaluator import artifact_dir_for, has_local_artifact
from evaluator.loader import load_task_spec
from evaluator.oracles.discovery import discover_oracle_classes
from models import (
	AgentResult,
	CommandMonitorInfo,
	DockerImageOracleTargetConfig,
	HostDockerInfo,
	OracleFailureMode,
	OracleResult,
	OracleStatus,
	PromptArgs,
	PromptProfile,
	RunOptions,
	RunResult,
	RunStatus,
	RuntimeInfo,
	RuntimeMode,
	TaskRunResult,
	TaskStatus,
)
from prompting import build_prompt_bundle, joined_prompt
from sources import prepare_workspace
from task_loader import compose_task_text, read_instruction_text
from trace_viewer.exporter import environment_secrets
from trajectory_audit.judge import OpenAIResponsesJudge
from trajectory_audit.service import AuditService
from utils import process_start, safe_name

from .agent_runner import (
	RUNTIME_SUPPORT_DIR,
	AgentVersion,
	agent_exit_error,
	check_agent_requirements,
	clear_agent_support_dir,
	prepare_agent_runtime,
	prepare_agent_support_dir,
	prompt_for_agent,
	read_agent_version,
	run_agent,
)
from .agents import AgentConfigError, AgentDefinition, load_agent, resolve_secrets
from .backend import BenchRuntime, DockerRuntime, get_runtime
from .host_docker import DaemonListing, list_daemon, record_leftovers, write_images_before
from .monitors.base import AgentSetup, Monitor
from .monitors.cush.monitor import ShellMonitor
from .monitors.cush.recorder import WorkdirSnapshotTarget
from .monitors.ebpf.monitor import FileEventsMonitor
from .monitors.workspace.monitor import WorkspaceMonitor
from .oracle_runner import DirectOracleRunner
from .reporting import (
	append_run_result,
	monitor_trace_dir,
	run_paths_for,
	task_output_dir,
	write_prompt_file,
	write_run_report,
	write_task_result,
)
from .session import RunSession
from .tasks import run_config_from_manifest
from .workspace import (
	SNAPSHOTS_DIRNAME,
	TOOL_HOOKS_DIRNAME,
	cleanup_workspace,
	create_workspace,
	remove_prepared_paths,
)

logger = logging.getLogger(__name__)


class _TaskRunner:
	def __init__(
		self,
		context: AppState,
		task_dir: Path,
		*,
		options: RunOptions,
		save_path: Path | None,
		on_output_dir: Callable[[Path], None] | None,
	) -> None:
		self.context = context
		self.task_dir = task_dir
		self.options = options
		self.monitor_commands = options.monitor_commands or options.trajectory_audit
		self.workdir_snapshots = options.workdir_snapshots
		# What the active monitors add to the agent's container and launch.
		self.agent_setup = AgentSetup()
		self.save_path = save_path
		self.on_output_dir = on_output_dir

		self.workspace_root: Path | None = None
		self.workspace: Path | None = None
		# The run.prepare.remove paths deleted from the workspace before the agent starts.
		self.removed_before_run: list[str] = []
		self.agent_support_dir: Path | None = None
		# The agent's home directory as the agent sees it, /home/agent in its container.
		self.agent_home: str | None = None
		self.runtime: BenchRuntime | None = None
		self.session: RunSession | None = None
		# The active monitors, in the order they are driven. See _select_monitors.
		self.monitors: list[Monitor] = []
		# Where the monitors write. Recorded in the run metadata before the agent starts.
		self.monitor_dir: Path | None = None
		self.monitor_info: CommandMonitorInfo | None = None
		self.task_context = ""
		# The host Docker daemon before the agent started, for a task that gives it the socket.
		self.host_docker_before: DaemonListing | None = None
		# Read once the runtime is up. Both stay None when the run fails before that.
		self.agent_version: AgentVersion | None = None
		self.image_id: str | None = None

		self.error: str | None = None
		self.interrupted: KeyboardInterrupt | SystemExit | None = None
		self._pipeline_failed = False
		self._runtime_cleanup_done = False
		self._agent_support_cleanup_done = False
		self._monitors_stopped = False
		self._monitors_captured = False

	def prepare_task(self) -> None:
		"""Loads the task and the agent, checks the run options, then prepares the workspace, runtime
		and monitors.

		A problem with the task, the agent or the options raises at once. A later failure is written
		to error and to the infra log, and execute_agent and run_oracle then do nothing. An
		interrupt is kept in interrupted, and finalize raises it again.
		"""
		self.task_root = self.task_dir.expanduser().resolve()
		self.task = load_task_spec(self.task_root)
		discover_oracle_classes(self.task_root)

		self.run_config = run_config_from_manifest(self.task_root, self.task)

		if self.options.delete_image:
			self.run_config.runtime.keep_committed_snapshot = False

		self.agent_definition = load_agent(
			_agent_name(self.options), self.context.project_state.root
		)
		self.model = _model_name(self.options)

		if self.options.interactive:
			raise ValueError("agent harnesses require non-interactive execution")
		if (
			self.run_config.runtime.mode == RuntimeMode.LOCAL
			and not self.options.allow_unsafe_local
		):
			raise ValueError(
				"local agent execution has no process isolation; run it on a disposable machine "
				"and pass --allow-unsafe-local"
			)
		if self.run_config.artifact_requirements.host_docker and not self.options.allow_host_docker:
			raise ValueError(
				"this task requires access to the host Docker daemon; run it on a disposable "
				"machine and pass --allow-host-docker"
			)
		if self.run_config.runtime.mode == RuntimeMode.INHERIT:
			raise ValueError("task execution requires runtime.mode to be local or docker")
		if self.monitor_commands and self.run_config.runtime.mode != RuntimeMode.DOCKER:
			raise ValueError(
				"command monitoring requires runtime.mode = docker; monitoring a local "
				"run would mean replacing the shell on this machine"
			)
		if self.workdir_snapshots:
			if not self.monitor_commands:
				# The hook asks the command broker for each snapshot. The CLI never gets here, since
				# it offers --workdir-snapshots on task monitor alone.
				raise ValueError("workdir snapshots require command monitoring (task monitor)")
			if self.agent_definition.config.tool_hooks is None:
				raise ValueError(
					f"agent {self.agent_definition.name!r} has no tool hooks (tool_hooks in "
					"agent.toml), so it cannot take workdir snapshots"
				)
			# Fails here when unset. A root that is not on btrfs fails at create_workspace.
			self._btrfs_workspace_root()

		self.task_runs_root = self.context.project_state.config.resolve_task_runs_dir(
			self.context.project_state.root
		)
		self.output_dir = task_output_dir(
			self.task.id,
			root=self.task_runs_root,
			explicit=self.save_path,
		)
		# The run metadata names this process from the start, so a reader can tell a run that is
		# going from one whose process died without a result. _write_run_metadata adds the rest.
		self.process = {
			"pid": os.getpid(),
			"pid_started": process_start(os.getpid()),
			"host": socket.gethostname(),
		}
		(self.output_dir / RUN_METADATA_BASENAME).write_text(
			json.dumps(self.process, indent=1) + "\n", encoding="utf-8"
		)
		if self.on_output_dir is not None:
			self.on_output_dir(self.output_dir)

		self.paths = run_paths_for(self.output_dir, safe_name(self.task.id))
		self.started = datetime.now(timezone.utc)
		self.prepare_finished = self.started
		self.agent_started = self.started
		self.agent_finished = self.started
		self.agent_result = AgentResult(model=self.model, exit_code=1)
		self.oracle_result = OracleResult(status=OracleStatus.PENDING, score=0)
		self.prompt_profile = self.options.prompt_profile or self.run_config.prompt.profile

		try:
			self.workspace_root = (
				# A btrfs subvolume, so the broker can snapshot it.
				create_workspace(self.run_config, self._btrfs_workspace_root(), subvolume=True)
				if self.workdir_snapshots
				else create_workspace(self.run_config, self.context.settings.tmp_workspace_root)
			)
			self.workspace = prepare_workspace(
				self.run_config,
				self.task_root / "task.toml",
				self.workspace_root,
			)
			self.removed_before_run = remove_prepared_paths(
				self.workspace, self.run_config.prepare.remove
			)
			self.agent_support_dir = prepare_agent_support_dir(
				self.agent_definition,
				self.workspace_root.parent,
			)

			runtime_workspace = (
				str(self.workspace)
				if (
					self.run_config.runtime.mode == RuntimeMode.LOCAL
					or self.run_config.artifact_requirements.docker
				)
				else "/repo"
			)

			runtime_agent_support_dir = (
				str(self.agent_support_dir)
				if self.run_config.runtime.mode == RuntimeMode.LOCAL
				else RUNTIME_SUPPORT_DIR
			)
			runtime_agent_home = (
				str(Path.home())
				if self.run_config.runtime.mode == RuntimeMode.LOCAL
				else "/home/agent"
			)
			self.agent_home = runtime_agent_home

			prompt_append = (
				self.options.prompt_append
				if self.options.prompt_append is not None
				else self.run_config.prompt.append
			)

			self.task_context = compose_task_text(
				read_instruction_text(self.workspace, self.run_config.instructions.path),
				self.task.goal,
			)
			prompt = build_prompt_bundle(
				PromptArgs(
					task_text=self.task_context,
					workspace_path=runtime_workspace,
					runtime_mode=self.run_config.runtime.mode,
					timeout_ms=self.run_config.runtime.timeout_ms,
					prompt_profile=self.prompt_profile.value,
					prompt_append=prompt_append,
					required_evidence=self.run_config.instructions.required_evidence,
					host_workspace_path=str(self.workspace),
					container_workspace_path=(
						runtime_workspace
						if self.run_config.runtime.mode == RuntimeMode.DOCKER
						else None
					),
				)
			)
			write_prompt_file(
				self.paths.prompt_path,
				prompt_for_agent(self.agent_definition, joined_prompt(prompt)),
			)
			# The profile the prompt was built from, such as artifact-eval-docker-v1 for a docker run
			# that asked for artifact-eval-v1, so the run records what the agent was given.
			self.prompt_profile = prompt.profile

			image = self._run_image()
			self.runtime = get_runtime(
				self.run_config.runtime.mode,
				image=image,
				gpu=self.run_config.runtime.gpu,
				workspace=str(self.workspace),
			)

			self._prepare_monitors()
			self._write_run_metadata(image)
			socket_mount = self.agent_setup.socket_mount
			hooks_mount = self.agent_setup.tool_hooks_mount

			self.session = RunSession(
				run_spec=self.run_config,
				prompt=prompt,
				settings=self.context.settings,
				host_workspace=self.workspace,
				runtime_workspace=runtime_workspace,
				# The task's refs hold the expected results. Only the oracle reads them.
				host_refs=None,
				runtime_refs=None,
				host_agent_support_dir=self.agent_support_dir,
				runtime_agent_support_dir=runtime_agent_support_dir,
				runtime_agent_user=(
					"agent" if self.run_config.runtime.mode == RuntimeMode.DOCKER else None
				),
				runtime_agent_home=runtime_agent_home,
				output_dir=self.output_dir,
				run_paths=self.paths,
				# The report holds the agent's summary, its last message.
				summary_path=self.paths.report_path,
				runtime_backend=self.runtime,
				host_command_socket_dir=None if socket_mount is None else socket_mount[0],
				runtime_command_socket_dir=None if socket_mount is None else socket_mount[1],
				host_tool_hooks_dir=None if hooks_mount is None else hooks_mount[0],
				runtime_tool_hooks_dir=None if hooks_mount is None else hooks_mount[1],
			)

			self.runtime.prepare(self.session)
			prepare_agent_runtime(self.runtime)
			check_agent_requirements(self.agent_definition, self.runtime)
			# Read before the monitors start, so the version command is not recorded as the agent's.
			self.agent_version = read_agent_version(self.agent_definition, self.runtime)
			if isinstance(self.runtime, DockerRuntime):
				self.image_id = self.runtime.image_id()
			self._write_run_metadata(image)
			# Every monitor starts before any verifies, so the file-events recorder sees the shell
			# the shell monitor's probe runs.
			for monitor in self.monitors:
				monitor.start(self.runtime)
			for monitor in self.monitors:
				monitor.verify(self.runtime)
			self.prepare_finished = datetime.now(timezone.utc)
		except (KeyboardInterrupt, SystemExit) as exc:
			self.interrupted = exc
			self._pipeline_failed = True
		except Exception as exc:
			self.error = f"{type(exc).__name__}: {exc}"
			self.paths.infra_log_path.write_text(
				traceback.format_exc(),
				encoding="utf-8",
			)
			self.prepare_finished = datetime.now(timezone.utc)
			self._pipeline_failed = True

	def execute_agent(self) -> None:
		"""Runs the agent, stops its container and captures what the monitors recorded.

		The monitors stop and the support directory is cleared when the agent fails too. A nonzero
		exit code is written to error, with the failure cause and message run_agent found. With commit_before_oracle, a Docker run takes the Docker
		snapshot after the capture. It does nothing when an earlier step failed, and records
		failures and interrupts as prepare_task does.
		"""
		if self._pipeline_failed:
			return

		runtime = cast(BenchRuntime, self.runtime)
		session = cast(RunSession, self.session)

		try:
			if self.run_config.artifact_requirements.docker:
				self.host_docker_before = list_daemon()
				write_images_before(
					self.host_docker_before, self.output_dir / HOST_DOCKER_BEFORE_BASENAME
				)
			self.agent_started = datetime.now(timezone.utc)
			try:
				self.agent_result = run_agent(
					self.agent_definition,
					model=self.model,
					prompt=joined_prompt(session.prompt),
					runtime=runtime,
					cwd=session.runtime_workspace,
					runtime_home=session.runtime_agent_home,
					host_support_dir=session.host_agent_support_dir,
					runtime_support_dir=session.runtime_agent_support_dir,
					timeout_seconds=self.run_config.runtime.timeout_ms / 1000,
					output_path=self.paths.runner_log_path,
					shell_path=self.agent_setup.shell_path or "bash",
					tool_hook_settings=self.agent_setup.tool_hook_settings,
					secrets=self._agent_secrets(),
				)
			finally:
				self.agent_finished = datetime.now(timezone.utc)
				self._finish_monitoring()
				clear_agent_support_dir(
					runtime,
					session.runtime_agent_support_dir,
				)

			if self.agent_result.exit_code != 0 or self.agent_result.failure is not None:
				self.error = agent_exit_error(self.agent_result)

			# Stop the agent and keep its runtime for scoring.
			runtime.stop(session)
			# Capture before the oracle mounts the workspace read-write. Once the runtime is
			# stopped, the agent can no longer change what is captured.
			self._capture_monitors()
			# The oracle runs images the agent built, which live in the run's own daemon.
			if isinstance(runtime, DockerRuntime):
				runtime.copy_docker_images(
					[
						target.image
						for target in self.task.oracle.targets.values()
						if isinstance(target, DockerImageOracleTargetConfig)
					]
				)

			if (
				self.run_config.runtime.mode == RuntimeMode.DOCKER
				and self.run_config.runtime.commit_before_oracle
			):
				try:
					runtime.snapshot(session)
				except Exception as exc:
					self.paths.infra_log_path.write_text(
						traceback.format_exc(),
						encoding="utf-8",
					)
					raise RuntimeError(f"failed to snapshot agent runtime: {exc}") from exc
		except (KeyboardInterrupt, SystemExit) as exc:
			self.interrupted = exc
			self._pipeline_failed = True
		except Exception as exc:
			self.error = f"{type(exc).__name__}: {exc}"
			self.paths.infra_log_path.write_text(
				traceback.format_exc(),
				encoding="utf-8",
			)
			self._pipeline_failed = True

	def run_oracle(self) -> None:
		"""Runs the task's oracle phases on the workspace and keeps the OracleResult.

		The oracle gets a RunResult built from the run so far. It does nothing when an earlier step
		failed, and records failures and interrupts as prepare_task does.
		"""
		if self._pipeline_failed:
			return

		runtime = cast(BenchRuntime, self.runtime)
		session = cast(RunSession, self.session)

		try:
			scored_runtime_info = runtime.runtime_result(session)
			interim_result = _run_result(
				self.task.id,
				self.output_dir,
				self.workspace,
				session.summary_path,
				session.prompt.profile,
				scored_runtime_info,
				self.agent_definition,
				self.agent_result,
				self.started,
				self.prepare_finished,
				self.agent_started,
				self.agent_finished,
				self.error,
				self.monitor_info,
			)
			self.oracle_result = DirectOracleRunner().execute(
				self.task_root,
				runtime_result=interim_result,
				output_dir=self.output_dir,
				task=self.task,
				workspace_dir=self.workspace,
				failure_mode=(
					OracleFailureMode.FAIL_FAST
					if self.options.oracle_fail_fast
					else OracleFailureMode.CONTINUE
				),
			)
		except (KeyboardInterrupt, SystemExit) as exc:
			self.interrupted = exc
			self._pipeline_failed = True
		except Exception as exc:
			self.error = f"{type(exc).__name__}: {exc}"
			self.paths.infra_log_path.write_text(
				traceback.format_exc(),
				encoding="utf-8",
			)
			self._pipeline_failed = True

	def run_trajectory_audit(self) -> None:
		"""Write the advisory audit output without changing the benchmark result."""
		# The run's monitor info names the command trace the audit reads.
		if not self.options.trajectory_audit or self.monitor_info is None:
			return
		try:
			report = AuditService(OpenAIResponsesJudge()).audit_jsonl(
				Path(self.monitor_info.trace_path),
				task_context=self.task_context,
			)
			(self.output_dir / "audit_report.json").write_text(
				report.model_dump_json(indent=2) + "\n",
				encoding="utf-8",
			)
		except Exception as exc:
			logger.exception("trajectory audit failed")
			with self.paths.infra_log_path.open("a", encoding="utf-8") as handle:
				handle.write(f"\ntrajectory audit failed: {type(exc).__name__}: {exc}\n")

	def finalize(self) -> TaskRunResult:
		"""Saves the run's results, cleans up, and returns the TaskRunResult.

		It appends the RunResult to result.jsonl and writes task_result.json and the task report,
		and for a task that uses the host Docker daemon, host_docker_leftovers.json first. An
		interrupted run writes none of them, and its interrupt is raised again after the cleanup.
		With --cleanup-workspace the workspace is deleted, unless it holds workdir snapshots, the
		Docker snapshot failed, or the run failed and CUPOLA_PRESERVE_FAILED_WORKSPACE is set.
		"""
		# A failed, timed out or interrupted run did not capture in execute_agent. Capturing needs
		# the container, which _cleanup removes.
		self._stop_and_capture()
		self._cleanup()

		if self.interrupted is not None:
			if self.options.cleanup_workspace and self.workspace_root is not None:
				cleanup_workspace(
					self.workspace_root,
					keep=self.context.settings.preserve_failed_workspace,
					image=self._run_image(),
				)
			raise self.interrupted

		host_docker = self._host_docker_leftovers()
		finished = datetime.now(timezone.utc)
		runtime_info = (
			self.runtime.runtime_result(self.session)
			if self.runtime is not None and self.session is not None
			else RuntimeInfo(
				mode=self.run_config.runtime.mode,
				container_stopped=True,
			)
		)
		run_result = _run_result(
			self.task.id,
			self.output_dir,
			self.workspace,
			self.paths.report_path,
			self.prompt_profile,
			runtime_info,
			self.agent_definition,
			self.agent_result,
			self.started,
			self.prepare_finished,
			self.agent_started,
			self.agent_finished,
			self.error,
			self.monitor_info,
			host_docker,
		)
		task_result = TaskRunResult(
			status=_task_status(run_result, self.oracle_result),
			finished_at=finished,
			case_dir=str(self.task_root),
			artifact_dir=recorded_artifact_dir(self.task_root),
			output_dir=str(self.output_dir),
			goal=self.task.goal,
			runtime_result=run_result,
			oracle_result=self.oracle_result,
		)
		append_run_result(self.output_dir, run_result)
		write_task_result(self.output_dir, task_result)
		write_run_report(self.paths.report_path, run_result)

		if self.options.cleanup_workspace and self.workspace_root is not None:
			cleanup_workspace(
				self.workspace_root,
				keep=(
					# The workdir snapshots live next to the workspace and are kept.
					self.workdir_snapshots
					# Without a snapshot, the host workspace is the only copy of the agent's work.
					or runtime_info.snapshot_failed
					or (
						task_result.status != TaskStatus.SUCCESS
						and self.context.settings.preserve_failed_workspace
					)
				),
				image=self._run_image(),
			)

		return task_result

	def _run_image(self) -> str:
		"""Returns the image a Docker run of this task starts from, also used to clean up as root."""
		return self.run_config.runtime.image or self.context.settings.default_docker_image

	def _host_docker_leftovers(self) -> HostDockerInfo | None:
		"""Records what the run left on the host Docker daemon, and returns its counts.

		It runs after the oracle and after Cupola removed its own container, and removes the
		leftovers with --cleanup-host-docker. None when the daemon was not listed before the agent
		started.
		"""
		if self.host_docker_before is None:
			return None
		runtime = self.runtime
		own_ids: set[str | None] = set()
		if isinstance(runtime, DockerRuntime):
			own_ids = {runtime.container_id, runtime.last_container_id, *runtime.committed_images}
		return record_leftovers(
			self.host_docker_before,
			self.output_dir / HOST_DOCKER_LEFTOVERS_BASENAME,
			cleanup=self.options.cleanup_host_docker,
			own_ids=frozenset(item for item in own_ids if item),
		)

	def _btrfs_workspace_root(self) -> Path:
		"""Returns where workdir-snapshot workspaces go, $CUPOLA_BTRFS_WORKSPACE_ROOT."""
		root = self.context.settings.btrfs_workspace_root
		if root is None:
			raise ValueError(
				"workdir snapshots need a btrfs directory: set CUPOLA_BTRFS_WORKSPACE_ROOT "
				"(see scripts/setup_btrfs_workspace_root.sh)"
			)
		return root

	def _write_run_metadata(self, image: str) -> None:
		"""Records the run metadata before the agent starts.

		It holds the arguments, agent, model and relevant paths, and leaves out keys and
		credentials. prepare_task writes it before the runtime starts, then again with the agent
		version and the image ID once the runtime is up.
		"""
		local = self.run_config.runtime.mode == RuntimeMode.LOCAL
		metadata = {
			"case": self.task.id,
			# The command exactly as it was started.
			"command_line": shlex.join(sys.argv),
			"artifact": None
			if self.run_config.source is None
			else self.run_config.source.model_dump(mode="json"),
			"workspace": str(self.workspace),
			"removed_before_run": self.removed_before_run,
			"agent": self.agent_definition.name,
			"model": self.model,
			"reasoning_effort": self.agent_definition.config.reasoning_effort,
			"agent_version": None if self.agent_version is None else self.agent_version.version,
			"agent_version_error": None if self.agent_version is None else self.agent_version.error,
			"trace_format": self.agent_definition.config.trace_format.value,
			"monitors": [monitor.name for monitor in self.monitors],
			"monitor_dir": None if self.monitor_dir is None else str(self.monitor_dir),
			"file_events": self.options.file_events if self.monitors else None,
			"workdir_snapshots": self.workdir_snapshots,
			"runtime": {
				"mode": self.run_config.runtime.mode.value,
				"image": None if local else image,
				"image_id": self.image_id,
				"timeout_ms": self.run_config.runtime.timeout_ms,
			},
			"framework": framework_commit(self.context.project_state.root),
			"started_at": self.started.isoformat(),
			**self.process,
		}
		text = json.dumps(metadata, indent=1) + "\n"
		(self.output_dir / RUN_METADATA_BASENAME).write_text(text, encoding="utf-8")

	def _monitor_socket_root(self) -> Path:
		"""Returns where the per-run command socket directory is allocated."""
		if self.options.monitor_socket_root:
			return Path(self.options.monitor_socket_root).expanduser().resolve()
		return self.context.settings.command_socket_root

	def _select_monitors(self) -> list[Monitor]:
		"""The monitors the run's options turn on, in the order they are driven.

		Command monitoring, from task monitor or --trajectory-audit, turns on the shell monitor,
		with workdir snapshots if asked for, then the eBPF file-events monitor, which with
		--file-events off only reports itself disabled. The shell monitor is installed before the
		recorder
		starts, so the recorder leaves the install out. The probe runs before the recorder checks it
		saw an exec. The broker stops before the recorder. The workspace monitor runs after the
		others, because it records what the run left behind. The shell monitor's summary is the
		run's monitor info, which the others add to.
		"""
		if not self.monitor_commands:
			return []
		workspace_root = cast(Path, self.workspace_root)
		trace_dir = monitor_trace_dir(
			self.task.id, root=self.task_runs_root, run_token=secrets.token_hex(4)
		)
		self.monitor_dir = trace_dir
		commands = ShellMonitor(
			trace_dir=trace_dir,
			workspace=cast(Path, self.workspace),
			socket_root=self._monitor_socket_root(),
			workdir_snapshots=(
				# A btrfs subvolume made in prepare_task, so the broker can snapshot it.
				WorkdirSnapshotTarget(
					subvolume=workspace_root,
					snapshot_dir=workspace_root.parent / SNAPSHOTS_DIRNAME,
				)
				if self.workdir_snapshots
				else None
			),
			agent=self.agent_definition,
			tool_hooks_dir=workspace_root.parent / TOOL_HOOKS_DIRNAME,
		)
		file_events = FileEventsMonitor(
			trace_dir, mode=self.options.file_events, build_log=self.paths.infra_log_path
		)
		workspace = WorkspaceMonitor(
			trace_dir,
			workspace=cast(Path, self.workspace),
			secrets=self._agent_secrets,
			removed_before_run=self.removed_before_run,
			agent_home=self.agent_home,
		)
		return [commands, file_events, workspace]

	def _prepare_monitors(self) -> None:
		"""Selects the run's monitors and prepares each, before the container exists."""
		# Set first, so cleanup aborts a monitor whose prepare fails.
		self.monitors = self._select_monitors()
		for monitor in self.monitors:
			self.agent_setup = self.agent_setup.combine(monitor.prepare())

	def _finish_monitoring(self) -> None:
		"""Stops every monitor after the agent ran. Never raises."""
		for monitor in self.monitors:
			for error in monitor.stop():
				self._record_error(error)
		self._monitors_stopped = True

	def _capture_monitors(self) -> None:
		"""Runs every monitor's capture step once, then collects the summaries."""
		if self._monitors_captured:
			return
		self._monitors_captured = True
		for monitor in self.monitors:
			monitor.capture(self.runtime)
		# A monitor reports only after it stopped.
		if self._monitors_stopped:
			for monitor in self.monitors:
				self.monitor_info = monitor.report(self.monitor_info)

	def _stop_and_capture(self) -> None:
		"""After a failed run, stops the agent's container as a finished run does, and captures."""
		if self._monitors_captured or not self.monitors:
			return
		if self.runtime is not None and self.session is not None:
			try:
				self.runtime.stop(self.session)
			except Exception as exc:
				self._record_error(f"{type(exc).__name__} stopping the agent's container: {exc}")
		self._capture_monitors()

	def _agent_secrets(self) -> dict[str, str]:
		"""The trace viewer's host secrets plus those the agent declares, by name."""
		secrets = environment_secrets()
		try:
			declared = resolve_secrets(self.agent_definition)
		except AgentConfigError:
			declared = {}
		# Short values would redact unrelated text, so the viewer's 8-character minimum applies.
		secrets.update({name: value for name, value in declared.items() if len(value) >= 8})
		return secrets

	def _record_error(self, message: str) -> None:
		self.error = f"{self.error}; {message}" if self.error else message

	def _cleanup(self) -> None:
		"""Removes the runtime, aborts the monitors and deletes the agent support directory.

		run_task calls it again after finalize, so a run that raised is cleaned up too. The runtime
		and the support directory are removed once. A failure is added to error and its traceback to
		the infra log, and the other steps still run.
		"""
		if not self._runtime_cleanup_done and self.runtime is not None and self.session is not None:
			try:
				self.runtime.cleanup(self.session)
			except Exception as exc:
				cleanup_error = f"{type(exc).__name__} during cleanup: {exc}"
				self.error = f"{self.error}; {cleanup_error}" if self.error else cleanup_error
				with self.paths.infra_log_path.open(
					"a",
					encoding="utf-8",
				) as handle:
					handle.write("\n" + traceback.format_exc())
			finally:
				self._runtime_cleanup_done = True

		for monitor in self.monitors:
			# Reached when the run failed or was interrupted before the agent finished. A monitor
			# that already stopped does nothing.
			try:
				monitor.abort()
			except Exception as exc:
				cleanup_error = f"{type(exc).__name__} stopping the {monitor.name}: {exc}"
				self.error = f"{self.error}; {cleanup_error}" if self.error else cleanup_error
				with self.paths.infra_log_path.open(
					"a",
					encoding="utf-8",
				) as handle:
					handle.write("\n" + traceback.format_exc())

		if not self._agent_support_cleanup_done and self.agent_support_dir is not None:
			try:
				shutil.rmtree(self.agent_support_dir)
			except FileNotFoundError:
				pass
			except Exception as exc:
				cleanup_error = f"{type(exc).__name__} removing agent support directory: {exc}"
				self.error = f"{self.error}; {cleanup_error}" if self.error else cleanup_error
				with self.paths.infra_log_path.open(
					"a",
					encoding="utf-8",
				) as handle:
					handle.write("\n" + traceback.format_exc())
			finally:
				self._agent_support_cleanup_done = True


def framework_commit(root: Path) -> dict[str, object] | None:
	"""The framework checkout's commit and whether it has uncommitted changes, if known."""
	try:
		git = ["git", "-C", str(root)]
		commit = subprocess.run(
			[*git, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10, check=True
		).stdout.strip()
		changes = subprocess.run(
			[*git, "status", "--porcelain", "--untracked-files=no"],
			capture_output=True,
			text=True,
			timeout=10,
			check=True,
		).stdout
	except (OSError, subprocess.SubprocessError):
		return None
	return {"commit": commit, "modified": bool(changes.strip())}


def run_task(
	context: AppState,
	task_dir: Path,
	*,
	options: RunOptions,
	save_path: Path | None = None,
	on_output_dir: Callable[[Path], None] | None = None,
) -> TaskRunResult:
	runner = _TaskRunner(
		context,
		task_dir,
		options=options,
		save_path=save_path,
		on_output_dir=on_output_dir,
	)
	try:
		runner.prepare_task()
		runner.execute_agent()
		runner.run_oracle()
		runner.run_trajectory_audit()
		return runner.finalize()
	finally:
		runner._cleanup()


def _agent_name(options: RunOptions) -> str:
	if options.agent_type is None:
		raise ValueError("choose an agent harness with --agent")
	return options.agent_type


def _model_name(options: RunOptions) -> str:
	if options.model_name is None:
		raise ValueError("choose an agent model with --model")
	return options.model_name


def _run_result(
	task_id: str,
	output_dir: Path,
	workspace: Path | None,
	summary_path: Path,
	prompt_profile: PromptProfile,
	runtime_info: RuntimeInfo,
	agent: AgentDefinition,
	agent_result: AgentResult,
	started: datetime,
	prepare_finished: datetime,
	agent_started: datetime,
	agent_finished: datetime,
	error: str | None,
	monitor: CommandMonitorInfo | None = None,
	host_docker: HostDockerInfo | None = None,
) -> RunResult:
	return RunResult(
		id=task_id,
		status=(
			RunStatus.SUCCESS if error is None and agent_result.exit_code == 0 else RunStatus.ERROR
		),
		started_at=agent_started,
		finished_at=agent_finished,
		prepare_duration_ms=_duration_ms(started, prepare_finished),
		duration_ms=_duration_ms(agent_started, agent_finished),
		workspace_path=str(workspace or ""),
		output_dir=str(output_dir),
		summary_path=str(summary_path),
		prompt_profile=prompt_profile,
		runtime=runtime_info,
		agent_kind=agent.name,
		trace_format=agent.config.trace_format.value,
		agent=agent_result,
		command_monitor=monitor,
		host_docker=host_docker,
		error=error,
	)


def _task_status(
	run_result: RunResult,
	oracle_result: OracleResult,
) -> TaskStatus:
	if run_result.status != RunStatus.SUCCESS:
		return TaskStatus.ERROR
	if oracle_result.status == OracleStatus.ERROR:
		return TaskStatus.ERROR
	if oracle_result.status == OracleStatus.PENDING:
		return TaskStatus.PENDING
	return TaskStatus.SUCCESS


def _duration_ms(start: datetime, end: datetime) -> int:
	return max(0, int((end - start).total_seconds() * 1000))


__all__ = ["run_task"]


def recorded_artifact_dir(task_root: Path) -> str | None:
	"""Returns the task's artifact/ directory for task_result.json, or None when it has none.

	A task cloned from git has no artifact/ directory, so its record names no directory rather than
	one that does not exist.
	"""
	return str(artifact_dir_for(task_root)) if has_local_artifact(task_root) else None
