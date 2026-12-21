"""Tests for the lookup of tools that agents installed outside the default PATH."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from evaluator.oracles import tool_lookup
from evaluator.oracles.oracle_checks_runtime import (
	LocalRuntimeCheckExecutor,
	OraclePath,
	RuntimePath,
)
from evaluator.oracles.process import ProcResult
from evaluator.oracles.tool_lookup import (
	ToolFinder,
	find_tool,
	path_env,
	python_probe,
	tool_command_check,
	tool_search_dirs,
	tool_version_check,
)


@pytest.fixture(autouse=True)
def _private_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	"""Searches tmp_path/tmp and tmp_path/home instead of the real /tmp and /home."""
	monkeypatch.setattr(tool_lookup, "_TMP", PurePosixPath(tmp_path / "tmp"))
	monkeypatch.setattr(
		tool_lookup, "_SEARCH_ROOTS", (str(tmp_path / "tmp"), str(tmp_path / "home"))
	)


class _FakeExecutor(LocalRuntimeCheckExecutor):
	"""Uses the real files under a temporary directory, with a fake PATH, HOME and processes."""

	def __init__(self, root: Path, *, on_path: Mapping[str, str] | None = None) -> None:
		super().__init__(default_cwd=root / "ws")
		self.root = root
		self.on_path = dict(on_path or {})
		self.env = {"HOME": str(root / "home"), "PATH": "/usr/bin:/bin"}
		self.passing: set[str] = set()
		self.stdout = ""
		# Probe output per executable, printed whether the probe passes or not.
		self.outputs: dict[str, str] = {}
		self.calls: list[dict[str, Any]] = []
		# Runtime paths that count as files without existing, such as /usr/local/dotnet/dotnet.
		self.extra_files: set[str] = set()
		# The filesystem searches, which run for real since their roots lie under root.
		self.searches: list[tuple[str, ...]] = []

	def path_is_file(self, path: OraclePath) -> bool:
		# Only files under root are real, so tools installed on the test machine never count.
		return str(path) in self.extra_files or (
			self._under_root(path) and super().path_is_file(path)
		)

	def _under_root(self, path: OraclePath) -> bool:
		return Path(str(path)).is_relative_to(self.root)

	def resolve_executable(
		self, executable: str, *, env: Mapping[str, str] | None = None
	) -> str | None:
		if executable.startswith("/"):
			real = self._under_root(executable) and Path(executable).is_file()
			return executable if real or executable in self.extra_files else None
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
		if tuple(cmd[:2]) == ("sh", "-c"):
			self.searches.append(tuple(cmd))
			roots = cmd[cmd.index("-P") + 1 : cmd.index("-maxdepth")]
			assert all(self._under_root(root) for root in roots), roots
			done = subprocess.run(list(cmd), check=False, capture_output=True, text=True)
			return ProcResult(
				returncode=done.returncode, stdout=done.stdout, stderr="", timed_out=False
			)
		self.calls.append({"cmd": tuple(cmd), "cwd": cwd, "env": env})
		ok = cmd[0] in self.passing
		stdout = self.outputs.get(cmd[0], self.stdout if ok else "")
		if on_chunk is not None and stdout:
			on_chunk("stdout", stdout)
		return ProcResult(returncode=0 if ok else 1, stdout=stdout, stderr="", timed_out=False)


def _touch(path: Path) -> str:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text("")
	return str(path)


def _touch_executable(path: Path) -> str:
	_touch(path)
	path.chmod(0o755)
	return str(path)


def test_search_dirs_follow_the_documented_order(tmp_path: Path) -> None:
	executor = _FakeExecutor(tmp_path)
	ws, home, tmp = tmp_path / "ws", tmp_path / "home", tmp_path / "tmp"
	venvs = (ws / ".venv", ws / ".venv-ppipe", ws / "b-env", ws / "src" / "env", home / "gaia")
	nested = (home / ".cache" / "env", tmp / "calchas.qpvD1H" / ".venv", tmp / "a" / "b" / "c")
	for venv in (*venvs, *nested, tmp / "nbenv", tmp / "z-env"):
		_touch(venv / "pyvenv.cfg")
	(ws / "src" / "bin").mkdir(parents=True)
	(tmp / "not-a-venv" / "bin").mkdir(parents=True)
	for name in ("tools-b", "tools-a"):
		(tmp_path / "extra" / name / "bin").mkdir(parents=True)

	dirs = tool_search_dirs(
		executor,
		workspace=RuntimePath.from_parts("."),
		extra_patterns=(f"{tmp_path}/extra/tools-*/bin", "~/opt/bin"),
	)

	assert [str(d) for d in dirs] == [
		f"{ws}/.venv/bin",
		f"{ws}/venv/bin",
		f"{ws}/.venv-ppipe/bin",
		f"{ws}/b-env/bin",
		f"{home}/.dotnet",
		f"{home}/.cargo/bin",
		f"{home}/.local/bin",
		"/usr/local/dotnet",
		"/usr/share/dotnet",
		"/usr/local/share/dotnet",
		"/opt/dotnet",
		f"{home}/gaia/bin",
		f"{home}/.cache/env/bin",
		f"{tmp}/nbenv/bin",
		f"{tmp}/z-env/bin",
		f"{tmp}/calchas.qpvD1H/.venv/bin",
		f"{tmp_path}/extra/tools-a/bin",
		f"{tmp_path}/extra/tools-b/bin",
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
	first = _touch(tmp_path / "extra" / "tools-1" / "bin" / "tool")
	second = _touch(tmp_path / "extra" / "tools-2" / "bin" / "tool")
	executor = _FakeExecutor(tmp_path)
	executor.passing = {first, second}

	location = find_tool(
		executor, "tool", extra_patterns=(f"{tmp_path}/extra/tools-*/bin",), probe=("-V",)
	)

	assert location is not None
	assert location.executable == first


def test_venvs_are_found_by_pyvenv_cfg_in_workspace_home_then_tmp(tmp_path: Path) -> None:
	pythons = [
		_touch(tmp_path / "ws" / "env311" / "bin" / "python3"),
		_touch(tmp_path / "home" / "calchas-venv" / "bin" / "python3"),
		_touch(tmp_path / "tmp" / "venv38" / "bin" / "python3"),
	]
	for python in pythons:
		_touch(Path(python).parent.parent / "pyvenv.cfg")
	_touch(tmp_path / "tmp" / "aaa" / "bin" / "python3")
	executor = _FakeExecutor(tmp_path, on_path={"python3": "/usr/bin/python3"})
	workspace = RuntimePath.from_parts(".")

	found = []
	for python in reversed(pythons):
		executor.passing = {python}
		location = find_tool(executor, "python3", workspace=workspace, probe=("-V",))
		assert location is not None
		found.append(location.executable)
		executor.calls.clear()
	executor.passing = set(pythons)
	location = find_tool(executor, "python3", workspace=workspace, probe=("-V",))

	assert found == list(reversed(pythons))
	assert location is not None
	assert location.executable == pythons[0]
	assert [call["cmd"][0] for call in executor.calls] == ["/usr/bin/python3", pythons[0]]


def test_dotnet_is_found_in_a_system_directory(tmp_path: Path) -> None:
	executor = _FakeExecutor(tmp_path)
	executor.extra_files = {"/usr/local/dotnet/dotnet", "/opt/dotnet/dotnet"}

	location = find_tool(executor, "dotnet")

	assert location is not None
	assert (location.executable, location.directory) == (
		"/usr/local/dotnet/dotnet",
		"/usr/local/dotnet",
	)


class _OptExecutor(_FakeExecutor):
	"""Shows a venv under /opt to every glob and records the glob roots."""

	def __init__(self, root: Path) -> None:
		super().__init__(root)
		self.env["HOME"] = "/opt/artevalbench"
		self.extra_files = {"/opt/artevalbench/.venv/bin/python3"}
		self.glob_roots: list[str] = []

	def glob(self, path: OraclePath, pattern: str) -> list[Path]:
		self.glob_roots.append(str(self.resolve_path(path)))
		if pattern.endswith("pyvenv.cfg"):
			return [Path("/opt/artevalbench/.venv/pyvenv.cfg")]
		return [Path("/opt/artevalbench/.venv/bin")]


def test_a_venv_under_opt_is_never_found(tmp_path: Path) -> None:
	executor = _OptExecutor(tmp_path)
	patterns = ("/opt/*/.venv/bin", "/*/*/.venv/bin", "~/*/bin")

	location = find_tool(
		executor, "python3", workspace=RuntimePath.from_parts("."), extra_patterns=patterns
	)
	dirs = tool_search_dirs(executor, extra_patterns=patterns)

	assert location is None
	assert not any(root == "/opt" or root.startswith("/opt/") for root in executor.glob_roots)
	assert "/opt/artevalbench/.venv/bin" not in [str(d) for d in dirs]


@pytest.mark.parametrize(
	("modules", "min_version", "max_version", "passes"),
	[
		(("json",), None, None, True),
		(("no_such_module_xyz",), None, None, False),
		(("json",), sys.version_info[:2], sys.version_info[:2], True),
		(("json",), (sys.version_info[0], sys.version_info[1] + 1), None, False),
		((), None, (sys.version_info[0], sys.version_info[1] - 1), False),
	],
)
def test_python_probe_checks_imports_and_version(
	modules: tuple[str, ...],
	min_version: tuple[int, int] | None,
	max_version: tuple[int, int] | None,
	passes: bool,
) -> None:
	probe = python_probe(modules, min_version=min_version, max_version=max_version)

	result = subprocess.run([sys.executable, *probe], check=False, capture_output=True)

	assert (result.returncode == 0) == passes


def _probe_output(modules: Sequence[str], missing: Sequence[str]) -> str:
	"""Returns what python_probe prints for this Python when exactly missing fail to import."""
	probe = python_probe(modules, min_version=(3, 6))
	# A None entry in sys.modules makes the import fail, a stub module makes it succeed.
	stub = "import sys, types\n" + "".join(
		f"sys.modules[{name!r}] = {None if name in missing else f'types.ModuleType({name!r})'}\n"
		for name in modules
	)
	result = subprocess.run(
		[sys.executable, "-B", "-c", stub + probe[-1]], check=False, capture_output=True, text=True
	)
	assert (result.returncode == 0) == (not missing)
	return result.stdout


def test_python_probe_reports_every_missing_module() -> None:
	probe = python_probe(("json", "no_such_module_xyz", "no_such_module_abc"), max_version=(3, 0))

	result = subprocess.run([sys.executable, *probe], check=False, capture_output=True, text=True)
	report = tool_lookup._ProbeReport.parse(result.stdout)

	assert result.returncode == 1
	assert report is not None
	assert report.missing == ("no_such_module_xyz", "no_such_module_abc")
	assert report.lacks() == (
		f"is Python {sys.version_info[0]}.{sys.version_info[1]} and lacks no_such_module_xyz, "
		"no_such_module_abc"
	)
	assert report.requirement("python3") == (
		"no python3 is Python 3.0 or older and imports all of json, no_such_module_xyz, "
		"no_such_module_abc"
	)


def test_probe_fallback_names_the_closest_location(tmp_path: Path) -> None:
	modules = ("numpy", "pandas", "sklearn", "matplotlib")
	venv_python = _touch(tmp_path / "ws" / ".venv" / "bin" / "python3")
	executor = _FakeExecutor(tmp_path, on_path={"python3": "/usr/local/bin/python3"})
	executor.outputs = {
		"/usr/local/bin/python3": _probe_output(modules, modules),
		venv_python: _probe_output(modules, ("matplotlib",)),
	}
	finder = ToolFinder(
		"python3",
		workspace=RuntimePath.from_parts("."),
		probe=python_probe(modules, min_version=(3, 6)),
	)
	check = tool_command_check(
		name="dep_numpy_importable",
		finder=finder,
		cmd=("python3", "-B", "-c", "import numpy"),
		timeout_seconds=10.0,
	)

	result = check.check(executor)

	assert not result.ok
	assert executor.calls[-1]["cmd"][0] == "/usr/local/bin/python3"
	assert result.message.endswith(
		"(used python3 from PATH at /usr/local/bin/python3, the first one found, since no python3 "
		"is Python 3.6 or newer and imports all of numpy, pandas, sklearn, matplotlib; closest was "
		f"{venv_python}, which lacks matplotlib)"
	)


def test_probe_fallback_without_a_report_names_the_tried_locations(tmp_path: Path) -> None:
	venv_python = _touch(tmp_path / "ws" / ".venv" / "bin" / "python3")
	executor = _FakeExecutor(tmp_path, on_path={"python3": "/usr/bin/python3"})

	location = find_tool(executor, "python3", workspace=RuntimePath.from_parts("."), probe=("-V",))

	assert location is not None
	assert location.executable == "/usr/bin/python3"
	assert (
		location.fallback_reason
		== f"no python3 passed the probe, tried /usr/bin/python3, {venv_python}"
	)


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
	assert result.message == (
		f"python3 version 3.11.9 satisfies >= 3.8.0 (used python3 from {tmp_path}/ws/.venv/bin)"
	)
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


def _dotnet_finder() -> ToolFinder:
	return ToolFinder("dotnet", probe=("--version",), probe_min_version=(6, 0, 0))


def test_search_finds_a_tool_that_the_ordered_lookup_misses(tmp_path: Path) -> None:
	dotnet = _touch_executable(tmp_path / "tmp" / "kondo-dotnet" / "dotnet")
	executor = _FakeExecutor(tmp_path)
	executor.passing = {dotnet}
	executor.stdout = "6.0.428"
	check = tool_version_check(
		name="dotnet", finder=_dotnet_finder(), args=("--version",), min_version=(6, 0, 0)
	)

	result = check.check(executor)

	assert result.ok, result.message
	assert result.message == (
		f"dotnet version 6.0.428 satisfies >= 6.0.0 (used dotnet found at {dotnet} by a filesystem "
		"search, not on PATH)"
	)
	assert executor.calls[-1]["cmd"] == (dotnet, "--version")
	assert len(executor.searches) == 1


def test_command_check_puts_a_searched_tool_directory_on_path(tmp_path: Path) -> None:
	dotnet = _touch_executable(tmp_path / "tmp" / "kondo-dotnet" / "dotnet")
	executor = _FakeExecutor(tmp_path)
	executor.passing = {dotnet, "./Scripts/dafny"}
	executor.outputs = {dotnet: "6.0.428", "./Scripts/dafny": "1 verified, 0 errors"}
	check = tool_command_check(
		name="dafny",
		finder=_dotnet_finder(),
		cmd=("./Scripts/dafny", "test.dfy"),
		timeout_seconds=10.0,
		signature="1 verified",
	)

	result = check.check(executor)

	assert result.ok, result.message
	assert executor.calls[-1]["env"] == {"PATH": f"{tmp_path}/tmp/kondo-dotnet:/usr/bin:/bin"}


def test_search_is_skipped_when_the_ordered_lookup_finds_the_tool(tmp_path: Path) -> None:
	home_dotnet = _touch_executable(tmp_path / "home" / ".dotnet" / "dotnet")
	_touch_executable(tmp_path / "tmp" / "kondo-dotnet" / "dotnet")
	executor = _FakeExecutor(tmp_path)
	executor.passing = {home_dotnet}
	executor.stdout = "6.0.428"

	location = find_tool(executor, "dotnet", probe=("--version",), probe_min_version=(6, 0, 0))

	assert location is not None
	assert (location.executable, location.searched) == (home_dotnet, False)
	assert executor.searches == []


def test_search_skips_a_candidate_that_fails_the_probe(tmp_path: Path) -> None:
	old = _touch_executable(tmp_path / "tmp" / "a-dotnet" / "dotnet")
	new = _touch_executable(tmp_path / "tmp" / "b-dotnet" / "dotnet")
	executor = _FakeExecutor(tmp_path)
	executor.passing = {old, new}
	executor.outputs = {old: "5.0.408", new: "6.0.428"}

	location = find_tool(executor, "dotnet", probe=("--version",), probe_min_version=(6, 0, 0))

	assert location is not None
	assert (location.executable, location.directory) == (new, f"{tmp_path}/tmp/b-dotnet")
	assert [call["cmd"][0] for call in executor.calls] == [old, new]


def test_search_never_enters_opt_and_skips_cupola_locally(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setattr(
		tool_lookup, "_SEARCH_ROOTS", ("/opt", "/opt/x", "/proc/1", str(tmp_path / "tmp"))
	)
	executor = _FakeExecutor(tmp_path)

	location = find_tool(executor, "dotnet", workspace=RuntimePath.from_parts("/opt/cupola"))

	assert location is None
	(cmd,) = executor.searches
	assert cmd[cmd.index("-P") + 1 : cmd.index("-maxdepth")] == (str(tmp_path / "tmp"),)
	pruned = {cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-path"}
	assert {"/opt", "/proc", "/sys", "/dev", "/run", sys.prefix} <= pruned
	assert str(Path(tool_lookup.__file__).resolve().parents[3]) in pruned


def test_search_stops_five_directory_levels_below_a_root(tmp_path: Path) -> None:
	deep = tmp_path / "tmp" / "a" / "b" / "c" / "d"
	_touch_executable(deep / "e" / "a" / "dotnet")
	allowed = _touch_executable(deep / "e" / "dotnet")
	executor = _FakeExecutor(tmp_path)

	location = find_tool(executor, "dotnet")

	assert location is not None
	assert (location.executable, location.searched) == (allowed, True)


def test_search_probes_the_first_candidates_in_sorted_order(tmp_path: Path) -> None:
	names = [f"c{i:02d}" for i in range(20)]
	for name in reversed(names):
		_touch_executable(tmp_path / "tmp" / name / "dotnet")
	_touch(tmp_path / "tmp" / "a-not-executable" / "dotnet")
	executor = _FakeExecutor(tmp_path)

	location = find_tool(executor, "dotnet", probe=("--version",))
	message = ToolFinder("dotnet", probe=("--version",)).not_found_message(executor)

	assert location is None
	assert [call["cmd"][0] for call in executor.calls] == [
		f"{tmp_path}/tmp/{name}/dotnet" for name in names[: tool_lookup._SEARCH_MAX_CANDIDATES]
	]
	assert message.endswith(
		f", and a filesystem search under {tmp_path}/tmp, {tmp_path}/home found none that "
		"passes the probe"
	)
