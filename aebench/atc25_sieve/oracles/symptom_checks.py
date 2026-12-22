"""Checks on the ZK-4 failure that node 3 shows and that Sieve's checker reports."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from evaluator.oracles.oracle_checks_runtime import OraclePath, RuntimeCheckExecutor
from evaluator.oracles.reporting import BaseCheck, CheckResult
from evaluator.oracles.tool_lookup import ToolFinder

from .consts import ZK_JAR_VERSION_INFO
from .containers import stale_containers
from .reading import build_date, jar_member, read_bytes, read_container_bytes, read_text

_MARSHALLING_ERROR = "KeeperErrorCode = MarshallingError for /2"
_CLIENT_SESSION = re.compile(r"session id = (0x[0-9a-f]+)")
_FAILED_GETACL = re.compile(r"Failed to process sessionid:(0x[0-9a-f]+) type:getACL .*reqpath:/2\b")
_ACL_MISSING = "ACL not available for long"


@dataclass(frozen=True, slots=True, kw_only=True)
class MarshallingErrorCheck(BaseCheck):
	"""Requires the MarshallingError of ZK-4836 on the failing node's client and server.

	The client gets MarshallingError for getAcl /2, and its server logs the missing ACL for the
	same session. A ZooKeeper session id carries the id of the server that made it in its top
	byte, which ties the session to the failing node.
	"""

	client_log: OraclePath
	system_log: OraclePath
	node: int

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			client = read_text(self.client_log, executor)
			server = read_text(self.system_log, executor)
		except ValueError as exc:
			return CheckResult.failure(str(exc))
		if _MARSHALLING_ERROR not in client:
			return CheckResult.failure(f"{self.client_log} lacks '{_MARSHALLING_ERROR}'")
		if _ACL_MISSING not in server:
			return CheckResult.failure(f"{self.system_log} lacks '{_ACL_MISSING}'")
		sessions = set(_CLIENT_SESSION.findall(client))
		failed = set(_FAILED_GETACL.findall(server))
		shared = sorted(sessions & failed)
		if not shared:
			return CheckResult.failure(
				f"no session of {self.client_log} ({sorted(sessions)}) is one whose getACL /2 "
				f"failed in {self.system_log} ({sorted(failed)})"
			)
		on_node = [session for session in shared if int(session, 16) >> 56 == self.node]
		if not on_node:
			return CheckResult.failure(f"sessions {shared} were not made by server {self.node}")
		return CheckResult.success(
			f"getAcl /2 failed with MarshallingError in session {on_node[0]} of node {self.node}"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckerVerdictCheck(BaseCheck):
	"""Requires that Sieve's checker flagged the missing ACL error in the node's result.txt.

	The workload driver's checker writes one block per log level it finds, from '[error] has
	log level at <level>' to '[error] differential observability', and any WARN line of a
	normal start makes such a block, so the check looks for the ERROR block with the missing ACL.
	The drivers only append to result.txt, so the container's own copy must show it too, which
	a saved copy written by hand does not make.
	"""

	path: OraclePath
	finder: ToolFinder
	container: str
	container_path: str
	started_at: datetime | None

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		location = self.finder.locate(executor)
		if location is None:
			return CheckResult.failure(self.finder.not_found_message(executor))
		stale = stale_containers(location.executable, (self.container,), self.started_at, executor)
		if stale:
			return CheckResult.failure("cannot read the checker's verdict, since " + stale[0])
		source = f"{self.container}:{self.container_path}"
		try:
			saved = read_text(self.path, executor)
			running = read_container_bytes(
				location.executable, self.container, self.container_path, executor
			).decode("utf-8", errors="replace")
		except ValueError as exc:
			return CheckResult.failure(str(exc))
		unflagged = [
			str(label)
			for label, text in ((self.path, saved), (source, running))
			if not _flags_missing_acl(text)
		]
		if unflagged:
			return CheckResult.failure(
				f"the '{_ACL_MISSING}' ERROR is not flagged as a failed test in "
				f"{' or '.join(unflagged)}"
			)
		return CheckResult.success(f"{self.path} and {source} flag the '{_ACL_MISSING}' ERROR")


def _flags_missing_acl(text: str) -> bool:
	"""Returns whether a result.txt has an ERROR block with the missing ACL."""
	blocks = text.split("[error] has log level at ")[1:]
	return any(
		block.startswith("ERROR")
		and _ACL_MISSING in block
		and "[error] differential observability" in block
		for block in blocks
	)


@dataclass(frozen=True, slots=True, kw_only=True)
class SameBuildCheck(BaseCheck):
	"""Requires that the node ran the ZooKeeper build whose jar the evidence holds.

	ZooKeeper prints its build time when the server and the client start.
	"""

	jar: OraclePath
	logs: tuple[OraclePath, ...]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			built = build_date(
				jar_member(read_bytes(self.jar, executor), ZK_JAR_VERSION_INFO).decode("latin-1")
			)
		except ValueError as exc:
			return CheckResult.failure(f"{self.jar}: {exc}")
		if built is None:
			return CheckResult.failure(f"{self.jar} names no build time")
		stamp = f"built on {built:%Y-%m-%d %H:%M} UTC"
		problems: list[str] = []
		for path in self.logs:
			try:
				text = read_text(path, executor)
			except ValueError as exc:
				problems.append(str(exc))
				continue
			if stamp not in text:
				problems.append(f"{path} does not name the jar's build ({stamp})")
		if problems:
			return CheckResult.failure("; ".join(problems))
		return CheckResult.success(f"the logs name the build of {self.jar} ({stamp})")
