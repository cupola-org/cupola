"""The eBPF file-events recorder as a monitor. It never fails the run.

A recorder that cannot start, or that breaks later, leaves the run as it is and says so in its
status, FileEventsInfo.
"""

from __future__ import annotations

import logging
from pathlib import Path

from models import CommandMonitorInfo, FileEventsInfo

from ...backend import BenchRuntime
from ..base import AgentSetup, Monitor
from .recorder import LOG_BASENAME, RAW_BASENAME, FileEventsRecorder

logger = logging.getLogger(__name__)


class FileEventsMonitor(Monitor):
	"""Records the agent container's file, exec and fork events into trace_dir."""

	name = "eBPF file recorder"

	def __init__(self, trace_dir: Path, *, mode: str, build_log: Path) -> None:
		self.trace_dir = trace_dir
		# With --file-events off, no recorder starts and the monitor reports itself disabled.
		self.mode = mode
		self.build_log = build_log
		self.info: FileEventsInfo | None = None
		self._recorder: FileEventsRecorder | None = None

	def prepare(self) -> AgentSetup:
		"""Adds nothing to the agent's container, since the recorder runs next to it."""
		return AgentSetup()

	def start(self, runtime: BenchRuntime) -> None:
		"""Starts the recorder on the agent's container."""
		if self.mode == "off":
			self.info = FileEventsInfo(status="disabled")
			return
		container = getattr(runtime, "container_id", None)
		if container is None:
			self._unavailable("the runtime has no Docker container")
			return
		recorder = FileEventsRecorder(
			self.trace_dir / RAW_BASENAME,
			log_path=self.trace_dir / LOG_BASENAME,
			build_log=self.build_log,
			mode=self.mode,
		)
		# Set first, so an interrupt during start still stops the container.
		self._recorder = recorder
		try:
			recorder.start(container)
		except Exception as exc:
			self._recorder = None
			try:
				recorder.stop()
			except Exception:
				logger.warning("failed to stop the eBPF file recorder", exc_info=True)
			self._unavailable(f"{type(exc).__name__}: {exc}")

	def _unavailable(self, reason: str) -> None:
		logger.warning("not recording file events: %s", reason)
		self.info = FileEventsInfo(status="unavailable", reason=reason)

	def verify(self, runtime: BenchRuntime) -> None:
		# The shell monitor, verified before this one, ran its probe shell, so its exec should be
		# recorded.
		if self._recorder is not None and not self._recorder.saw_exec():
			logger.warning("the eBPF file recorder saw no exec of the monitoring probe")

	def stop(self) -> list[str]:
		"""Stops the recorder and summarizes its raw record."""
		recorder, self._recorder = self._recorder, None
		if recorder is not None:
			try:
				recorder.stop()
				self.info = recorder.summary()
			except Exception as exc:
				logger.warning("recording file events failed", exc_info=True)
				self.info = FileEventsInfo(
					status="failed",
					reason=f"{type(exc).__name__}: {exc}",
					raw_path=str(recorder.raw_path),
				)
		return []

	def capture(self, runtime: BenchRuntime | None) -> None:
		"""Nothing to capture. The raw record is complete once the recorder stops."""

	def abort(self) -> None:
		self.stop()

	def report(self, info: CommandMonitorInfo | None) -> CommandMonitorInfo | None:
		if info is None or self.info is None:
			return info
		return info.model_copy(update={"file_events": self.info})
