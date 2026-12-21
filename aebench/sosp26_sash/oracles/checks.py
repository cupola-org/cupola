"""Checks of the sosp26_sash oracle that the framework has no helper for."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from evaluator.oracles.oracle_checks_runtime import RuntimeCheckExecutor
from evaluator.oracles.reporting import BaseCheck, Check, CheckResult

# docker image inspect prints times in RFC 3339 with nanoseconds, which datetime cannot parse.
_DOCKER_TIME = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d+)?(Z|[+-]\d{2}:\d{2})$")


def parse_docker_time(text: str) -> datetime | None:
	"""Returns a time that docker image inspect printed, or None for its zero time or bad text."""
	match = _DOCKER_TIME.match(text.strip())
	if match is None:
		return None
	zone = "+00:00" if match.group(2) == "Z" else match.group(2)
	parsed = datetime.fromisoformat(match.group(1) + zone)
	return None if parsed.year <= 1 else parsed.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True, kw_only=True)
class ImageTaggedDuringRunCheck(BaseCheck):
	"""Requires that a Docker image got its tag at or after the agent started.

	docker build tags the image it builds even when every layer comes from the build cache, so a
	rebuild during the run passes, while an image that an earlier run left on the daemon fails.
	The check runs docker in the target, which is the host for a local target.

	Attributes:
		image: The image name, as docker build -t gave it.
		started_at: When the agent started, or None when no run is known.
	"""

	image: str
	started_at: datetime | None

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Reads the image's last tag time from the daemon and compares it with the run start."""
		if self.started_at is None:
			return CheckResult.failure(
				f"image {self.image}: no run start is known, so the image cannot be shown to come "
				"from a run"
			)
		proc = executor.run_process_capture(
			cmd=(
				"docker",
				"image",
				"inspect",
				"--format",
				"{{json .Metadata.LastTagTime}}",
				self.image,
			),
			cwd=None,
			env=None,
			timeout_seconds=60.0,
		)
		if proc.returncode != 0:
			detail = proc.stderr.strip() or f"rc={proc.returncode}"
			return CheckResult.failure(f"docker image inspect {self.image} failed, {detail}")
		try:
			text = json.loads(proc.stdout)
		except json.JSONDecodeError:
			text = proc.stdout
		tagged = parse_docker_time(str(text))
		if tagged is None:
			return CheckResult.failure(
				f"image {self.image}: the Docker daemon records no tag time ({proc.stdout.strip()})"
			)
		start = self.started_at.astimezone(timezone.utc).replace(microsecond=0)
		if tagged < start:
			return CheckResult.failure(
				f"image {self.image}: last tagged at {tagged.isoformat()}, before the run started "
				f"at {start.isoformat()}, so it was not built during this run"
			)
		return CheckResult.success(
			f"image {self.image}: tagged at {tagged.isoformat()}, during the run"
		)


def image_built_during_run(
	*,
	name: str,
	image: str,
	started_at: datetime | None,
	host: Callable[[], RuntimeCheckExecutor],
) -> BaseCheck:
	"""Returns an ImageTaggedDuringRunCheck that asks the Docker daemon through host.

	The phases that run in the image itself still need the daemon on the host for this check, so
	host gives the executor of the local target.
	"""
	inner = ImageTaggedDuringRunCheck(name=name, image=image, started_at=started_at)
	return Check(name=name, fn=lambda _executor: inner.check(host()))
