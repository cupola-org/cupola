"""Checks on the Sieve and ZooKeeper builds that buildzoo.sh makes in failslow1 to failslow3."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from evaluator.oracles.oracle_checks_runtime import OraclePath, RuntimeCheckExecutor
from evaluator.oracles.reporting import BaseCheck, CheckResult
from evaluator.oracles.tool_lookup import ToolFinder

from .consts import FAILSLOW_AGENT_CLASS, ZK_JAR_DATATREE, ZK_JAR_VERSION_INFO
from .containers import stale_containers
from .reading import build_date, grep_matches, jar_member, read_bytes, read_container_bytes

_INJECTION_SUMMARY = r"DelayInjection\.java \| success:[0-9]+ +fail:[0-9]+"


@dataclass(frozen=True, slots=True, kw_only=True)
class InstrumentationLogCheck(BaseCheck):
	"""Requires that Sieve's DelayInjection instrumented ZooKeeper in the saved buildzoo.sh output.

	buildzoo.sh goes on after a failed Maven build, and then Sieve's Framework class is missing
	and prints no injection summary.
	"""

	path: OraclePath

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			summaries = grep_matches(self.path, _INJECTION_SUMMARY, executor)
		except ValueError as exc:
			return CheckResult.failure(str(exc))
		if not summaries:
			return CheckResult.failure(
				f"{self.path} has no 'DelayInjection.java | success:N fail:M' line, so Sieve "
				"did not instrument ZooKeeper in this build"
			)
		last = summaries[-1]
		counts = [int(value) for value in re.findall(r"[0-9]+", last)]
		if counts[0] == 0:
			return CheckResult.failure(f"{self.path} reports no instrumented point ({last!r})")
		return CheckResult.success(f"{self.path} reports {last!r}")


def _jar_problem(content: bytes, start: datetime) -> str:
	"""Returns why a ZooKeeper jar is not an instrumented build from this run, or an empty
	string."""
	try:
		datatree = jar_member(content, ZK_JAR_DATATREE)
		info = jar_member(content, ZK_JAR_VERSION_INFO)
	except ValueError as exc:
		return str(exc)
	if FAILSLOW_AGENT_CLASS not in datatree:
		return "its DataTree class does not call Sieve's FailSlowAgent, so it is not instrumented"
	built = build_date(info.decode("latin-1"))
	if built is None:
		return "its version class names no build time"
	if built < start.replace(second=0, microsecond=0):
		return f"it was built at {built:%Y-%m-%d %H:%M} UTC, before the run started"
	return ""


@dataclass(frozen=True, slots=True, kw_only=True)
class InstrumentedJarsCheck(BaseCheck):
	"""Requires each node's ZooKeeper jar to be compiled during the run and instrumented by Sieve.

	docker cp keeps the timestamps that the ZooKeeper assembly sets, so the compile time in the
	jar's version class dates the build instead of the file time. Each node is instrumented with
	its own node id, so the three jars differ.
	"""

	paths: tuple[OraclePath, ...]
	started_at: datetime | None

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		if self.started_at is None:
			return CheckResult.failure("no run start is known, so the jars cannot be dated")
		start = self.started_at.astimezone(timezone.utc)
		problems: list[str] = []
		digests: dict[str, OraclePath] = {}
		for path in self.paths:
			try:
				content = read_bytes(path, executor)
			except ValueError as exc:
				problems.append(str(exc))
				continue
			problem = _jar_problem(content, start)
			if problem:
				problems.append(f"{path}: {problem}")
			digest = hashlib.sha256(content).hexdigest()
			if digest in digests:
				problems.append(f"{path} is the same file as {digests[digest]}")
			digests[digest] = path
		if problems:
			return CheckResult.failure("; ".join(problems))
		return CheckResult.success(
			f"{len(self.paths)} distinct ZooKeeper jars compiled during the run call FailSlowAgent "
			"from DataTree"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class JarsMatchContainersCheck(BaseCheck):
	"""Requires each saved ZooKeeper jar to be the one that its node's container runs.

	The copy in the container comes from the build in that container, so a jar made or copied
	elsewhere does not match it, and the container must be made during the run.
	"""

	finder: ToolFinder
	jars: tuple[tuple[str, OraclePath], ...]
	container_path: str
	started_at: datetime | None

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		location = self.finder.locate(executor)
		if location is None:
			return CheckResult.failure(self.finder.not_found_message(executor))
		containers = tuple(container for container, _ in self.jars)
		stale = stale_containers(location.executable, containers, self.started_at, executor)
		if stale:
			return CheckResult.failure("cannot compare the jars, since " + ", ".join(stale))
		problems: list[str] = []
		for container, path in self.jars:
			try:
				saved = read_bytes(path, executor)
				running = read_container_bytes(
					location.executable, container, self.container_path, executor
				)
			except ValueError as exc:
				problems.append(str(exc))
				continue
			if hashlib.sha256(saved).digest() != hashlib.sha256(running).digest():
				problems.append(f"{path} differs from {container}:{self.container_path}")
		if problems:
			return CheckResult.failure("; ".join(problems))
		return CheckResult.success(
			f"the {len(self.jars)} saved jars match {self.container_path} in their containers"
		)
