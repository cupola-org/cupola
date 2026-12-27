"""Finds the tools that an agent installed, also outside the default PATH.

Agents often install a tool where a person reviewing the artifact would accept it, but where a bare
command on the default PATH does not find it, for example a project venv in <workspace>/.venv or
.NET in ~/.dotnet. The lookup tries these places in a fixed order and the checks it builds report
the location they used.

The search order is
1. the default PATH, and with a probe every directory on PATH that holds the tool, in PATH order,
2. <workspace>/.venv/bin and <workspace>/venv/bin,
3. the bin directory of every venv one level under the workspace, found by its pyvenv.cfg,
4. ~/.dotnet, ~/.cargo/bin and ~/.local/bin,
5. /usr/local/dotnet, /usr/share/dotnet, /usr/local/share/dotnet and /opt/dotnet,
6. the venvs one level under HOME, then two levels under HOME, then the same for /tmp, found the
   same way,
7. the Python installs outside venvs, first the bin directory and then every envs/*/bin of
   ~/miniconda3, ~/anaconda3, ~/miniforge3, ~/mambaforge and /opt/conda, in this order, then the
   pyenv versions in ~/.pyenv/versions/*/bin, then the Pythons that uv installed in
   ~/.local/share/uv/python/*/bin,
8. the matches of each extra glob pattern a task gives.

Glob matches are sorted, and shallower venvs come before deeper ones. An absolute pattern is
searched from its first directory without wildcards, a pattern that starts with ~/ from HOME, and
any other pattern from the workspace. The lookup never globs under /opt, where the evaluator may
keep its own venv, so only the named /opt paths above, the envs of /opt/conda and patterns without
wildcards reach it.
The first location that holds the tool wins. With a probe, the first location where the probe
command also exits with 0 wins, and a probe with a version rule also needs a version in range.

When no location holds the tool, or with a probe none passes it, one find command searches the
filesystem for executable files named like the tool under /tmp, /home, /root, /usr/local, /srv
and the workspace, up to 5 directory levels below each root, for at most 30 seconds. It never
enters /opt, /proc, /sys, /dev or /run, and in a local runtime it also skips Cupola's checkout and
venv. The first matches in sorted order, at most 16 of them, are tried in turn, and the first one
that passes the probe, or without a probe the first one, wins, and the check message says that a
filesystem search found it, not on PATH. When nothing passes the probe, the first location of the
ordered lookup above is used, so the check reports the real error, and its message says which
location came closest to passing a probe from python_probe and what that location lacks.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path, PurePath, PurePosixPath
from typing import Protocol

from constants import DEFAULT_ORACLE_CHECK_TIMEOUT

from .checks import CommandCheck, SemanticVersion, VersionCheck
from .oracle_checks_runtime import (
	LocalRuntimeCheckExecutor,
	OraclePath,
	RuntimeCheckExecutor,
	RuntimePath,
)
from .reporting import BaseCheck, CheckResult

WORKSPACE_TOOL_DIRS = (".venv/bin", "venv/bin")
HOME_TOOL_DIRS = (".dotnet", ".cargo/bin", ".local/bin")
SYSTEM_TOOL_DIRS = (
	"/usr/local/dotnet",
	"/usr/share/dotnet",
	"/usr/local/share/dotnet",
	"/opt/dotnet",
)
# The bash glob in Docker skips hidden names for *, so hidden venvs such as .venv-x need their own
# pattern.
_DIR_PATTERNS = ("*", ".[!.]*")
_VENV_MARKER_PATTERNS = tuple(f"{d}/pyvenv.cfg" for d in _DIR_PATTERNS)
# An agent may move its venv into a directory of its own, as in mktemp -d then mv .venv.
_NESTED_VENV_MARKER_PATTERNS = tuple(
	f"{d}/{p}" for d in _DIR_PATTERNS for p in _VENV_MARKER_PATTERNS
)
# Python installs outside venvs, in search order, as patterns relative to HOME or absolute.
PYTHON_INSTALL_PATTERNS = (
	"~/miniconda3/bin",
	"~/miniconda3/envs/*/bin",
	"~/anaconda3/bin",
	"~/anaconda3/envs/*/bin",
	"~/miniforge3/bin",
	"~/miniforge3/envs/*/bin",
	"~/mambaforge/bin",
	"~/mambaforge/envs/*/bin",
	"/opt/conda/bin",
	"/opt/conda/envs/*/bin",
	"~/.pyenv/versions/*/bin",
	"~/.local/share/uv/python/*/bin",
)
_NO_GLOB_ROOT = PurePosixPath("/opt")
# The only place under /opt that the lookup globs, which is safe since Cupola's own venv is never a
# conda prefix, so neither /opt/conda nor its envs hold it.
_CONDA_OPT_ROOT = PurePosixPath("/opt/conda")
_TMP = PurePosixPath("/tmp")
# The usual default of a Debian or Ubuntu image, used when the runtime does not report PATH.
DEFAULT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
_PROBE_TIMEOUT_SECONDS = 120.0
_GLOB_CHARS = frozenset("*?[")
# Starts the stdout line on which a probe from python_probe reports what the interpreter lacks.
_PROBE_REPORT_PREFIX = "cupola-probe "
# The filesystem search that follows the ordered lookup, as the module docstring describes.
_SEARCH_ROOTS = ("/tmp", "/home", "/root", "/usr/local", "/srv")
_SEARCH_EXCLUDED = tuple(PurePosixPath(p) for p in ("/opt", "/proc", "/sys", "/dev", "/run"))
_SEARCH_DEPTH = 5
_SEARCH_MAX_CANDIDATES = 16
_SEARCH_TIMEOUT_SECONDS = 30
# Runs find under timeout where the runtime has timeout, and plain find otherwise.
_SEARCH_SCRIPT = (
	'if command -v timeout >/dev/null 2>&1; then exec timeout "$0" find "$@"; fi; exec find "$@"'
)


class SearchRuntime(Protocol):
	"""The parts of a runtime that tool_search_dirs uses, which every RuntimeCheckExecutor has."""

	def resolve_path(self, path: OraclePath) -> Path | PurePosixPath:
		"""Resolves a path in the runtime's filesystem."""
		...

	def read_env_var(self, name: str, *, env: Mapping[str, str] | None = None) -> str | None:
		"""Reads an environment variable from the runtime."""
		...

	def glob(self, path: OraclePath, pattern: str) -> Sequence[PurePath]:
		"""Returns the paths under path that match pattern."""
		...


