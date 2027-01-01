"""Local and Docker runtime backends."""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Protocol

from constants import DEFAULT_ORACLE_CHECK_TIMEOUT
from models import RuntimeInfo, RuntimeMode

if TYPE_CHECKING:
	from .session import RunSession

logger = logging.getLogger(__name__)

_ENV_VAR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# How long an interrupted agent process has to exit after SIGTERM, before it is killed.
_TERMINATE_SECONDS = 10


def validate_env_var_name(name: str) -> str:
	if not _ENV_VAR_NAME_RE.fullmatch(name):
		raise ValueError(f"invalid environment variable name: {name!r}")
	return name


class BenchRuntime(Protocol):
	@property
	def path_separator(self) -> str: ...

	def prepare(self, session: RunSession) -> None: ...

	def run_process(
		self,
		cmd: list[str],
		*,
		cwd: str | None = None,
		env: Mapping[str, str] | None = None,
		stdin_text: str | None = None,
		timeout: float = DEFAULT_ORACLE_CHECK_TIMEOUT,
	) -> subprocess.CompletedProcess[str]: ...

	def run_process_to_file(
		self,
		cmd: list[str],
		*,
		output_path: Path,
		cwd: str | None = None,
		env: Mapping[str, str] | None = None,
		stdin_text: str | None = None,
		timeout: float = DEFAULT_ORACLE_CHECK_TIMEOUT,
	) -> subprocess.CompletedProcess[str]: ...

	def open_shell(
		self, *, cwd: str | None = None, env: Mapping[str, str] | None = None
	) -> int: ...

	def resolve_executable(
		self,
		executable: str,
		*,
		cwd: str | None = None,
		env: Mapping[str, str] | None = None,
	) -> str | None: ...

	def read_env_var(
		self,
		name: str,
		*,
		cwd: str | None = None,
		env: Mapping[str, str] | None = None,
	) -> str | None: ...

	def snapshot(self, session: RunSession) -> str | None: ...

	def stop(self, session: RunSession) -> None: ...

	def cleanup(self, session: RunSession) -> None: ...

	def runtime_result(self, session: RunSession) -> RuntimeInfo: ...


# Variables that uv run and an activated virtual environment add for Cupola itself.
_CUPOLA_INTERPRETER_VARS = ("VIRTUAL_ENV", "VIRTUAL_ENV_PROMPT", "UV", "UV_RUN_RECURSION_DEPTH")


def host_process_env() -> dict[str, str]:
	"""Returns the host environment for local agent and oracle processes.

	Cupola runs from its own virtual environment, through uv run. This removes that environment, so
	python3 in a local run resolves as it would in the user's shell. The variables uv and the
	virtual environment set are dropped, and so is the virtual environment's bin directory in PATH.
	"""
	env = {key: value for key, value in os.environ.items() if key not in _CUPOLA_INTERPRETER_VARS}
	if sys.prefix != sys.base_prefix and "PATH" in env:
		venv_bin = os.path.realpath(os.path.join(sys.prefix, "bin"))
		entries = env["PATH"].split(os.pathsep)
		kept = [entry for entry in entries if not entry or os.path.realpath(entry) != venv_bin]
		env["PATH"] = os.pathsep.join(kept)
	return env


def _merged_env(env: Mapping[str, str] | None) -> dict[str, str]:
	merged = host_process_env()
	if env:
		merged.update(env)
	return merged


def _env_flags(env: Mapping[str, str] | None) -> list[str]:
	if not env:
		return []
	flags: list[str] = []
	for key, value in env.items():
		flags.extend(["-e", f"{validate_env_var_name(key)}={value}"])
	return flags


# The run's own Docker daemon runs in a container of this image, and the run waits this long
# for it to answer.
DOCKER_HELPER_IMAGE = "docker:27-dind"
_DOCKER_HELPER_READY_SECONDS = 120


