"""Runs agent harnesses inside a Cupola runtime.

Nothing here is specific to one agent. Everything an agent needs is declared in its directory, in
agent.sh and agent.toml. See runtime.agents.

The per-run support directory is mounted at $AGENT_SUPPORT_DIR, which is RUNTIME_SUPPORT_DIR in
Docker. Its support/ directory holds the entry script, the output timestamper, the prompt and the
secrets, all owned by Cupola. Its agent/ directory, $AGENT_DIR, holds agent.sh and the agent's data
files. Its state/ directory, $AGENT_STATE_DIR, holds the harness's config and sessions.

The agent's container sees these paths, so none of them names the benchmark. entry.sh un-exports the
AGENT_* variables before it sources agent.sh, so the agent CLI and the commands it runs do not
inherit them. The support directory is deleted after the run.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path

from constants import AGENT_SUMMARY_MAX_CHARS
from models import AgentResult
from trace_viewer.exporter import final_text, trace_reader, turn_count

from .agents import AgentDefinition, ToolHookFormat, TraceFormat, resolve_files, resolve_secrets
from .backend import BenchRuntime, DockerRuntime, LocalRuntime, host_process_env

_RUNTIME_ENV_KEYS = ("PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "LANG", "LC_ALL", "TERM")
_PRIVATE_DIRECTORY_MODE = 0o700
_PRIVATE_FILE_MODE = 0o600
_RUNTIME_SETUP_TIMEOUT_SECONDS = 30
_AGENT_TERMINATION_GRACE_SECONDS = 30
_HOST_PROCESS_GRACE_SECONDS = 5
_DOCKER_HOST_SOCKET_SETUP = (
	'socket="/var/run/docker.sock"; '
	'if [ -S "$socket" ]; then '
	'socket_gid=$(stat -c %g "$socket"); '
	'socket_group=$(getent group "$socket_gid" | cut -d: -f1 || true); '
	'if [ -z "$socket_group" ]; then '
	'socket_group=docker; groupadd --gid "$socket_gid" "$socket_group"; '
	"fi; "
	'usermod -aG "$socket_group" agent; '
	"fi"
)

_SUPPORT_FILES_DIR = Path(__file__).with_name("agent_support")
# Where the support directory is mounted in a Docker runtime.
RUNTIME_SUPPORT_DIR = "/run/agent"
SUPPORT_SUBDIR = "support"
AGENT_SUBDIR = "agent"
STATE_SUBDIR = "state"
ENTRY_SCRIPT = "entry.sh"
TIMESTAMP_SCRIPT = "timestamp_lines.py"
PROMPT_FILE = "prompt.txt"
SECRETS_FILE = "secrets.sh"
# agent.toml, install.sh and any notes are used on the host or at image build time.
_COPY_IGNORE = shutil.ignore_patterns(
	"__pycache__", "*.pyc", ".git", "agent.toml", "install.sh", "*.md"
)

# Workdir snapshots use a hook the harness runs before every tool call, and the harness settings
# that install it. They live in their own directory, mounted read-only into the container, so the
# agent cannot edit or disable them. agent.sh reads the settings path from
# $AGENT_TOOL_HOOK_SETTINGS, which is set only when the hook is installed.
WORKDIR_SNAPSHOT_HOOK = "workdir_snapshot_hook.py"
TOOL_HOOK_SETTINGS = "tool_hooks.json"
TOOL_HOOK_SETTINGS_ENV = "AGENT_TOOL_HOOK_SETTINGS"
RUNTIME_TOOL_HOOKS_DIR = "/run/agent-hooks"
# The hook gives up and stops the agent before the harness would kill it. For Claude Code, a killed
# hook would let the tool run without a snapshot.
_HOOK_CLIENT_TIMEOUT_SECONDS = 300
_HOOK_TIMEOUT_SECONDS = 330


def install_workdir_snapshot_hook(
	agent: AgentDefinition,
	host_hooks_dir: Path,
	runtime_hooks_dir: str,
	*,
	runtime_socket_path: str,
) -> str:
	"""Writes the snapshot hook run before each tool call, and its settings, into a new host_hooks_dir.

	The caller mounts that directory read-only at runtime_hooks_dir. Returns the settings file's
	path in the runtime, for run_agent(tool_hook_settings=...).
	"""
	if agent.config.tool_hooks != ToolHookFormat.CLAUDE_CODE:
		raise ValueError(
			f"agent {agent.name!r} declares no supported tool_hooks in agent.toml, so it "
			"cannot take workdir snapshots (supported: claude_code)"
		)
	host_hooks_dir.mkdir(mode=_PRIVATE_DIRECTORY_MODE)
	_write_private(
		host_hooks_dir / WORKDIR_SNAPSHOT_HOOK,
		(_SUPPORT_FILES_DIR / WORKDIR_SNAPSHOT_HOOK).read_text(encoding="utf-8"),
	)
	hook = shlex.join(
		[
			"python3",
			f"{runtime_hooks_dir}/{WORKDIR_SNAPSHOT_HOOK}",
			runtime_socket_path,
			str(_HOOK_CLIENT_TIMEOUT_SECONDS),
		]
	)
	settings = {
		# --settings outranks the user settings the agent can write in $CLAUDE_CONFIG_DIR.
		"disableAllHooks": False,
		"hooks": {
			"PreToolUse": [
				{
					"matcher": "*",
					"hooks": [
						{
							"type": "command",
							"command": hook,
							"timeout": _HOOK_TIMEOUT_SECONDS,
							# Block the tool call if the hook cannot start, crashes or times out. By
							# default Claude Code lets the call run. Needs Claude Code 2.1.295 or
							# later. Older versions ignore the key.
							"onFailure": "block",
						}
					],
				}
			]
		},
	}
	_write_private(host_hooks_dir / TOOL_HOOK_SETTINGS, json.dumps(settings, indent=1))
	return f"{runtime_hooks_dir}/{TOOL_HOOK_SETTINGS}"


def prepare_agent_support_dir(
	agent: AgentDefinition,
	parent: Path,
	*,
	environ: Mapping[str, str] | None = None,
) -> Path:
	"""Creates the private per-run support directory, with the agent's credentials."""
	support_dir = parent / "agent-support"
	support_dir.mkdir(mode=_PRIVATE_DIRECTORY_MODE, parents=True)
	try:
		# Resolve first, so a missing credential fails before anything is copied.
		secrets = resolve_secrets(agent, environ=environ)
		files = resolve_files(agent, environ=environ)

		own_dir = support_dir / SUPPORT_SUBDIR
		own_dir.mkdir(mode=_PRIVATE_DIRECTORY_MODE)
		for name in (ENTRY_SCRIPT, TIMESTAMP_SCRIPT):
			shutil.copyfile(_SUPPORT_FILES_DIR / name, own_dir / name)
		if secrets:
			_write_private(own_dir / SECRETS_FILE, _secrets_script(secrets))

		shutil.copytree(agent.directory, support_dir / AGENT_SUBDIR, ignore=_COPY_IGNORE)

		state_dir = support_dir / STATE_SUBDIR
		state_dir.mkdir(mode=_PRIVATE_DIRECTORY_MODE)
		for source, target in files:
			destination = state_dir / target
			destination.parent.mkdir(mode=_PRIVATE_DIRECTORY_MODE, parents=True, exist_ok=True)
			shutil.copyfile(source, destination)
			destination.chmod(_PRIVATE_FILE_MODE)

	except BaseException:
		shutil.rmtree(support_dir, ignore_errors=True)
		raise

	return support_dir