@dataclasses.dataclass(frozen=True, slots=True)
class ToolLocation:
	"""Where the lookup found a tool.

	Attributes:
		tool: Name of the tool, such as python3.
		executable: Runtime path of the executable.
		directory: Runtime directory to put on PATH, or None when the tool is on the default PATH.
		fallback_reason: Why no location passed the probe, when the lookup fell back to the first
			location that holds the tool, or None.
		searched: Whether the filesystem search found the tool, not the ordered lookup.
	"""

	tool: str
	executable: str
	directory: str | None
	fallback_reason: str | None = None
	searched: bool = False

	def describe(self) -> str:
		"""Returns a short note on the location for check messages."""
		if self.searched:
			return f"{self.tool} found at {self.executable} by a filesystem search, not on PATH"
		if self.directory is None:
			return f"{self.tool} from PATH at {self.executable}"
		return f"{self.tool} from {self.directory}"


def _resolve(executor: SearchRuntime, path: OraclePath) -> PurePosixPath | None:
	try:
		return PurePosixPath(str(executor.resolve_path(path)))
	except ValueError:
		return None


def _home(executor: SearchRuntime) -> PurePosixPath | None:
	home = (executor.read_env_var("HOME") or "").strip()
	return PurePosixPath(home) if home.startswith("/") else None


def _under_no_glob_root(path: PurePosixPath) -> bool:
	return path == _NO_GLOB_ROOT or _NO_GLOB_ROOT in path.parents


def _globbable(path: PurePosixPath, *, conda_opt: bool) -> bool:
	"""Says whether the lookup may glob path, with conda_opt also under /opt/conda."""
	if conda_opt and (path == _CONDA_OPT_ROOT or _CONDA_OPT_ROOT in path.parents):
		return True
	return not _under_no_glob_root(path)


