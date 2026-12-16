from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from constants import (
	DEFAULT_DOCKER_IMAGE,
	DEFAULT_EPHEMERAL_WORKSPACE_ROOT,
	DEFAULT_MONITOR_SOCKET_ROOT_DIR,
	DEFAULT_OUTPUTS_DIR,
	DEFAULT_PROMPT_PROFILE,
	DEFAULT_TIMEOUT_MS,
)
from project_config import ProjectState
from settings import LogLevel, LogRenderer


@dataclass(frozen=True, slots=True)
class Config:
	default_timeout_ms: int
	default_docker_image: str
	default_prompt_profile: str
	default_outputs_dir: str
	tmp_workspace_root: Path
	command_socket_root: Path
	preserve_failed_workspace: bool
	log_level: LogLevel
	log_renderer: LogRenderer
	# Where task monitor --workdir-snapshots creates workspace subvolumes. Must be on btrfs.
	btrfs_workspace_root: Path | None = None


@dataclass(frozen=True, slots=True)
class AppState:
	project_state: ProjectState
	settings: Config


# Variables named for the framework before its rename to Cupola. They are never read.
_OLD_PREFIX, _PREFIX = "AEBENCH_", "CUPOLA_"


def old_variable_warnings(environ: Mapping[str, str]) -> list[str]:
	"""One warning per old variable that is set, naming the new variable to set."""
	return [
		f"{name} is ignored since the rename to Cupola;"
		f" set {_PREFIX}{name.removeprefix(_OLD_PREFIX)} instead."
		for name in sorted(environ)
		if name.startswith(_OLD_PREFIX)
	]


def resolve_settings(
	project_state: ProjectState, *, environ: Mapping[str, str] | None = None
) -> Config:
	"""Builds the Config from the CUPOLA_ environment variables and the project config.

	Each setting reads its CUPOLA_ variable, and the default in constants.py when the variable is
	unset. When CUPOLA_LOG_LEVEL or CUPOLA_LOG_RENDERER is unset, the logging table of the project
	config gives the value, and INFO or CONSOLE when that table is empty too. A relative path
	resolves against the project root.

	Args:
		environ: The variables to read. When it is None or empty, os.environ is read.
	"""
	env = environ or os.environ
	config = project_state.config

	tmp_workspace_root = _resolve_path(
		env.get("CUPOLA_EPHEMERAL_WORKSPACE_ROOT", DEFAULT_EPHEMERAL_WORKSPACE_ROOT),
		base=project_state.root,
	)
	default_outputs_dir = _resolve_path(
		env.get("CUPOLA_DEFAULT_OUTPUTS_DIR", DEFAULT_OUTPUTS_DIR),
		base=project_state.root,
	)
	command_socket_root = _resolve_path(
		env.get("CUPOLA_COMMAND_SOCKET_ROOT", DEFAULT_MONITOR_SOCKET_ROOT_DIR),
		base=project_state.root,
	)

	btrfs_root = env.get("CUPOLA_BTRFS_WORKSPACE_ROOT")
	btrfs_workspace_root = (
		_resolve_path(btrfs_root, base=project_state.root) if btrfs_root else None
	)

	return Config(
		default_timeout_ms=int(env.get("CUPOLA_DEFAULT_TIMEOUT_MS", DEFAULT_TIMEOUT_MS)),
		default_docker_image=env.get("CUPOLA_DEFAULT_DOCKER_IMAGE", DEFAULT_DOCKER_IMAGE),
		default_prompt_profile=env.get("CUPOLA_DEFAULT_PROMPT_PROFILE", DEFAULT_PROMPT_PROFILE),
		default_outputs_dir=str(default_outputs_dir),
		tmp_workspace_root=tmp_workspace_root,
		command_socket_root=command_socket_root,
		preserve_failed_workspace=_bool_env(env, "CUPOLA_PRESERVE_FAILED_WORKSPACE", False),
		log_level=LogLevel(
			env.get("CUPOLA_LOG_LEVEL", (config.logging.level or LogLevel.INFO).value)
		),
		log_renderer=LogRenderer(
			env.get("CUPOLA_LOG_RENDERER", (config.logging.renderer or LogRenderer.CONSOLE).value)
		),
		btrfs_workspace_root=btrfs_workspace_root,
	)


def _resolve_path(value: str, *, base: Path) -> Path:
	path = Path(value).expanduser()
	return path.resolve() if path.is_absolute() else (base / path).resolve()


def _bool_env(env: Mapping[str, str], key: str, default: bool) -> bool:
	raw = env.get(key)
	if raw is None:
		return default
	return raw.strip().lower() in {"1", "true", "yes", "on"}
