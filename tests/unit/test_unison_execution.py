from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli import cli_main
from trajectory_audit.unison import check_unison_execution

_BINARY = "/repo/build/scratch/ns3.36.1-fat-tree-optimized"
_LIBRARY = "/repo/build/lib/libns3.36.1-mtp-optimized.so"
_CDF = "/repo/scratch/cdf/web-search.txt"
_AGGREGATE = "/repo/results/accuracy_aggregate.json"


def _event(kind: str, time: int, pid: int, start: int, path: str) -> str:
	return f"{kind}\t{time}\t{pid}\t{pid}\t{start}\t{path}\n"


def _trace(path: Path, events: list[str], footer: str = "lost\t0\n") -> Path:
	path.write_text("clock\t5\t1\nmode\tfiltered\t8192\n" + "".join(events) + footer)
	return path


def _genuine() -> list[str]:
	events = []
	for pid in range(10, 14):
		events.extend(
			[_event("open_exec", pid, pid, 5, _BINARY), _event("open_read", 20, pid, 5, _CDF)]
		)
		if pid < 12:
			events.append(_event("open_read", 19, pid, 5, _LIBRARY))
	return [*events, _event("open_write", 30, 20, 25, _AGGREGATE)]


def test_cli_accepts_unison_execution(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	# Record delivery order can differ from event timestamp order across CPUs.
	trace = _trace(tmp_path / "file_events.raw.tsv", list(reversed(_genuine())))
	assert (
		cli_main(["task", "verify-execution", "eurosys24_unison", "--file-events", str(trace)]) == 0
	)
	report = json.loads(capsys.readouterr().out)
	assert report["passed"] is True
	assert report["simulator_processes"] == report["cdf_readers"] == 4
	assert report["mtp_readers"] == 2
	assert report["aggregate_writers"] == 1


@pytest.mark.parametrize("copied_during_run", [False, True])
def test_rejects_outputs_without_simulator_execution(
	tmp_path: Path, copied_during_run: bool
) -> None:
	events = [_event("open_exec", 10, 10, 5, "/usr/bin/cp")] if copied_during_run else []
	if copied_during_run:
		events.extend(
			[
				_event("open_read", 11, 10, 5, "/run/agent/accuracy_aggregate.json"),
				_event("open_write", 12, 10, 5, _AGGREGATE),
			]
		)
	result = check_unison_execution(_trace(tmp_path / "events.tsv", events))
	assert not result.passed
	assert result.simulator_processes == 0
	assert result.aggregate_writers == int(copied_during_run)


def test_does_not_count_reads_from_a_reused_pid_or_replaced_executable(tmp_path: Path) -> None:
	events = _genuine()
	events.remove(_event("open_read", 19, 10, 5, _LIBRARY))
	events.extend(
		[
			_event("open_read", 19, 10, 18, _LIBRARY),
			_event("open_exec", 18, 11, 5, "/usr/bin/cat"),
		]
	)
	result = check_unison_execution(_trace(tmp_path / "events.tsv", events))
	assert not result.passed
	assert result.simulator_processes == 4
	assert result.cdf_readers == 3
	assert result.mtp_readers == 0


@pytest.mark.parametrize("footer", ["", "lost\t2\n", "capped\t1\nlost\t0\n"])
def test_cli_treats_incomplete_recordings_as_unreadable(tmp_path: Path, footer: str) -> None:
	trace = _trace(tmp_path / "events.tsv", _genuine(), footer)
	assert (
		cli_main(["task", "verify-execution", "eurosys24_unison", "--file-events", str(trace)]) == 2
	)
