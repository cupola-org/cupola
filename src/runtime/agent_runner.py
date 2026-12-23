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
import re
import shlex
import shutil
import subprocess
import time
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

from constants import AGENT_FAILURE_MESSAGE_MAX_CHARS, AGENT_SUMMARY_MAX_CHARS
from models import AgentFailure, AgentFailureCause, AgentResult
from trace_viewer.exporter import (
	final_text,
	redact_secrets,
	split_trace_line,
	trace_reader,
	turn_count,
)

from .agents import AgentDefinition, ToolHookFormat, TraceFormat, resolve_files, resolve_secrets
from .backend import BenchRuntime, DockerRuntime, LocalRuntime, host_process_env

_RUNTIME_ENV_KEYS = ("PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "LANG", "LC_ALL", "TERM")
_PRIVATE_DIRECTORY_MODE = 0o700
_PRIVATE_FILE_MODE = 0o600
_RUNTIME_SETUP_TIMEOUT_SECONDS = 30
_AGENT_TERMINATION_GRACE_SECONDS = 30
_HOST_PROCESS_GRACE_SECONDS = 5
_VERSION_TIMEOUT_SECONDS = 30
_VERSION_MAX_CHARS = 200
# Runs the version command with a home directory of its own, removed afterwards, so the CLI leaves
# no files in the agent's home before the agent starts.
_VERSION_SCRIPT = (
	'HOME="$(mktemp -d)" || exit 1; sh -c "$1"; status=$?; rm -rf "$HOME"; exit $status'
)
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

# The exit codes GNU timeout gives when it stopped the agent with SIGTERM or, after the grace
# period, with SIGKILL.
_TIMEOUT_EXIT_CODES = frozenset({124, 137})
# Matched in order against a failure message, case insensitively. A message that matches none is
# an agent_error.
_FAILURE_PATTERNS = (
	(
		AgentFailureCause.USAGE_LIMIT,
		re.compile(
			r"usage limit|hit your (usage )?limit|(hour|weekly|daily|monthly) limit|"
			r"rate.?limit|quota|too many requests|credit balance|out of credits|"
			r"insufficient credits",
			re.IGNORECASE,
		),
	),
	(
		AgentFailureCause.PROVIDER_CAPACITY,
		re.compile(
			r"at capacity|overloaded|server is busy|temporarily unavailable|service unavailable",
			re.IGNORECASE,
		),
	),
	(
		AgentFailureCause.SAFETY_FILTER,
		re.compile(r"cybersecurity|flagged|usage polic|content polic|safety|violat", re.IGNORECASE),
	),
)
# Claude Code's api_error_status values that name a failure cause.
_HTTP_STATUS_CAUSES = {
	429: AgentFailureCause.USAGE_LIMIT,
	503: AgentFailureCause.PROVIDER_CAPACITY,
	529: AgentFailureCause.PROVIDER_CAPACITY,
}
# Claude Code tools that schedule a prompt for later in the same session. In --print mode the CLI
# exits when the turn ends, so an agent whose last tool call is one of them stopped while it waited.
# Both Claude agents disallow them in agent.sh, and this catches a harness that still offers them.
_WAKEUP_TOOLS = frozenset({"ScheduleWakeup", "CronCreate"})


class AgentLog(NamedTuple):
	"""What read_agent_log finds in the agent's runner_output.log."""

	# The agent's turns, or None when the log reports none.
	turns: int | None
	# The agent's last message.
	summary: str
	# The last failure the log reports, or None when it reports none.
	failure: AgentFailure | None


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
	kind = agent.config.tool_hooks
	if kind is None:
		raise ValueError(
			f"agent {agent.name!r} declares no supported tool_hooks in agent.toml, so it "
			"cannot take workdir snapshots"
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
	filename = "hooks.json" if kind == ToolHookFormat.CODEX else TOOL_HOOK_SETTINGS
	settings = _snapshot_settings(kind, hook)
	_write_private(host_hooks_dir / filename, json.dumps(settings, indent=1))
	return f"{runtime_hooks_dir}/{filename}"


def _snapshot_settings(kind: ToolHookFormat, hook: str) -> dict[str, object]:
	if kind == ToolHookFormat.CODEX:
		hook += " --exit-code-2"
		command = {"type": "command", "command": hook, "timeout": _HOOK_TIMEOUT_SECONDS}
		return {"hooks": {"PreToolUse": [{"hooks": [command]}]}}
	if kind == ToolHookFormat.ZCODE:
		command = {
			"type": "command",
			"command": hook,
			"timeoutMs": _HOOK_TIMEOUT_SECONDS * 1000,
			"onError": "deny",
		}
		events = {"PreToolUse": [{"hooks": [command]}]}
		return {"hooks": {"enabled": True, "events": events}}
	return {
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
		read_agent_log. A nonzero exit code also gets a failure, the time limit when GNU timeout
		or the host stopped the agent, or else the last failure in the log, or unknown. A zero
		exit code gets a failure only when the agent ended waiting for a wakeup, agent_waiting.
	"""
	reasoning_effort = agent.config.reasoning_effort
	_write_private(host_support_dir / SUPPORT_SUBDIR / PROMPT_FILE, prompt_for_agent(agent, prompt))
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

	started = time.monotonic()
	timed_out = False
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
		timed_out = True
	timed_out = timed_out or (
		exit_code in _TIMEOUT_EXIT_CODES and time.monotonic() - started >= timeout_seconds
	)
	log = read_agent_log(output_path, agent.config.trace_format, secrets or {})
	failure: AgentFailure | None = None
	if timed_out and exit_code != 0:
		failure = AgentFailure(
			cause=AgentFailureCause.TIMEOUT, message=log.failure.message if log.failure else None
		)
	elif exit_code != 0:
		failure = log.failure or AgentFailure(cause=AgentFailureCause.UNKNOWN)
	elif log.failure is not None and log.failure.cause == AgentFailureCause.AGENT_WAITING:
		failure = log.failure
	return AgentResult(
		model=model,
		exit_code=exit_code,
		reasoning_effort=reasoning_effort,
		message_count=log.turns,
		output=log.summary,
		failure=failure,
	)


def agent_exit_error(result: AgentResult) -> str:
	"""Returns the run's error text for an agent that exited with a nonzero code or has a failure.

	It names the failure cause and quotes its message, such as
	"agent exited with code 1 (usage_limit): You've hit your usage limit.".
	"""
	text = f"agent exited with code {result.exit_code}"
	if result.failure is None:
		return text
	text += f" ({result.failure.cause.value})"
	return f"{text}: {result.failure.message}" if result.failure.message else text


def read_agent_log(path: Path, trace_format: TraceFormat, secrets: Mapping[str, str]) -> AgentLog:
	"""Reads the agent's turn count, last message and last failure from its runner_output.log.

	The trace viewer's reader for trace_format parses the log and redacts secrets. The message is
	cut to AGENT_SUMMARY_MAX_CHARS. The failure is read by _logged_failure. A raw log, or a log
	that cannot be read, gives None, an empty message and no failure.
	"""
	reader = trace_reader(trace_format.value)
	if reader is None:
		return AgentLog(None, "", None)
	try:
		lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
	except OSError:
		return AgentLog(None, "", None)
	events = list(reader(lines, secrets, {}))
	text = final_text(events).strip()
	if len(text) > AGENT_SUMMARY_MAX_CHARS:
		text = text[: AGENT_SUMMARY_MAX_CHARS - 3] + "..."
	return AgentLog(turn_count(trace_format.value, events), text, _logged_failure(lines, secrets))


def _logged_failure(lines: Sequence[str], secrets: Mapping[str, str]) -> AgentFailure | None:
	"""Returns the last failure the agent's log reports, or None when it reports none.

	The failure is the last Codex or ZCode turn.failed, or Claude Code result with is_error,
	unless a later turn or result succeeded. Without one, it is the last error event, which Codex
	and DSH write. The cause comes from _FAILURE_PATTERNS, then from Claude Code's
	api_error_status and refusal stop reason. A Claude Code rate_limit_event whose status is not
	allowed makes an unmatched or missing failure a usage_limit. With no failure, a successful
	Claude Code result whose last tool call was one of _WAKEUP_TOOLS gives agent_waiting.
	"""
	final: tuple[str, AgentFailureCause | None] | None = None
	error_message: str | None = None
	rate_limit: str | None = None
	last_tool: str | None = None
	waiting_on: str | None = None
	for raw_line in lines:
		_, _, payload = split_trace_line(raw_line)
		if payload is None:
			continue
		event_type = payload.get("type")
		if event_type == "turn.failed":
			error = _as_dict(payload.get("error")) or _as_dict(
				_as_dict(payload.get("payload")).get("error")
			)
			final = (str(error.get("message") or "turn failed"), None)
		elif event_type == "turn.completed":
			final = None
		elif event_type == "result" and isinstance(payload.get("is_error"), bool):
			final = _claude_result_failure(payload) if payload["is_error"] else None
			waiting_on = (
				None if payload["is_error"] or last_tool not in _WAKEUP_TOOLS else last_tool
			)
		elif event_type == "assistant" and payload.get("parent_tool_use_id") is None:
			last_tool = _last_tool_name(payload) or last_tool
		elif event_type == "error":
			error_message = str(payload.get("message") or "") or error_message
		elif event_type == "rate_limit_event":
			rate_limit = _rate_limit_failure(_as_dict(payload.get("rate_limit_info")))

	message, hint = final if final is not None else (error_message, None)
	cause = _failure_cause(message, hint) if message else None
	if rate_limit is not None and cause in {None, AgentFailureCause.AGENT_ERROR}:
		cause = AgentFailureCause.USAGE_LIMIT
		message = message or rate_limit
	if cause is None and waiting_on is not None:
		cause = AgentFailureCause.AGENT_WAITING
		message = (
			f"the agent ended its turn after calling {waiting_on}, "
			"but a non-interactive run never wakes it"
		)
	if cause is None:
		return None
	return AgentFailure(cause=cause, message=_short_message(message or "", secrets))


def _last_tool_name(payload: Mapping[str, Any]) -> str | None:
	"""The name of the last tool a Claude Code assistant event calls, or None when it calls none."""
	content = _as_dict(payload.get("message")).get("content")
	blocks = content if isinstance(content, list) else []
	names = [
		str(block.get("name"))
		for block in blocks
		if isinstance(block, dict) and block.get("type") == "tool_use"
	]
	return names[-1] if names else None


def _claude_result_failure(payload: Mapping[str, Any]) -> tuple[str, AgentFailureCause | None]:
	"""The message and the cause its status suggests, for a Claude Code result with is_error."""
	message = str(payload.get("result") or payload.get("subtype") or "result is an error")
	if payload.get("stop_reason") == "refusal":
		return message, AgentFailureCause.SAFETY_FILTER
	status = payload.get("api_error_status")
	return message, _HTTP_STATUS_CAUSES.get(status) if isinstance(status, int) else None


def _rate_limit_failure(info: Mapping[str, Any]) -> str | None:
	"""Describes a Claude Code rate_limit_info that stopped the agent, or None when it allowed it.

	allowed_warning only warns that the limit is near.
	"""
	status = str(info.get("status") or "")
	if not status or status.startswith("allowed"):
		return None
	text = f"rate limit {status}"
	if info.get("rateLimitType"):
		text += f" ({info['rateLimitType']})"
	resets = info.get("resetsAt")
	if isinstance(resets, int | float):
		reset_time = datetime.fromtimestamp(resets, tz=timezone.utc)
		text += f", resets at {reset_time.strftime('%Y-%m-%dT%H:%M:%SZ')}"
	return text


def _failure_cause(message: str, hint: AgentFailureCause | None) -> AgentFailureCause:
	for cause, pattern in _FAILURE_PATTERNS:
		if pattern.search(message):
			return cause
	return hint or AgentFailureCause.AGENT_ERROR


def _short_message(message: str, secrets: Mapping[str, str]) -> str | None:
	"""The message redacted first, then on one line and cut to AGENT_FAILURE_MESSAGE_MAX_CHARS."""
	text = " ".join(redact_secrets(message, secrets).split())
	if len(text) > AGENT_FAILURE_MESSAGE_MAX_CHARS:
		text = text[: AGENT_FAILURE_MESSAGE_MAX_CHARS - 3] + "..."
	return text or None


def _as_dict(value: Any) -> dict[str, Any]:
	return value if isinstance(value, dict) else {}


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


class AgentVersion(NamedTuple):
	"""The agent CLI's version, or the reason Cupola could not read it."""

	version: str | None
	error: str | None


def read_agent_version(agent: AgentDefinition, runtime: BenchRuntime) -> AgentVersion:
	"""Runs the agent's version_command in the runtime and returns the first line it printed.

	The task runner calls this after check_agent_requirements and before the agent starts. In Docker
	the command runs as the agent user. A missing command, a nonzero exit code, a timeout or empty
	output gives no version and the reason, and the run goes on.
	"""
	command = agent.config.version_command
	if command is None:
		return AgentVersion(None, f"agent {agent.name!r} sets no version_command in agent.toml")
	script = ["sh", "-c", _VERSION_SCRIPT, "sh", command]
	if isinstance(runtime, DockerRuntime):
		script = ["runuser", "--user", "agent", "--preserve-environment", "--", *script]
	try:
		result = runtime.run_process(script, timeout=_VERSION_TIMEOUT_SECONDS)
	except subprocess.TimeoutExpired:
		return AgentVersion(None, f"{command} ran longer than {_VERSION_TIMEOUT_SECONDS} seconds")
	except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
		return AgentVersion(None, f"{command} could not run: {exc}")
	if result.returncode != 0:
		detail = _first_line(result.stderr) or _first_line(result.stdout)
		reason = f"{command} exited with code {result.returncode}"
		return AgentVersion(None, f"{reason}: {detail}" if detail else reason)
	version = _first_line(result.stdout)
	if version is None:
		return AgentVersion(None, f"{command} printed nothing")
	return AgentVersion(version, None)


def _first_line(text: str | None) -> str | None:
	"""Returns the first line of text that is not blank, stripped and cut to _VERSION_MAX_CHARS."""
	for line in (text or "").splitlines():
		if line.strip():
			return line.strip()[:_VERSION_MAX_CHARS]
	return None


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


def prompt_for_agent(agent: AgentDefinition, prompt: str) -> str:
	"""Returns the text the agent gets, the prompt followed by its agent.toml's prompt_append."""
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
	"AgentLog",
	"AgentVersion",
	"agent_exit_error",
	"check_agent_requirements",
	"clear_agent_support_dir",
	"install_workdir_snapshot_hook",
	"prepare_agent_runtime",
	"prepare_agent_support_dir",
	"read_agent_log",
	"read_agent_version",
	"run_agent",
]
