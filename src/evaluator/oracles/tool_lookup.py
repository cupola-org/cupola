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
6. the venvs one level under HOME, then the venvs one level under /tmp, found the same way,
7. the matches of each extra glob pattern a task gives.

Glob matches are sorted. An absolute pattern is searched from its first directory without
wildcards, a pattern that starts with ~/ from HOME, and any other pattern from the workspace. The
lookup never globs under /opt, where the evaluator may keep its own venv, so only the named /opt
paths above and patterns without wildcards reach it. The first location that holds the tool wins.
With a probe, the first location where the probe command also exits with 0 wins, and when no
location passes the probe the first location that holds the tool is used, so the check reports the
real error.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator, Sequence
from pathlib import PurePosixPath

from constants import DEFAULT_ORACLE_CHECK_TIMEOUT

from .checks import CommandCheck, SemanticVersion, VersionCheck
from .oracle_checks_runtime import OraclePath, RuntimeCheckExecutor, RuntimePath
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
_VENV_MARKER_PATTERNS = ("*/pyvenv.cfg", ".[!.]*/pyvenv.cfg")
_NO_GLOB_ROOT = PurePosixPath("/opt")
_TMP = PurePosixPath("/tmp")
# The usual default of a Debian or Ubuntu image, used when the runtime does not report PATH.
DEFAULT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
_PROBE_TIMEOUT_SECONDS = 120.0
_GLOB_CHARS = frozenset("*?[")


@dataclasses.dataclass(frozen=True, slots=True)
class ToolLocation:
	"""Where the lookup found a tool.

	Attributes:
		tool: Name of the tool, such as python3.
		executable: Runtime path of the executable.
		directory: Runtime directory to put on PATH, or None when the tool is on the default PATH.
	"""

	tool: str
	executable: str
	directory: str | None

	def describe(self) -> str:
		"""Returns a short note on the location for check messages."""
		if self.directory is None:
			return f"{self.tool} from PATH at {self.executable}"
		return f"{self.tool} from {self.directory}"


def _resolve(executor: RuntimeCheckExecutor, path: OraclePath) -> PurePosixPath | None:
	try:
		return PurePosixPath(str(executor.resolve_path(path)))
	except ValueError:
		return None


def _home(executor: RuntimeCheckExecutor) -> PurePosixPath | None:
	home = (executor.read_env_var("HOME") or "").strip()
	return PurePosixPath(home) if home.startswith("/") else None


def _under_no_glob_root(path: PurePosixPath) -> bool:
	return path == _NO_GLOB_ROOT or _NO_GLOB_ROOT in path.parents


def _glob(executor: RuntimeCheckExecutor, root: PurePosixPath, pattern: str) -> list[PurePosixPath]:
	"""Returns the sorted matches of pattern under root, and never a path under /opt."""
	if _under_no_glob_root(root):
		return []
	try:
		matches = executor.glob(RuntimePath(root), pattern)
	except (OSError, NotImplementedError):
		return []
	found = (PurePosixPath(str(match)) for match in matches)
	return sorted(path for path in found if not _under_no_glob_root(path))


def _venv_bin_dirs(executor: RuntimeCheckExecutor, root: PurePosixPath) -> list[PurePosixPath]:
	"""Returns the bin directories of the venvs one level under root, sorted by venv path."""
	markers: set[PurePosixPath] = set()
	for pattern in _VENV_MARKER_PATTERNS:
		markers.update(_glob(executor, root, pattern))
	return [marker.parent / "bin" for marker in sorted(markers)]


def _pattern_dirs(
	executor: RuntimeCheckExecutor, workspace: PurePosixPath | None, pattern: str
) -> list[PurePosixPath]:
	"""Returns the sorted directories that match one extra glob pattern."""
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
	return _glob(executor, root, "/".join(parts[split:]))


