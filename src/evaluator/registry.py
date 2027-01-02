"""Workspace and task registry helpers."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from constants import TASK_MANIFEST_FILENAME
from models import UpstreamConfig, UpstreamSourceType
from project_config import (
	BundleRegistry,
	BundleRegistryTask,
	ProjectState,
	default_user_config_path,
	load_bundle_registry_file,
)

_WORKSPACE_CONFIG_TEXT = "# Cupola workspace configuration.\n"


@dataclass(frozen=True, slots=True)
class WorkspaceInitResult:
	created: tuple[Path, ...]


@dataclass(frozen=True, slots=True)
class TaskListing:
	"""A task that cupola task list shows.

	Attributes:
		task_id: The id in tasks.json, or the directory name for an unregistered task.
		path: The task directory, resolved.
		status: registered, unregistered, or missing for a registered path with no task.toml.
	"""

	task_id: str
	path: Path
	status: str


def initialize_workspace(workspace: Path) -> WorkspaceInitResult:
	root = workspace.expanduser().resolve()
	root.mkdir(parents=True, exist_ok=True)

	created: list[Path] = []

	config_path = root / "cupola.toml"
	if not config_path.exists():
		config_path.write_text(_WORKSPACE_CONFIG_TEXT, encoding="utf-8")
		created.append(config_path)

	registry_path = root / "tasks.json"
	if not registry_path.exists():
		_write_registry(registry_path, _empty_registry())
		created.append(registry_path)

	tasks_dir = root / "aebench"
	if not tasks_dir.exists():
		tasks_dir.mkdir(parents=True, exist_ok=True)
		created.append(tasks_dir)

	return WorkspaceInitResult(created=tuple(created))


def initialize_user_config() -> Path:
	path = default_user_config_path()
	path.parent.mkdir(parents=True, exist_ok=True)
	if not path.exists():
		path.write_text("", encoding="utf-8")
	return path


def register_task(
	task_id: str,
	task_dir: Path,
	*,
	project_state: ProjectState,
) -> None:
	registry_path = project_state.root / "tasks.json"
	registry = (
		load_bundle_registry_file(registry_path) if registry_path.exists() else _empty_registry()
	)

	registry.tasks[task_id] = BundleRegistryTask(
		path=_relative_to_project_root(task_dir, project_state.root)
	)
	_write_registry(registry_path, registry)


class TaskResolutionError(ValueError):
	"""A task reference names no existing task bundle."""


def resolve_task_ref(task_ref: str, *, project_state: ProjectState) -> Path:
	"""Resolves a user's task reference to an existing task directory.

	A registered id resolves to its path in tasks.json. Otherwise it tries, in order, a path
	relative to the current directory or an absolute path, a path relative to the project root, and
	an unregistered id under the bundles directory.

	Raises:
		TaskResolutionError: If no candidate holds a task.toml, or a registered id also names a
			different task directory as a path.
	"""
	root = project_state.root
	as_paths = [Path(task_ref).expanduser(), root / task_ref]
	entry = project_state.registry.tasks.get(task_ref)
	if entry is not None:
		registered = entry.resolve(root)
		if not (registered / TASK_MANIFEST_FILENAME).is_file():
			raise TaskResolutionError(
				f"cannot resolve task reference: {task_ref} "
				f"(registered at {entry.path}, which has no {TASK_MANIFEST_FILENAME})"
			)
		for path in as_paths:
			if (path / TASK_MANIFEST_FILENAME).is_file() and path.resolve() != registered.resolve():
				raise TaskResolutionError(
					f"ambiguous task reference: {task_ref} is registered at {entry.path} "
					f"and is also the task directory {path.resolve()}; pass {entry.path} "
					f"for the registered task or ./{task_ref} for the directory"
				)
		return registered.resolve()
	for candidate in [*as_paths, project_state.config.resolve_bundles_dir(root) / task_ref]:
		if (candidate / TASK_MANIFEST_FILENAME).is_file():
			return candidate.resolve()
	raise TaskResolutionError(f"cannot resolve task reference: {task_ref}")


def list_tasks(project_state: ProjectState) -> list[TaskListing]:
	"""Returns the registered tasks and the unregistered ones in the bundles directory, sorted by id.

	A directory in the bundles directory counts as a task when it holds a task.toml. It is
	unregistered when no tasks.json entry points to it.
	"""
	root = project_state.root
	listings = []
	for task_id, entry in project_state.registry.tasks.items():
		path = entry.resolve(root)
		registered = (path / TASK_MANIFEST_FILENAME).is_file()
		listings.append(TaskListing(task_id, path, "registered" if registered else "missing"))
	registered_paths = {listing.path for listing in listings}
	bundles_dir = project_state.config.resolve_bundles_dir(root)
	if bundles_dir.is_dir():
		for child in bundles_dir.iterdir():
			path = child.resolve()
			if (path / TASK_MANIFEST_FILENAME).is_file() and path not in registered_paths:
				listings.append(TaskListing(path.name, path, "unregistered"))
	return sorted(listings, key=lambda listing: (listing.task_id, str(listing.path)))


def new_task_dir(
	task_id: str, *, project_state: ProjectState, target_dir: Path | None = None
) -> Path:
	"""Returns where cupola task init creates a task, target_dir if given, else the bundles directory."""
	if target_dir is not None:
		return target_dir.expanduser().resolve()
	return project_state.config.resolve_bundles_dir(project_state.root) / task_id


def infer_upstream_config(source: str, ref: str | None = None) -> UpstreamConfig:
	path = Path(source).expanduser()
	if path.exists():
		return UpstreamConfig(
			source_type=UpstreamSourceType.LOCAL,
			path=str(path.resolve()),
			requested_ref=ref,
		)

	parsed = urlparse(source)
	if source.startswith("git@") or source.endswith(".git") or parsed.scheme in {"ssh", "git"}:
		return UpstreamConfig(
			source_type=UpstreamSourceType.GIT,
			url=source,
			ref=ref,
			requested_ref=ref,
		)

	if parsed.scheme in {"http", "https"}:
		return UpstreamConfig(
			source_type=UpstreamSourceType.ARCHIVE,
			url=source,
			requested_ref=ref,
		)

	raise ValueError(f"unsupported task source: {source}")


def _empty_registry() -> BundleRegistry:
	return BundleRegistry.model_validate(
		{
			"tasks_dir": "aebench",
			"default_source": {
				"url": None,
				"ref": None,
				"tasks_subdir": "aebench",
			},
			"tasks": {},
		}
	)


def _relative_to_project_root(path: Path, root: Path) -> str:
	try:
		return path.expanduser().resolve().relative_to(root.expanduser().resolve()).as_posix()
	except ValueError as exc:
		raise ValueError(f"a task must live under the workspace root: {path}") from exc


def _write_registry(path: Path, registry: BundleRegistry) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(
		json.dumps(registry.model_dump(mode="json", by_alias=True), indent=2) + "\n",
		encoding="utf-8",
	)


__all__ = [
	"TaskListing",
	"TaskResolutionError",
	"WorkspaceInitResult",
	"infer_upstream_config",
	"initialize_user_config",
	"initialize_workspace",
	"list_tasks",
	"new_task_dir",
	"register_task",
	"resolve_task_ref",
]