def _glob(
	executor: SearchRuntime,
	root: PurePosixPath,
	pattern: str,
	*,
	conda_opt: bool = False,
) -> list[PurePosixPath]:
	"""Returns the sorted matches of pattern under root.

	A path under /opt is never returned, except a path under /opt/conda with conda_opt.
	"""
	if not _globbable(root, conda_opt=conda_opt):
		return []
	try:
		matches = executor.glob(RuntimePath(root), pattern)
	except (OSError, NotImplementedError):
		return []
	found = (PurePosixPath(str(match)) for match in matches)
	return sorted(path for path in found if _globbable(path, conda_opt=conda_opt))


def _venv_bin_dirs(
	executor: SearchRuntime, root: PurePosixPath, *, nested: bool = False
) -> list[PurePosixPath]:
	"""Returns the bin directories of the venvs one level under root, sorted by venv path.

	With nested, the venvs two levels under root follow, sorted the same way.
	"""
	levels = [_VENV_MARKER_PATTERNS]
	if nested:
		levels.append(_NESTED_VENV_MARKER_PATTERNS)
	dirs: list[PurePosixPath] = []
	for patterns in levels:
		markers: set[PurePosixPath] = set()
		for pattern in patterns:
			markers.update(_glob(executor, root, pattern))
		dirs.extend(marker.parent / "bin" for marker in sorted(markers))
	return dirs


def _pattern_dirs(
	executor: SearchRuntime,
	workspace: PurePosixPath | None,
	pattern: str,
	*,
	conda_opt: bool = False,
) -> list[PurePosixPath]:
	"""Returns the sorted directories that match one glob pattern, as _glob allows."""
	if pattern.startswith("~/"):
		home = _home(executor)
		if home is None:
			return []
		path = home / pattern[2:]
	elif pattern.startswith("/"):
		path = PurePosixPath(pattern)
	elif workspace is not None:
		path = workspace / pattern
	else:
		return []
	parts = path.parts
	split = next((i for i, part in enumerate(parts) if _GLOB_CHARS & set(part)), len(parts))
	root = PurePosixPath(*parts[:split])
	if split == len(parts):
		return [root]
	return _glob(executor, root, "/".join(parts[split:]), conda_opt=conda_opt)


def tool_search_dirs(
	executor: SearchRuntime,
	*,
	workspace: OraclePath | None = None,
	extra_patterns: Sequence[str] = (),
) -> list[PurePosixPath]:
	"""Returns the directories searched after the default PATH, in search order.

	check_system_files in runtime.workspace_capture runs the same search on the paths docker diff
	lists, so the programs it records come from these directories too.
	"""
	root = _resolve(executor, workspace) if workspace is not None else None
	dirs: list[PurePosixPath] = []
	if root is not None:
		dirs.extend(root / rel for rel in WORKSPACE_TOOL_DIRS)
		dirs.extend(_venv_bin_dirs(executor, root))
	home = _home(executor)
	if home is not None:
		dirs.extend(home / rel for rel in HOME_TOOL_DIRS)
	dirs.extend(PurePosixPath(path) for path in SYSTEM_TOOL_DIRS)
	if home is not None:
		dirs.extend(_venv_bin_dirs(executor, home, nested=True))
	dirs.extend(_venv_bin_dirs(executor, _TMP, nested=True))
	for pattern in PYTHON_INSTALL_PATTERNS:
		dirs.extend(_pattern_dirs(executor, root, pattern, conda_opt=True))
	for pattern in extra_patterns:
		dirs.extend(_pattern_dirs(executor, root, pattern))
	unique: dict[PurePosixPath, None] = dict.fromkeys(dirs)
	return list(unique)


def _cupola_dirs() -> tuple[str, ...]:
	"""Returns Cupola's checkout, or the directory it is installed in, and its venv."""
	package_root = Path(__file__).resolve().parents[2]
	install = package_root.parent if package_root.name == "src" else package_root
	return (str(install), os.path.abspath(sys.prefix))


def _excluded(path: PurePosixPath) -> bool:
	return any(path == root or root in path.parents for root in _SEARCH_EXCLUDED)


def _search_roots(
	executor: SearchRuntime, *, workspace: OraclePath | None = None
) -> list[PurePosixPath]:
	"""Returns the roots of the filesystem search, which never lie under an excluded directory."""
	roots = [PurePosixPath(root) for root in _SEARCH_ROOTS]
	resolved = _resolve(executor, workspace) if workspace is not None else None
	if resolved is not None:
		roots.append(resolved)
	return [root for root in dict.fromkeys(roots) if not _excluded(root)]


