"""What the shell monitor reports about the process around the command.

These tests run the shell monitor with stdio and parents of their own choosing, so they start it
directly and
do not use run_cush.
"""

from __future__ import annotations

import os
import pty
import signal
import subprocess
import time
from pathlib import Path
from typing import IO, Any

import pytest

from .conftest import REAL_SHELL, _clean_path
from .fake_broker import Decision, FakeBroker

pytestmark = pytest.mark.cush


def _env(broker: FakeBroker) -> dict[str, str]:
	"""Returns an environment that points the shell monitor at broker."""
	return {
		"PATH": _clean_path(),
		"HOME": os.environ.get("HOME", "/tmp"),
		"SHELL_WRAPPER_REAL_SHELL": REAL_SHELL,
		"SHELL_WRAPPER_SOCKET": str(broker.socket_path),
	}


def _run(
	cush: Path,
	broker: FakeBroker,
	args: list[str],
	*,
	stdout: int | IO[Any] = subprocess.PIPE,
	stderr: int | IO[Any] = subprocess.PIPE,
) -> int:
	"""Runs the shell monitor against broker and returns its exit status."""
	process = subprocess.run(
		[str(cush), *args],
		stdin=subprocess.DEVNULL,
		stdout=stdout,
		stderr=stderr,
		env=_env(broker),
		timeout=60,
		check=False,
	)
	return process.returncode


def test_a_terminal_stdout_is_reported_as_a_tty(cush: Path, broker: FakeBroker) -> None:
	leader, follower = pty.openpty()
	try:
		assert _run(cush, broker, ["-c", "true"], stdout=follower) == 0
	finally:
		os.close(follower)
		os.close(leader)

	info = broker.wait_for_session().command_info
	assert info["stdout_tty"] is True
	assert info["stderr_tty"] is False


def test_piped_streams_are_not_reported_as_ttys(cush: Path, broker: FakeBroker) -> None:
	assert _run(cush, broker, ["-c", "true"]) == 0

	info = broker.wait_for_session().command_info
	assert info["stdout_tty"] is False
	assert info["stderr_tty"] is False


def test_stdio_targets_are_reported(cush: Path, broker: FakeBroker, tmp_path: Path) -> None:
	log = tmp_path / "out.log"
	with log.open("w") as handle:
		assert _run(cush, broker, ["-c", "true"], stdout=handle) == 0

	stdin, stdout, stderr = broker.wait_for_session().command_info["stdio"]
	assert stdin == "/dev/null"
	assert stdout == str(log)
	assert stderr.startswith("pipe:[")


def test_the_shim_clock_brackets_the_command(cush: Path, broker: FakeBroker) -> None:
	before = time.time()
	assert _run(cush, broker, ["-c", "sleep 0.2"]) == 0
	after = time.time()

	session = broker.wait_for_session()
	assert session.end is not None
	assert before <= session.command_info["t_info"] <= session.end["t_exit"] <= after
	assert session.end["t_exit"] - session.command_info["t_info"] >= 0.2


def test_a_nested_shell_reports_the_outer_cush_among_its_ancestors(
	cush: Path, broker: FakeBroker
) -> None:
	# The trailing true keeps bash from replacing itself with the inner shell monitor through exec.
	assert _run(cush, broker, ["-c", f"{cush} -c true; true"]) == 0

	outer = broker.wait_for_session(0).command_info
	inner = broker.wait_for_session(1).command_info
	ancestry = inner["ancestry"]
	assert inner["ppid"] == ancestry[0]["pid"]
	assert ancestry[0]["pname"] == "bash"
	assert {"pid": outer["pid"], "start_ticks": outer["start_ticks"]} in [
		{"pid": entry["pid"], "start_ticks": entry["start_ticks"]} for entry in ancestry
	]
	assert isinstance(inner["pgid"], int) and isinstance(inner["sid"], int)


def test_the_started_frame_names_the_real_shell_a_nested_shell_runs_under(
	cush: Path, broker: FakeBroker
) -> None:
	before = time.time()
	assert _run(cush, broker, ["-c", f"{cush} -c true; true"]) == 0

	outer = broker.wait_for_session(0)
	inner = broker.wait_for_session(1).command_info
	assert outer.started is not None
	assert outer.started["child_pid"] == inner["ppid"]
	assert outer.started["child_start_ticks"] == inner["ancestry"][0]["start_ticks"]
	assert before <= outer.started["t_spawn"] <= inner["t_info"]


