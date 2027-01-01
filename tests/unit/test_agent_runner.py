from __future__ import annotations

import os
import re
import signal
import subprocess
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace

import pytest
from identity_names import identifying_names_in

from models import (
	ArtifactRequirementsConfig,
	RunConfig,
	RuntimeConfig,
	RuntimeMode,
)
from runtime import agent_runner
from runtime.agent_runner import (
	AgentVersion,
	_agent_env,
	_agent_shell_command,
	_timeout_command,
	check_agent_requirements,
	install_workdir_snapshot_hook,
	prepare_agent_runtime,
	prepare_agent_support_dir,
	prompt_for_agent,
	read_agent_log,
	read_agent_version,
	run_agent,
)
from runtime.agents import (
	BUILTIN_AGENTS_DIR,
	AgentConfigError,
	AgentDefinition,
	TraceFormat,
	load_agent_dir,
)
from runtime.backend import DockerRuntime, LocalRuntime, _run_to_file
from runtime.monitors.cush.recorder import RUNTIME_SOCKET_DIR

from .test_trace_viewer import _CLAUDE_LOG, _CODEX_LOG, _DSH_LOG, _ZCODE_LOG

_PIPELINE = (
	'bash "$AGENT_SUPPORT_DIR"/support/entry.sh </dev/null 2>&1 | '
	'python3 "$AGENT_SUPPORT_DIR"/support/timestamp_lines.py'
)


class FakeRuntime:
	path_separator = ":"

	def __init__(self, installed: tuple[str, ...] = ("timeout",)) -> None:
		self.command: list[str] = []
		self.cwd: str | None = None
		self.env: dict[str, str] = {}
		self.stdin_text: str | None = None
		self.installed = set(installed)
		self.log = '{"type":"result"}\n'

	def resolve_executable(
		self,
		executable: str,
		*,
		cwd: str | None = None,
		env: Mapping[str, str] | None = None,
	) -> str | None:
		_ = cwd, env
		return f"/usr/bin/{executable}" if executable in self.installed else None

	def run_process_to_file(
		self,
		cmd: list[str],
		*,
		output_path: Path,
		cwd: str | None = None,
		env: Mapping[str, str] | None = None,
		stdin_text: str | None = None,
		timeout: float = 5.0,
	) -> subprocess.CompletedProcess[str]:
		_ = timeout
		self.command = cmd
		self.cwd = cwd
		self.env = dict(env or {})
		self.stdin_text = stdin_text
		output_path.write_text(self.log, encoding="utf-8")
		return subprocess.CompletedProcess(cmd, 0, "", "")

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
		return subprocess.CompletedProcess(cmd, 0, "", "")


def _write_agent(directory: Path, script: str, config: str = "") -> AgentDefinition:
	directory.mkdir(parents=True)
	(directory / "agent.sh").write_text(script, encoding="utf-8")
	if config:
		(directory / "agent.toml").write_text(config, encoding="utf-8")
	return load_agent_dir(directory)


_TOKEN_AGENT = """
reasoning_effort = "high"

[[secrets]]
name = "API_TOKEN"
hint = "export API_TOKEN"
"""


def _token_agent(tmp_path: Path) -> AgentDefinition:
	return _write_agent(tmp_path / "agents" / "token_agent", "true\n", _TOKEN_AGENT)