def run_agent(
	agent: AgentDefinition,
	*,
	model: str,
	prompt: str,
	runtime: BenchRuntime,
	cwd: str,
	runtime_home: str,
	host_support_dir: Path,
	runtime_support_dir: str,
	timeout_seconds: float,
	output_path: Path,
	shell_path: str = "bash",
	tool_hook_settings: str | None = None,
	secrets: Mapping[str, str] | None = None,
) -> AgentResult:
	"""Runs the agent's entry script in the runtime and writes its timestamped output to output_path.

	The prompt, with the agent's prompt_append added, goes into the support directory as a file. GNU
	timeout sends SIGTERM after timeout_seconds, then SIGKILL after a grace period. If the host
	stops waiting as well, the result has exit code 124, the code timeout uses.

	Args:
		host_support_dir: The directory from prepare_agent_support_dir, on the host.
		runtime_support_dir: The same directory as the runtime sees it.
		tool_hook_settings: The path from install_workdir_snapshot_hook, or None when the run takes
			no workdir snapshots.
		secrets: Values to redact from the agent's last message, by name.

	Returns:
		The agent's exit code, with its turn count and last message read from output_path by
		read_agent_log.
	"""
	reasoning_effort = agent.config.reasoning_effort
	_write_private(
		host_support_dir / SUPPORT_SUBDIR / PROMPT_FILE, _prompt_for_agent(agent, prompt)
	)
	env = _agent_env(
		agent,
		model=model,
		runtime_home=runtime_home,
		runtime_support_dir=runtime_support_dir,
		include_host_runtime=isinstance(runtime, LocalRuntime),
	)
	if tool_hook_settings is not None:
		# Set by install_workdir_snapshot_hook. agent.sh passes it to the harness.
		env[TOOL_HOOK_SETTINGS_ENV] = tool_hook_settings
	command = _timeout_command(runtime, timeout_seconds) + _agent_shell_command(
		runtime, shell_path=shell_path
	)

	try:
		process = runtime.run_process_to_file(
			command,
			output_path=output_path,
			cwd=cwd,
			env=env,
			# Closes stdin. The agent never reads from the terminal that started Cupola.
			stdin_text="",
			timeout=(
				timeout_seconds + _AGENT_TERMINATION_GRACE_SECONDS + _HOST_PROCESS_GRACE_SECONDS
			),
		)
		exit_code = process.returncode
	except subprocess.TimeoutExpired:
		exit_code = 124
	message_count, summary = read_agent_log(output_path, agent.config.trace_format, secrets or {})
	return AgentResult(
		model=model,
		exit_code=exit_code,
		reasoning_effort=reasoning_effort,
		message_count=message_count,
		output=summary,
	)


