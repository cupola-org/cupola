"""Checks of the sosp26_sash oracle that the framework has no helper for."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from evaluator.oracles.oracle_checks_runtime import OraclePath, RuntimeCheckExecutor
from evaluator.oracles.reporting import BaseCheck, Check, CheckResult
from evaluator.oracles.tool_lookup import ToolFinder

# Runs the `sash` entry point of pyproject.toml without installing it.
_RUN_SASH = "import sys; sys.argv[0] = 'sash'; from sash.main import cli_main; cli_main()"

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


@dataclass(frozen=True, slots=True, kw_only=True)
class MinimalExampleCheck(BaseCheck):
	"""Runs SaSh from the checkout on one script of the minimal example and looks for a warning.

	INSTRUCTIONS.md runs `sash` on sf-access_del_resource, where posix.sh warns that a command
	moves a path that an earlier loop iteration deleted, and fixed.sh does not. The check runs
	SaSh's cli_main with the python3 that python finds and the checkout's src on PYTHONPATH, so it
	writes nothing to the workspace. sash exits 1 whenever it reports issues, so the check reads
	its JSON report instead of the exit code.

	Attributes:
		python: Finds the python3 that imports SaSh's dependencies.
		src: The checkout's src directory.
		script: The script SaSh analyzes.
		line: The line of the warning.
		command: The command the warning names, as in "Command 'mv' expects ...".
		expect_warning: Whether the warning should be there (posix.sh) or not (fixed.sh).
	"""

	python: ToolFinder
	src: OraclePath
	script: OraclePath
	line: int
	command: str
	expect_warning: bool

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Runs SaSh and compares its warnings at the line with the expectation."""
		location = self.python.locate(executor)
		if location is None:
			return CheckResult.failure(self.python.not_found_message(executor))
		script = executor.resolve_path(self.script)
		proc = executor.run_process_capture(
			cmd=(location.executable, "-B", "-c", _RUN_SASH, "--json", str(script)),
			cwd=None,
			env={"PYTHONPATH": str(executor.resolve_path(self.src))},
			timeout_seconds=600.0,
		)
		try:
			issues = json.loads(proc.stdout)["issues"]
		except (json.JSONDecodeError, KeyError, TypeError):
			tail = (proc.stderr.strip() or proc.stdout.strip())[-400:]
			return CheckResult.failure(
				f"sash on {script} printed no JSON report (rc={proc.returncode}), {tail}"
			)
		prefix = f"Command '{self.command}'"
		found = [
			issue
			for issue in issues
			if issue.get("line") == self.line and str(issue.get("message", "")).startswith(prefix)
		]
		warnings = sorted(
			{(int(issue.get("line") or 0), str(issue.get("code"))) for issue in issues}
		)
		lines = [f"L{line}:{code}" for line, code in warnings]
		seen = "reports" if found else "does not report"
		message = (
			f"sash {seen} the {self.command} warning at line {self.line} of {script} "
			f"(all warnings {lines}, used {location.describe()})"
		)
		if bool(found) != self.expect_warning:
			return CheckResult.failure(message)
		return CheckResult.success(message)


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