def tool_search_dirs(
	executor: RuntimeCheckExecutor,
	*,
	workspace: OraclePath | None = None,
	extra_patterns: Sequence[str] = (),
) -> list[PurePosixPath]:
	"""Returns the directories searched after the default PATH, in search order."""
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
		dirs.extend(_venv_bin_dirs(executor, home))
	dirs.extend(_venv_bin_dirs(executor, _TMP))
	for pattern in extra_patterns:
		dirs.extend(_pattern_dirs(executor, root, pattern))
	unique: dict[PurePosixPath, None] = dict.fromkeys(dirs)
	return list(unique)


def python_probe(
	modules: Sequence[str],
	*,
	min_version: tuple[int, int] | None = None,
	max_version: tuple[int, int] | None = None,
) -> tuple[str, ...]:
	"""Returns probe arguments that pass when a Python imports modules and fits the versions.

	The versions are major and minor numbers, both bounds included. A task that declares them
	keeps the lookup away from a venv with the right packages on the wrong Python, such as one an
	agent made for a side check and then abandoned.
	"""
	lines: list[str] = []
	if min_version is not None or max_version is not None:
		low = "" if min_version is None else f"{min_version!r} <= "
		high = "" if max_version is None else f" <= {max_version!r}"
		lines.append(f"import sys\nif not ({low}sys.version_info[:2]{high}):\n\tsys.exit(1)")
	if modules:
		lines.append("import " + ", ".join(modules))
	return ("-B", "-c", "\n".join(lines) or "pass")


def _probe_passes(executor: RuntimeCheckExecutor, executable: str, probe: Sequence[str]) -> bool:
	try:
		proc = executor.run_process_capture(
			cmd=(executable, *probe),
			cwd=None,
			env=None,
			timeout_seconds=_PROBE_TIMEOUT_SECONDS,
		)
	except (OSError, RuntimeError):
		return False
	return proc.returncode == 0 and not proc.timed_out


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


def find_tool(
	executor: RuntimeCheckExecutor,
	tool: str,
	*,
	workspace: OraclePath | None = None,
	extra_patterns: Sequence[str] = (),
	probe: Sequence[str] = (),
) -> ToolLocation | None:
	"""Finds tool in the search order described in the module docstring.

	Args:
		executor: Runtime to search.
		tool: Executable name, such as python3 or dotnet.
		workspace: Workspace whose venvs are searched, a relative runtime path is resolved against
			the runtime's working directory.
		extra_patterns: Glob patterns for more bin directories, such as /tmp/*venv*/bin.
		probe: Arguments of a command the location must pass, such as -c and an import.

	Returns:
		The chosen location, or None when no location holds the tool.
	"""
	first: ToolLocation | None = None
	locations = _candidates(executor, tool, workspace, extra_patterns, all_on_path=bool(probe))
	for location in locations:
		if not probe or _probe_passes(executor, location.executable, probe):
			return location
		if first is None:
			first = location
	return first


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
	) -> None:
		"""Stores the arguments for find_tool, which runs on the first call to locate."""
		self.tool = tool
		self._workspace = workspace
		self._extra_patterns = tuple(extra_patterns)
		self._probe = tuple(probe)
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
		)
		self._found[id(executor)] = (executor, location)
		return location

	def not_found_message(self, executor: RuntimeCheckExecutor) -> str:
		"""Describes where the lookup searched without finding the tool."""
		dirs = tool_search_dirs(
			executor, workspace=self._workspace, extra_patterns=self._extra_patterns
		)
		searched = ", ".join(str(directory) for directory in dirs) or "no other directory"
		return f"{self.tool!r} was not found on PATH or in {searched}"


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
	signature: str | None = None,
	optional: bool = False,
) -> ToolCheck:
	"""Runs cmd with the found tool, as cmd[0] or on PATH, as described in ToolCheck."""
	inner = CommandCheck(
		name=name,
		optional=optional,
		cmd=tuple(cmd),
		cwd=cwd,
		timeout_seconds=timeout_seconds,
		signature=signature,
	)
	return ToolCheck(name=name, optional=optional, finder=finder, inner=inner)