def read_agent_log(
	path: Path, trace_format: TraceFormat, secrets: Mapping[str, str]
) -> tuple[int | None, str]:
	"""Reads the agent's turn count and last message from its runner_output.log.

	The trace viewer's reader for trace_format parses the log and redacts secrets. The message is
	cut to AGENT_SUMMARY_MAX_CHARS. A raw log, or a log that cannot be read, gives None and an
	empty message.
	"""
	reader = trace_reader(trace_format.value)
	if reader is None:
		return None, ""
	try:
		lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
	except OSError:
		return None, ""
	events = list(reader(lines, secrets, {}))
	text = final_text(events).strip()
	if len(text) > AGENT_SUMMARY_MAX_CHARS:
		text = text[: AGENT_SUMMARY_MAX_CHARS - 3] + "..."
	return turn_count(trace_format.value, events), text


def check_agent_requirements(agent: AgentDefinition, runtime: BenchRuntime) -> None:
	"""Fails when an executable the agent requires is not installed in the runtime.

	The task runner calls this while it prepares the run, so a missing CLI is a setup error and no
	agent time is recorded.
	"""
	missing: list[str] = []
	for executable in agent.config.requires:
		try:
			resolved = runtime.resolve_executable(executable)
		except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
			raise RuntimeError(
				f"failed to look up {executable!r} for agent {agent.name!r}: {exc}"
			) from exc
		if resolved is None:
			missing.append(executable)
	if not missing:
		return
	where = (
		"the runtime image; rebuild it (docker build -t agent-env:latest .)"
		if isinstance(runtime, DockerRuntime)
		else "this machine's PATH"
	)
	install = agent.install_script
	hint = f"; see {install}" if install is not None else ""
	raise RuntimeError(
		f"agent {agent.name!r} requires {', '.join(missing)}, which is not installed in "
		f"{where}{hint}"
	)


def prepare_agent_runtime(runtime: BenchRuntime) -> None:
	if not isinstance(runtime, DockerRuntime):
		return

	result = runtime.run_process(
		[
			"sh",
			"-e",
			"-c",
			f"usermod --non-unique --uid {os.getuid()} agent; {_DOCKER_HOST_SOCKET_SETUP}",
		],
		timeout=_RUNTIME_SETUP_TIMEOUT_SECONDS,
	)
	if result.returncode != 0:
		detail = (result.stderr or result.stdout).strip()
		raise RuntimeError(
			f"failed to prepare the Docker agent user: {detail or result.returncode}"
		)