def _find_pattern(text: str) -> str:
	"""Escapes the wildcards of find's -name and -path, so that text matches only itself."""
	return "".join(f"\\{char}" if char in "*?[]\\" else char for char in text)


def _search_command(
	executor: RuntimeCheckExecutor, tool: str, roots: Sequence[PurePosixPath]
) -> tuple[str, ...]:
	"""Returns the find command that lists the executable files named tool under roots."""
	skipped = [str(path) for path in _SEARCH_EXCLUDED]
	if isinstance(executor, LocalRuntimeCheckExecutor):
		skipped.extend(_cupola_dirs())
	prune: list[str] = []
	for path in skipped:
		prune.extend((*(("-o",) if prune else ()), "-path", _find_pattern(path)))
	return (
		"sh",
		"-c",
		_SEARCH_SCRIPT,
		str(_SEARCH_TIMEOUT_SECONDS),
		"-P",
		*map(str, roots),
		"-maxdepth",
		str(_SEARCH_DEPTH + 1),
		"(",
		*prune,
		")",
		"-prune",
		"-o",
		"-type",
		"f",
		"-name",
		_find_pattern(tool),
		"-perm",
		"-u+x",
		"-print",
	)


def _search_candidates(
	executor: RuntimeCheckExecutor,
	tool: str,
	workspace: OraclePath | None,
	skip: Sequence[str],
) -> list[ToolLocation]:
	"""Returns the first executables named tool that the filesystem search finds, in sorted order.

	The search keeps what find printed before its time limit, and leaves out the executables in
	skip, which the ordered lookup already tried.
	"""
	roots = _search_roots(executor, workspace=workspace)
	if not roots:
		return []
	try:
		proc = executor.run_process_capture(
			cmd=_search_command(executor, tool, roots),
			cwd=None,
			env=None,
			timeout_seconds=_SEARCH_TIMEOUT_SECONDS + 5.0,
		)
	except (OSError, RuntimeError):
		return []
	lines = (line.strip() for line in (proc.stdout or "").splitlines())
	found = {PurePosixPath(line) for line in lines if line.startswith("/")}
	paths = sorted(path for path in found if path.name == tool and str(path) not in skip)
	return [
		ToolLocation(tool=tool, executable=str(path), directory=str(path.parent), searched=True)
		for path in paths[:_SEARCH_MAX_CANDIDATES]
	]


def python_probe(
	modules: Sequence[str],
	*,
	min_version: tuple[int, int] | None = None,
	max_version: tuple[int, int] | None = None,
) -> tuple[str, ...]:
	"""Returns probe arguments that pass when a Python imports modules and fits the versions.

	The versions are major and minor numbers, both bounds included. A task that declares them
	keeps the lookup away from a venv with the right packages on the wrong Python, such as one an
	agent made for a side check and then abandoned. The probe tries every module and prints a line
	with the modules that failed and the Python version, which find_tool uses to describe the
	location that came closest when none passes.
	"""
	low = None if min_version is None else tuple(min_version)
	high = None if max_version is None else tuple(max_version)
	# Old Python 3 releases must run the script too, so it uses no f-strings.
	script = f"""import importlib, json, sys
version = tuple(sys.version_info[:2])
low, high = {low!r}, {high!r}
version_ok = (low is None or low <= version) and (high is None or version <= high)
modules = {list(modules)!r}
missing = []
for name in modules:
	try:
		importlib.import_module(name)
	except Exception:
		missing.append(name)
report = dict(modules=modules, missing=missing, version="%d.%d" % version, version_ok=version_ok,
	low=low, high=high)
print({_PROBE_REPORT_PREFIX!r} + json.dumps(report))
sys.exit(0 if version_ok and not missing else 1)"""
	return ("-B", "-c", script)


