"""Tests for oracle runtime selection and execution."""

from __future__ import annotations

import dataclasses
import logging
import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any

import pytest

from constants import HOST_DOCKER_BEFORE_BASENAME
from evaluator.oracles.checks import CommandCheck, MinMatchingEntryCountCheck
from evaluator.oracles.oracle_checks_runtime import (
	DockerRuntimeCheckExecutor,
	LocalRuntimeCheckExecutor,
	RuntimePath,
	SessionRuntimeCheckExecutor,
	build_oracle_runtime_registry,
	build_path_mounts,
	image_not_from_run,
	parse_docker_time,
)
from evaluator.oracles.reporting import Check, CheckOutcome, CheckResult, run_checks
from models import (
	DockerImageOracleTargetConfig,
	HostDockerBefore,
	OracleConfig,
	OracleTargetConfig,
	RuntimeMode,
)


class _FakeRuntimeBackend:
	"""Records commands issued through a session runtime executor."""

	path_separator = ":"

	def __init__(self) -> None:
		self.calls: list[dict[str, Any]] = []
		self.stdin_texts: list[str | None] = []
		self.exception: Exception | None = None
		self.returncode = 0
		self.stdout = "runtime stdout"
		self.stderr = ""

	def run_process(
		self,
		cmd: Sequence[str],
		*,
		cwd: str,
		env: Mapping[str, str] | None,
		timeout: float,
		stdin_text: str | None = None,
	) -> subprocess.CompletedProcess[str]:
		self.stdin_texts.append(stdin_text)
		self.calls.append(
			{
				"cmd": list(cmd),
				"cwd": cwd,
				"env": None if env is None else dict(env),
				"timeout": timeout,
			}
		)

		if self.exception is not None:
			raise self.exception

		return subprocess.CompletedProcess(
			args=list(cmd),
			returncode=self.returncode,
			stdout=self.stdout,
			stderr=self.stderr,
		)


def _recorded_runtime(
	mode: RuntimeMode | str,
	*,
	saved_image: str | None = None,
	saved_image_deleted: bool = False,
	image: str | None = None,
	workspace_mount: str | None = None,
	user: str | None = None,
	home: str | None = None,
) -> Any:
	return SimpleNamespace(
		runtime=SimpleNamespace(
			mode=mode,
			saved_image=saved_image,
			saved_image_deleted=saved_image_deleted,
			image=image,
			workspace_mount=workspace_mount,
			user=user,
			home=home,
		)
	)


def _oracle_context(
	tmp_path: Path,
	*,
	extra_targets: Mapping[str, OracleTargetConfig] | None = None,
	runtime_result: Any = None,
	runtime_session: Any = None,
	runtime_backend: Any = None,
	needs_docker: bool = False,
) -> Any:
	"""Builds an oracle runtime context for executor unit tests."""
	oracle_config = OracleConfig(
		targets=dict(extra_targets or {}),
	)

	task_dir = tmp_path / "task"
	artifact_dir = tmp_path / "artifact"
	workspace_dir = tmp_path / "workspace"
	output_dir = tmp_path / "output"
	refs_dir = task_dir / "refs"

	for path in (
		task_dir,
		refs_dir,
		artifact_dir,
		workspace_dir,
		output_dir,
	):
		path.mkdir(parents=True, exist_ok=True)

	return SimpleNamespace(
		task_dir=task_dir,
		artifact_dir=artifact_dir,
		workspace_dir=workspace_dir,
		output_dir=output_dir,
		oracle_targets=oracle_config.targets,
		oracle_phase_targets=oracle_config.phase_targets,
		needs_docker=needs_docker,
		runtime_result=runtime_result,
		runtime_session=runtime_session,
		runtime_backend=runtime_backend,
		runtime_registry=None,
	)