@dataclass(slots=True)
class DockerRuntime:
	image: str | None = None
	gpu: bool = False

	container_id: str | None = None
	container_name: str | None = None
	resolved_image: str | None = None
	last_container_id: str | None = None
	container_removed: bool = False
	container_stopped: bool = False
	saved_image: str | None = None
	saved_image_deleted: bool = False
	snapshot_failed: bool = False
	workspace_in_snapshot: bool = False
	# The IDs of the images docker commit made for the snapshot, which are Cupola's own and not
	# what the agent left on the host daemon.
	committed_images: list[str] = field(default_factory=list)
	path_separator: str = ":"
	# The run's own Docker daemon and the host directory that holds its socket.
	docker_helper: str | None = None
	docker_socket_dir: str | None = None
	# The socket that daemon had, kept for the run's record after the daemon is removed.
	last_docker_socket: str | None = None

	@property
	def docker_socket(self) -> str | None:
		"""Returns the host path of the run's own daemon's socket, or None when none is running."""
		return None if self.docker_socket_dir is None else f"{self.docker_socket_dir}/docker.sock"

	def _docker_run_command(self, session: RunSession) -> list[str]:
		"""Returns the docker run command that starts the task container.

		The container runs sleep infinity, and each later command runs in it through docker exec.
		The workspace and the agent support directory are always mounted. The refs, the command
		socket directory and the tool hooks directory are mounted read-only when the session has
		them. The host Docker socket is mounted when the artifact needs Docker, and all GPUs are
		passed when gpu is set on the runtime or in the run spec.
		"""
		assert self.container_name is not None
		assert self.resolved_image is not None
		cmd = [
			"docker",
			"run",
			"-d",
			"--init",
			"--name",
			self.container_name,
			"-v",
			f"{session.host_workspace}:{session.runtime_workspace}",
			"-v",
			f"{session.host_agent_support_dir}:{session.runtime_agent_support_dir}",
			"-w",
			session.runtime_workspace,
		]
		if session.host_refs is not None:
			cmd.extend(["-v", f"{session.host_refs}:/refs:ro"])
		if (
			session.host_command_socket_dir is not None
			and session.runtime_command_socket_dir is not None
		):
			# Mounted read-only because the agent runs with sudo. A read-only bind still lets it
			# connect to the socket but not unlink it.
			cmd.extend(
				[
					"-v",
					f"{session.host_command_socket_dir}:{session.runtime_command_socket_dir}:ro",
				]
			)
		if session.host_tool_hooks_dir is not None and session.runtime_tool_hooks_dir is not None:
			# Read-only, so the agent cannot edit or remove its own tool hook, even with sudo. The
			# container lacks CAP_SYS_ADMIN, so it cannot remount it.
			cmd.extend(["-v", f"{session.host_tool_hooks_dir}:{session.runtime_tool_hooks_dir}:ro"])
		requirements = session.run_spec.artifact_requirements
		if requirements.host_docker:
			cmd.extend(["-v", "/var/run/docker.sock:/var/run/docker.sock"])
		elif requirements.docker:
			if self.docker_socket is None:
				raise RuntimeError("the run's Docker daemon was not started")
			cmd.extend(["-v", f"{self.docker_socket}:/var/run/docker.sock"])
		if self.gpu or bool(getattr(session.run_spec.runtime, "gpu", False)):
			cmd.extend(["--gpus", "all"])
		cmd.extend([self.resolved_image, "sleep", "infinity"])
		return cmd

	def prepare(self, session: RunSession) -> None:
		image = (
			self.image
			or session.run_spec.runtime.image
			or getattr(session.settings, "default_docker_image", None)
		)
		if not image:
			raise RuntimeError("docker runtime requires an image")

		self.resolved_image = image
		self.last_container_id = None
		self.last_docker_socket = None
		self.container_removed = False
		self.container_stopped = False
		self.saved_image = None
		self.saved_image_deleted = False
		# An agent with the host Docker socket sees this name, so it names neither the benchmark nor
		# the task.
		self.container_name = f"run-{uuid.uuid4().hex[:12]}"

		requirements = session.run_spec.artifact_requirements
		if requirements.docker and not requirements.host_docker:
			self._start_docker_helper(session)
		cmd = self._docker_run_command(session)

		result = subprocess.run(cmd, capture_output=True, text=True, check=False)
		if result.returncode != 0:
			self.container_name = None
			raise RuntimeError(f"docker run failed: {(result.stderr or result.stdout).strip()}")

		self.container_id = result.stdout.strip()
		logger.info("started docker container %s (%s)", self.container_id, self.container_name)

	def run_process(
		self,
		cmd: list[str],
		*,
		cwd: str | None = None,
		env: Mapping[str, str] | None = None,
		stdin_text: str | None = None,
		timeout: float | None = None,
	) -> subprocess.CompletedProcess[str]:
		if self.container_id is None:
			raise RuntimeError("docker runtime is not prepared")

		docker_cmd = ["docker", "exec"]
		if stdin_text is not None:
			docker_cmd.append("-i")
		if cwd:
			docker_cmd.extend(["-w", cwd])
		docker_cmd.extend(_env_flags(env))
		docker_cmd.append(self.container_id)
		docker_cmd.extend(cmd)

		return subprocess.run(
			docker_cmd,
			input=stdin_text,
			capture_output=True,
			text=True,
			timeout=timeout,
			check=False,
		)

	def run_process_to_file(
		self,
		cmd: list[str],
		*,
		output_path: Path,
		cwd: str | None = None,
		env: Mapping[str, str] | None = None,
		stdin_text: str | None = None,
		timeout: float | None = None,
	) -> subprocess.CompletedProcess[str]:
		if self.container_id is None:
			raise RuntimeError("docker runtime is not prepared")
		docker_cmd = ["docker", "exec", "-i"]
		if cwd:
			docker_cmd.extend(["-w", cwd])
		docker_cmd.extend(_env_flags(env))
		docker_cmd.append(self.container_id)
		docker_cmd.extend(cmd)
		return _run_to_file(
			docker_cmd,
			output_path=output_path,
			stdin_text=stdin_text,
			timeout=timeout,
		)

	def open_shell(self, *, cwd: str | None = None, env: Mapping[str, str] | None = None) -> int:
		if self.container_id is None:
			raise RuntimeError("docker runtime is not prepared")

		shell_check = self.run_process(["sh", "-lc", "command -v bash >/dev/null 2>&1"], timeout=5)
		shell = "bash" if shell_check.returncode == 0 else "sh"

		cmd = ["docker", "exec", "-it"]
		if cwd:
			cmd.extend(["-w", cwd])
		cmd.extend(_env_flags(env))
		cmd.extend([self.container_id, shell])
		return subprocess.call(cmd)

	def resolve_executable(
		self,
		executable: str,
		*,
		cwd: str | None = None,
		env: Mapping[str, str] | None = None,
	) -> str | None:
		result = self.run_process(
			["sh", "-lc", f"command -v {shlex.quote(executable)}"],
			cwd=cwd,
			env=env,
			timeout=5.0,
		)
		if result.returncode != 0:
			return None
		resolved = result.stdout.strip()
		return resolved or None

	def read_env_var(
		self,
		name: str,
		*,
		cwd: str | None = None,
		env: Mapping[str, str] | None = None,
	) -> str | None:
		result = self.run_process(
			["printenv", validate_env_var_name(name)],
			cwd=cwd,
			env=env,
			timeout=5.0,
		)
		if result.returncode != 0:
			return None
		return result.stdout.removesuffix("\n")

	def image_id(self) -> str | None:
		"""Returns the ID of the image the container was started from.

		The tag can move to a newer build after the run, so the ID names the image the agent ran
		in. It is None before prepare and when docker inspect fails.
		"""
		if self.container_id is None:
			return None
		try:
			result = subprocess.run(
				["docker", "inspect", "--format", "{{.Image}}", self.container_id],
				capture_output=True,
				text=True,
				timeout=30,
				check=False,
			)
		except (OSError, subprocess.SubprocessError) as exc:
			logger.warning("could not read the image ID of %s: %s", self.container_id, exc)
			return None
		if result.returncode != 0:
			logger.warning(
				"could not read the image ID of %s: %s",
				self.container_id,
				(result.stderr or result.stdout).strip(),
			)
			return None
		return result.stdout.strip() or None

	def snapshot(self, session: RunSession) -> str | None:
		if self.container_id is None:
			return None if self.saved_image_deleted else self.saved_image

		# Visible to agents with the host Docker socket, like the container name.
		tag = f"run-snapshots:{uuid.uuid4().hex[:12]}"
		# Cleared only on success, since a timeout raises out of subprocess.run below.
		self.snapshot_failed = True
		result = subprocess.run(
			["docker", "commit", self.container_id, tag],
			capture_output=True,
			text=True,
			timeout=session.run_spec.runtime.snapshot_timeout_seconds,
			check=False,
		)
		if result.returncode != 0:
			raise RuntimeError(
				f"docker commit failed: {(result.stderr or result.stdout).strip() or tag}"
			)

		self.saved_image = tag
		self.committed_images.append(result.stdout.strip())
		self.snapshot_failed = False
		logger.info("committed docker container %s to %s", self.container_id, tag)
		if session.run_spec.runtime.include_workspace_in_snapshot:
			try:
				self._copy_workspace_into(tag, session)
			except (RuntimeError, subprocess.TimeoutExpired) as exc:
				# The snapshot without the workspace is still valid for the oracle.
				logger.warning("could not add the workspace to %s: %s", tag, exc)
		return tag

	def _copy_workspace_into(self, tag: str, session: RunSession) -> None:
		"""Adds the host workspace to the committed image tag, at session.runtime_workspace.

		Raises:
			RuntimeError: A docker command fails, or the image declares a volume at, above or under
				the workspace path.
			subprocess.TimeoutExpired: A docker command runs longer than snapshot_timeout_seconds.
		"""
		# docker commit leaves out bind mounts, so copy the workspace into a container created
		# without one and commit it over the same tag. The oracle mounts the host workspace over
		# this copy, so what it sees is unchanged.
		timeout = session.run_spec.runtime.snapshot_timeout_seconds

		def docker(*args: str) -> str:
			result = subprocess.run(
				["docker", *args], capture_output=True, text=True, timeout=timeout, check=False
			)
			if result.returncode != 0:
				raise RuntimeError(
					f"docker {args[0]} failed: {(result.stderr or result.stdout).strip()}"
				)
			return result.stdout.strip()

		# Files copied into a declared volume, or under one, would not be committed.
		volumes = docker("image", "inspect", "--format", "{{json .Config.Volumes}}", tag)
		workspace = PurePosixPath(session.runtime_workspace)
		for volume in json.loads(volumes) or {}:
			path = PurePosixPath(volume)
			if path == workspace or path in workspace.parents or workspace in path.parents:
				raise RuntimeError(
					f"the image declares {volume} as a volume, which overlaps {workspace}"
				)

		container = docker("create", tag)
		try:
			docker(
				"cp",
				"-a",
				f"{session.host_workspace}/.",
				f"{container}:{session.runtime_workspace}",
			)
			self.committed_images.append(docker("commit", container, tag))
		finally:
			subprocess.run(["docker", "rm", "-f", container], capture_output=True, check=False)
		self.workspace_in_snapshot = True
		logger.info("added workspace %s to %s", session.host_workspace, tag)

	def stop(self, session: RunSession) -> None:
		_ = session
		if self.container_id is None or self.container_stopped:
			return
		result = subprocess.run(
			["docker", "stop", "--time", "30", self.container_id],
			capture_output=True,
			text=True,
			check=False,
		)
		if result.returncode != 0:
			raise RuntimeError(
				"failed to stop docker container "
				f"{self.container_id}: {(result.stderr or result.stdout).strip()}"
			)
		self.last_container_id = self.container_id
		self.container_stopped = True

	def cleanup(self, session: RunSession) -> None:
		target = self.container_id or self.container_name
		if self.snapshot_failed and self.container_id is not None:
			# Nothing else holds the environment the agent built, so keep the container for the
			# commit to be retried.
			logger.warning("keeping container %s after the failed snapshot", self.container_id)
		elif target:
			if self.container_id is not None:
				self.last_container_id = self.container_id
			result = subprocess.run(
				["docker", "rm", "-f", target], capture_output=True, text=True, check=False
			)
			if result.returncode != 0:
				raise RuntimeError(
					"failed to remove docker container "
					f"{target}: {(result.stderr or result.stdout).strip()}"
				)
			self.container_id = None
			self.container_name = None
			self.container_removed = True
			self.container_stopped = True

		if (
			self.saved_image
			and not self.saved_image_deleted
			and not session.run_spec.runtime.keep_committed_snapshot
		):
			image = self.saved_image
			result = subprocess.run(
				["docker", "rmi", "-f", image], capture_output=True, text=True, check=False
			)
			if result.returncode == 0:
				# The tag stays, so the records still name the image that the oracle ran in.
				self.saved_image_deleted = True
			else:
				logger.warning(
					"failed to remove docker image %s: %s",
					image,
					(result.stderr or result.stdout).strip(),
				)
		self._remove_docker_helper()

	def _start_docker_helper(self, session: RunSession) -> None:
		"""Starts the run's own Docker daemon, which sees the workspace at its host path."""
		assert self.container_name is not None
		self.docker_socket_dir = tempfile.mkdtemp(prefix="docker-")
		self.docker_helper = f"{self.container_name}-docker"
		workspace = str(session.host_workspace)
		cmd = ["docker", "run", "-d", "--privileged", "--name", self.docker_helper]
		# dind mounts an empty tmpfs over /tmp unless /tmp is a mount already, which
		# would hide a workspace under /tmp.
		cmd += ["--tmpfs", "/tmp", "-e", "DOCKER_TLS_CERTDIR="]
		cmd += ["-v", f"{self.docker_socket_dir}:/run/inner", "-v", f"{workspace}:{workspace}"]
		# The socket gets the group of the host's socket, so this process can use it, and
		# agent_runner adds the agent's user to that group, as it does for the host's socket.
		group = os.stat("/var/run/docker.sock").st_gid
		cmd += [DOCKER_HELPER_IMAGE, "--host=unix:///run/inner/docker.sock", f"--group={group}"]
		result = subprocess.run(cmd, capture_output=True, text=True, check=False)
		if result.returncode != 0:
			raise RuntimeError(
				f"failed to start the run's Docker daemon: {(result.stderr or result.stdout).strip()}"
			)
		deadline = time.monotonic() + _DOCKER_HELPER_READY_SECONDS
		version = self._inner_docker("version")
		while subprocess.run(version, capture_output=True, check=False).returncode != 0:
			if time.monotonic() > deadline:
				raise RuntimeError("the run's Docker daemon did not start")
			time.sleep(1)

	def _inner_docker(self, *args: str) -> list[str]:
		"""Returns a docker command that talks to the run's own daemon."""
		return ["docker", "-H", f"unix://{self.docker_socket}", *args]

	def copy_docker_images(self, images: list[str]) -> None:
		"""Copies images the agent built in the run's own daemon to the host's, for the oracle."""
		if self.docker_helper is None:
			return
		for image in images:
			size = subprocess.run(
				self._inner_docker("image", "inspect", "--format", "{{.Size}}", image),
				capture_output=True,
				text=True,
				check=False,
			)
			if size.returncode != 0:
				logger.warning("the run's Docker daemon has no image %s for the oracle", image)
				continue
			started = time.monotonic()
			save = subprocess.Popen(self._inner_docker("save", image), stdout=subprocess.PIPE)
			assert save.stdout is not None
			load = subprocess.run(
				["docker", "load", "-q"], stdin=save.stdout, capture_output=True, check=False
			)
			save.stdout.close()
			if save.wait() != 0 or load.returncode != 0:
				raise RuntimeError(f"failed to copy image {image} from the run's Docker daemon")
			# Copying stays cheap while images are a few GB, and this line logs the size and time
			# of each copy to track that.
			logger.info(
				"copied image %s (%s bytes) from the run's Docker daemon in %.0f s",
				image,
				size.stdout.strip(),
				time.monotonic() - started,
			)

	def _remove_docker_helper(self) -> None:
		if self.docker_helper is not None:
			result = subprocess.run(
				["docker", "rm", "-fv", self.docker_helper],
				capture_output=True,
				text=True,
				check=False,
			)
			if result.returncode != 0:
				raise RuntimeError(
					f"failed to remove the run's Docker daemon {self.docker_helper}: "
					f"{(result.stderr or result.stdout).strip()}"
				)
			self.docker_helper = None
		if self.docker_socket_dir is not None:
			self.last_docker_socket = self.docker_socket
			shutil.rmtree(self.docker_socket_dir, ignore_errors=True)
			self.docker_socket_dir = None

	def runtime_result(self, session: RunSession) -> RuntimeInfo:
		return RuntimeInfo(
			mode=RuntimeMode.DOCKER,
			image=self.resolved_image or self.image,
			workspace_mount=session.runtime_workspace,
			user=session.runtime_agent_user,
			home=session.runtime_agent_home,
			container_id=self.container_id or self.last_container_id,
			saved_image=self.saved_image,
			saved_image_deleted=self.saved_image_deleted,
			container_stopped=self.container_stopped or self.container_removed,
			container_removed=self.container_removed,
			snapshot_failed=self.snapshot_failed,
			workspace_in_snapshot=self.workspace_in_snapshot,
			docker_socket=self.docker_socket or self.last_docker_socket,
		)