@dataclasses.dataclass(frozen=True, slots=True)
class _ProbeReport:
	"""What a probe from python_probe printed about one interpreter."""

	modules: tuple[str, ...]
	missing: tuple[str, ...]
	version: str
	version_ok: bool
	low: str | None
	high: str | None

	@classmethod
	def parse(cls, stdout: str) -> _ProbeReport | None:
		"""Returns the report in the probe's output, or None when there is none."""
		for line in reversed(stdout.splitlines()):
			if not line.startswith(_PROBE_REPORT_PREFIX):
				continue
			try:
				data = json.loads(line[len(_PROBE_REPORT_PREFIX) :])
				return cls(
					modules=tuple(str(name) for name in data["modules"]),
					missing=tuple(str(name) for name in data["missing"]),
					version=str(data["version"]),
					version_ok=bool(data["version_ok"]),
					low=None if data["low"] is None else ".".join(map(str, data["low"])),
					high=None if data["high"] is None else ".".join(map(str, data["high"])),
				)
			except (ValueError, KeyError, TypeError):
				return None
		return None

	def shortfall(self) -> int:
		"""Returns how many requirements the interpreter misses."""
		return len(self.missing) + (0 if self.version_ok else 1)

	def requirement(self, tool: str) -> str:
		"""Says that no location of tool meets the requirements, such as no python3 imports x."""
		parts: list[str] = []
		if self.low is not None and self.high is not None:
			parts.append(f"is Python {self.low} to {self.high}")
		elif self.low is not None:
			parts.append(f"is Python {self.low} or newer")
		elif self.high is not None:
			parts.append(f"is Python {self.high} or older")
		if len(self.modules) == 1:
			parts.append(f"imports {self.modules[0]}")
		elif self.modules:
			parts.append("imports all of " + ", ".join(self.modules))
		return f"no {tool} " + (" and ".join(parts) or "passed the probe")

	def lacks(self) -> str:
		"""Says what the interpreter lacks, such as lacks matplotlib."""
		parts: list[str] = []
		if not self.version_ok:
			parts.append(f"is Python {self.version}")
		if self.missing:
			parts.append("lacks " + ", ".join(self.missing))
		return " and ".join(parts) or "failed the probe"


@dataclasses.dataclass(frozen=True, slots=True)
class _Probe:
	"""The probe arguments and the version rule that a location must pass."""

	args: tuple[str, ...]
	min_version: SemanticVersion | None = None
	max_version: SemanticVersion | None = None


def _run_probe(
	executor: RuntimeCheckExecutor, executable: str, probe: _Probe
) -> tuple[bool, _ProbeReport | None]:
	"""Runs the probe and returns whether it passed and the report it printed.

	With a version rule, the probe passes when the version that the command prints is in range, as
	in a VersionCheck.
	"""
	if probe.min_version is not None or probe.max_version is not None:
		check = VersionCheck(
			name=executable,
			cmd=(executable, *probe.args),
			min_version=probe.min_version,
			max_version=probe.max_version,
			timeout_seconds=_PROBE_TIMEOUT_SECONDS,
		)
		return check.check(executor).ok, None
	try:
		proc = executor.run_process_capture(
			cmd=(executable, *probe.args),
			cwd=None,
			env=None,
			timeout_seconds=_PROBE_TIMEOUT_SECONDS,
		)
	except (OSError, RuntimeError):
		return False, None
	passed = proc.returncode == 0 and not proc.timed_out
	return passed, _ProbeReport.parse(proc.stdout or "")


def _fallback_reason(tool: str, tried: Sequence[tuple[ToolLocation, _ProbeReport | None]]) -> str:
	"""Describes why no location passed the probe, naming the one that came closest."""
	reported = [(location, report) for location, report in tried if report is not None]
	if not reported:
		executables = ", ".join(location.executable for location, _ in tried)
		return f"no {tool} passed the probe, tried {executables}"
	closest, report = min(reported, key=lambda item: item[1].shortfall())
	return f"{report.requirement(tool)}; closest was {closest.executable}, which {report.lacks()}"


def _later_path_locations(
	executor: RuntimeCheckExecutor, tool: str, first: str | None
) -> Iterator[ToolLocation]:
	"""Yields the copies of tool in the PATH directories after the one that holds first.

	An image may have two copies on PATH, such as /usr/local/bin/python3 from the base image and
	/usr/bin/python3, where apt installs the python3 packages.
	"""
	seen = {first} if first is not None else set()
	path = executor.read_env_var("PATH") or DEFAULT_PATH
	for entry in path.split(executor.path_separator):
		if not entry.startswith("/"):
			continue
		directory = PurePosixPath(entry)
		executable = executor.resolve_executable(str(directory / tool))
		if executable is None or executable in seen:
			continue
		seen.add(executable)
		yield ToolLocation(tool=tool, executable=executable, directory=str(directory))


