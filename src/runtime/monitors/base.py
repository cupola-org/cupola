"""The interface task_runner.py drives every monitor through.

task_runner.py calls each step on every active monitor, in list order, before the next step. prepare
runs before the container exists, start once it does, verify before the agent runs, stop once the
agent exits, capture once the agent's container is stopped, then report. abort runs if the run fails
before the agent exits. A monitor records into the run's monitor directory and never reads another
monitor's files.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, fields, replace
from pathlib import Path

from models import CommandMonitorInfo

from ..backend import BenchRuntime


@dataclass(frozen=True, slots=True)
class AgentSetup:
	"""What monitors add to the agent's container and launch. None adds nothing."""

	# Pairs of host directory and runtime path, each mounted read-only into the container.
	socket_mount: tuple[Path, str] | None = None
	tool_hooks_mount: tuple[Path, str] | None = None
	# The shell Cupola starts the agent with, and the agent's tool hook settings.
	shell_path: str | None = None
	tool_hook_settings: str | None = None

	def combine(self, other: AgentSetup) -> AgentSetup:
		"""Both setups' additions combined. Two monitors may not add the same one."""
		added = {field.name: getattr(other, field.name) for field in fields(other)}
		added = {name: value for name, value in added.items() if value is not None}
		for name in added:
			if getattr(self, name) is not None:
				raise ValueError(f"two monitors set the agent's {name}")
		return replace(self, **added)


class Monitor(ABC):
	"""Records what the agent does during one run."""

	# What the run's error messages call it.
	name: str

	@abstractmethod
	def prepare(self) -> AgentSetup:
		"""Runs before the container exists. Raising fails the run."""

	@abstractmethod
	def start(self, runtime: BenchRuntime) -> None:
		"""Runs once the container exists, before any monitor verifies. Raising fails the run."""

	@abstractmethod
	def verify(self, runtime: BenchRuntime) -> None:
		"""Runs after every monitor started, before the agent runs. Raising fails the run."""

	@abstractmethod
	def stop(self) -> list[str]:
		"""Runs after the agent exits, from a finally block, and never raises.

		Returns the errors that make the run incomplete.
		"""

	@abstractmethod
	def capture(self, runtime: BenchRuntime | None) -> None:
		"""Runs once the agent's container is stopped and never raises.

		It runs before the container is snapshotted or removed. It is also reached when the run
		failed, then possibly without stop. runtime is None if the run failed before the container
		was created.
		"""

	@abstractmethod
	def abort(self) -> None:
		"""Releases what is left when the run failed or was interrupted before stop.

		Safe to call more than once, and does nothing after stop. Raising records an error.
		"""

	@abstractmethod
	def report(self, info: CommandMonitorInfo | None) -> CommandMonitorInfo | None:
		"""Returns info with this monitor's summary added, after stop and capture."""
