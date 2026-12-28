"""Loads and validates project, workspace, and user configuration."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Mapping, TypeVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

from settings import LogLevel, LogRenderer

if sys.version_info >= (3, 11):
	import tomllib
else:  # pragma: no cover
	import tomli as tomllib


class _Model(BaseModel):
	model_config = ConfigDict(extra="forbid")


_ModelT = TypeVar("_ModelT", bound=BaseModel)
_DEFAULT_TASK_RUNS_DIR = "~/.cache/cupola/task-runs"
_DEFAULT_USER_CONFIG_PATH = "~/.config/cupola/config.toml"
_REGISTRY_FILENAME = "tasks.json"


def _require_relative(path_text: str, field_name: str) -> None:
	path = Path(path_text)
	if path.is_absolute() or ".." in path.parts:
		raise ValueError(f"{field_name} must be a relative path")


class LoggingConfig(_Model):
	level: LogLevel | None = None
	renderer: LogRenderer | None = None


class GitCacheConfig(_Model):
	root: str = "~/.cache/cupola/git"
	max_size_bytes: int = 10 * 1024 * 1024 * 1024
	prune_on_fetch: bool = True
	symlink_artifact: bool = True

	def resolve_root(self, project_root: Path) -> Path:
		path = Path(self.root).expanduser()
		return path.resolve() if path.is_absolute() else (project_root / path).resolve()


class GitCacheOverrideConfig(_Model):
	root: str | None = None
	max_size_bytes: int | None = None
	prune_on_fetch: bool | None = None
	symlink_artifact: bool | None = None


class CacheConfig(_Model):
	git: GitCacheConfig = Field(default_factory=GitCacheConfig)


class CacheOverrideConfig(_Model):
	git: GitCacheOverrideConfig = Field(default_factory=GitCacheOverrideConfig)


class BundleSourceConfig(_Model):
	url: str | None = None
	ref: str | None = None
	tasks_subdir: str = "aebench"

	@model_validator(mode="after")
	def _validate_relative_subdir(self) -> "BundleSourceConfig":
		_require_relative(self.tasks_subdir, "bundle_source.tasks_subdir")
		return self


class BundleSourceOverrideConfig(_Model):
	url: str | None = None
	ref: str | None = None
	tasks_subdir: str | None = None

	@model_validator(mode="after")
	def _validate_relative_subdir(self) -> "BundleSourceOverrideConfig":
		if self.tasks_subdir is not None:
			_require_relative(self.tasks_subdir, "bundle_source.tasks_subdir")
		return self


class RepoLaunchConfig(_Model):
	enabled: bool = False
	source: str | None = None


class RepoLaunchOverrideConfig(_Model):
	enabled: bool | None = None
	source: str | None = None


class BundleRegistryTask(_Model):
	path: str

	@model_validator(mode="after")
	def _validate_path(self) -> "BundleRegistryTask":
		_require_relative(self.path, "registry task path")
		return self

	def resolve(self, project_root: Path) -> Path:
		return (project_root / self.path).resolve()


class BundleRegistry(BaseModel):
	model_config = ConfigDict(extra="forbid", populate_by_name=True)

	schema_version: int = 1
	bundles_dir: str = Field(default="aebench", alias="tasks_dir", validation_alias="tasks_dir")
	default_source: BundleSourceConfig = Field(default_factory=BundleSourceConfig)
	tasks: dict[str, BundleRegistryTask] = Field(default_factory=dict)

	@model_validator(mode="after")
	def _validate_bundles_dir(self) -> "BundleRegistry":
		_require_relative(self.bundles_dir, "bundles_dir")
		return self


class UserConfig(_Model):
	task_runs_dir: str | None = None
	logging: LoggingConfig = Field(default_factory=LoggingConfig)
	cache: CacheOverrideConfig = Field(default_factory=CacheOverrideConfig)


class WorkspaceConfig(_Model):
	bundle_source: BundleSourceOverrideConfig = Field(default_factory=BundleSourceOverrideConfig)
	bundles_dir: str | None = None
	task_runs_dir: str | None = None
	default_bundle_layout: str | None = None
	logging: LoggingConfig = Field(default_factory=LoggingConfig)
	cache: CacheOverrideConfig = Field(default_factory=CacheOverrideConfig)
	repo_launch: RepoLaunchOverrideConfig = Field(default_factory=RepoLaunchOverrideConfig)

	@model_validator(mode="before")
	@classmethod
	def _drop_artifact_mode(cls, values: object) -> object:
		# Older cupola init wrote artifact_mode. Each task.toml now owns it.
		if isinstance(values, dict) and "artifact_mode" in values:
			values = {key: value for key, value in values.items() if key != "artifact_mode"}
		return values


class ProjectConfig(_Model):
	bundles_dir: str = "aebench"
	task_runs_dir: str = _DEFAULT_TASK_RUNS_DIR
	default_bundle_layout: str = "structured"
	logging: LoggingConfig = Field(default_factory=LoggingConfig)
	cache: CacheConfig = Field(default_factory=CacheConfig)
	bundle_source: BundleSourceConfig = Field(default_factory=BundleSourceConfig)
	repo_launch: RepoLaunchConfig = Field(default_factory=RepoLaunchConfig)

	def resolve_bundles_dir(self, root: Path) -> Path:
		return (root / self.bundles_dir).resolve()

	def resolve_task_runs_dir(self, root: Path) -> Path:
		path = Path(self.task_runs_dir).expanduser()
		return path.resolve() if path.is_absolute() else (root / path).resolve()


class ProjectState(BaseModel):
	model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

	root: Path
	path: Path | None
	user_path: Path | None
	registry_path: Path | None
	config: ProjectConfig
	registry: BundleRegistry


def load_project_config(
	start: Path | None = None, *, config_path: Path | None = None
) -> ProjectState:
	override_path = config_path.expanduser().resolve() if config_path is not None else None
	start_path = (start or Path.cwd()).resolve()
	if start_path.is_file():
		start_path = start_path.parent

	root, workspace_path, registry_path = _discover_workspace(start_path)
	workspace = _load_workspace_config(workspace_path)
	if override_path is not None:
		workspace = _merge_workspace_override(workspace, _load_workspace_config(override_path))

	user_path = default_user_config_path()
	user = _load_user_config(user_path if user_path.is_file() else None)
	registry, effective_registry_path = _load_registry(registry_path)
	config = _merge_project_config(registry, workspace, user)

	return ProjectState(
		root=root,
		path=override_path or workspace_path,
		user_path=user_path if user_path.is_file() else None,
		registry_path=effective_registry_path,
		config=config,
		registry=registry,
	)


def project_config_dict(state: ProjectState) -> dict[str, Any]:
	return state.config.model_dump(mode="json")


def default_user_config_path() -> Path:
	return Path(_DEFAULT_USER_CONFIG_PATH).expanduser()


def load_bundle_registry_file(path: Path) -> BundleRegistry:
	with path.open("r", encoding="utf-8") as handle:
		return BundleRegistry.model_validate(json.load(handle))


def _discover_workspace(start: Path) -> tuple[Path, Path | None, Path | None]:
	for directory in (start, *start.parents):
		workspace = directory / "cupola.toml"
		registry = directory / _REGISTRY_FILENAME
		if workspace.is_file() or registry.is_file():
			return (
				directory,
				workspace.resolve() if workspace.is_file() else None,
				registry.resolve() if registry.is_file() else None,
			)
	return start, None, None


def _load_workspace_config(path: Path | None) -> WorkspaceConfig:
	if path is None:
		return WorkspaceConfig()
	with path.open("rb") as handle:
		return WorkspaceConfig.model_validate(tomllib.load(handle))


def _load_user_config(path: Path | None) -> UserConfig:
	if path is None:
		return UserConfig()
	with path.open("rb") as handle:
		return UserConfig.model_validate(tomllib.load(handle))


def _load_registry(path: Path | None) -> tuple[BundleRegistry, Path | None]:
	if path is not None:
		return load_bundle_registry_file(path), path
	return BundleRegistry(), None


def _merge_project_config(
	registry: BundleRegistry, workspace: WorkspaceConfig, user: UserConfig
) -> ProjectConfig:
	config = ProjectConfig(bundles_dir=registry.bundles_dir, bundle_source=registry.default_source)
	config = config.model_copy(
		update={
			"logging": _apply_overrides(config.logging, user.logging),
			"cache": config.cache.model_copy(
				update={"git": _apply_overrides(config.cache.git, user.cache.git)}
			),
			"task_runs_dir": user.task_runs_dir or config.task_runs_dir,
		}
	)

	updates: dict[str, Any] = {
		"logging": _apply_overrides(config.logging, workspace.logging),
		"cache": config.cache.model_copy(
			update={"git": _apply_overrides(config.cache.git, workspace.cache.git)}
		),
		"bundle_source": _apply_overrides(config.bundle_source, workspace.bundle_source),
		"repo_launch": _apply_overrides(config.repo_launch, workspace.repo_launch),
	}
	for name in ("bundles_dir", "task_runs_dir", "default_bundle_layout"):
		value = getattr(workspace, name)
		if value is not None:
			updates[name] = value
	return config.model_copy(update=updates)


def _apply_overrides(base: _ModelT, override: BaseModel) -> _ModelT:
	merged = _deep_merge_dict(
		base.model_dump(mode="json"), override.model_dump(exclude_none=True, mode="json")
	)
	return base.__class__.model_validate(merged)


def _merge_workspace_override(base: WorkspaceConfig, override: WorkspaceConfig) -> WorkspaceConfig:
	return WorkspaceConfig.model_validate(
		_deep_merge_dict(
			base.model_dump(mode="json"), override.model_dump(exclude_unset=True, mode="json")
		)
	)


def _deep_merge_dict(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
	merged = dict(base)
	for key, value in override.items():
		current = merged.get(key)
		merged[key] = (
			_deep_merge_dict(current, value)
			if isinstance(current, dict) and isinstance(value, dict)
			else value
		)
	return merged
