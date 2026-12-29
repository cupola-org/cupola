"""Check the saved kernel evidence for the four-run Unison accuracy workload."""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

_WORKSPACE = PurePosixPath("/repo")
_CDF = "/repo/scratch/cdf/web-search.txt"
_AGGREGATE = "/repo/results/accuracy_aggregate.json"


@dataclass(frozen=True)
class UnisonExecution:
	"""Recorded execution signals, separate from the numeric oracle score."""

	passed: bool
	reason: str
	simulator_processes: int
	cdf_readers: int
	mtp_readers: int
	aggregate_writers: int


@dataclass
class _Simulator:
	read_cdf: bool = False
	read_mtp: bool = False


def check_unison_execution(file_events: Path) -> UnisonExecution:
	"""Join simulator starts to subsequent CDF and MTP reads by kernel process identity."""
	active: dict[tuple[int, int], _Simulator] = {}
	simulators: list[_Simulator] = []
	writers: set[tuple[int, int]] = set()
	for _, process, kind, path in sorted(_relevant_events(file_events)):
		if kind == "open_exec":
			active.pop(process, None)
			executable = PurePosixPath(path)
			if (
				executable.is_relative_to(_WORKSPACE)
				and executable.parent.name == "scratch"
				and fnmatchcase(executable.name, "ns3*-fat-tree-optimized")
			):
				simulator = _Simulator()
				active[process] = simulator
				simulators.append(simulator)
		elif kind == "open_write":
			writers.add(process)
		elif (active_run := active.get(process)) is not None:
			if path == _CDF:
				active_run.read_cdf = True
			else:
				active_run.read_mtp = True

	process_count = len(simulators)
	cdf_count = sum(s.read_cdf for s in simulators)
	mtp_count = sum(s.read_mtp for s in simulators)
	passed = process_count == cdf_count == 4 and mtp_count == 2 and bool(writers)
	reason = (
		"Recorded four fat-tree runs reading the expected CDF, two loading MTP, and an aggregate write."
		if passed
		else "Expected four fat-tree runs reading the CDF, two loading MTP, and an aggregate write."
	)
	return UnisonExecution(passed, reason, process_count, cdf_count, mtp_count, len(writers))


def _relevant_events(file_events: Path) -> list[tuple[int, tuple[int, int], str, str]]:
	"""Read selected recorder TSV events and require a complete, loss-free capture."""
	events: list[tuple[int, tuple[int, int], str, str]] = []
	last_kind = ""
	with file_events.open(encoding="utf-8") as stream:
		for line in stream:
			if not line.strip():
				continue
			fields = line.rstrip("\n").split("\t", 5)
			kind = fields[0]
			if last_kind == "lost":
				raise ValueError("Unexpected data after the file-event recorder's loss footer.")
			last_kind = kind
			if kind in {"lost", "capped"}:
				if len(fields) != 2 or int(fields[1]) != 0:
					raise ValueError("The file-event recorder reported lost or capped events.")
			elif kind in {"open_exec", "open_read", "open_write"}:
				if len(fields) != 6:
					raise ValueError(f"Malformed {kind} record in the file-event trace.")
				_, timestamp, pid, _, start, path = fields
				if (
					kind == "open_exec"
					or (kind == "open_write" and path == _AGGREGATE)
					or (kind == "open_read" and (path == _CDF or _is_mtp_library(path)))
				):
					events.append((int(timestamp), (int(pid), int(start)), kind, path))
	if last_kind != "lost":
		raise ValueError("The file-event trace is missing the recorder's loss footer.")
	return events


def _is_mtp_library(path: str) -> bool:
	return path.startswith("/repo/") and fnmatchcase(path.rpartition("/")[2], "libns3*-mtp-*.so")