@dataclass(slots=True)
class LocalRuntime:
	workspace: str | None = None
	path_separator: str = os.pathsep

	def prepare(self, session: RunSession) -> None:
		self.workspace = str(session.host_workspace)

	def run_process(
		self,
		cmd: list[str],
		*,
		cwd: str | None = None,
		env: Mapping[str, str] | None = None,
		stdin_text: str | None = None,
		timeout: float | None = None,
	) -> subprocess.CompletedProcess[str]:
		return subprocess.run(
			cmd,
			input=stdin_text,
			capture_output=True,
			text=True,
			cwd=cwd or self.workspace,
			env=_merged_env(env),
			timeout=timeout,
			check=False,
		)

	def run_process_to_file(
		self,
		cmd: list[str],
		*,
		output_path: Path,
		cwd: str | None = None,
		env: Mapping[str, str] | None = None,
		stdin_text: str | None = None,
		timeout: float | None = None,
	) -> subprocess.CompletedProcess[str]:
		return _run_to_file(
			cmd,
			output_path=output_path,
			cwd=cwd or self.workspace,
			env=dict(env or {}),
			stdin_text=stdin_text,
			timeout=timeout,
		)

	def open_shell(self, *, cwd: str | None = None, env: Mapping[str, str] | None = None) -> int:
		return subprocess.call(
			[os.environ.get("SHELL", "bash")], cwd=cwd or self.workspace, env=_merged_env(env)
		)

	def resolve_executable(
		self,
		executable: str,
		*,
		cwd: str | None = None,
		env: Mapping[str, str] | None = None,
	) -> str | None:
		_ = cwd
		return shutil.which(executable, path=_merged_env(env).get("PATH"))

	def read_env_var(
		self,
		name: str,
		*,
		cwd: str | None = None,
		env: Mapping[str, str] | None = None,
	) -> str | None:
		_ = cwd
		validate_env_var_name(name)
		return _merged_env(env).get(name)

	def snapshot(self, session: RunSession) -> str | None:
		_ = session
		return None

	def stop(self, session: RunSession) -> None:
		_ = session

	def cleanup(self, session: RunSession) -> None:
		_ = session

	def runtime_result(self, session: RunSession) -> RuntimeInfo:
		_ = session
		return RuntimeInfo(
			mode=RuntimeMode.LOCAL,
			image=None,
			workspace_mount=str(session.host_workspace),
			container_id=None,
			saved_image=None,
			container_stopped=True,
		)