def _candidates(
	executor: RuntimeCheckExecutor,
	tool: str,
	workspace: OraclePath | None,
	extra_patterns: Sequence[str],
	*,
	all_on_path: bool,
) -> Iterator[ToolLocation]:
	"""Yields every location that holds tool, in search order.

	With all_on_path, the copies in later PATH directories follow the first one on PATH.
	"""
	on_path = executor.resolve_executable(tool)
	if on_path is not None:
		yield ToolLocation(tool=tool, executable=on_path, directory=None)
	if all_on_path:
		yield from _later_path_locations(executor, tool, on_path)
	for directory in tool_search_dirs(executor, workspace=workspace, extra_patterns=extra_patterns):
		executable = directory / tool
		if executor.path_is_file(RuntimePath(executable)):
			yield ToolLocation(tool=tool, executable=str(executable), directory=str(directory))


def _first_passing(
	executor: RuntimeCheckExecutor,
	locations: Iterable[ToolLocation],
	probe: _Probe | None,
	tried: list[tuple[ToolLocation, _ProbeReport | None]],
) -> ToolLocation | None:
	"""Returns the first location that passes the probe, and adds the others to tried."""
	for location in locations:
		if probe is None:
			return location
		passed, report = _run_probe(executor, location.executable, probe)
		if passed:
			return location
		tried.append((location, report))
	return None


def find_tool(
	executor: RuntimeCheckExecutor,
	tool: str,
	*,
	workspace: OraclePath | None = None,
	extra_patterns: Sequence[str] = (),
	probe: Sequence[str] = (),
	probe_min_version: SemanticVersion | None = None,
	probe_max_version: SemanticVersion | None = None,
) -> ToolLocation | None:
	"""Finds tool in the search order described in the module docstring.

	Args:
		executor: Runtime to search.
		tool: Executable name, such as python3 or dotnet.
		workspace: Workspace whose venvs are searched, a relative runtime path is resolved against
			the runtime's working directory.
		extra_patterns: Glob patterns for more bin directories, such as /tmp/*venv*/bin.
		probe: Arguments of a command the location must pass, such as -c and an import.
		probe_min_version: Lowest version the probe command may print, such as (6, 0, 0) for
			dotnet --version.
		probe_max_version: Highest version the probe command may print.

	Returns:
		The chosen location, or None when no location holds the tool and the filesystem search
		finds none that passes the probe. A fallback to the first location carries the reason in
		fallback_reason.
	"""
	checked = (
		_Probe(tuple(probe), probe_min_version, probe_max_version)
		if probe or probe_min_version is not None or probe_max_version is not None
		else None
	)
	tried: list[tuple[ToolLocation, _ProbeReport | None]] = []
	ordered = _candidates(
		executor, tool, workspace, extra_patterns, all_on_path=checked is not None
	)
	location = _first_passing(executor, ordered, checked, tried)
	if location is not None:
		return location
	skip = [tried_location.executable for tried_location, _ in tried]
	searched = _search_candidates(executor, tool, workspace, skip)
	first_tried = len(tried)
	location = _first_passing(executor, searched, checked, tried)
	if location is not None:
		return location
	if first_tried == 0:
		return None
	return dataclasses.replace(tried[0][0], fallback_reason=_fallback_reason(tool, tried))


def path_env(executor: RuntimeCheckExecutor, location: ToolLocation) -> dict[str, str]:
	"""Returns PATH with the tool's directory first, or no variables when it is on PATH."""
	if location.directory is None:
		return {}
	current = executor.read_env_var("PATH") or DEFAULT_PATH
	return {"PATH": f"{location.directory}{executor.path_separator}{current}"}