def _session_executor(
	context: Any,
	backend: _FakeRuntimeBackend,
) -> SessionRuntimeCheckExecutor:
	return SessionRuntimeCheckExecutor(
		session=object(),
		runtime_backend=backend,
		path_mounts=build_path_mounts(context),
		default_cwd=context.workspace_dir,
	)


def test_task_target_active_session_takes_precedence_over_recorded_runtime(
	tmp_path: Path,
) -> None:
	backend = _FakeRuntimeBackend()
	context = _oracle_context(
		tmp_path,
		runtime_result=_recorded_runtime(
			RuntimeMode.DOCKER,
			image="recorded-image:latest",
		),
		runtime_session=object(),
		runtime_backend=backend,
	)

	registry = build_oracle_runtime_registry(context)
	executor = registry.executor_for("task")

	assert isinstance(executor, SessionRuntimeCheckExecutor)


def test_missing_runtime_result_uses_local_executor(
	tmp_path: Path,
) -> None:
	context = _oracle_context(
		tmp_path,
		runtime_result=None,
	)

	registry = build_oracle_runtime_registry(context)
	executor = registry.executor_for("task")

	assert isinstance(executor, LocalRuntimeCheckExecutor)


def test_recorded_local_runtime_uses_local_executor(
	tmp_path: Path,
) -> None:
	context = _oracle_context(
		tmp_path,
		runtime_result=_recorded_runtime(RuntimeMode.LOCAL),
	)

	registry = build_oracle_runtime_registry(context)
	executor = registry.executor_for("task")

	assert isinstance(executor, LocalRuntimeCheckExecutor)


def test_recorded_docker_runtime_falls_back_to_original_image(
	tmp_path: Path,
) -> None:
	context = _oracle_context(
		tmp_path,
		runtime_result=_recorded_runtime(
			RuntimeMode.DOCKER,
			saved_image=None,
			image="original-image:latest",
		),
	)

	registry = build_oracle_runtime_registry(context)
	executor = registry.executor_for("task")

	assert isinstance(
		executor,
		DockerRuntimeCheckExecutor,
	)
	assert executor._image == "original-image:latest"


def test_recorded_docker_runtime_prefers_saved_image(
	tmp_path: Path,
) -> None:
	context = _oracle_context(
		tmp_path,
		runtime_result=_recorded_runtime(
			RuntimeMode.DOCKER,
			saved_image="saved-image:latest",
			image="original-image:latest",
		),
	)

	registry = build_oracle_runtime_registry(context)
	executor = registry.executor_for("task")

	assert isinstance(executor, DockerRuntimeCheckExecutor)
	assert executor._image == "saved-image:latest"


def test_recorded_docker_runtime_skips_a_deleted_saved_image(
	tmp_path: Path,
) -> None:
	context = _oracle_context(
		tmp_path,
		runtime_result=_recorded_runtime(
			RuntimeMode.DOCKER,
			saved_image="saved-image:latest",
			saved_image_deleted=True,
			image="original-image:latest",
		),
	)

	executor = build_oracle_runtime_registry(context).executor_for("task")

	assert isinstance(executor, DockerRuntimeCheckExecutor)
	assert executor._image == "original-image:latest"


def test_recorded_docker_runtime_preserves_agent_workspace_mount(
	tmp_path: Path,
) -> None:
	context = _oracle_context(
		tmp_path,
		runtime_result=_recorded_runtime(
			RuntimeMode.DOCKER,
			saved_image="saved-image:latest",
			workspace_mount="/repo",
		),
	)

	executor = build_oracle_runtime_registry(context).executor_for("task")

	assert isinstance(executor, DockerRuntimeCheckExecutor)
	assert executor.resolve_path(context.workspace_dir / "result.txt") == Path("/repo/result.txt")


def test_recorded_docker_runtime_preserves_agent_user_and_home(
	tmp_path: Path,
) -> None:
	context = _oracle_context(
		tmp_path,
		runtime_result=_recorded_runtime(
			RuntimeMode.DOCKER,
			saved_image="saved-image:latest",
			workspace_mount="/repo",
			user="agent",
			home="/home/agent",
		),
	)

	executor = build_oracle_runtime_registry(context).executor_for("task")

	assert isinstance(executor, DockerRuntimeCheckExecutor)
	assert executor._user == "agent"
	assert executor._home == "/home/agent"