def get_runtime(mode: str | RuntimeMode, **kwargs: Any) -> BenchRuntime:
	runtime_mode = mode if isinstance(mode, RuntimeMode) else RuntimeMode(mode)
	if runtime_mode == RuntimeMode.LOCAL:
		return LocalRuntime(workspace=kwargs.get("workspace"))
	if runtime_mode == RuntimeMode.DOCKER:
		return DockerRuntime(image=kwargs.get("image"), gpu=bool(kwargs.get("gpu", False)))
	raise ValueError(f"unsupported runtime mode: {runtime_mode!r}")


def _run_to_file(
	cmd: list[str],
	*,
	output_path: Path,
	cwd: str | None = None,
	env: Mapping[str, str] | None = None,
	stdin_text: str | None = None,
	timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
	output_path.parent.mkdir(parents=True, exist_ok=True)
	with (
		output_path.open("w", encoding="utf-8") as output,
		subprocess.Popen(
			cmd,
			stdin=None if stdin_text is None else subprocess.PIPE,
			stdout=output,
			stderr=subprocess.STDOUT,
			text=True,
			cwd=cwd,
			env=env,
		) as process,
	):
		try:
			process.communicate(stdin_text, timeout=timeout)
		except subprocess.TimeoutExpired:
			process.kill()
			process.wait()
			raise
		except BaseException:
			# GNU timeout runs the agent in a process group of its own, which an interrupt of this
			# process does not reach. On SIGTERM, timeout passes the signal on to that group.
			process.terminate()
			try:
				process.wait(timeout=_TERMINATE_SECONDS)
			except subprocess.TimeoutExpired:
				process.kill()
			raise
		return subprocess.CompletedProcess(cmd, process.wait())
