"""What the agent image contains from the Cupola checkout, and the paths it names."""

from __future__ import annotations

import re
import shlex
import subprocess
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest
from identity_names import IDENTIFYING_NAMES, identifying_names_in

import constants
from evaluator.oracles.oracle_checks_runtime import DockerRuntimeCheckExecutor
from models import RunConfig, RuntimeConfig
from runtime import agent_runner
from runtime.backend import DockerRuntime
from runtime.monitors.cush import recorder as monitoring
from runtime.monitors.cush.recorder import _INSTALL_CUSH, CUSH_PATH, REAL_SHELL_PATH

_DOCKERFILE = Path(__file__).parents[2] / "Dockerfile"


def _instructions(text: str) -> list[str]:
	"""The Dockerfile's instructions, with continuation lines joined and comments dropped."""
	instructions: list[str] = []
	current = ""
	for line in text.splitlines():
		stripped = line.strip()
		if not current and (not stripped or stripped.startswith("#")):
			continue
		if stripped.endswith("\\"):
			current += stripped[:-1] + " "
			continue
		instructions.append(current + stripped)
		current = ""
	if current:
		instructions.append(current)
	return instructions


def _final_stage(instructions: list[str]) -> list[str]:
	starts = [i for i, inst in enumerate(instructions) if inst.upper().startswith("FROM ")]
	return instructions[starts[-1] :]


def _context_sources(instruction: str) -> list[str]:
	"""Build-context paths a COPY or ADD instruction copies, or [] for other instructions."""
	words = shlex.split(instruction)
	if words[0].upper() not in {"COPY", "ADD"}:
		return []
	args = words[1:]
	if any(arg.startswith("--from=") for arg in args):
		return []
	paths = [arg for arg in args if not arg.startswith("--")]
	return paths[:-1]


def _image_context_sources() -> list[str]:
	instructions = _final_stage(_instructions(_DOCKERFILE.read_text(encoding="utf-8")))
	return [source for inst in instructions for source in _context_sources(inst)]


def test_the_agent_image_copies_nothing_from_the_cupola_checkout() -> None:
	# The final stage once copied pyproject.toml and uv.lock for a dependency sync that nothing
	# used. Any file from the checkout can name the benchmark.
	assert _image_context_sources() == []


def test_the_agent_image_has_no_benchmark_named_paths() -> None:
	instructions = "\n".join(_final_stage(_instructions(_DOCKERFILE.read_text(encoding="utf-8"))))

	assert not re.findall(
		rf"/[\w./-]*(?:{'|'.join(IDENTIFYING_NAMES)})[\w./-]*", instructions, re.IGNORECASE
	)
	assert not re.search(r"^WORKDIR\s+/opt/", instructions, re.MULTILINE)


def test_the_shell_cush_paths_do_not_name_the_benchmark() -> None:
	main_rs = (_DOCKERFILE.parent / "src/runtime/monitors/cush/bin/src/main.rs").read_text(
		encoding="utf-8"
	)
	default = re.search(r'const DEFAULT_REAL_SHELL: &str = "([^"]+)";', main_rs)

	for path in (CUSH_PATH, REAL_SHELL_PATH):
		assert not identifying_names_in(path)
	assert default is not None and default.group(1) == REAL_SHELL_PATH
	assert not identifying_names_in(_INSTALL_CUSH)


def test_the_shell_cush_binary_strings_do_not_name_the_benchmark() -> None:
	# The shell monitor replaces /bin/bash, so strings /bin/bash shows every literal in it.
	cush = _DOCKERFILE.parent / "src/runtime/monitors/cush/bin"
	for source in sorted((cush / "src").glob("*.rs")):
		code = re.sub(r"^\s*//.*$", "", source.read_text(encoding="utf-8"), flags=re.MULTILINE)
		for literal in re.findall(r'"(?:[^"\\]|\\.)*"', code):
			assert not identifying_names_in(literal), (source.name, literal)
			assert "cush:" not in literal, (source.name, literal)
	cargo = (cush / "Cargo.toml").read_text(encoding="utf-8")
	assert re.search(r"^\[profile\.release\][^[]*^strip = true$", cargo, re.MULTILINE)


def test_agent_scripts_copied_into_runs_do_not_name_the_benchmark() -> None:
	# agent.sh is copied into every run and install.sh into the image build, where docker history
	# shows the variables the install step sets.
	agents = _DOCKERFILE.parent / "agents"
	for script in sorted([*agents.glob("*/agent.sh"), *agents.glob("*/install.sh")]):
		assert not identifying_names_in(script.read_text(encoding="utf-8")), script
	assert not identifying_names_in(_DOCKERFILE.read_text(encoding="utf-8"))


def test_runtime_paths_and_docker_names_do_not_name_the_benchmark_or_the_task(
	monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
	# An agent with the host Docker socket sees every container and image name.
	calls: list[list[str]] = []

	def run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
		calls.append(cmd)
		return subprocess.CompletedProcess(cmd, 0, "container-id\n", "")

	monkeypatch.setattr(subprocess, "run", run)
	monkeypatch.setattr(DockerRuntime, "_docker_run_command", lambda _self, _session: ["run"])
	runtime = DockerRuntime(image="image")
	session = SimpleNamespace(
		task_id="secret_task",
		run_spec=RunConfig(
			id="secret_task",
			runtime=RuntimeConfig(mode="docker", include_workspace_in_snapshot=False),
		),
	)
	runtime.prepare(session)  # type: ignore[arg-type]
	runtime.snapshot(session)  # type: ignore[arg-type]
	agent_runner.prepare_agent_runtime(runtime)
	agent_runner.clear_agent_support_dir(runtime, "/run/support")
	oracle = DockerRuntimeCheckExecutor(
		image="image", path_mounts=(), default_cwd=tmp_path, runtime_cwd=PurePosixPath("/repo")
	)

	names = [
		monitoring.RUNTIME_SOCKET_DIR,
		agent_runner.RUNTIME_SUPPORT_DIR,
		agent_runner.RUNTIME_TOOL_HOOKS_DIR,
		constants.DEFAULT_DOCKER_IMAGE,
		constants.DEFAULT_MONITOR_SOCKET_ROOT_DIR,
		str(runtime.container_name),
		str(runtime.saved_image),
		oracle._container_name,
		# docker commit, the socket group setup and the support dir cleanup.
		*(shlex.join(call) for call in calls),
	]
	for name in names:
		assert not identifying_names_in(name), name
		assert "secret_task" not in name, name


def test_the_agent_image_does_not_create_a_readme_for_the_dependency_sync() -> None:
	# A README written by a RUN step to satisfy pyproject's readme field would leave Cupola's
	# description in a layer, as a COPY would.
	text = _DOCKERFILE.read_text(encoding="utf-8")

	assert not re.search(r"README", "\n".join(_final_stage(_instructions(text))))


def test_the_agent_user_installs_tools_into_its_own_bin_directory_on_path() -> None:
	# The base image sets UV_TOOL_BIN_DIR to /usr/local/bin, which the agent user cannot write.
	instructions = _final_stage(_instructions(_DOCKERFILE.read_text(encoding="utf-8")))
	useradd = next(i for i, inst in enumerate(instructions) if "useradd" in inst)
	later = instructions[useradd + 1 :]

	assert "ENV UV_TOOL_BIN_DIR=/home/agent/.local/bin" in later
	assert "ENV PATH=/home/agent/.local/bin:$PATH" in later
	assert (
		"RUN install -d -o agent -g agent -m 0755 /home/agent/.local /home/agent/.local/bin"
		in later
	)