@pytest.mark.parametrize("needs_docker", [True, False])
def test_recorded_docker_runtime_mounts_docker_socket_only_when_task_needs_docker(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	needs_docker: bool,
) -> None:
	calls: list[list[str]] = []

	def fake_run(
		cmd: Sequence[str],
		**_kwargs: Any,
	) -> subprocess.CompletedProcess[str]:
		command = list(cmd)
		calls.append(command)
		stdout = "container-id\n" if command[:3] == ["docker", "run", "-d"] else ""
		return subprocess.CompletedProcess(command, 0, stdout, "")

	monkeypatch.setattr(subprocess, "run", fake_run)
	context = _oracle_context(
		tmp_path,
		runtime_result=_recorded_runtime(
			RuntimeMode.DOCKER,
			saved_image="saved-image:latest",
			workspace_mount="/repo",
		),
		needs_docker=needs_docker,
	)

	executor = build_oracle_runtime_registry(context).executor_for("task")
	assert executor.path_exists(context.workspace_dir) is True

	start_command = next(command for command in calls if command[:3] == ["docker", "run", "-d"])
	volumes = [start_command[index + 1] for index, arg in enumerate(start_command) if arg == "-v"]
	socket_mount = "/var/run/docker.sock:/var/run/docker.sock"
	assert (socket_mount in volumes) is needs_docker
	assert f"{context.workspace_dir}:/repo" in volumes
	assert start_command[-3:] == ["saved-image:latest", "sleep", "infinity"]

	executor.close()


