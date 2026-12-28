"""Shell monitor installation and broker supervision, without Docker or the Rust binary."""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, Mapping

import pytest

from models import WorkdirSnapshotsInfo
from runtime.agent_runner import TOOL_HOOK_SETTINGS
from runtime.agents import AgentConfig, AgentDefinition, ToolHookFormat
from runtime.monitors.cush import broker as broker_script
from runtime.monitors.cush import monitor as shell_monitor
from runtime.monitors.cush import recorder
from runtime.monitors.cush.recorder import (
	BROKER_SCRIPT,
	CUSH_PATH,
	MAX_SOCKET_PATH_BYTES,
	PROBE_SENTINEL,
	REAL_SHELL_PATH,
	BrokerProcess,
	WorkdirSnapshotTarget,
	install_cush,
	verify_monitoring,
)
from runtime.workspace_capture import write_tracked_files

if sys.version_info >= (3, 11):
	import tomllib
else:  # pragma: no cover
	import tomli as tomllib


class FakeRuntime:
	"""Records what the task runner asked the container to do."""

	path_separator = ":"

	def __init__(self, *, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
		self.commands: list[list[str]] = []
		self.returncode = returncode
		self.stdout = stdout
		self.stderr = stderr
		self.on_run: object | None = None

	def run_process(
		self,
		cmd: list[str],
		*,
		cwd: str | None = None,
		env: Mapping[str, str] | None = None,
		stdin_text: str | None = None,
		timeout: float = 5.0,
	) -> subprocess.CompletedProcess[str]:
		_ = cwd, env, stdin_text, timeout
		self.commands.append(cmd)
		if callable(self.on_run):
			self.on_run()
		return subprocess.CompletedProcess(cmd, self.returncode, self.stdout, self.stderr)


def test_install_cush_preserves_the_real_shell_and_renames_into_place() -> None:
	runtime = FakeRuntime()
	install_cush(runtime)  # type: ignore[arg-type]

	(command,) = runtime.commands
	assert command[:3] == ["sh", "-e", "-c"]
	script = command[3]
	assert CUSH_PATH in script
	assert REAL_SHELL_PATH in script
	# Uses rename(2) so it never writes onto the live binary, which fails with ETXTBSY.
	assert 'mv -f "$target.new" "$target"' in script
	assert 'cp -p "$cush" "$target"' not in script
	# The real shell is captured once, so a reinstall cannot overwrite it with the shell monitor
	# and leave no
	# real shell to go back to.
	assert 'if [ ! -e "$real" ]; then cp -p "$target" "$real"; fi' in script


def test_install_cush_reports_a_missing_cush_rather_than_continuing() -> None:
	runtime = FakeRuntime(returncode=2, stderr="cush is missing from the image")

	with pytest.raises(RuntimeError) as excinfo:
		install_cush(runtime)  # type: ignore[arg-type]

	assert "install cush" in str(excinfo.value)
	# The script's own message reaches the caller, which makes the failure diagnosable without a
	# dedicated exception type.
	assert "cush is missing from the image" in str(excinfo.value)


def test_socket_path_beyond_sun_path_is_rejected_before_binding(tmp_path: Path) -> None:
	# AF_UNIX silently truncates a long path, so it must be caught here.
	broker = BrokerProcess(
		trace_dir=tmp_path / "trace",
		workspace_dir=tmp_path,
		socket_root=tmp_path / ("d" * 120),
	)

	with pytest.raises(RuntimeError) as excinfo:
		broker.start()

	assert f"AF_UNIX allows {MAX_SOCKET_PATH_BYTES}" in str(excinfo.value)
	# A failed start cleans up after itself. The caller need not call stop.
	assert list((tmp_path / ("d" * 120)).iterdir()) == []
	assert broker.socket_dir is None


def test_a_start_that_fails_to_spawn_leaves_nothing_behind(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	# Fails late. The socket is already bound and chmodded when the spawn fails.
	def refuse(*_args: object, **_kwargs: object) -> None:
		raise OSError("fork failed")

	monkeypatch.setattr(recorder.subprocess, "Popen", refuse)
	with tempfile.TemporaryDirectory(prefix="run-test-", dir="/tmp") as socket_root:
		broker = BrokerProcess(
			trace_dir=tmp_path / "trace",
			workspace_dir=tmp_path,
			socket_root=Path(socket_root),
		)

		with pytest.raises(OSError, match="fork failed"):
			broker.start()

		assert list(Path(socket_root).iterdir()) == []
		assert broker.socket_dir is None


class FakeProcess:
	def __init__(self, *, status: int = 0, hangs: bool = False) -> None:
		self.status = status
		self.hangs = hangs
		self.signals: list[int] = []
		self.killed = False
		self.waited = False

	def send_signal(self, signum: int) -> None:
		self.signals.append(signum)

	def kill(self) -> None:
		self.killed = True

	def wait(self, timeout: float | None = None) -> int:
		if self.hangs and not self.killed:
			raise subprocess.TimeoutExpired("broker.py", timeout or 0)
		self.waited = True
		return -9 if self.killed else self.status


def _stopped(tmp_path: Path, process: FakeProcess) -> BrokerProcess:
	broker = BrokerProcess(trace_dir=tmp_path, workspace_dir=tmp_path, socket_root=tmp_path)
	broker._process = process  # type: ignore[assignment]
	broker.stop()
	return broker


def test_stop_terminates_the_broker_and_reaps_it(tmp_path: Path) -> None:
	# SIGTERM, so a snapshotting broker can take its final snapshot on the way out.
	process = FakeProcess()
	broker = _stopped(tmp_path, process)

	assert process.signals == [signal.SIGTERM]
	assert process.waited is True
	assert process.killed is False
	assert broker.stop_error is None


def test_stop_kills_a_broker_that_ignores_sigterm(tmp_path: Path) -> None:
	process = FakeProcess(hangs=True)
	broker = _stopped(tmp_path, process)

	assert process.killed is True
	assert process.waited is True
	assert broker.stop_error is not None and "did not exit" in broker.stop_error


def test_stop_reports_a_failed_final_snapshot(tmp_path: Path) -> None:
	broker = _stopped(tmp_path, FakeProcess(status=3))

	assert broker.stop_error is not None and "final workdir snapshot failed" in broker.stop_error


def test_a_command_that_never_started_is_neither_counted_nor_in_flight(tmp_path: Path) -> None:
	broker = BrokerProcess(trace_dir=tmp_path, workspace_dir=tmp_path, socket_root=tmp_path)
	broker.trace_path.write_text(
		'{"event": "start", "command_id": "1", "child_pid": 10}\n'
		'{"event": "end", "command_id": "1", "end_reason": "broker_shutdown", "child_pid": 10}\n'
		# The agent stopped before this command's child was spawned.
		'{"event": "end", "command_id": "2", "end_reason": "broker_shutdown", "child_pid": null}\n',
		encoding="utf-8",
	)

	assert broker.command_count() == 1
	assert broker.in_flight_count() == 1


def test_verify_probes_as_the_agent_user(tmp_path: Path) -> None:
	# Running the probe as root would pass against a socket the agent cannot open, which is exactly
	# the failure the probe exists to catch.
	broker = BrokerProcess(trace_dir=tmp_path, workspace_dir=tmp_path, socket_root=tmp_path)
	runtime = FakeRuntime(stdout=f"{PROBE_SENTINEL}\n")
	runtime.on_run = lambda: broker.trace_path.write_text('{"command_id": "1"}\n', encoding="utf-8")

	verify_monitoring(runtime, broker)  # type: ignore[arg-type]

	(command,) = runtime.commands
	assert command == [
		"runuser",
		"--user",
		"agent",
		"--",
		"/bin/bash",
		"-c",
		f"echo {PROBE_SENTINEL}",
	]


def test_verify_fails_when_the_cush_never_reaches_the_broker(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setattr(recorder, "_PROBE_RECORD_TIMEOUT_SECONDS", 0.2)
	broker = BrokerProcess(trace_dir=tmp_path, workspace_dir=tmp_path, socket_root=tmp_path)
	# A working shell, but nothing arrives. That means a wrong mount or an unreachable socket.
	runtime = FakeRuntime(stdout=f"{PROBE_SENTINEL}\n")

	with pytest.raises(RuntimeError) as excinfo:
		verify_monitoring(runtime, broker)  # type: ignore[arg-type]

	assert "never reached the command broker" in str(excinfo.value)


def test_verify_fails_when_the_swapped_shell_is_broken(tmp_path: Path) -> None:
	broker = BrokerProcess(trace_dir=tmp_path, workspace_dir=tmp_path, socket_root=tmp_path)
	runtime = FakeRuntime(returncode=127, stderr="bash: cannot execute")

	with pytest.raises(RuntimeError) as excinfo:
		verify_monitoring(runtime, broker)  # type: ignore[arg-type]

	assert "did not behave like a shell" in str(excinfo.value)


def test_command_count_is_zero_before_the_broker_writes_anything(tmp_path: Path) -> None:
	broker = BrokerProcess(trace_dir=tmp_path, workspace_dir=tmp_path, socket_root=tmp_path)
	assert broker.command_count() == 0


def test_the_shell_monitor_ships_from_the_monitors_package() -> None:
	# The runner starts the broker from the installed package, and the agent image builds the shell
	# monitor
	# from the crate beside it.
	root = Path(__file__).resolve().parents[2]
	monitor_dir = root / "src" / "runtime" / "monitors" / "cush"
	pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
	package_data = pyproject["tool"]["setuptools"]["package-data"]["runtime"]
	assert BROKER_SCRIPT.resolve() == monitor_dir / "broker.py"
	assert BROKER_SCRIPT.is_file() and "monitors/cush/broker.py" in package_data
	assert (monitor_dir / "__init__.py").is_file()
	assert (monitor_dir / "bin" / "Cargo.toml").is_file()
	assert (monitor_dir / "bin" / "src" / "main.rs").is_file()
	dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
	builder = dockerfile.split(" AS cush-builder", 1)[1].split("\nFROM ", 1)[0]
	assert "COPY src/runtime/monitors/cush/bin ./" in builder
	assert not (root / "src" / "runtime" / "monitoring.py").exists()


def _records_section(name: str) -> str:
	root = Path(__file__).resolve().parents[2]
	records = (root / "docs" / "architecture" / "records.md").read_text(encoding="utf-8")
	sections = {part.split("\n", 1)[0]: part for part in records.split("\n## ")}
	return sections.get(name, "")


def test_every_command_trace_field_is_documented() -> None:
	# Readers of the command trace rely on docs/architecture/records.md.
	source = Path(broker_script.__file__).read_text(encoding="utf-8")
	fields = set(broker_script.START_FIELDS) | set(re.findall(r'record\["([a-z_]+)"\]', source))
	fields |= {"event", "shim_clock", "monitor_errors", "timing", "file_snapshot"}
	commands = _records_section("commands.jsonl")

	assert {"orphans", "child_pid", "monitors", "return_code"} <= fields
	assert not [field for field in sorted(fields) if f"`{field}`" not in commands]

	snapshots = _records_section("workdir_snapshots.jsonl")
	hook_fields = ("tool_use_id", "tool_name", "session_id", "agent_id", "agent_type")
	keys = ("seq", "kind", "snapshot", "ok", "error", "requested_at", "taken_at", "duration_ms")
	assert not [key for key in (*keys, *hook_fields) if f"`{key}`" not in snapshots]
	meta = _records_section("trace_meta.json")
	assert "`run_token`" in meta and "`start_events`" in meta


def _probe(tmp_path: Path, tracked: bool) -> tuple[broker_script.FileSnapshot, Path]:
	"""A probe of a workspace holding src/main.c, listed in tracked_files.json if tracked."""
	workspace = tmp_path / "workspace"
	(workspace / "src").mkdir(parents=True)
	source = workspace / "src" / "main.c"
	source.write_text("int main(void) { return 0; }\n", encoding="utf-8")
	tracked_files = write_tracked_files(workspace, tmp_path) if tracked else None
	return broker_script.FileSnapshot(workspace, tracked_files), source


def _run(
	probe: broker_script.FileSnapshot, path: Path, change: Callable[[Path], None]
) -> dict[str, object]:
	"""The probe's record of one command that runs change on path."""
	ctx = broker_script.CommandContext({}, str(path.parent), "run")
	probe.before_command(ctx)
	change(path)
	result = probe.after_command(ctx)
	assert result is not None and "skipped" not in result
	return result


def _hard_link(path: Path) -> None:
	# SCons links sources into build/ this way.
	build = path.parent.parent / "build"
	build.mkdir()
	os.link(path, build / path.name)


def _rewrite(path: Path) -> None:
	path.write_text(path.read_text(encoding="utf-8") + "// edited\n", encoding="utf-8")


def _replace(path: Path) -> None:
	fresh = path.with_name(path.name + ".new")
	fresh.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
	os.replace(fresh, path)


def _disguised_rewrite(path: Path) -> None:
	"""Changes the content at the same size and sets the old mtime back, as touch -r does."""
	before = path.stat()
	# Past the kernel's coarse clock tick, so ctime is sure to move.
	time.sleep(0.02)
	path.write_bytes(path.read_bytes().swapcase())
	os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
	after = path.stat()
	assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)


@pytest.mark.parametrize("tracked", [True, False])
def test_a_hard_link_to_a_file_is_not_a_modification(tmp_path: Path, tracked: bool) -> None:
	probe, source = _probe(tmp_path, tracked)
	# Hashed by an earlier command, so the ctime change is checked against the content.
	_run(probe, source, _rewrite)
	time.sleep(0.02)
	result = _run(probe, source, _hard_link)
	assert result["modified"] == []
	created = result["created_untracked"] if tracked else result["created"]
	assert created == ["build/main.c"]


@pytest.mark.parametrize("tracked", [True, False])
@pytest.mark.parametrize(
	("change", "field"),
	[
		(_rewrite, "modified"),
		(_replace, "modified"),
		(lambda path: path.chmod(0o755), "mode_changed"),
	],
	ids=["rewrite", "replace", "chmod"],
)
def test_content_replacement_and_mode_changes_are_listed(
	tmp_path: Path, tracked: bool, change: Callable[[Path], None], field: str
) -> None:
	probe, source = _probe(tmp_path, tracked)
	result = _run(probe, source, change)
	assert result[field] == ["src/main.c"]
	assert result["modified" if field == "mode_changed" else "mode_changed"] == []


def test_a_disguised_rewrite_of_a_tracked_file_is_a_modification(tmp_path: Path) -> None:
	# The baseline is the checksum in tracked_files.json.
	probe, source = _probe(tmp_path, tracked=True)
	assert _run(probe, source, _disguised_rewrite)["modified"] == ["src/main.c"]


@pytest.mark.parametrize("tracked", [True, False])
def test_a_disguised_rewrite_of_an_untracked_file_seen_before_is_a_modification(
	tmp_path: Path, tracked: bool
) -> None:
	probe, _source = _probe(tmp_path, tracked)
	notes = tmp_path / "workspace" / "notes.txt"
	notes.write_text("first draft\n", encoding="utf-8")
	field = "modified_untracked" if tracked else "modified"

	# Never hashed, so there is nothing to compare with, and this one goes unreported.
	assert _run(probe, notes, _disguised_rewrite)[field] == []
	assert _run(probe, notes, _disguised_rewrite)[field] == ["notes.txt"]
	assert _run(probe, notes, _rewrite)[field] == ["notes.txt"]
	assert _run(probe, notes, _disguised_rewrite)[field] == ["notes.txt"]


class _FakeBroker:
	"""Stands in for BrokerProcess, logging what the shell monitor asks of it."""

	def __init__(self, *, trace_dir: Path, socket_root: Path, **kwargs: object) -> None:
		self.trace_dir = trace_dir
		self.trace_path = trace_dir / "commands.jsonl"
		self.socket_dir: Path | None = None
		self.socket_root = socket_root
		self.workdir_snapshots = kwargs["workdir_snapshots"]
		self.stop_error: str | None = None
		self.failed_snapshots = 0
		self.stop_raises = False
		self.calls: list[str] = []

	def start(self) -> None:
		self.calls.append("start")
		self.socket_dir = self.socket_root / "mon-x"

	def request_workdir_snapshot(self, kind: str) -> None:
		self.calls.append(f"snapshot:{kind}")

	def stop(self) -> None:
		self.calls.append("stop")
		if self.stop_raises:
			raise OSError("socket directory is busy")

	def command_count(self) -> int:
		return 3

	def in_flight_count(self) -> int:
		return 1

	def workdir_snapshots_info(self) -> WorkdirSnapshotsInfo | None:
		if self.workdir_snapshots is None:
			return None
		return WorkdirSnapshotsInfo(
			index_path=str(self.trace_dir / "workdir_snapshots.jsonl"),
			snapshot_dir="/snapshots",
			failed_count=self.failed_snapshots,
		)


def _shell_monitor(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, snapshots: bool = False
) -> tuple[shell_monitor.ShellMonitor, FakeRuntime]:
	runtime = FakeRuntime()
	monkeypatch.setattr(shell_monitor, "BrokerProcess", _FakeBroker)
	monkeypatch.setattr(shell_monitor, "install_cush", lambda _r: runtime.commands.append(["cush"]))
	monkeypatch.setattr(
		shell_monitor, "verify_monitoring", lambda _r, _b: runtime.commands.append(["probe"])
	)
	monitor = shell_monitor.ShellMonitor(
		trace_dir=tmp_path / "trace" / "t0ken",
		workspace=tmp_path / "workspace",
		socket_root=tmp_path / "sockets",
		workdir_snapshots=(
			WorkdirSnapshotTarget(subvolume=tmp_path, snapshot_dir=tmp_path / "snapshots")
			if snapshots
			else None
		),
		agent=AgentDefinition(
			name="claude",
			directory=tmp_path,
			config=AgentConfig(tool_hooks=ToolHookFormat.CLAUDE_CODE),
		),
		tool_hooks_dir=tmp_path / "tool-hooks",
	)
	return monitor, runtime


def test_the_shell_monitor_binds_the_broker_then_swaps_and_probes_the_shell(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monitor, runtime = _shell_monitor(tmp_path, monkeypatch)
	broker = monitor.broker

	setup = monitor.prepare()
	# Bound before the container exists. Cupola's own shells bypass the shell monitor.
	assert broker.calls == ["start"]
	assert setup.socket_mount == (tmp_path / "sockets" / "mon-x", "/run/cmd")
	assert setup.shell_path == REAL_SHELL_PATH
	assert setup.tool_hooks_mount is None and setup.tool_hook_settings is None
	monitor.start(runtime)
	monitor.verify(runtime)
	assert runtime.commands == [["cush"], ["probe"]]

	assert monitor.stop() == []
	monitor.abort()
	assert broker.calls == ["start", "stop"]
	info = monitor.report(None)
	assert info is not None and info.run_token == "t0ken"
	assert (info.command_count, info.in_flight_at_stop) == (3, 1)
	assert info.trace_path == str(tmp_path / "trace" / "t0ken" / "commands.jsonl")
	assert monitor.trace_path == broker.trace_path


def test_the_shell_monitor_installs_the_snapshot_hook_and_takes_snapshot_zero(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monitor, runtime = _shell_monitor(tmp_path, monkeypatch, snapshots=True)

	setup = monitor.prepare()
	assert setup.tool_hooks_mount == (tmp_path / "tool-hooks", "/run/agent-hooks")
	assert setup.tool_hook_settings == f"/run/agent-hooks/{TOOL_HOOK_SETTINGS}"
	assert "/run/cmd/command.sock" in (tmp_path / "tool-hooks" / TOOL_HOOK_SETTINGS).read_text()
	monitor.start(runtime)
	monitor.verify(runtime)
	# Snapshot 0, after the probe proved the broker reachable.
	assert runtime.commands == [["cush"], ["probe"]]
	assert monitor.broker.calls == ["start", "snapshot:initial"]

	# A failed snapshot becomes the run's error.
	monitor.broker.stop_error = "the final workdir snapshot failed; see the broker log"
	monitor.broker.failed_snapshots = 2
	errors = monitor.stop()
	assert errors[0] == "the final workdir snapshot failed; see the broker log"
	assert errors[1].startswith("2 workdir snapshot(s) failed; see ")
	info = monitor.report(None)
	assert info is not None and info.workdir_snapshots is not None


def test_the_shell_monitor_warns_when_the_broker_fails_to_stop_after_the_agent(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monitor, _runtime = _shell_monitor(tmp_path, monkeypatch)
	monitor.prepare()
	monitor.broker.stop_raises = True

	assert monitor.stop() == []
	assert monitor.report(None) is not None


def test_an_aborted_run_stops_the_broker_once_and_raises_its_failure(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monitor, _runtime = _shell_monitor(tmp_path, monkeypatch)
	monitor.prepare()
	monitor.broker.stop_raises = True

	with pytest.raises(OSError, match="busy"):
		monitor.abort()
	monitor.abort()
	assert monitor.stop() == []

	assert monitor.broker.calls == ["start", "stop"]
	assert monitor.report(None) is None


def test_the_runtime_doc_names_the_broker_s_snapshot_frame_numbers() -> None:
	# docs/architecture/runtime.md shows the messages the snapshot hook exchanges.
	doc = (Path(__file__).resolve().parents[2] / "docs/architecture/runtime.md").read_text(
		encoding="utf-8"
	)

	assert f"frame {recorder.WORKDIR_SNAPSHOT_FRAME} WORKDIR_SNAPSHOT " in doc
	assert f"frame {recorder.WORKDIR_SNAPSHOT_DONE_FRAME} WORKDIR_SNAPSHOT_DONE " in doc