def clear_agent_support_dir(runtime: BenchRuntime, runtime_support_dir: str) -> None:
	result = runtime.run_process(
		[
			"sh",
			"-c",
			'test ! -d "$1" || find "$1" -mindepth 1 -delete',
			"clear-support",
			runtime_support_dir,
		],
		timeout=_RUNTIME_SETUP_TIMEOUT_SECONDS,
	)
	if result.returncode != 0:
		detail = (result.stderr or result.stdout).strip()
		raise RuntimeError(
			f"failed to clear the temporary agent support directory: {detail or result.returncode}"
		)


def _prompt_for_agent(agent: AgentDefinition, prompt: str) -> str:
	append = (agent.config.prompt_append or "").strip()
	if not append:
		return prompt
	return f"{prompt.rstrip()}\n\n{append}"


def _agent_env(
	agent: AgentDefinition,
	*,
	model: str,
	runtime_home: str,
	runtime_support_dir: str,
	include_host_runtime: bool,
) -> dict[str, str]:
	"""Returns the agent's environment, without the secrets and the prompt.

	Docker passes these as docker exec -e arguments, which other host users can read. So the secrets
	and the prompt go as files in the support directory.
	"""
	host_env = host_process_env() if include_host_runtime else {}
	env = {key: host_env[key] for key in _RUNTIME_ENV_KEYS if key in host_env}
	env.update(
		{
			"HOME": runtime_home,
			"AGENT_SUPPORT_DIR": runtime_support_dir,
			"AGENT_DIR": f"{runtime_support_dir}/{AGENT_SUBDIR}",
			"AGENT_STATE_DIR": f"{runtime_support_dir}/{STATE_SUBDIR}",
			"AGENT_MODEL": model,
		}
	)
	if agent.config.reasoning_effort is not None:
		env["AGENT_REASONING_EFFORT"] = agent.config.reasoning_effort
	return env


def _secrets_script(secrets: Mapping[str, str]) -> str:
	return "".join(f"export {name}={shlex.quote(value)}\n" for name, value in secrets.items())


def _write_private(path: Path, text: str) -> None:
	descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _PRIVATE_FILE_MODE)
	with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
		handle.write(text)
	path.chmod(_PRIVATE_FILE_MODE)


def _timeout_command(runtime: BenchRuntime, timeout_seconds: float) -> list[str]:
	for executable in ("timeout", "gtimeout"):
		try:
			resolved = runtime.resolve_executable(executable)
		except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
			raise RuntimeError(
				f"failed to locate {executable} in the agent runtime: {exc}"
			) from exc
		if resolved is not None:
			return [
				executable,
				"--signal=TERM",
				f"--kill-after={_AGENT_TERMINATION_GRACE_SECONDS}s",
				f"{timeout_seconds:g}s",
			]
	raise RuntimeError("agent runtime requires GNU timeout (timeout or gtimeout)")


def _agent_shell_command(runtime: BenchRuntime, *, shell_path: str = "bash") -> list[str]:
	if isinstance(runtime, DockerRuntime):
		prefix = ["runuser", "--user", "agent", "--preserve-environment", "--", shell_path]
	else:
		prefix = [shell_path]
	support = '"$AGENT_SUPPORT_DIR"'
	pipeline = (
		f"{shlex.join(prefix)} {support}/{SUPPORT_SUBDIR}/{ENTRY_SCRIPT} </dev/null 2>&1 | "
		f"python3 {support}/{SUPPORT_SUBDIR}/{TIMESTAMP_SCRIPT}"
	)
	return [shell_path, "-o", "pipefail", "-c", pipeline]


__all__ = [
	"check_agent_requirements",
	"clear_agent_support_dir",
	"install_workdir_snapshot_hook",
	"prepare_agent_runtime",
	"prepare_agent_support_dir",
	"read_agent_log",
	"run_agent",
]
