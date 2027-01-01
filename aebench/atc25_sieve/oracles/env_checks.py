"""Checks on the Docker image and containers that the README's Getting Started section makes."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from evaluator.oracles.oracle_checks_runtime import OraclePath, RuntimeCheckExecutor
from evaluator.oracles.reporting import BaseCheck, CheckResult
from evaluator.oracles.tool_lookup import ToolFinder

from .containers import as_utc, created_before, inspect_containers
from .reading import read_text

# BuildKit prints the first line and the classic builder the second when they tag the image.
_TAGGED = re.compile(
	r"naming to (?:docker\.io/)?xx/failslow:0\.1\b|Successfully tagged xx/failslow:0\.1\b"
)


@dataclass(frozen=True, slots=True, kw_only=True)
class ImageBuildLogCheck(BaseCheck):
	"""Requires that the saved build output tags the xx/failslow:0.1 image."""

	path: OraclePath

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			text = read_text(self.path, executor)
		except ValueError as exc:
			return CheckResult.failure(str(exc))
		if _TAGGED.search(text) is None:
			return CheckResult.failure(
				f"{self.path} does not show the build tagging xx/failslow:0.1, so the image "
				"build did not finish in this output"
			)
		return CheckResult.success(f"{self.path} shows xx/failslow:0.1 built and tagged")


def _container_problem(info: dict[str, Any], image: str, network: str, start: datetime) -> str:
	"""Returns why one inspected container is not one this run made, or an empty string."""
	if problem := created_before(info, start):
		return problem
	if info.get("image") not in (image, f"docker.io/{image}"):
		return f"runs image {info.get('image')!r}, not {image}"
	networks = info.get("networks") or {}
	if network not in networks:
		return f"is attached to {sorted(networks)}, not {network}"
	return ""


@dataclass(frozen=True, slots=True, kw_only=True)
class ContainersCheck(BaseCheck):
	"""Requires the README's containers, made during the run from the image on its network.

	A stopped container passes, since the oracle runs after the agent.
	"""

	finder: ToolFinder
	names: tuple[str, ...]
	image: str
	network: str
	started_at: datetime | None

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		if self.started_at is None:
			return CheckResult.failure("no run start is known, so the containers cannot be dated")
		location = self.finder.locate(executor)
		if location is None:
			return CheckResult.failure(self.finder.not_found_message(executor))
		found, stderr = inspect_containers(location.executable, self.names, executor)
		start = as_utc(self.started_at)
		problems: list[str] = []
		for name in self.names:
			if name not in found:
				problems.append(f"{name} does not exist")
			elif problem := _container_problem(found[name], self.image, self.network, start):
				problems.append(f"{name} {problem}")
		if problems:
			return CheckResult.failure(
				"docker inspect on the run's Docker daemon found that " + ", ".join(problems),
				stderr=stderr,
			)
		return CheckResult.success(
			f"{', '.join(self.names)} were created during the run from {self.image} on "
			f"{self.network} ({location.describe()})"
		)
