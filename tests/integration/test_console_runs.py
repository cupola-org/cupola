"""A task run typed in the console keeps going after the console quits, with the real CLI.

The runs use the mock task in local mode and an agent that waits for a file, so no container starts
and no credentials are read.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import subprocess
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path

import pytest
from textual.pilot import Pilot

import console
from trace_viewer import run_alive

_FIXTURE = Path(__file__).parent / "mock-task" / "fixture"
Script = Callable[[console.CupolaConsole, Pilot[int]], Awaitable[None]]


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
	"""Copies the mock task's project with an agent that runs until tmp_path/finish appears.

	Every process left whose command line names tmp_path is killed at the end.
	"""
	project = tmp_path / "project"
	shutil.copytree(_FIXTURE, project)
	agent = project / "agents" / "waiting_agent"
	agent.mkdir(parents=True)
	(agent / "agent.toml").write_text('description = "test agent"\nrequires = ["bash"]\n')
	(agent / "agent.sh").write_text(
		f'echo "agent started"\nwhile [ ! -e {tmp_path}/finish ]; do sleep 0.1; done\n'
	)
	# No user configuration moves the runs out of the project.
	monkeypatch.setenv("HOME", str(tmp_path / "home"))
	monkeypatch.setenv("CUPOLA_EPHEMERAL_WORKSPACE_ROOT", str(tmp_path / "workspaces"))
	monkeypatch.chdir(project)
	yield project
	for pid in _processes_naming(tmp_path):
		os.kill(pid, signal.SIGKILL)


def _processes_naming(text: Path) -> list[int]:
	found = []
	for cmdline in Path("/proc").glob("[0-9]*/cmdline"):
		try:
			if str(text).encode() in cmdline.read_bytes():
				found.append(int(cmdline.parent.name))
		except OSError:
			pass
	return found


def _drive(project: Path, script: Script) -> None:
	async def run() -> None:
		app = console.CupolaConsole(project.parent / "session", project / "task-runs")
		async with app.run_test(size=(200, 40)) as pilot:
			await script(app, pilot)

	asyncio.run(run())


def _timeline(app: console.CupolaConsole) -> str:
	return "\n".join(line.text.rstrip() for line in app.query_one(console.RichLog).lines)


async def _until(pilot: Pilot[int], done: Callable[[], bool], seconds: float = 60) -> None:
	for _ in range(int(seconds / 0.1)):
		if done():
			return
		await pilot.pause(0.1)
	raise AssertionError("timed out")


def _start_and_quit(project: Path) -> tuple[subprocess.Popen[bytes], Path]:
	"""Types a task run in a console, waits for the agent, and quits the console."""
	started: list[subprocess.Popen[bytes]] = []

	async def script(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
		command = "task run mock_apt_task --agent waiting_agent --model m --allow-unsafe-local"
		app.query_one(console.CommandLine).load_text(command)
		await pilot.press("enter")
		started.extend(app.running)
		await _until(pilot, lambda: "agent started" in _timeline(app))
		assert app.status().startswith("mock_apt_task · waiting_agent · running")
		await pilot.press("ctrl+q")
		assert not app.is_running

	_drive(project, script)
	(run,) = (project / "task-runs" / "mock_apt_task").glob("20*")
	return started[0], run


def test_a_run_finishes_after_the_console_quits_and_a_new_console_follows_it(
	project: Path,
) -> None:
	process, run = _start_and_quit(project)
	try:
		assert process.poll() is None and run_alive(run) is True

		async def script(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
			await _until(pilot, lambda: app.run_dir == run)
			await _until(pilot, lambda: f"Output: {run}" in _timeline(app))
			(project.parent / "finish").touch()
			await _until(pilot, lambda: "Task status: success" in _timeline(app))
			await _until(pilot, lambda: "success after" in app.status())

		_drive(project, script)
		assert process.wait(timeout=60) == 0
		result = json.loads((run / "task_result.json").read_text())
		assert result["status"] == "success"
		assert "Oracle score: 4" in (run / "console_output.log").read_text()
		assert _processes_naming(project.parent) == []
	finally:
		process.kill()
		process.wait()


def test_stop_in_a_new_console_stops_the_run_and_its_agent(project: Path) -> None:
	process, run = _start_and_quit(project)
	try:

		async def script(app: console.CupolaConsole, pilot: Pilot[int]) -> None:
			await _until(pilot, lambda: app.run_dir == run)
			assert _processes_naming(project.parent), "the agent is not running"
			app.query_one(console.CommandLine).load_text("stop")
			await pilot.press("enter")
			await _until(pilot, lambda: run_alive(run) is False)
			await _until(pilot, lambda: "Interrupted" in _timeline(app))
			assert app.status().endswith("ended without a result")

		_drive(project, script)
		assert process.wait(timeout=60) == 130
		assert not (run / "task_result.json").exists()
		# The agent, its pipeline and its workspace process are gone with the run.
		deadline = time.monotonic() + 10
		while _processes_naming(project.parent) and time.monotonic() < deadline:
			time.sleep(0.1)
		assert _processes_naming(project.parent) == []
	finally:
		process.kill()
		process.wait()