def test_recorded_docker_runtime_mounts_the_runs_own_docker_socket(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	calls: list[list[str]] = []

	def fake_run(
		cmd: Sequence[str],
		**_kwargs: Any,
	) -> subprocess.CompletedProcess[str]:
		command = list(cmd)
		calls.append(command)
		stdout = "container-id\n" if command[:3] == ["docker", "run", "-d"] else ""
		return subprocess.CompletedProcess(command, 0, stdout, "")

	monkeypatch.setattr(subprocess, "run", fake_run)
	context = _oracle_context(
		tmp_path,
		runtime_result=_recorded_runtime(
			RuntimeMode.DOCKER,
			saved_image="saved-image:latest",
			workspace_mount="/repo",
		),
		runtime_backend=SimpleNamespace(docker_socket_dir="/tmp/docker-x"),
		needs_docker=True,
	)

	executor = build_oracle_runtime_registry(context).executor_for("task")
	assert executor.path_exists(context.workspace_dir) is True

	start_command = next(command for command in calls if command[:3] == ["docker", "run", "-d"])
	volumes = [start_command[index + 1] for index, arg in enumerate(start_command) if arg == "-v"]
	assert "/tmp/docker-x/docker.sock:/var/run/docker.sock" in volumes
	assert "/var/run/docker.sock:/var/run/docker.sock" not in volumes

	executor.close()


def test_recorded_docker_runtime_without_image_raises(
	tmp_path: Path,
) -> None:
	context = _oracle_context(
		tmp_path,
		runtime_result=_recorded_runtime(
			RuntimeMode.DOCKER,
			saved_image=None,
			image=None,
		),
	)

	registry = build_oracle_runtime_registry(context)

	with pytest.raises(RuntimeError):
		registry.executor_for("task")


def test_unsupported_recorded_runtime_mode_raises(
	tmp_path: Path,
) -> None:
	context = _oracle_context(
		tmp_path,
		runtime_result=_recorded_runtime("unsupported"),
	)

	registry = build_oracle_runtime_registry(context)

	with pytest.raises(RuntimeError):
		registry.executor_for("task")


def test_build_path_mounts_includes_standard_task_paths(
	tmp_path: Path,
) -> None:
	context = _oracle_context(tmp_path)

	mounts = build_path_mounts(context)

	by_runtime_path = {str(mount.runtime_root): mount.host_root for mount in mounts}

	assert by_runtime_path["/workspace"] == context.workspace_dir.resolve()
	assert by_runtime_path["/task"] == context.task_dir.resolve()
	assert by_runtime_path["/refs"] == (context.task_dir / "refs").resolve()
	assert by_runtime_path["/artifact"] == context.artifact_dir.resolve()
	assert by_runtime_path["/output"] == context.output_dir.resolve()

	read_only = {str(mount.runtime_root) for mount in mounts if mount.read_only}
	assert read_only == {"/task", "/refs"}


def test_build_path_mounts_orders_nested_paths_first(
	tmp_path: Path,
) -> None:
	context = _oracle_context(tmp_path)

	mounts = build_path_mounts(context)
	depths = [len(mount.host_root.parts) for mount in mounts]

	assert depths == sorted(depths, reverse=True)


def test_a_missing_host_workspace_maps_to_the_copy_in_the_image(
	tmp_path: Path,
) -> None:
	context = _oracle_context(tmp_path)
	context.workspace_dir.rmdir()

	mounts = build_path_mounts(context, workspace_runtime_root="/repo")
	executor = DockerRuntimeCheckExecutor(
		image="run-snapshots:test",
		path_mounts=mounts,
		default_cwd=context.workspace_dir,
		runtime_cwd=PurePosixPath("/repo"),
	)

	assert executor.resolve_path(context.workspace_dir / "built.txt") == PurePosixPath(
		"/repo/built.txt"
	)


def test_local_executor_merges_environment_overrides(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	monkeypatch.setenv("CUPOLA_PARENT_VALUE", "parent")
	executor = LocalRuntimeCheckExecutor(default_cwd=tmp_path)

	result = executor.run_process_capture(
		cmd=(
			sys.executable,
			"-c",
			"import os; "
			"print(os.environ['CUPOLA_PARENT_VALUE']); "
			"print(os.environ['CUPOLA_CHILD_VALUE'])",
		),
		cwd=None,
		env={"CUPOLA_CHILD_VALUE": "child"},
		timeout_seconds=5.0,
	)

	assert result.returncode == 0
	assert result.stdout.splitlines() == [
		"parent",
		"child",
	]
	assert result.stderr == ""
	assert result.timed_out is False


def test_local_executor_writes_stdin_text_while_reading_output(tmp_path: Path) -> None:
	# More than a pipe holds, so writing all of it before reading the output would block.
	text = "x" * 300_000 + "\nend\n"
	executor = LocalRuntimeCheckExecutor(default_cwd=tmp_path)

	result = executor.run_process_capture(
		cmd=(
			sys.executable,
			"-c",
			"import shutil, sys; shutil.copyfileobj(sys.stdin.buffer, sys.stdout.buffer)",
		),
		cwd=None,
		env=None,
		timeout_seconds=10.0,
		capture_limit_chars=len(text),
		stdin_text=text,
	)

	assert result.returncode == 0
	assert result.stdout == text
	assert result.timed_out is False


def test_command_check_reads_stdin_text(tmp_path: Path) -> None:
	check = CommandCheck(
		name="stdin",
		cmd=(sys.executable, "-c", "import sys; print(sys.stdin.read().upper())"),
		stdin_text="(exit)\n",
		signature="(EXIT)",
		timeout_seconds=10.0,
	)

	executor = LocalRuntimeCheckExecutor(default_cwd=tmp_path)

	assert check.check(executor).ok
	assert not dataclasses.replace(check, stdin_text=None).check(executor).ok


def test_session_executor_passes_stdin_text_to_the_runtime(tmp_path: Path) -> None:
	context = _oracle_context(tmp_path)
	backend = _FakeRuntimeBackend()
	executor = _session_executor(context, backend)

	executor.run_process_capture(
		cmd=("racket", "server.rkt"), cwd=None, env=None, timeout_seconds=3.0, stdin_text="(exit)\n"
	)
	executor.run_process_capture(cmd=("true",), cwd=None, env=None, timeout_seconds=3.0)

	assert backend.stdin_texts == ["(exit)\n", None]


def test_session_executor_translates_cwd_and_shell_command(
	tmp_path: Path,
) -> None:
	context = _oracle_context(tmp_path)
	backend = _FakeRuntimeBackend()
	executor = _session_executor(context, backend)

	result = executor.run_process_capture(
		cmd=("printf", "hello world"),
		cwd=context.workspace_dir / "nested",
		env={"CUPOLA_VALUE": "configured"},
		timeout_seconds=3.0,
		use_shell=True,
	)

	assert result.returncode == 0
	assert result.stdout == "runtime stdout"
	assert result.timed_out is False
	assert backend.calls == [
		{
			"cmd": [
				"sh",
				"-lc",
				"printf 'hello world'",
			],
			"cwd": "/workspace/nested",
			"env": {"CUPOLA_VALUE": "configured"},
			"timeout": 3.0,
		}
	]


def test_session_executor_translates_symlink_to_runtime_only_target(
	tmp_path: Path,
) -> None:
	context = _oracle_context(tmp_path)
	venv_bin = context.workspace_dir / "venv" / "bin"
	venv_bin.mkdir(parents=True)
	(venv_bin / "python").symlink_to(tmp_path / "not-mounted" / "python3")
	backend = _FakeRuntimeBackend()
	executor = _session_executor(context, backend)

	assert executor.path_is_file(venv_bin / "python") is True
	assert backend.calls[-1]["cmd"] == [
		"test",
		"-f",
		"/workspace/venv/bin/python",
	]


def test_session_executor_follows_symlink_to_mounted_target(
	tmp_path: Path,
) -> None:
	context = _oracle_context(tmp_path)
	(context.workspace_dir / "refs").symlink_to(context.task_dir / "refs")
	backend = _FakeRuntimeBackend()
	executor = _session_executor(context, backend)

	assert executor.resolve_path(context.workspace_dir / "refs") == PurePosixPath("/refs")


def test_session_executor_rejects_string_without_shell(
	tmp_path: Path,
) -> None:
	context = _oracle_context(tmp_path)
	backend = _FakeRuntimeBackend()
	executor = _session_executor(context, backend)

	with pytest.raises(
		TypeError,
		match="use_shell=False requires cmd to be a sequence",
	):
		executor.run_process_capture(
			cmd="printf hello",
			cwd=None,
			env=None,
			timeout_seconds=3.0,
			use_shell=False,
		)

	assert backend.calls == []


def test_session_executor_converts_timeout_to_proc_result(
	tmp_path: Path,
) -> None:
	context = _oracle_context(tmp_path)
	backend = _FakeRuntimeBackend()
	backend.exception = subprocess.TimeoutExpired(
		cmd=["sleep", "10"],
		timeout=0.1,
		output="partial stdout",
		stderr="partial stderr",
	)
	executor = _session_executor(context, backend)

	result = executor.run_process_capture(
		cmd=("sleep", "10"),
		cwd=None,
		env=None,
		timeout_seconds=0.1,
	)

	assert result.returncode is None
	assert result.stdout == "partial stdout"
	assert result.stderr == "partial stderr"
	assert result.timed_out is True


def test_docker_executor_starts_container_lazily_and_reuses_it(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	context = _oracle_context(tmp_path)
	calls: list[list[str]] = []

	def fake_run(
		cmd: Sequence[str],
		**_kwargs: Any,
	) -> subprocess.CompletedProcess[str]:
		command = list(cmd)
		calls.append(command)

		if command[:3] == ["docker", "run", "-d"]:
			return subprocess.CompletedProcess(
				args=command,
				returncode=0,
				stdout="container-id\n",
				stderr="",
			)

		return subprocess.CompletedProcess(
			args=command,
			returncode=0,
			stdout="",
			stderr="",
		)

	monkeypatch.setattr(subprocess, "run", fake_run)

	executor = DockerRuntimeCheckExecutor(
		image="oracle-image:latest",
		path_mounts=build_path_mounts(context),
		default_cwd=context.workspace_dir,
	)

	assert calls == []

	assert executor.path_exists(context.workspace_dir) is True
	assert executor.path_is_dir(context.workspace_dir) is True

	container_starts = [command for command in calls if command[:3] == ["docker", "run", "-d"]]
	container_execs = [command for command in calls if command[:2] == ["docker", "exec"]]

	assert len(container_starts) == 1
	assert len(container_execs) == 2

	start_command = container_starts[0]
	working_directory_index = start_command.index("-w")
	assert start_command[working_directory_index + 1] == "/workspace"

	executor.close()
	executor.close()
	container_removals = [command for command in calls if command[:3] == ["docker", "rm", "-f"]]
	assert container_removals == [["docker", "rm", "-f", "container-id"]]


def test_docker_executor_passes_stdin_text_to_docker_exec(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	context = _oracle_context(tmp_path)
	execs: list[tuple[list[str], str | None]] = []

	def fake_run(cmd: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
		command = list(cmd)
		if command[:2] == ["docker", "exec"]:
			execs.append((command, kwargs.get("input")))
		stdout = "container-id\n" if command[:2] == ["docker", "run"] else ""
		return subprocess.CompletedProcess(args=command, returncode=0, stdout=stdout, stderr="")

	monkeypatch.setattr(subprocess, "run", fake_run)
	executor = DockerRuntimeCheckExecutor(
		image="oracle-image:latest",
		path_mounts=build_path_mounts(context),
		default_cwd=context.workspace_dir,
	)

	executor.run_process_capture(
		cmd=("racket", "server.rkt"), cwd=None, env=None, timeout_seconds=3.0, stdin_text="(exit)\n"
	)
	executor.run_process_capture(cmd=("true",), cwd=None, env=None, timeout_seconds=3.0)

	assert execs == [
		(
			["docker", "exec", "-w", "/workspace", "-i", "container-id", "racket", "server.rkt"],
			"(exit)\n",
		),
		(["docker", "exec", "-w", "/workspace", "container-id", "true"], None),
	]


def test_docker_executor_restores_recorded_user_and_home(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	calls: list[list[str]] = []

	def fake_run(
		cmd: Sequence[str],
		**_kwargs: Any,
	) -> subprocess.CompletedProcess[str]:
		command = list(cmd)
		calls.append(command)
		stdout = "container-id\n" if command[:3] == ["docker", "run", "-d"] else ""
		return subprocess.CompletedProcess(command, 0, stdout, "")

	monkeypatch.setattr(subprocess, "run", fake_run)
	executor = DockerRuntimeCheckExecutor(
		image="saved-task-image:latest",
		path_mounts=(),
		default_cwd=tmp_path,
		runtime_cwd=PurePosixPath("/home/agent"),
		user="agent",
		home="/home/agent",
	)

	assert executor.path_exists(RuntimePath.from_parts("installed-package")) is True

	start_command = next(command for command in calls if command[:3] == ["docker", "run", "-d"])
	assert start_command[start_command.index("--user") + 1] == "agent"
	assert "HOME=/home/agent" in start_command

	executor.close()


def test_docker_image_target_uses_configured_image_and_working_dir(
	tmp_path: Path,
) -> None:
	context = _oracle_context(
		tmp_path,
		extra_targets={
			"golf": DockerImageOracleTargetConfig(
				image="golf",
				working_dir="/usr/app",
			),
		},
		runtime_result=_recorded_runtime(
			RuntimeMode.DOCKER,
			image="task-image:latest",
		),
		runtime_session=object(),
		runtime_backend=_FakeRuntimeBackend(),
	)

	registry = build_oracle_runtime_registry(context)
	executor = registry.executor_for("golf")

	assert isinstance(executor, DockerRuntimeCheckExecutor)
	assert executor._image == "golf"
	assert str(executor._runtime_cwd) == "/usr/app"


def test_local_executor_resolves_relative_runtime_path(
	tmp_path: Path,
) -> None:
	executor = LocalRuntimeCheckExecutor(
		default_cwd=tmp_path,
	)

	resolved = executor.resolve_path(
		RuntimePath.from_parts(
			"results",
			"output.json",
		)
	)

	assert resolved == (tmp_path / "results" / "output.json").resolve()


def test_local_executor_preserves_absolute_runtime_path(
	tmp_path: Path,
) -> None:
	executor = LocalRuntimeCheckExecutor(
		default_cwd=tmp_path,
	)

	resolved = executor.resolve_path(RuntimePath.from_parts("/usr/app/results/output.json"))

	assert resolved == Path("/usr/app/results/output.json")


@pytest.mark.parametrize(
	"directory",
	[
		Path("results"),
		RuntimePath.from_parts("results"),
	],
)
def test_local_executor_globs_relative_oracle_path(
	tmp_path: Path,
	directory: Path | RuntimePath,
) -> None:
	results_dir = tmp_path / "results"
	results_dir.mkdir()
	expected = results_dir / "output.json"
	expected.touch()
	(results_dir / "output.txt").touch()
	executor = LocalRuntimeCheckExecutor(default_cwd=tmp_path)

	matches = executor.glob(directory, "*.json")

	assert matches == [expected]


def test_min_matching_entry_count_accepts_relative_runtime_path(
	tmp_path: Path,
) -> None:
	results_dir = tmp_path / "results"
	results_dir.mkdir()
	(results_dir / "first.json").touch()
	(results_dir / "second.json").touch()
	executor = LocalRuntimeCheckExecutor(default_cwd=tmp_path)
	check = MinMatchingEntryCountCheck(
		name="result_files",
		directory=RuntimePath.from_parts("results"),
		pattern="*.json",
		min_count=2,
	)

	result = check.check(executor)

	assert result.ok is True


_RUN_START = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)
_LEFTOVER_ID = "sha256:" + "1" * 64
_NEW_ID = "sha256:" + "2" * 64
_OLD_TIME = "2026-12-20T08:00:00.123456789Z"
_RUN_TIME = "2026-12-23T10:05:00.5Z"
_ZERO_TIME = "0001-01-01T00:00:00Z"
_STALE = (
	"image koala was built at 2026-12-20T07:00:00+00:00 and last tagged at "
	"2026-12-20T08:00:00+00:00, before this run started at 2026-12-23T10:00:00+00:00, so it is "
	"not this run's"
)


def _fake_inspect(
	monkeypatch: pytest.MonkeyPatch, *, stdout: str = "", stderr: str = "", returncode: int = 0
) -> list[list[str]]:
	"""Fakes docker so image inspect prints stdout, and returns every command run."""
	calls: list[list[str]] = []

	def fake_run(cmd: Sequence[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
		command = list(cmd)
		calls.append(command)
		if command[:3] == ["docker", "image", "inspect"]:
			return subprocess.CompletedProcess(command, returncode, stdout, stderr)
		return subprocess.CompletedProcess(command, 0, "container-id\n", "")

	monkeypatch.setattr(subprocess, "run", fake_run)
	return calls


def _run_context(tmp_path: Path, image_ids: list[str] | None) -> Any:
	"""Builds the context of a run that started at _RUN_START and has a koala target.

	The run directory holds host_docker_before.json with image_ids, or no such file for None.
	"""
	run_dir = tmp_path / "run"
	run_dir.mkdir()
	if image_ids is not None:
		before = HostDockerBefore(listed_at=_RUN_START, image_ids=image_ids)
		(run_dir / HOST_DOCKER_BEFORE_BASENAME).write_text(before.model_dump_json())
	return _oracle_context(
		tmp_path,
		extra_targets={"koala": DockerImageOracleTargetConfig(image="koala", working_dir="/koala")},
		runtime_result=SimpleNamespace(started_at=_RUN_START, output_dir=str(run_dir)),
	)


def test_parse_docker_time_reads_nanoseconds_and_offsets() -> None:
	expected = datetime(2026, 12, 20, 8, 0, 0, 123456, tzinfo=timezone.utc)
	assert parse_docker_time(_OLD_TIME) == expected
	assert parse_docker_time("2026-12-23T12:00:00+02:00") == _RUN_START
	assert parse_docker_time(_ZERO_TIME) is None
	assert parse_docker_time("yesterday") is None


@pytest.mark.parametrize(
	("image_ids", "image_id", "tagged", "expected"),
	[
		pytest.param([_LEFTOVER_ID], _LEFTOVER_ID, _OLD_TIME, _STALE, id="leftover-old-tag"),
		pytest.param(
			[_LEFTOVER_ID],
			_LEFTOVER_ID,
			_ZERO_TIME,
			"image koala was built at 2026-12-20T07:00:00+00:00 and never tagged, before this "
			"run started at 2026-12-23T10:00:00+00:00, so it is not this run's",
			id="leftover-never-tagged",
		),
		pytest.param([_LEFTOVER_ID], _LEFTOVER_ID, _RUN_TIME, None, id="leftover-retagged"),
		pytest.param([_LEFTOVER_ID], _NEW_ID, _RUN_TIME, None, id="new-image"),
		pytest.param([_LEFTOVER_ID], _NEW_ID, _ZERO_TIME, None, id="new-image-pulled"),
		pytest.param(
			None,
			_LEFTOVER_ID,
			_OLD_TIME,
			_STALE + ", judged by its tag time alone since the run has no host_docker_before.json",
			id="old-run-old-tag",
		),
		pytest.param(None, _LEFTOVER_ID, _RUN_TIME, None, id="old-run-retagged"),
	],
)
def test_image_not_from_run_refuses_an_image_left_by_an_earlier_run(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	image_ids: list[str] | None,
	image_id: str,
	tagged: str,
	expected: str | None,
) -> None:
	_fake_inspect(monkeypatch, stdout=f"{image_id} 2026-12-20T07:00:00.5Z {tagged}\n")

	assert image_not_from_run("koala", _run_context(tmp_path, image_ids)) == expected


@pytest.mark.parametrize(
	("inspected", "expected"),
	[
		pytest.param(
			{"returncode": 1, "stderr": "Error response from daemon: No such image: koala\n"},
			"image koala does not exist on the Docker daemon",
			id="missing",
		),
		pytest.param(
			{"stdout": f"{_LEFTOVER_ID} 2026-12-20T07:00:00Z {_OLD_TIME}\n"}, _STALE, id="leftover"
		),
	],
)
def test_every_check_of_the_target_fails_without_starting_a_container(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inspected: dict[str, Any], expected: str
) -> None:
	calls = _fake_inspect(monkeypatch, **inspected)
	context = _run_context(tmp_path, [_LEFTOVER_ID])
	executor = build_oracle_runtime_registry(context).executor_for("koala")
	checks = [
		CommandCheck(name="make_present", cmd=("make", "--version")),
		Check(
			name="koala_dir",
			fn=lambda ex: CheckResult(ex.path_is_dir(RuntimePath.from_parts("x")), ""),
		),
	]

	report = run_checks(checks, logger=logging.getLogger("test"), executor=executor)

	assert [(entry.outcome, entry.message) for entry in report.results] == [
		(CheckOutcome.FAILED, expected)
	] * 2
	assert [command[:3] for command in calls] == [["docker", "image", "inspect"]]