def test_a_subreaper_cush_reports_what_its_command_left_running(cush: Path, tmp_path: Path) -> None:
	with FakeBroker(tmp_path / "reaper.sock", Decision(subreaper=True)).start() as broker:
		started = time.monotonic()
		assert _run(cush, broker, ["-c", "nohup sleep 3 >/dev/null 2>&1 &"]) == 0
		assert time.monotonic() - started < 3

		end = broker.wait_for_session().end
	assert end is not None
	(orphan,) = end["orphans"]
	# Listed right away, so the forked job may still be bash or nohup and not sleep yet.
	assert orphan["pname"] in {"bash", "nohup", "sleep"}
	assert orphan["start_ticks"] > 0
	assert orphan["still_running"] is True


def test_an_orphan_that_exits_soon_is_reported_as_no_longer_running(
	cush: Path, tmp_path: Path
) -> None:
	# Gone by the second look, 100 ms after the command ended, but still reported.
	with FakeBroker(tmp_path / "reaper.sock", Decision(subreaper=True)).start() as broker:
		assert _run(cush, broker, ["-c", "sleep 0.05 >/dev/null 2>&1 &"]) == 0

		end = broker.wait_for_session().end
	assert end is not None
	(orphan,) = end["orphans"]
	assert orphan["still_running"] is False


def test_a_subreaper_cush_reaps_orphans_that_exit(cush: Path, tmp_path: Path) -> None:
	script = (
		"pid=$(sleep 0.1 >/dev/null 2>&1 & echo $!); sleep 0.6; "
		"if kill -0 $pid 2>/dev/null; then echo zombie; else echo reaped; fi"
	)
	with FakeBroker(tmp_path / "reaper.sock", Decision(subreaper=True)).start() as broker:
		assert _run(cush, broker, ["-c", script]) == 0

		session = broker.wait_for_session()
	assert session.stdout == b"reaped\n"


def test_a_subreaper_cush_reaps_orphans_while_output_drains(cush: Path, tmp_path: Path) -> None:
	# The subshell holds stdout open after the command exits, and looks at the orphan within the
	# 200 ms that the shell monitor still reads the pipes.
	script = (
		"pid=$(sleep 0.02 >/dev/null 2>&1 & echo $!); "
		'(sleep 0.1; cut -d" " -f3 /proc/$pid/stat 2>/dev/null || echo gone) & exit 0'
	)
	with FakeBroker(tmp_path / "reaper.sock", Decision(subreaper=True)).start() as broker:
		process = subprocess.run(
			[str(cush), "-c", script],
			stdin=subprocess.DEVNULL,
			capture_output=True,
			env=_env(broker),
			timeout=60,
			check=False,
		)
	assert process.returncode == 0
	assert process.stdout == b"gone\n"


def test_a_background_job_that_holds_the_pipes_does_not_hold_the_shell_monitor(
	cush: Path, broker: FakeBroker
) -> None:
	# As in `make && nohup ./run.sh &`, the job keeps stdout and stderr open after the shell exits.
	# The agent waits for the process, not for the end of its output, as the real shell allows.
	process = subprocess.Popen(
		[str(cush), "-c", "nohup sleep 30 & echo $!"],
		stdin=subprocess.DEVNULL,
		stdout=subprocess.PIPE,
		stderr=subprocess.PIPE,
		env=_env(broker),
	)
	started = time.monotonic()
	session = None
	try:
		assert process.wait(timeout=20) == 0
		assert time.monotonic() - started < 5
		session = broker.wait_for_session()
	finally:
		if session is not None and session.stdout.strip().isdigit():
			os.kill(int(session.stdout), signal.SIGKILL)
		if process.poll() is None:
			process.kill()
		process.communicate(timeout=10)

	assert session.end is not None
	assert session.end["exit_code"] == 0
	assert session.end["held_open"] == ["stdout", "stderr"]


def test_output_a_background_job_writes_later_still_reaches_the_agent(
	cush: Path, broker: FakeBroker
) -> None:
	script = "(sleep 0.5; echo late; echo oops >&2) & echo early; exit 3"
	process = subprocess.run(
		[str(cush), "-c", script],
		stdin=subprocess.DEVNULL,
		capture_output=True,
		env=_env(broker),
		timeout=60,
		check=False,
	)
	assert process.returncode == 3
	assert process.stdout == b"early\nlate\n"
	assert process.stderr == b"oops\n"

	# The record has only what was written while the shell monitor still read the pipes.
	session = broker.wait_for_session()
	assert session.stdout == b"early\n"
	assert session.end is not None
	assert session.end["exit_code"] == 3
	assert session.end["held_open"] == ["stdout", "stderr"]