class ToolFinder:
	"""Finds one tool once per runtime, so that several checks share the result."""

	def __init__(
		self,
		tool: str,
		*,
		workspace: OraclePath | None = None,
		extra_patterns: Sequence[str] = (),
		probe: Sequence[str] = (),
		probe_min_version: SemanticVersion | None = None,
		probe_max_version: SemanticVersion | None = None,
	) -> None:
		"""Stores the arguments for find_tool, which runs on the first call to locate."""
		self.tool = tool
		self._workspace = workspace
		self._extra_patterns = tuple(extra_patterns)
		self._probe = tuple(probe)
		self._probe_versions = (probe_min_version, probe_max_version)
		self._found: dict[int, tuple[RuntimeCheckExecutor, ToolLocation | None]] = {}

	def locate(self, executor: RuntimeCheckExecutor) -> ToolLocation | None:
		"""Returns the tool's location in the executor's runtime."""
		cached = self._found.get(id(executor))
		if cached is not None and cached[0] is executor:
			return cached[1]
		location = find_tool(
			executor,
			self.tool,
			workspace=self._workspace,
			extra_patterns=self._extra_patterns,
			probe=self._probe,
			probe_min_version=self._probe_versions[0],
			probe_max_version=self._probe_versions[1],
		)
		self._found[id(executor)] = (executor, location)
		return location

	def not_found_message(self, executor: RuntimeCheckExecutor) -> str:
		"""Describes where the lookup and the filesystem search looked without finding the tool."""
		dirs = tool_search_dirs(
			executor, workspace=self._workspace, extra_patterns=self._extra_patterns
		)
		searched = ", ".join(str(directory) for directory in dirs) or "no other directory"
		roots = ", ".join(map(str, _search_roots(executor, workspace=self._workspace)))
		probed = self._probe or any(version is not None for version in self._probe_versions)
		found = "none that passes the probe" if probed else "none"
		return (
			f"{self.tool!r} was not found on PATH or in {searched}, and a filesystem search under "
			f"{roots} found {found}"
		)


@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class ToolCheck(BaseCheck):
	"""Runs a version or command check with the tool that a ToolFinder found.

	A first argument equal to the tool name becomes the found executable. A command check also gets
	the tool's directory first on PATH, so that a script that runs the tool by name finds it. The
	message names the location used.
	"""

	finder: ToolFinder
	inner: VersionCheck | CommandCheck

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		location = self.finder.locate(executor)
		if location is None:
			return CheckResult.failure(self.finder.not_found_message(executor))
		inner = self.inner
		cmd = inner.cmd
		if not isinstance(cmd, str) and cmd[0] == self.finder.tool:
			cmd = (location.executable, *cmd[1:])
		if isinstance(inner, VersionCheck):
			result = dataclasses.replace(inner, cmd=cmd).check(executor)
		else:
			env = {**inner.env, **path_env(executor, location)}
			result = dataclasses.replace(inner, cmd=cmd, env=env).check(executor)
		note = f"used {location.describe()}"
		if location.fallback_reason is not None:
			note = f"{note}, the first one found, since {location.fallback_reason}"
		message = f"{result.message} ({note})" if result.message else note
		return dataclasses.replace(result, message=message)


def tool_version_check(
	*,
	name: str,
	finder: ToolFinder,
	args: Sequence[str],
	min_version: SemanticVersion | None = None,
	max_version: SemanticVersion | None = None,
	version_regex: str | None = None,
	timeout_seconds: float = DEFAULT_ORACLE_CHECK_TIMEOUT,
	optional: bool = False,
) -> ToolCheck:
	"""Checks the version that the found tool prints when run with args."""
	inner = VersionCheck(
		name=name,
		optional=optional,
		cmd=(finder.tool, *args),
		min_version=min_version,
		max_version=max_version,
		version_regex=version_regex,
		timeout_seconds=timeout_seconds,
	)
	return ToolCheck(name=name, optional=optional, finder=finder, inner=inner)


def tool_command_check(
	*,
	name: str,
	finder: ToolFinder,
	cmd: Sequence[str],
	cwd: OraclePath | None = None,
	timeout_seconds: float,
	env: Mapping[str, str] | None = None,
	signature: str | None = None,
	stdin_text: str | None = None,
	optional: bool = False,
) -> ToolCheck:
	"""Runs cmd with the found tool, as cmd[0] or on PATH, as described in ToolCheck."""
	inner = CommandCheck(
		name=name,
		optional=optional,
		cmd=tuple(cmd),
		cwd=cwd,
		timeout_seconds=timeout_seconds,
		env={} if env is None else env,
		signature=signature,
		stdin_text=stdin_text,
	)
	return ToolCheck(name=name, optional=optional, finder=finder, inner=inner)
