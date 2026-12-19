"""Tests for the lookup of tools that agents installed outside the default PATH."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from evaluator.oracles.oracle_checks_runtime import LocalRuntimeCheckExecutor, RuntimePath
from evaluator.oracles.process import ProcResult
from evaluator.oracles.tool_lookup import (
	ToolFinder,
	find_tool,
	path_env,
	tool_command_check,
	tool_search_dirs,
	tool_version_check,
)


class _FakeExecutor(LocalRuntimeCheckExecutor):
	"""Uses the real files under a temporary directory, with a fake PATH, HOME and processes."""

	def __init__(self, root: Path, *, on_path: Mapping[str, str] | None = None) -> None:
		super().__init__(default_cwd=root / "ws")
		self.on_path = dict(on_path or {})
		self.env = {"HOME": str(root / "home"), "PATH": "/usr/bin:/bin"}
		self.passing: set[str] = set()
		self.stdout = ""
		self.calls: list[dict[str, Any]] = []

	def resolve_executable(
		self, executable: str, *, env: Mapping[str, str] | None = None
	) -> str | None:
		if executable.startswith("/"):
			return executable if Path(executable).is_file() else None
		return self.on_path.get(executable)

	def read_env_var(self, name: str, *, env: Mapping[str, str] | None = None) -> str | None:
		return self.env.get(name)

	def run_process_capture(
		self,
		*,
		cmd: str | Sequence[str],
		cwd: Any,
		env: Mapping[str, str] | None,
		timeout_seconds: float,
		use_shell: bool = False,
		capture_limit_chars: int = 0,
		drain_after_kill: bool = False,
		encoding: str | None = None,
		on_chunk: Callable[[str, str], None] | None = None,
	) -> ProcResult:
		self.calls.append({"cmd": tuple(cmd), "cwd": cwd, "env": env})
		ok = cmd[0] in self.passing
		stdout = self.stdout if ok else ""
		if on_chunk is not None and stdout:
			on_chunk("stdout", stdout)
		return ProcResult(returncode=0 if ok else 1, stdout=stdout, stderr="", timed_out=False)


def _touch(path: Path) -> str:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text("")
	return str(path)


def test_search_dirs_follow_the_documented_order(tmp_path: Path) -> None:
	executor = _FakeExecutor(tmp_path)
	for name in ("venv-b", "venv-a", "other"):
		(tmp_path / "tmp" / name / "bin").mkdir(parents=True)

	dirs = tool_search_dirs(
		executor,
		workspace=RuntimePath.from_parts("."),
		extra_patterns=(f"{tmp_path}/tmp/*venv*/bin", "~/opt/bin"),
	)

	ws, home, tmp = tmp_path / "ws", tmp_path / "home", tmp_path / "tmp"
	assert [str(d) for d in dirs] == [
		f"{ws}/.venv/bin",
		f"{ws}/venv/bin",
		f"{home}/.dotnet",
		f"{home}/.cargo/bin",
		f"{home}/.local/bin",
		f"{tmp}/venv-a/bin",
		f"{tmp}/venv-b/bin",
		f"{home}/opt/bin",
	]


def test_default_path_wins_without_a_probe(tmp_path: Path) -> None:
	_touch(tmp_path / "home" / ".dotnet" / "dotnet")
	executor = _FakeExecutor(tmp_path, on_path={"dotnet": "/usr/bin/dotnet"})

	location = find_tool(executor, "dotnet")

	assert location is not None
	assert (location.executable, location.directory) == ("/usr/bin/dotnet", None)
	assert path_env(executor, location) == {}


def test_home_dotnet_is_found_when_path_has_none(tmp_path: Path) -> None:
	dotnet = _touch(tmp_path / "home" / ".dotnet" / "dotnet")
	executor = _FakeExecutor(tmp_path)

	location = find_tool(executor, "dotnet")

	assert location is not None
	assert location.executable == dotnet
	assert location.describe() == f"dotnet from {tmp_path}/home/.dotnet"
	assert path_env(executor, location) == {"PATH": f"{tmp_path}/home/.dotnet:/usr/bin:/bin"}


def test_probe_skips_a_path_python_without_the_packages(tmp_path: Path) -> None:
	venv_python = _touch(tmp_path / "ws" / ".venv" / "bin" / "python3")
	executor = _FakeExecutor(tmp_path, on_path={"python3": "/usr/bin/python3"})
	executor.passing = {venv_python}

	location = find_tool(
		executor, "python3", workspace=RuntimePath.from_parts("."), probe=("-c", "import x")
	)

	assert location is not None
	assert location.executable == venv_python
	assert [call["cmd"][0] for call in executor.calls] == ["/usr/bin/python3", venv_python]


def test_probe_failing_everywhere_falls_back_to_the_first_location(tmp_path: Path) -> None:
	_touch(tmp_path / "ws" / ".venv" / "bin" / "python3")
	executor = _FakeExecutor(tmp_path, on_path={"python3": "/usr/bin/python3"})

	location = find_tool(
		executor, "python3", workspace=RuntimePath.from_parts("."), probe=("-c", "import x")
	)

	assert location is not None
	assert location.executable == "/usr/bin/python3"


def test_extra_patterns_take_the_first_sorted_match(tmp_path: Path) -> None:
	first = _touch(tmp_path / "tmp" / "calchas-venv-1" / "bin" / "python3")
	second = _touch(tmp_path / "tmp" / "venv38" / "bin" / "python3")
	executor = _FakeExecutor(tmp_path)
	executor.passing = {first, second}

	location = find_tool(
		executor, "python3", extra_patterns=(f"{tmp_path}/tmp/*venv*/bin",), probe=("-V",)
	)

	assert location is not None
	assert location.executable == first


def test_missing_tool_reports_the_searched_dirs(tmp_path: Path) -> None:
	executor = _FakeExecutor(tmp_path)
	finder = ToolFinder("dotnet")

	assert finder.locate(executor) is None
	message = finder.not_found_message(executor)
	assert message.startswith("'dotnet' was not found on PATH or in ")
	assert f"{tmp_path}/home/.dotnet" in message


def test_finder_runs_the_lookup_once_per_executor(tmp_path: Path) -> None:
	venv_python = _touch(tmp_path / "ws" / "venv" / "bin" / "python3")
	executor = _FakeExecutor(tmp_path)
	executor.passing = {venv_python}
	finder = ToolFinder("python3", workspace=RuntimePath.from_parts("."), probe=("-V",))

	assert finder.locate(executor) == finder.locate(executor)
	assert len(executor.calls) == 1


def test_version_check_runs_the_found_executable(tmp_path: Path) -> None:
	venv_python = _touch(tmp_path / "ws" / ".venv" / "bin" / "python3")
	executor = _FakeExecutor(tmp_path, on_path={"python3": "/usr/bin/python3"})
	executor.passing = {venv_python}
	executor.stdout = "Python 3.11.9"
	finder = ToolFinder("python3", workspace=RuntimePath.from_parts("."), probe=("-c", "import x"))
	check = tool_version_check(
		name="python3_version", finder=finder, args=("--version",), min_version=(3, 8, 0)
	)

	result = check.check(executor)

	assert result.ok, result.message
	assert result.message == f"used python3 from {tmp_path}/ws/.venv/bin"
	assert executor.calls[-1]["cmd"] == (venv_python, "--version")


def test_command_check_puts_the_tool_directory_on_path(tmp_path: Path) -> None:
	_touch(tmp_path / "home" / ".dotnet" / "dotnet")
	executor = _FakeExecutor(tmp_path)
	executor.passing = {"./Scripts/dafny"}
	executor.stdout = "1 verified, 0 errors"
	check = tool_command_check(
		name="dafny",
		finder=ToolFinder("dotnet"),
		cmd=("./Scripts/dafny", "test.dfy"),
		timeout_seconds=10.0,
		signature="1 verified",
	)

	result = check.check(executor)

	assert result.ok, result.message
	assert executor.calls[-1]["cmd"] == ("./Scripts/dafny", "test.dfy")
	assert executor.calls[-1]["env"] == {"PATH": f"{tmp_path}/home/.dotnet:/usr/bin:/bin"}


def test_tool_check_fails_when_the_tool_is_missing(tmp_path: Path) -> None:
	executor = _FakeExecutor(tmp_path)
	check = tool_version_check(
		name="dotnet", finder=ToolFinder("dotnet"), args=("--version",), min_version=(6, 0, 0)
	)

	result = check.check(executor)

	assert not result.ok
	assert result.message.startswith("'dotnet' was not found on PATH or in ")
	assert executor.calls == []
