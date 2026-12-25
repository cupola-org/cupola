"""Checks on the outputs of the README's ZK-4 reproduction."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from evaluator.oracles.oracle_checks_runtime import OraclePath, RuntimeCheckExecutor
from evaluator.oracles.reporting import BaseCheck, CheckResult
from evaluator.oracles.tool_lookup import ToolFinder

from .containers import stale_containers
from .reading import read_container_bytes, read_text

# A ZooKeeper log line starts with "2026-12-21 22:05:37,845 [myid:3] - INFO".
_LOG_TIME = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}) ")
_PEER_STATE = re.compile(r"Peer state changed: (\S.*)$", re.MULTILINE)


def _read_all(
	paths: tuple[OraclePath, ...], executor: RuntimeCheckExecutor
) -> tuple[list[str], list[str]]:
	"""Returns the texts of the paths that could be read, and the errors of the others."""
	texts: list[str] = []
	errors: list[str] = []
	for path in paths:
		try:
			texts.append(read_text(path, executor))
		except ValueError as exc:
			errors.append(str(exc))
	return texts, errors


@dataclass(frozen=True, slots=True, kw_only=True)
class EngineStartedCheck(BaseCheck):
	"""Requires that Sieve's injection controller started a trial in the saved output."""

	path: OraclePath

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			text = read_text(self.path, executor)
		except ValueError as exc:
			return CheckResult.failure(str(exc))
		missing = [
			label
			for label, pattern in (
				("'Engine | start server, port is 2359'", r"Engine \| start server, port is 2359"),
				("'Engine | start trial:N'", r"Engine \| start trial:\d+"),
			)
			if re.search(pattern, text) is None
		]
		if missing:
			return CheckResult.failure(f"{self.path} lacks {' and '.join(missing)}")
		return CheckResult.success(f"{self.path} shows the injection controller start a trial")


@dataclass(frozen=True, slots=True, kw_only=True)
class ClusterFormedCheck(BaseCheck):
	"""Requires that the three ZooKeeper nodes formed a quorum with one leader in the saved logs."""

	paths: tuple[OraclePath, ...]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		texts, errors = _read_all(self.paths, executor)
		if errors:
			return CheckResult.failure("; ".join(errors))
		roles = [_roles(text) for text in texts]
		lacking = [str(path) for path, role in zip(self.paths, roles, strict=True) if not role]
		if lacking:
			return CheckResult.failure(
				f"no 'Peer state changed: leading' or 'following' line in {', '.join(lacking)}, "
				"so these nodes did not join the ZooKeeper cluster"
			)
		if not any("leading" in role for role in roles):
			return CheckResult.failure("no node logs 'Peer state changed: leading'")
		return CheckResult.success(f"all {len(self.paths)} nodes joined a cluster with a leader")


def _roles(text: str) -> set[str]:
	"""Returns the roles, leading or following, that a ZooKeeper log shows its node take."""
	states = {match.group(1).split(" ")[0] for match in _PEER_STATE.finditer(text)}
	return states & {"leading", "following"}


@dataclass(frozen=True, slots=True, kw_only=True)
class ContainerClustersCheck(BaseCheck):
	"""Requires that a workload driver ran a cluster node in each container.

	Each driver of the README writes the node's server log to system.log in its container, so a
	saved system log written by hand has no such copy, and the containers must be made during
	the run.
	"""

	finder: ToolFinder
	containers: tuple[str, ...]
	container_path: str
	started_at: datetime | None

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		location = self.finder.locate(executor)
		if location is None:
			return CheckResult.failure(self.finder.not_found_message(executor))
		stale = stale_containers(location.executable, self.containers, self.started_at, executor)
		if stale:
			return CheckResult.failure("cannot read the cluster logs, since " + ", ".join(stale))
		problems: list[str] = []
		for container in self.containers:
			try:
				text = read_container_bytes(
					location.executable, container, self.container_path, executor
				).decode("utf-8", errors="replace")
			except ValueError as exc:
				problems.append(str(exc))
				continue
			if not _roles(text):
				problems.append(f"{container}:{self.container_path} shows no leading or following")
		if problems:
			return CheckResult.failure("; ".join(problems))
		return CheckResult.success(
			f"{self.container_path} in {', '.join(self.containers)} shows each node in the cluster"
		)


def _injections(text: str) -> list[dict[str, str]]:
	"""Returns the fields of each injection the controller logs as 'SchedulerServiceImpl | k:v'."""
	blocks: list[dict[str, str]] = []
	for line in text.splitlines():
		match = re.match(r"SchedulerServiceImpl \| (\w+):(.*)$", line.strip())
		if match is None:
			continue
		key, value = match.group(1), match.group(2).strip()
		if key == "className":
			blocks.append({})
		if blocks:
			blocks[-1].setdefault(key, value)
	return blocks


@dataclass(frozen=True, slots=True, kw_only=True)
class InjectionCheck(BaseCheck):
	"""Requires the ZK-4 delay in the controller's output and the end of its trial."""

	path: OraclePath
	class_name: str
	function: str
	node: int
	delay_ms: int

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			text = read_text(self.path, executor)
		except ValueError as exc:
			return CheckResult.failure(str(exc))
		wanted = {
			"className": self.class_name,
			"funcName": self.function,
			"nodeId": str(self.node),
			"timeout": str(self.delay_ms),
		}
		blocks = _injections(text)
		if not any(all(block.get(k) == v for k, v in wanted.items()) for block in blocks):
			seen = [f"{b.get('className')}.{b.get('funcName')}@{b.get('nodeId')}" for b in blocks]
			return CheckResult.failure(
				f"{self.path} logs no {self.delay_ms} ms delay at {self.class_name}."
				f"{self.function} on node {self.node}, only {seen[:5] or 'no injection'}"
			)
		if re.search(r"Engine \| end trial:\d+", text) is None:
			return CheckResult.failure(f"{self.path} has no 'Engine | end trial' line")
		return CheckResult.success(
			f"{self.path} delays {self.class_name}.{self.function} on node {self.node} by "
			f"{self.delay_ms} ms and ends the trial"
		)


def _log_time(line: str) -> datetime | None:
	match = _LOG_TIME.match(line)
	if match is None:
		return None
	return datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S,%f")


@dataclass(frozen=True, slots=True, kw_only=True)
class SnapSyncDelayCheck(BaseCheck):
	"""Requires that the follower's snapshot synchronization waited out the injected delay.

	The follower logs 'synchronization - snap' when the leader starts sending the snapshot and
	its next peer state when the snapshot arrived.
	"""

	path: OraclePath
	min_seconds: float

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			text = read_text(self.path, executor)
		except ValueError as exc:
			return CheckResult.failure(str(exc))
		longest: float | None = None
		snap_at: datetime | None = None
		for line in text.splitlines():
			state = _PEER_STATE.search(line)
			when = _log_time(line)
			if state is None or when is None:
				continue
			if snap_at is not None:
				seconds = (when - snap_at).total_seconds()
				longest = seconds if longest is None else max(longest, seconds)
				snap_at = None
			if state.group(1).strip().endswith("synchronization - snap"):
				snap_at = when
		if longest is None:
			return CheckResult.failure(
				f"{self.path} shows no finished snapshot synchronization of this node"
			)
		if longest < self.min_seconds:
			return CheckResult.failure(
				f"the longest snapshot synchronization in {self.path} took {longest:.1f} s, "
				f"less than the {self.min_seconds:.0f} s the injected delay holds it"
			)
		return CheckResult.success(
			f"the snapshot synchronization in {self.path} took {longest:.1f} s"
		)
