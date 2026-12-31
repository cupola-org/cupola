"""The shell monitor, with the broker on the host and the shell monitor in the container.

With workdir snapshots, it also installs the agent's snapshot hook, which asks this monitor's broker
for each snapshot.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import cast

from models import CommandMonitorInfo

from ...agent_runner import RUNTIME_TOOL_HOOKS_DIR, install_workdir_snapshot_hook
from ...agents import AgentDefinition, ToolHookFormat
from ...backend import BenchRuntime
from ..base import AgentSetup, Monitor
from .recorder import (
	COMMAND_SOCKET_BASENAME,
	REAL_SHELL_PATH,
	RUNTIME_SOCKET_DIR,
	BrokerProcess,
	WorkdirSnapshotTarget,
	install_cush,
	verify_monitoring,
)

logger = logging.getLogger(__name__)


def snapshot_hook_setup(agent: AgentDefinition, tool_hooks_dir: Path) -> AgentSetup:
	"""Installs the agent's workdir snapshot hook, which talks to the broker's socket."""
	# Written before the container starts, which mounts it read-only. Kept out of the support
	# directory, which the container mounts writable.
	# Codex trusts system hooks without also trusting hooks from the artifact.
	mount = RUNTIME_TOOL_HOOKS_DIR
	if agent.config.tool_hooks == ToolHookFormat.CODEX:
		mount = "/etc/codex"
	settings = install_workdir_snapshot_hook(
		agent,
		tool_hooks_dir,
		mount,
		runtime_socket_path=f"{RUNTIME_SOCKET_DIR}/{COMMAND_SOCKET_BASENAME}",
	)
	return AgentSetup(tool_hooks_mount=(tool_hooks_dir, mount), tool_hook_settings=settings)


class ShellMonitor(Monitor):
	"""Records every shell the agent starts into trace_dir/commands.jsonl."""

	name = "command broker"

	def __init__(
		self,
		*,
		trace_dir: Path,
		workspace: Path,
		socket_root: Path,
		workdir_snapshots: WorkdirSnapshotTarget | None = None,
		# Used only with workdir snapshots. Says whose hook to install, and where.
		agent: AgentDefinition | None = None,
		tool_hooks_dir: Path | None = None,
	) -> None:
		self.broker = BrokerProcess(
			trace_dir=trace_dir,
			workspace_dir=workspace,
			socket_root=socket_root,
			workdir_snapshots=workdir_snapshots,
		)
		self.workdir_snapshots = workdir_snapshots
		self.agent = agent
		self.tool_hooks_dir = tool_hooks_dir
		self.info: CommandMonitorInfo | None = None
		self._stopped = False

	@property
	def trace_dir(self) -> Path:
		return self.broker.trace_dir

	@property
	def trace_path(self) -> Path:
		return self.broker.trace_path

	def prepare(self) -> AgentSetup:
		# Bound before the container starts, so no shell can ever reach a socket that is not yet
		# listening.
		self.broker.start()
		setup = AgentSetup(
			socket_mount=(cast(Path, self.broker.socket_dir), RUNTIME_SOCKET_DIR),
			# Cupola's own shells bypass the shell monitor. The agent's do not.
			shell_path=REAL_SHELL_PATH,
		)
		if self.workdir_snapshots is None:
			return setup
		assert self.agent is not None and self.tool_hooks_dir is not None
		return setup.combine(snapshot_hook_setup(self.agent, self.tool_hooks_dir))

	def start(self, runtime: BenchRuntime) -> None:
		install_cush(runtime)

	def verify(self, runtime: BenchRuntime) -> None:
		# Check monitoring works before the agent starts. Otherwise a broken shell monitor, socket
		# mount or
		# permission setup could go unnoticed and leave the run with an empty trace.
		verify_monitoring(runtime, self.broker)
		if self.workdir_snapshots is not None:
			# Snapshot 0 holds the workspace before the agent touches it. It also shows the broker
			# can snapshot before any agent time is spent.
			self.broker.request_workdir_snapshot("initial")

	def stop(self) -> list[str]:
		"""Stops the broker and summarizes its trace."""
		if self._stopped:
			return []
		broker = self.broker
		errors: list[str] = []
		try:
			try:
				broker.stop()
			except Exception:
				logger.warning("failed to stop the command broker", exc_info=True)
			snapshots = broker.workdir_snapshots_info()
			self.info = CommandMonitorInfo(
				# The trace directory is keyed by the token.
				run_token=broker.trace_dir.name,
				trace_path=str(broker.trace_path),
				command_count=broker.command_count(),
				in_flight_at_stop=broker.in_flight_count(),
				workdir_snapshots=snapshots,
			)
			if snapshots is not None:
				# A failed snapshot stops the agent, so no tool runs without one. A gap in the
				# snapshots means the run is incomplete.
				if broker.stop_error is not None:
					errors.append(broker.stop_error)
				if snapshots.failed_count:
					errors.append(
						f"{snapshots.failed_count} workdir snapshot(s) failed; see "
						f"{snapshots.index_path}"
					)
		except BaseException as exc:
			errors.append(f"{type(exc).__name__} tearing down command monitoring: {exc}")
		finally:
			self._stopped = True
		return errors

	def capture(self, runtime: BenchRuntime | None) -> None:
		"""Nothing to capture. The trace is complete once the broker stops."""

	def abort(self) -> None:
		# The container may already be deleted, so only the broker and its socket are released, and
		# the shell is left in place.
		if self._stopped:
			return
		try:
			self.broker.stop()
		finally:
			self._stopped = True

	def report(self, info: CommandMonitorInfo | None) -> CommandMonitorInfo | None:
		# The run's monitor info starts as this monitor's summary. The other monitors add to it.
		return self.info