@pytest.mark.parametrize(
	("script", "status", "exit_code", "signal"),
	[("exit 7", 7, 7, None), ("kill -TERM $$", 128 + 15, None, 15)],
)
def test_a_subreaper_cush_reproduces_the_exit_status(
	cush: Path, tmp_path: Path, script: str, status: int, exit_code: int | None, signal: int | None
) -> None:
	with FakeBroker(tmp_path / "reaper.sock", Decision(subreaper=True)).start() as broker:
		assert _run(cush, broker, ["-c", f"(sleep 0.1 >/dev/null 2>&1 &); {script}"]) == status

		end = broker.wait_for_session().end
	assert end is not None
	assert (end["exit_code"], end["signal"]) == (exit_code, signal)


def test_a_subreaper_cush_forwards_a_signal_to_its_command(cush: Path, tmp_path: Path) -> None:
	with FakeBroker(tmp_path / "reaper.sock", Decision(subreaper=True)).start() as broker:
		env = {
			"PATH": _clean_path(),
			"SHELL_WRAPPER_REAL_SHELL": REAL_SHELL,
			"SHELL_WRAPPER_SOCKET": str(broker.socket_path),
		}
		process = subprocess.Popen(
			[str(cush), "-c", "sleep 5 >/dev/null 2>&1; true"],
			stdin=subprocess.DEVNULL,
			stdout=subprocess.DEVNULL,
			stderr=subprocess.DEVNULL,
			env=env,
		)
		deadline = time.monotonic() + 10
		while not broker.sessions or broker.sessions[0].started is None:
			assert time.monotonic() < deadline
			time.sleep(0.02)
		process.send_signal(signal.SIGTERM)

		assert process.wait(timeout=10) == 128 + 15
		end = broker.wait_for_session().end
	assert end is not None
	assert end["signal"] == 15


def test_a_signal_after_the_command_exits_keeps_its_exit_status(cush: Path, tmp_path: Path) -> None:
	with FakeBroker(tmp_path / "reaper.sock", Decision(subreaper=True)).start() as broker:
		env = {
			"PATH": _clean_path(),
			"SHELL_WRAPPER_REAL_SHELL": REAL_SHELL,
			"SHELL_WRAPPER_SOCKET": str(broker.socket_path),
		}
		# The background job holds stdout, so the shell monitor still reads it for 200 ms after its
		# command exits, and a detached process forwards what the job writes after that.
		process = subprocess.Popen(
			[str(cush), "-c", "(sleep 0.8; echo done) & exit 3"],
			stdin=subprocess.DEVNULL,
			stdout=subprocess.PIPE,
			stderr=subprocess.DEVNULL,
			env=env,
		)
		deadline = time.monotonic() + 10
		while not broker.sessions or broker.sessions[0].started is None:
			assert time.monotonic() < deadline
			time.sleep(0.02)
		time.sleep(0.05)
		process.send_signal(signal.SIGTERM)

		stdout, _ = process.communicate(timeout=10)
		end = broker.wait_for_session().end
	assert process.returncode == 3
	assert stdout == b"done\n"
	assert end is not None
	assert end["exit_code"] == 3


def _ignore_sigchld() -> None:
	signal.signal(signal.SIGCHLD, signal.SIG_IGN)


def test_an_ignored_sigchld_neither_hangs_nor_hides_the_exit_status(
	cush: Path, tmp_path: Path
) -> None:
	script = "grep SigIgn /proc/self/status; sleep 1.5 >/dev/null 2>&1 & exit 5"
	with FakeBroker(tmp_path / "reaper.sock", Decision(subreaper=True)).start() as broker:
		env = {
			"PATH": _clean_path(),
			"SHELL_WRAPPER_REAL_SHELL": REAL_SHELL,
			"SHELL_WRAPPER_SOCKET": str(broker.socket_path),
		}
		started = time.monotonic()
		process = subprocess.run(
			[str(cush), "-c", script],
			stdin=subprocess.DEVNULL,
			capture_output=True,
			env=env,
			preexec_fn=_ignore_sigchld,
			timeout=60,
			check=False,
		)
		assert time.monotonic() - started < 1.2
		end = broker.wait_for_session().end

	assert process.returncode == 5
	assert end is not None
	assert end["exit_code"] == 5
	# The command still inherits the ignored SIGCHLD.
	ignored = int(process.stdout.split()[1], 16)
	assert ignored & 1 << (signal.SIGCHLD - 1)


def test_without_a_subreaper_orphans_are_unknown(cush: Path, broker: FakeBroker) -> None:
	assert _run(cush, broker, ["-c", "nohup sleep 1 >/dev/null 2>&1 &"]) == 0

	end = broker.wait_for_session().end
	assert end is not None
	assert end["orphans"] is None
