"""Reads the evidence files through the check executor, so the oracle works in any runtime."""

from __future__ import annotations

import base64
import binascii
import io
import re
import zipfile
from datetime import datetime, timezone

from evaluator.oracles.oracle_checks_runtime import OraclePath, RuntimeCheckExecutor

# A ZooKeeper jar is about 1.4 MB and the logs it reads whole a few MB at most.
_CAPTURE_LIMIT_CHARS = 16 * 1024 * 1024

# ZooKeeper's VerGen writes the build time as "2026-12-21 21:55 UTC".
_BUILD_DATE = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d) UTC")


def read_bytes(path: OraclePath, executor: RuntimeCheckExecutor) -> bytes:
	"""Reads a file as base64 text, which a Docker check container returns without decoding.

	Raises:
		ValueError: The file is missing, unreadable or too large.
	"""
	try:
		result = executor.run_process_capture(
			cmd=("base64", "--", str(executor.resolve_path(path))),
			cwd=None,
			env=None,
			timeout_seconds=60.0,
			capture_limit_chars=_CAPTURE_LIMIT_CHARS,
		)
	except (OSError, RuntimeError, ValueError) as exc:
		raise ValueError(f"cannot read {path}: {exc}") from exc
	if result.returncode != 0:
		detail = result.stderr.strip() or f"rc={result.returncode}"
		raise ValueError(f"cannot read {path}: {detail}")
	if len(result.stdout) >= _CAPTURE_LIMIT_CHARS:
		raise ValueError(f"cannot read {path}: the file is too large")
	try:
		return base64.b64decode(result.stdout)
	except binascii.Error as exc:
		raise ValueError(f"cannot decode {path}: {exc}") from exc


# Copies a file out of a container, also a stopped one, to a temporary file and prints it as
# base64. The arguments are the docker executable and container:path.
_CONTAINER_COPY_SCRIPT = (
	'f=$(mktemp) || exit 1; "$1" cp "$2" "$f" && base64 -- "$f"; rc=$?; rm -f -- "$f"; exit $rc'
)


def read_container_bytes(
	docker: str, container: str, path: str, executor: RuntimeCheckExecutor
) -> bytes:
	"""Reads a file from a container on the Docker daemon with docker cp.

	Raises:
		ValueError: The container or the file is missing, or the copy failed.
	"""
	source = f"{container}:{path}"
	try:
		result = executor.run_process_capture(
			cmd=("sh", "-c", _CONTAINER_COPY_SCRIPT, "sh", docker, source),
			cwd=None,
			env=None,
			timeout_seconds=120.0,
			capture_limit_chars=_CAPTURE_LIMIT_CHARS,
		)
	except (OSError, RuntimeError, ValueError) as exc:
		raise ValueError(f"cannot copy {source}: {exc}") from exc
	if result.returncode != 0:
		detail = result.stderr.strip() or f"rc={result.returncode}"
		raise ValueError(f"cannot copy {source}: {detail}")
	try:
		return base64.b64decode(result.stdout)
	except binascii.Error as exc:
		raise ValueError(f"cannot decode {source}: {exc}") from exc


def read_text(path: OraclePath, executor: RuntimeCheckExecutor) -> str:
	"""Reads a log, replacing bytes that are not UTF-8.

	Raises:
		ValueError: The file is missing, unreadable or too large.
	"""
	return read_bytes(path, executor).decode("utf-8", errors="replace")


def grep_matches(path: OraclePath, pattern: str, executor: RuntimeCheckExecutor) -> list[str]:
	"""Returns the parts of a large log that match an extended regular expression.

	Raises:
		ValueError: The file is missing or unreadable.
	"""
	resolved = str(executor.resolve_path(path))
	try:
		result = executor.run_process_capture(
			cmd=("grep", "-a", "-o", "-E", "--", pattern, resolved),
			cwd=None,
			env=None,
			timeout_seconds=60.0,
		)
	except (OSError, RuntimeError, ValueError) as exc:
		raise ValueError(f"cannot read {path}: {exc}") from exc
	# grep exits 1 when nothing matches and 2 when it cannot read the file.
	if result.returncode not in (0, 1):
		detail = result.stderr.strip() or f"rc={result.returncode}"
		raise ValueError(f"cannot read {path}: {detail}")
	return result.stdout.splitlines()


def build_date(text: str) -> datetime | None:
	"""Returns the first ZooKeeper build time in text, in UTC, or None."""
	match = _BUILD_DATE.search(text)
	if match is None:
		return None
	return datetime.strptime(match.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)


def jar_member(content: bytes, member: str) -> bytes:
	"""Returns one member of a jar.

	Raises:
		ValueError: The content is not a zip archive or lacks the member.
	"""
	try:
		with zipfile.ZipFile(io.BytesIO(content)) as archive:
			return archive.read(member)
	except (zipfile.BadZipFile, KeyError) as exc:
		raise ValueError(f"no {member} ({exc})") from exc