@pytest.mark.parametrize(
	"error", [OSError("docker unavailable"), subprocess.TimeoutExpired("docker", 5)]
)
def test_timeout_lookup_reports_runtime_failure(
	monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
	runtime = FakeRuntime()

	def fail_lookup(*args: object, **kwargs: object) -> None:
		raise error

	monkeypatch.setattr(runtime, "resolve_executable", fail_lookup)
	with pytest.raises(RuntimeError, match="failed to locate timeout") as caught:
		_timeout_command(runtime, 600)  # type: ignore[arg-type]
	assert caught.value.__cause__ is error


def test_agent_without_prompt_append_gets_the_prompt_unchanged(tmp_path: Path) -> None:
	agent = _write_agent(tmp_path / "plain", "true\n")
	assert prompt_for_agent(agent, "do the task") == "do the task"


def test_prompt_append_follows_a_blank_line(tmp_path: Path) -> None:
	agent = _write_agent(tmp_path / "append", "true\n", 'prompt_append = "Be brief."\n')
	assert prompt_for_agent(agent, "do the task\n") == "do the task\n\nBe brief."


def test_docker_agent_runs_as_unprivileged_user() -> None:
	command = _agent_shell_command(DockerRuntime())
	assert command[:4] == ["bash", "-o", "pipefail", "-c"]
	assert command[-1].startswith(
		'runuser --user agent --preserve-environment -- bash "$AGENT_SUPPORT_DIR"'
		"/support/entry.sh </dev/null 2>&1 | "
	)


def test_docker_agent_runtime_matches_host_socket_group(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	commands: list[list[str]] = []

	def run_process(
		_self: DockerRuntime,
		cmd: list[str],
		**_kwargs: object,
	) -> subprocess.CompletedProcess[str]:
		commands.append(cmd)
		return subprocess.CompletedProcess(cmd, 0, "", "")

	monkeypatch.setattr(DockerRuntime, "run_process", run_process)

	prepare_agent_runtime(DockerRuntime())

	assert len(commands) == 1
	assert commands[0][:3] == ["sh", "-e", "-c"]
	assert f"usermod --non-unique --uid {os.getuid()} agent;" in commands[0][3]
	assert 'socket="/var/run/docker.sock"' in commands[0][3]
	assert 'usermod -aG "$socket_group" agent' in commands[0][3]


def test_local_agent_uses_current_user() -> None:
	assert _agent_shell_command(LocalRuntime()) == ["bash", "-o", "pipefail", "-c", _PIPELINE]


def test_runner_passes_harness_contract_and_saves_output(tmp_path: Path) -> None:
	agent = _token_agent(tmp_path)
	support_dir = prepare_agent_support_dir(
		agent, tmp_path / "run", environ={"API_TOKEN": "token-secret"}
	)
	runtime = FakeRuntime()
	output_path = tmp_path / "runner_output.log"

	result = run_agent(
		agent,
		model="model-test",
		prompt="do the task",
		runtime=runtime,  # type: ignore[arg-type]
		cwd="/repo",
		runtime_home="/home/agent",
		host_support_dir=support_dir,
		runtime_support_dir="/run/agent",
		timeout_seconds=600,
		output_path=output_path,
	)

	assert runtime.command == [
		"timeout",
		"--signal=TERM",
		"--kill-after=30s",
		"600s",
		"bash",
		"-o",
		"pipefail",
		"-c",
		_PIPELINE,
	]
	assert runtime.cwd == "/repo"
	assert runtime.env == {
		"HOME": "/home/agent",
		"AGENT_SUPPORT_DIR": "/run/agent",
		"AGENT_DIR": "/run/agent/agent",
		"AGENT_STATE_DIR": "/run/agent/state",
		"AGENT_MODEL": "model-test",
		"AGENT_REASONING_EFFORT": "high",
	}
	# Secrets and the prompt never travel on the docker exec command line.
	assert "token-secret" not in " ".join(runtime.command + list(runtime.env.values()))
	assert runtime.stdin_text == ""
	assert (support_dir / "support" / "prompt.txt").read_text(encoding="utf-8") == "do the task"
	assert (support_dir / "support" / "secrets.sh").read_text(encoding="utf-8") == (
		"export API_TOKEN=token-secret\n"
	)
	assert result.exit_code == 0
	assert result.reasoning_effort == "high"
	assert output_path.read_text(encoding="utf-8") == '{"type":"result"}\n'


def test_runner_fails_before_starting_when_the_harness_is_not_installed(
	tmp_path: Path,
) -> None:
	agent = _write_agent(tmp_path / "needs_cli", "probe-cli\n", 'requires = ["probe-cli"]\n')
	(agent.directory / "install.sh").write_text("true\n", encoding="utf-8")
	runtime = FakeRuntime(installed=("timeout",))
	with pytest.raises(RuntimeError, match="requires probe-cli") as caught:
		check_agent_requirements(agent, runtime)  # type: ignore[arg-type]
	assert str(agent.directory / "install.sh") in str(caught.value)
	assert runtime.command == []


def test_agent_version_is_the_first_line_the_version_command_prints(tmp_path: Path) -> None:
	agent = _write_agent(
		tmp_path / "versioned",
		"true\n",
		"version_command = \"printf '\\\\n  mycli 1.2.3  \\\\nbuilt today\\\\n'\"\n",
	)
	runtime = LocalRuntime(workspace=str(tmp_path))
	assert read_agent_version(agent, runtime) == AgentVersion("mycli 1.2.3", None)


def test_agent_version_command_runs_with_a_home_it_removes(tmp_path: Path) -> None:
	agent = _write_agent(
		tmp_path / "home_writer",
		"true\n",
		'version_command = "touch \\"$HOME/.state\\" && echo \\"$HOME\\""\n',
	)
	version = read_agent_version(agent, LocalRuntime(workspace=str(tmp_path))).version
	assert version is not None
	assert version != str(Path.home())
	assert not Path(version).exists()


def test_a_failed_version_command_gives_the_reason_and_no_version(tmp_path: Path) -> None:
	agent = _write_agent(
		tmp_path / "broken",
		"true\n",
		'version_command = "echo starting; echo no such option >&2; exit 3"\n',
	)
	assert read_agent_version(agent, LocalRuntime(workspace=str(tmp_path))) == AgentVersion(
		None, "echo starting; echo no such option >&2; exit 3 exited with code 3: no such option"
	)


def test_a_version_command_that_prints_nothing_gives_no_version(tmp_path: Path) -> None:
	agent = _write_agent(tmp_path / "quiet", "true\n", 'version_command = "true"\n')
	assert read_agent_version(agent, LocalRuntime(workspace=str(tmp_path))) == AgentVersion(
		None, "true printed nothing"
	)


def test_an_agent_without_a_version_command_gives_the_reason(tmp_path: Path) -> None:
	agent = _write_agent(tmp_path / "plain", "true\n")
	runtime = FakeRuntime()
	assert read_agent_version(agent, runtime) == AgentVersion(  # type: ignore[arg-type]
		None, "agent 'plain' sets no version_command in agent.toml"
	)
	assert runtime.command == []


def test_a_version_command_that_hangs_gives_the_reason(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	agent = _write_agent(tmp_path / "slow", "true\n", 'version_command = "mycli --version"\n')

	def hang(*args: object, **kwargs: object) -> None:
		raise subprocess.TimeoutExpired("docker", 30)

	monkeypatch.setattr(DockerRuntime, "run_process", hang)
	assert read_agent_version(agent, DockerRuntime()) == AgentVersion(
		None, "mycli --version ran longer than 30 seconds"
	)


def test_docker_agent_version_runs_as_the_agent_user(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	agent = _write_agent(tmp_path / "docker", "true\n", 'version_command = "mycli --version"\n')
	commands: list[list[str]] = []

	def run_process(
		_self: DockerRuntime, cmd: list[str], **_kwargs: object
	) -> subprocess.CompletedProcess[str]:
		commands.append(cmd)
		return subprocess.CompletedProcess(cmd, 0, "mycli 4.5.6\n", "")

	monkeypatch.setattr(DockerRuntime, "run_process", run_process)
	assert read_agent_version(agent, DockerRuntime()) == AgentVersion("mycli 4.5.6", None)
	assert commands[0][:5] == ["runuser", "--user", "agent", "--preserve-environment", "--"]
	assert commands[0][-1] == "mycli --version"


@pytest.mark.parametrize(
	"name", sorted(path.parent.name for path in BUILTIN_AGENTS_DIR.glob("*/agent.sh"))
)
def test_every_builtin_agent_that_requires_a_cli_has_a_version_command(name: str) -> None:
	config = load_agent_dir(BUILTIN_AGENTS_DIR / name).config
	assert (config.version_command is not None) == bool(config.requires)


def test_support_dir_holds_agent_copy_and_support_files(tmp_path: Path) -> None:
	agent = _token_agent(tmp_path)
	support_dir = prepare_agent_support_dir(
		agent, tmp_path / "run", environ={"API_TOKEN": "token-secret"}
	)

	assert support_dir.stat().st_mode & 0o777 == 0o700
	assert (support_dir / "support" / "entry.sh").is_file()
	assert (support_dir / "support" / "timestamp_lines.py").is_file()
	assert (support_dir / "agent" / "agent.sh").read_text(encoding="utf-8") == "true\n"
	assert (support_dir / "state").is_dir()
	secrets = support_dir / "support" / "secrets.sh"
	assert secrets.stat().st_mode & 0o777 == 0o600


_FILE_AGENT = """
[[files]]
target = ".cli/auth.json"
sources = ["${AUTH_OVERRIDE}", "${CLI_HOME}/auth.json"]
hint = "log in first"
"""


def test_declared_files_are_copied_to_private_state_dir(tmp_path: Path) -> None:
	auth = tmp_path / "auth.json"
	auth.write_text('{"tokens":{}}', encoding="utf-8")
	support_dir = prepare_agent_support_dir(
		_write_agent(tmp_path / "file_agent", "true\n", _FILE_AGENT),
		tmp_path / "run",
		environ={"AUTH_OVERRIDE": str(auth)},
	)

	target = support_dir / "state" / ".cli" / "auth.json"
	assert target.read_text(encoding="utf-8") == '{"tokens":{}}'
	assert target.stat().st_mode & 0o777 == 0o600
	assert not (support_dir / "support" / "secrets.sh").exists()


def test_missing_declared_file_does_not_leave_support_dir(tmp_path: Path) -> None:
	parent = tmp_path / "run"
	with pytest.raises(AgentConfigError, match="log in first") as caught:
		prepare_agent_support_dir(
			_write_agent(tmp_path / "file_agent", "true\n", _FILE_AGENT),
			parent,
			environ={"AUTH_OVERRIDE": str(tmp_path / "missing.json")},
		)
	assert "missing.json" in str(caught.value)
	assert not (parent / "agent-support").exists()


def test_missing_secret_names_the_variable_and_hint(tmp_path: Path) -> None:
	with pytest.raises(AgentConfigError, match="missing API_TOKEN: export API_TOKEN"):
		prepare_agent_support_dir(_token_agent(tmp_path), tmp_path / "run", environ={})


def test_docker_agent_environment_does_not_copy_host_runtime(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setenv("API_TOKEN", "token-secret")
	monkeypatch.setenv("PATH", "/host/bin")
	env = _agent_env(
		_token_agent(tmp_path),
		model="model-test",
		runtime_home="/home/agent",
		runtime_support_dir="/run/agent",
		include_host_runtime=False,
	)
	assert "PATH" not in env
	assert "API_TOKEN" not in env
	assert "PROMPT" not in env


def test_local_agent_runs_through_the_whole_contract(tmp_path: Path) -> None:
	"""A throwaway agent, run for real, covering environment, secrets, stdin and exit code."""
	agent = _write_agent(
		tmp_path / "agents" / "probe",
		r"""#!/bin/bash
printf 'prompt=%s\n' "$PROMPT"
printf 'secret=%s\n' "$PROBE_TOKEN"
printf 'model=%s effort=%s\n' "$AGENT_MODEL" "$AGENT_REASONING_EFFORT"
printf 'cwd=%s\n' "$(pwd)"
if read -r line; then echo "stdin=open"; else echo "stdin=empty"; fi
test -f "$AGENT_SUPPORT_DIR/support/secrets.sh" && echo "secrets-file=present" || echo "secrets-file=removed"
cat "$AGENT_DIR/notes.txt"
echo 'to stderr' >&2
exit 7
""",
		"""
reasoning_effort = "low"
prompt_append = "Be brief."

[[secrets]]
name = "PROBE_TOKEN"
from_env = ["HOST_PROBE_TOKEN"]
""",
	)
	(agent.directory / "notes.txt").write_text("helper file\n", encoding="utf-8")
	workspace = tmp_path / "workspace"
	workspace.mkdir()
	support_dir = prepare_agent_support_dir(
		agent, tmp_path / "run", environ={"HOST_PROBE_TOKEN": 'it\'s $ecret "x"'}
	)
	output_path = tmp_path / "runner_output.log"

	result = run_agent(
		agent,
		model="model-x",
		prompt="line one\nline two",
		runtime=LocalRuntime(workspace=str(workspace)),
		cwd=str(workspace),
		runtime_home=str(tmp_path),
		host_support_dir=support_dir,
		runtime_support_dir=str(support_dir),
		timeout_seconds=30,
		output_path=output_path,
	)

	assert result.exit_code == 7
	assert result.reasoning_effort == "low"
	lines = output_path.read_text(encoding="utf-8").splitlines()
	assert all(re.match(r"^\[\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\] ", line) for line in lines)
	text = [line.split("] ", 1)[1] for line in lines]
	assert text[:4] == ["prompt=line one", "line two", "", "Be brief."]
	assert 'secret=it\'s $ecret "x"' in text
	assert "model=model-x effort=low" in text
	assert f"cwd={workspace}" in text
	assert "stdin=empty" in text
	assert "secrets-file=removed" in text
	assert "helper file" in text
	assert "to stderr" in text


def test_entry_script_keeps_the_runner_variables_from_the_agent_cli(tmp_path: Path) -> None:
	# agent.sh reads the runner's variables. The commands it starts do not inherit them.
	agent = _write_agent(
		tmp_path / "agents" / "probe",
		'printf %s "$AGENT_MODEL" > model.txt\nenv > env.txt\n',
		'reasoning_effort = "high"\n',
	)
	support_dir = prepare_agent_support_dir(agent, tmp_path / "run")
	runtime = FakeRuntime()
	run_agent(
		agent,
		model="model-x",
		prompt="do the task",
		runtime=runtime,  # type: ignore[arg-type]
		cwd=str(tmp_path),
		runtime_home=str(tmp_path),
		host_support_dir=support_dir,
		runtime_support_dir=str(support_dir),
		timeout_seconds=30,
		output_path=tmp_path / "runner_output.log",
		tool_hook_settings="/hooks/settings.json",
	)
	(entry,) = support_dir.glob(f"*/{agent_runner.ENTRY_SCRIPT}")

	subprocess.run(
		["/bin/bash", str(entry)],
		cwd=tmp_path,
		env=runtime.env,
		stdin=subprocess.DEVNULL,
		check=True,
		timeout=30,
	)

	assert (tmp_path / "model.txt").read_text(encoding="utf-8") == "model-x"
	child_env = (tmp_path / "env.txt").read_text(encoding="utf-8").replace(str(tmp_path), "")
	assert not identifying_names_in(child_env)
	names = {line.split("=", 1)[0] for line in child_env.splitlines() if "=" in line}
	assert names & set(runtime.env) == {"HOME"}
	assert "PROMPT=do the task" in child_env


@pytest.mark.parametrize(
	"name", sorted(path.parent.name for path in BUILTIN_AGENTS_DIR.glob("*/agent.sh"))
)
def test_support_dir_of_every_builtin_agent_does_not_name_the_benchmark(
	name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	agent = load_agent_dir(BUILTIN_AGENTS_DIR / name)
	credential = tmp_path / "credential"
	credential.write_text("{}", encoding="utf-8")
	monkeypatch.setattr(
		agent_runner,
		"resolve_secrets",
		lambda agent, environ: {s.name: "x" for s in agent.config.secrets},
	)
	monkeypatch.setattr(
		agent_runner,
		"resolve_files",
		lambda agent, environ: [(credential, f.target) for f in agent.config.files],
	)
	support_dir = prepare_agent_support_dir(agent, tmp_path / "run")
	run_agent(
		agent,
		model="model-x",
		prompt="do the task",
		runtime=FakeRuntime(),  # type: ignore[arg-type]
		cwd="/repo",
		runtime_home="/home/agent",
		host_support_dir=support_dir,
		runtime_support_dir="/support",
		timeout_seconds=30,
		output_path=tmp_path / "runner_output.log",
	)
	if agent.config.tool_hooks is not None:
		install_workdir_snapshot_hook(
			agent,
			support_dir / "hooks",
			agent_runner.RUNTIME_TOOL_HOOKS_DIR,
			runtime_socket_path=f"{RUNTIME_SOCKET_DIR}/command.sock",
		)

	# Only agent.sh and the agent's own data files are copied. agent.toml and install.sh stay
	# behind.
	assert not {"agent.toml", "install.sh"} & {path.name for path in support_dir.rglob("*")}
	for path in support_dir.rglob("*"):
		relative = str(path.relative_to(support_dir))
		assert not identifying_names_in(relative), relative
		if path.is_file():
			assert not identifying_names_in(path.read_text(encoding="utf-8")), relative


def test_local_runtime_streams_combined_output_to_file(tmp_path: Path) -> None:
	output_path = tmp_path / "runner_output.log"
	result = LocalRuntime(workspace=str(tmp_path)).run_process_to_file(
		["bash", "-c", "printf stdout; printf stderr >&2"],
		output_path=output_path,
	)
	assert result.returncode == 0
	assert output_path.read_text(encoding="utf-8") == "stdoutstderr"


def test_local_agent_process_does_not_inherit_unlisted_host_environment(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setenv("CUPOLA_HOST_SECRET", "must-not-leak")
	output_path = tmp_path / "runner_output.log"
	result = LocalRuntime(workspace=str(tmp_path)).run_process_to_file(
		["sh", "-c", 'printf %s "${CUPOLA_HOST_SECRET-unset}"'],
		output_path=output_path,
		env={"PATH": os.environ["PATH"]},
	)

	assert result.returncode == 0
	assert output_path.read_text(encoding="utf-8") == "unset"


def test_docker_artifact_workspace_mount_preserves_host_path(tmp_path: Path) -> None:
	task = RunConfig(
		id="docker-artifact",
		runtime=RuntimeConfig(mode=RuntimeMode.DOCKER, image="agent-env:latest"),
		artifact_requirements=ArtifactRequirementsConfig(docker=True),
	)
	support_dir = tmp_path / "agent-support"
	support_dir.mkdir()
	# start() starts the run's own Docker daemon before it builds this command.
	runtime = DockerRuntime(
		container_name="test-container",
		resolved_image="agent-env:latest",
		docker_socket_dir="/tmp/docker-x",
	)
	session = SimpleNamespace(
		run_spec=task,
		host_workspace=tmp_path,
		runtime_workspace=str(tmp_path),
		host_refs=None,
		host_agent_support_dir=support_dir,
		runtime_agent_support_dir="/run/agent",
		runtime_agent_user="agent",
		runtime_agent_home="/home/agent",
		host_command_socket_dir=None,
		runtime_command_socket_dir=None,
		host_tool_hooks_dir=None,
		runtime_tool_hooks_dir=None,
	)

	command = runtime._docker_run_command(session)  # type: ignore[arg-type]
	assert f"{tmp_path}:{tmp_path}" in command
	assert f"{support_dir}:/run/agent" in command
	assert f"{support_dir}:/home/agent" not in command
	assert command[command.index("-w") + 1] == str(tmp_path)
	assert "/tmp/docker-x/docker.sock:/var/run/docker.sock" in command
	assert "/var/run/docker.sock:/var/run/docker.sock" not in command


def test_docker_run_mounts_the_command_socket_read_only(tmp_path: Path) -> None:
	task = RunConfig(
		id="monitored",
		runtime=RuntimeConfig(mode=RuntimeMode.DOCKER, image="agent-env:latest"),
	)
	support_dir = tmp_path / "agent-support"
	support_dir.mkdir()
	socket_dir = tmp_path / "sockets" / "mon-abcd1234"
	socket_dir.mkdir(parents=True)
	runtime = DockerRuntime(container_name="test-container", resolved_image="agent-env:latest")
	session = SimpleNamespace(
		run_spec=task,
		host_workspace=tmp_path,
		runtime_workspace="/repo",
		host_refs=None,
		host_agent_support_dir=support_dir,
		runtime_agent_support_dir="/run/agent",
		runtime_agent_user="agent",
		runtime_agent_home="/home/agent",
		host_command_socket_dir=socket_dir,
		runtime_command_socket_dir="/run/cmd",
		host_tool_hooks_dir=None,
		runtime_tool_hooks_dir=None,
	)

	command = runtime._docker_run_command(session)  # type: ignore[arg-type]

	# Read-only. connect(2) still works, but the agent, which has sudo, cannot unlink the socket and
	# quietly end its own monitoring.
	assert f"{socket_dir}:/run/cmd:ro" in command
	# The socket directory is the only monitoring path the container can see. The trace itself is
	# never mounted.
	assert not any("commands.jsonl" in argument for argument in command)


def test_docker_run_has_no_socket_mount_without_monitoring(tmp_path: Path) -> None:
	task = RunConfig(
		id="unmonitored",
		runtime=RuntimeConfig(mode=RuntimeMode.DOCKER, image="agent-env:latest"),
	)
	support_dir = tmp_path / "agent-support"
	support_dir.mkdir()
	runtime = DockerRuntime(container_name="test-container", resolved_image="agent-env:latest")
	session = SimpleNamespace(
		run_spec=task,
		host_workspace=tmp_path,
		runtime_workspace="/repo",
		host_refs=None,
		host_agent_support_dir=support_dir,
		runtime_agent_support_dir="/run/agent",
		runtime_agent_user="agent",
		runtime_agent_home="/home/agent",
		host_command_socket_dir=None,
		runtime_command_socket_dir=None,
		host_tool_hooks_dir=None,
		runtime_tool_hooks_dir=None,
	)

	assert not any("/run/cmd:" in argument for argument in runtime._docker_run_command(session))  # type: ignore[arg-type]


def test_docker_run_mounts_the_tool_hooks_read_only(tmp_path: Path) -> None:
	task = RunConfig(
		id="snapshotted",
		runtime=RuntimeConfig(mode=RuntimeMode.DOCKER, image="agent-env:latest"),
	)
	support_dir = tmp_path / "agent-support"
	hooks_dir = tmp_path / "tool-hooks"
	runtime = DockerRuntime(container_name="test-container", resolved_image="agent-env:latest")
	session = SimpleNamespace(
		run_spec=task,
		host_workspace=tmp_path,
		runtime_workspace="/repo",
		host_refs=None,
		host_agent_support_dir=support_dir,
		runtime_agent_support_dir="/run/agent",
		runtime_agent_user="agent",
		runtime_agent_home="/home/agent",
		host_command_socket_dir=None,
		runtime_command_socket_dir=None,
		host_tool_hooks_dir=hooks_dir,
		runtime_tool_hooks_dir="/run/agent-hooks",
	)

	command = runtime._docker_run_command(session)  # type: ignore[arg-type]

	# Read-only, and outside the writable support directory. The agent has sudo, so this keeps it
	# from editing or removing the hook that snapshots its workspace.
	assert f"{hooks_dir}:/run/agent-hooks:ro" in command
	assert f"{support_dir}:/run/agent" in command


def test_agent_shell_command_can_bypass_the_cush() -> None:
	"""Under monitoring the harness runs on the preserved real bash.

	Its outer shell carries the agent's whole transcript through a pipe, and the shell monitor
	buffers a
	command's output until the command ends. Routing it through the shell monitor would hold the
	entire run's
	output in container RAM, and would record Cupola's own two shells as if the agent had run them.
	"""
	real_shell = "/usr/lib/shell-wrapper/bash.real"

	command = _agent_shell_command(DockerRuntime(), shell_path=real_shell)

	assert command[0] == real_shell
	# Both the outer pipeline shell and the inner shell that runs the entry script use the real
	# bash.
	assert f'-- {real_shell} "$AGENT_SUPPORT_DIR"/support/entry.sh' in command[-1]
	assert "-- bash " not in command[-1]
	# The entry script sources agent.sh in that same shell, so agent.sh never runs on /bin/bash,
	# which is the shell monitor.
	entry = (Path(agent_runner.__file__).with_name("agent_support") / "entry.sh").read_text()
	assert '\n. "$AGENT_DIR/agent.sh"\n' in entry


def test_agent_shell_command_defaults_to_plain_bash() -> None:
	# An unmonitored run must be byte-identical to before.
	command = _agent_shell_command(DockerRuntime())

	assert command[0] == "bash"
	assert '-- bash "$AGENT_SUPPORT_DIR"/support/entry.sh' in command[-1]


def test_docker_stop_preserves_container_until_cleanup(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	commands: list[list[str]] = []

	def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
		commands.append(cmd)
		return subprocess.CompletedProcess(cmd, 0, "", "")

	monkeypatch.setattr(subprocess, "run", fake_run)
	runtime = DockerRuntime(
		container_id="container-id",
		container_name="container-name",
		resolved_image="agent-env:latest",
	)
	session = SimpleNamespace(
		task_id="test",
		run_spec=RunConfig(
			id="test",
			runtime=RuntimeConfig(
				mode="docker", keep_committed_snapshot=False, include_workspace_in_snapshot=False
			),
		),
	)

	runtime.stop(session)  # type: ignore[arg-type]
	assert runtime.container_id == "container-id"
	assert runtime.container_stopped is True
	assert commands == [["docker", "stop", "--time", "30", "container-id"]]

	saved_image = runtime.snapshot(session)  # type: ignore[arg-type]
	assert saved_image is not None
	assert commands[1] == ["docker", "commit", "container-id", saved_image]

	runtime.cleanup(session)  # type: ignore[arg-type]
	assert runtime.container_id is None
	assert runtime.container_removed is True
	assert commands[2] == ["docker", "rm", "-f", "container-id"]
	assert commands[3] == ["docker", "rmi", "-f", saved_image]


@pytest.mark.parametrize(("returncode", "expected"), [(0, "sha256:abc"), (1, None)])
def test_docker_image_id_names_the_image_the_container_started_from(
	monkeypatch: pytest.MonkeyPatch, returncode: int, expected: str | None
) -> None:
	commands: list[list[str]] = []

	def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
		commands.append(cmd)
		return subprocess.CompletedProcess(cmd, returncode, "sha256:abc\n", "no such container")

	monkeypatch.setattr(subprocess, "run", fake_run)
	assert DockerRuntime().image_id() is None
	assert DockerRuntime(container_id="container-id").image_id() == expected
	assert commands == [["docker", "inspect", "--format", "{{.Image}}", "container-id"]]


def test_docker_runtime_records_the_socket_of_its_own_daemon_after_removing_it(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
		return subprocess.CompletedProcess(cmd, 0, "", "")

	monkeypatch.setattr(subprocess, "run", fake_run)
	socket_dir = tmp_path / "docker-x"
	socket_dir.mkdir()
	runtime = DockerRuntime(
		container_id="container-id",
		container_name="container-name",
		resolved_image="agent-env:latest",
		docker_helper="container-name-docker",
		docker_socket_dir=str(socket_dir),
	)
	session = SimpleNamespace(
		task_id="test",
		run_spec=RunConfig(
			id="test",
			runtime=RuntimeConfig(
				mode="docker", keep_committed_snapshot=False, include_workspace_in_snapshot=False
			),
		),
		runtime_workspace="/repo",
		runtime_agent_user="agent",
		runtime_agent_home="/home/agent",
	)
	socket = f"{socket_dir}/docker.sock"
	assert runtime.runtime_result(session).docker_socket == socket  # type: ignore[arg-type]

	runtime.cleanup(session)  # type: ignore[arg-type]
	assert runtime.docker_socket is None
	assert not socket_dir.exists()
	# The record still names the daemon the agent used.
	assert runtime.runtime_result(session).docker_socket == socket  # type: ignore[arg-type]


def test_an_interrupt_stops_the_agent_that_timeout_runs_in_its_own_process_group(
	tmp_path: Path,
) -> None:
	"""GNU timeout moves the agent out of this process group, where an interrupt does not reach."""
	pid_file = tmp_path / "agent.pid"
	# A pipeline, as the agent runs in, so the sleep is a grandchild of timeout.
	command = ["timeout", "60s", "bash", "-c", f"bash -c 'echo $$ > {pid_file}; sleep 60' | cat"]

	def interrupt() -> None:
		for _ in range(100):
			if pid_file.is_file() and pid_file.read_text().strip():
				break
			time.sleep(0.05)
		os.kill(os.getpid(), signal.SIGINT)

	threading.Thread(target=interrupt).start()
	with pytest.raises(KeyboardInterrupt):
		_run_to_file(command, output_path=tmp_path / "out.log", timeout=30)
	agent = int(pid_file.read_text())
	for _ in range(100):
		try:
			os.kill(agent, 0)
		except ProcessLookupError:
			break
		time.sleep(0.05)
	else:
		os.kill(agent, signal.SIGKILL)
		raise AssertionError("the agent outlived the interrupt")


@pytest.mark.parametrize(
	("trace_format", "log", "count", "summary"),
	[
		(TraceFormat.CLAUDE_CODE, _CLAUDE_LOG, 1, "done"),
		(TraceFormat.CODEX, _CODEX_LOG, 1, "done"),
		(TraceFormat.DSH, _DSH_LOG, 1, "All done."),
		# Two replies, m1 and m2, each a turn.
		(TraceFormat.ZCODE, _ZCODE_LOG, 2, "All done."),
	],
)
def test_agent_log_gives_the_turn_count_and_last_message(
	tmp_path: Path, trace_format: TraceFormat, log: str, count: int, summary: str
) -> None:
	path = tmp_path / "runner_output.log"
	path.write_text(log, encoding="utf-8")

	assert read_agent_log(path, trace_format, {}) == (count, summary, None)


def test_raw_agent_log_leaves_the_count_unknown(tmp_path: Path) -> None:
	path = tmp_path / "runner_output.log"
	path.write_text(_CLAUDE_LOG, encoding="utf-8")

	assert read_agent_log(path, TraceFormat.RAW, {}) == (None, "", None)
	assert read_agent_log(tmp_path / "missing.log", TraceFormat.CLAUDE_CODE, {}) == (
		None,
		"",
		None,
	)


def test_claude_log_without_a_result_gives_the_last_text(tmp_path: Path) -> None:
	"""A Claude Code run stopped by its time limit writes no result event."""
	path = tmp_path / "runner_output.log"
	path.write_text(_CLAUDE_LOG.rsplit('{"type":"result"', 1)[0], encoding="utf-8")

	assert read_agent_log(path, TraceFormat.CLAUDE_CODE, {}) == (None, "done", None)


def test_agent_log_message_is_redacted_and_cut(tmp_path: Path) -> None:
	path = tmp_path / "runner_output.log"
	long_text = "secret-value " + "x" * 9_000
	path.write_text(f'{{"type":"result","num_turns":3,"result":"{long_text}"}}\n', encoding="utf-8")

	count, summary, _ = read_agent_log(
		path, TraceFormat.CLAUDE_CODE, {"TEST_TOKEN": "secret-value"}
	)

	assert count == 3
	assert summary.startswith("[REDACTED:TEST_TOKEN] xxx")
	assert len(summary) == 8_000 and summary.endswith("...")


def test_runner_fills_the_message_count_and_summary_from_the_log(tmp_path: Path) -> None:
	agent = _write_agent(tmp_path / "agents" / "claude", "true\n", 'trace_format = "claude_code"\n')
	runtime = FakeRuntime()
	runtime.log = _CLAUDE_LOG

	result = run_agent(
		agent,
		model="model-test",
		prompt="do the task",
		runtime=runtime,  # type: ignore[arg-type]
		cwd="/repo",
		runtime_home="/home/agent",
		host_support_dir=prepare_agent_support_dir(agent, tmp_path / "run", environ={}),
		runtime_support_dir="/run/agent",
		timeout_seconds=600,
		output_path=tmp_path / "runner_output.log",
		secrets={"TEST_TOKEN": "done"},
	)

	assert (result.message_count, result.output) == (1, "[REDACTED:TEST_TOKEN]")
