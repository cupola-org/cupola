"""The run-level evidence as a monitor.

It holds the artifact's tracked files, the final workspace and the container's changed system files.
They are captured once the agent's container is stopped, before the oracle runs in it. A failed
check of the tracked or system files leaves the run without that record. A failed capture of the
final workspace is kept in the error field of final_content, so the run shows it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TypeVar

from models import CommandMonitorInfo, FinalContentInfo, SystemFilesCheck, TrackedFilesCheck

from ...backend import BenchRuntime
from ...workspace_capture import (
	capture_final_workspace,
	check_system_files,
	check_tracked_files,
	describe_failure,
)
from ..base import AgentSetup, Monitor

logger = logging.getLogger(__name__)

_T = TypeVar("_T")


class WorkspaceMonitor(Monitor):
	"""Records what the run left behind into trace_dir."""

	name = "workspace capture"

	def __init__(
		self,
		trace_dir: Path,
		*,
		workspace: Path,
		secrets: Callable[[], Mapping[str, str]],
		removed_before_run: Sequence[str] = (),
		agent_home: str | None = None,
	) -> None:
		self.trace_dir = trace_dir
		self.workspace = workspace
		# The agent's home inside its container, whose tool directories count as program directories.
		self.agent_home = agent_home
		# The run.prepare.remove paths, which the agent did not delete.
		self.removed_before_run = tuple(removed_before_run)
		# The values redacted from final.diff, read when the workspace is captured.
		self.secrets = secrets
		self.tracked_files: TrackedFilesCheck | None = None
		self.system_files: SystemFilesCheck | None = None
		self.final_content: FinalContentInfo | None = None
		self._captured = False

	def prepare(self) -> AgentSetup:
		"""Adds nothing to the agent's container, since everything is captured after the agent."""
		return AgentSetup()

	def start(self, runtime: BenchRuntime) -> None:
		"""Nothing to start, since everything is captured after the agent."""

	def verify(self, runtime: BenchRuntime) -> None:
		"""Nothing to check before the agent runs."""

	def stop(self) -> list[str]:
		return []

	def capture(self, runtime: BenchRuntime | None) -> None:
		"""Checks the tracked and system files and saves the workspace, once."""
		if self._captured:
			return
		self._captured = True
		self.tracked_files = _attempt(
			"check the tracked artifact files",
			lambda: check_tracked_files(self.workspace, self.trace_dir, self.removed_before_run),
		)
		container = getattr(runtime, "container_id", None)
		if container is not None:
			self.system_files = _attempt(
				"check the container's system files",
				lambda: check_system_files(container, self.trace_dir, self.agent_home),
			)
		secrets: Mapping[str, str] = {}
		try:
			secrets = self.secrets()
			self.final_content = capture_final_workspace(
				self.workspace, self.trace_dir, secrets, self.removed_before_run
			)
		except Exception as error:
			message, trace = describe_failure(error, secrets)
			logger.warning("failed to capture the final workspace\n%s", trace)
			self.final_content = FinalContentInfo(error=f"{type(error).__name__}: {message}")

	def abort(self) -> None:
		"""Nothing to release."""

	def report(self, info: CommandMonitorInfo | None) -> CommandMonitorInfo | None:
		if info is None:
			return info
		captured = {
			"tracked_files": self.tracked_files,
			"system_files": self.system_files,
			"final_content": self.final_content,
		}
		update = {name: value for name, value in captured.items() if value is not None}
		return info.model_copy(update=update) if update else info


def _attempt(action: str, capture: Callable[[], _T | None]) -> _T | None:
	"""Returns the capture's result, or None after logging why it failed."""
	try:
		return capture()
	except Exception:
		logger.warning("failed to %s", action, exc_info=True)
		return None
