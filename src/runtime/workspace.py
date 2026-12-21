from __future__ import annotations

import logging
import os
import re
import secrets
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import unquote, urlparse

from models import BenchSource, GitSource, OverlaySource, RunConfig

from . import btrfs

logger = logging.getLogger(__name__)

# Beside the workspace subvolume. Snapshot N of a workdir-snapshot run is <tmp root>/snapshots/<N as
# 6 digits>, a read-only btrfs snapshot.
SNAPSHOTS_DIRNAME = "snapshots"
# Also beside it. The harness's tool hook and settings, mounted read-only into the container.
TOOL_HOOKS_DIRNAME = "tool-hooks"

# Also beside it, created by prepare_agent_support_dir.
_AGENT_SUPPORT_DIRNAME = "agent-support"

# A task that uses Docker mounts the workspace at its host path, so the agent sees <root>/<run
# dir>/<workspace>. The run directory is 8 random hex digits, and the workspace is named as a clone
# of the task's upstream repository would be, so neither names the task or the benchmark.
# cleanup_workspace removes only run directories named this way.
DEFAULT_WORKSPACE_NAME = "artifact"
_RUN_DIR_NAME = re.compile(r"^[0-9a-f]{8}$")
_WORKSPACE_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*$")
_RUN_DIR_ENTRIES = frozenset({SNAPSHOTS_DIRNAME, TOOL_HOOKS_DIRNAME, _AGENT_SUPPORT_DIRNAME})
_RUN_DIR_ATTEMPTS = 100
# How long the privileged fallback of cleanup_workspace may take.
_PRIVILEGED_CLEANUP_SECONDS = 600


def create_workspace(run_config: RunConfig, root_parent: Path, *, subvolume: bool = False) -> Path:
	"""Creates <root_parent>/<random>/<workspace_name(task.source)> and returns it.

	With subvolume, the workspace is a btrfs subvolume, and root_parent must be on btrfs.
	"""
	root_parent.mkdir(parents=True, exist_ok=True)
	workspace = _create_run_dir(root_parent) / workspace_name(run_config.source)
	if subvolume:
		btrfs.create_subvolume(workspace)
	else:
		workspace.mkdir()
	return workspace


def workspace_name(source: BenchSource | None) -> str:
	"""Names the workspace as git clone <url> would name the checkout.

	https://github.com/tsinghua-ideal/UniZK.git gives UniZK. Any other source, or a URL that yields
	no usable name, gives DEFAULT_WORKSPACE_NAME.
	"""
	if isinstance(source, OverlaySource):
		source = source.base
	if not isinstance(source, GitSource):
		return DEFAULT_WORKSPACE_NAME
	url = source.url.strip()
	# A URL's path, without credentials, query or fragment. For an scp-like host:path, the path
	# part.
	path = urlparse(url).path if "://" in url else url.rpartition(":")[2]
	path = unquote(path).rstrip("/").removesuffix("/.git").rstrip("/")
	name = path.rpartition("/")[2].removesuffix(".git")
	name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).lstrip(".-")
	if not _WORKSPACE_NAME.match(name) or name in _RUN_DIR_ENTRIES:
		return DEFAULT_WORKSPACE_NAME
	return name


def remove_prepared_paths(workspace: Path, paths: Sequence[str]) -> list[str]:
	"""Deletes the run.prepare.remove paths from the prepared workspace and returns them.

	A symbolic link is removed itself, and a directory with its contents. The paths stay in the
	workspace's git history.

	Raises:
		ValueError: A path leaves the workspace through a symbolic link in a parent directory.
		FileNotFoundError: A path does not exist, which usually means the task lists a wrong path.
	"""
	root = workspace.resolve()
	removed: list[str] = []
	for rel in paths:
		target = workspace / rel
		if not target.parent.resolve().is_relative_to(root):
			raise ValueError(f"run.prepare.remove path {rel!r} leaves the workspace")
		if target.is_symlink() or target.is_file():
			target.unlink()
		elif target.is_dir():
			shutil.rmtree(target)
		else:
			raise FileNotFoundError(f"run.prepare.remove path {rel!r} is not in the workspace")
		removed.append(rel)
	return removed


def _create_run_dir(root_parent: Path) -> Path:
	for _ in range(_RUN_DIR_ATTEMPTS):
		run_dir = root_parent / secrets.token_hex(4)
		try:
			run_dir.mkdir(mode=0o700)
		except FileExistsError:
			continue
		return run_dir
	raise FileExistsError(f"no unused run directory name under {root_parent}")


def refs_dir_for_task_manifest(task_manifest: Path) -> Path | None:
	refs_dir = task_manifest.resolve().parent / "refs"
	return refs_dir if refs_dir.is_dir() else None


def cleanup_workspace(workspace: Path | str, *, keep: bool, image: str | None = None) -> None:
	"""Deletes the run directory that holds the workspace, unless keep is set.

	An artifact's own containers can leave files owned by root in the workspace. When those stop
	the deletion, a container from image, run as root, deletes the run directory's contents, or
	sudo -n deletes the run directory. If neither works, the directory stays and a warning names it.

	Args:
		workspace: The workspace, <root>/<run directory>/<workspace name>.
		keep: Whether to keep the workspace.
		image: A local image for the cleanup container, such as the run's image.
	"""
	if keep:
		return

	# Do not follow symlinks. The agent may have replaced its workspace with a link to another
	# directory, and cleanup must delete only the directory made for this run.
	workspace_path = Path(workspace).expanduser().absolute()
	tmp_root = workspace_path.parent

	if not _WORKSPACE_NAME.match(workspace_path.name) or workspace_path.name in _RUN_DIR_ENTRIES:
		logger.warning("refusing to clean unexpected workspace path: %s", workspace_path)
		return
	if not _RUN_DIR_NAME.match(tmp_root.name) or tmp_root.is_symlink():
		logger.warning("refusing to clean unexpected temp root: %s", tmp_root)
		return

	try:
		shutil.rmtree(tmp_root)
	except FileNotFoundError:
		return
	except PermissionError as exc:
		if not _privileged_cleanup(tmp_root, image):
			logger.warning(
				"could not delete workspace tree %s, delete it as root: %s", tmp_root, exc
			)
	except Exception:
		logger.exception("failed to clean workspace tree under %s", tmp_root)


def _privileged_cleanup(run_dir: Path, image: str | None) -> bool:
	"""Deletes run_dir as root, through a container from image or with sudo -n.

	The container mounts only run_dir and deletes what is inside it, so nothing outside run_dir can
	be touched. The run directory itself belongs to the current user, so it is removed here. sudo
	rm -rf removes a symlink in place of run_dir, not the directory it points to.

	Returns:
		Whether run_dir is gone.
	"""
	for tool in ("docker", "sudo"):
		command = _privileged_cleanup_command(tool, run_dir, image)
		if command is None:
			continue
		try:
			subprocess.run(
				command, capture_output=True, timeout=_PRIVILEGED_CLEANUP_SECONDS, check=False
			)
			shutil.rmtree(run_dir, ignore_errors=True)
		except (OSError, subprocess.TimeoutExpired):
			continue
		if not os.path.lexists(run_dir):
			logger.info("deleted workspace tree %s with %s", run_dir, tool)
			return True
	return False


def _privileged_cleanup_command(tool: str, run_dir: Path, image: str | None) -> list[str] | None:
	"""Returns the command that deletes run_dir as root with tool, or None to skip tool.

	The container route is checked again right before it runs, since a process left from the run
	could have replaced run_dir with a symlink after cleanup_workspace checked it.
	"""
	if tool == "sudo":
		return ["sudo", "-n", "rm", "-rf", "--", str(run_dir)] if shutil.which("sudo") else None
	if not image or not shutil.which("docker"):
		return None
	resolved = _resolved_run_dir(run_dir)
	if resolved is None:
		logger.info("not deleting %s in a container, it is no longer the run directory", run_dir)
		return None
	return [
		*("docker", "run", "--rm", "--pull", "never", "--user", "0:0"),
		*("--mount", f"type=bind,source={resolved},target=/w"),
		*("--entrypoint", "find", image, "/w", "-mindepth", "1", "-delete"),
	]


def _resolved_run_dir(run_dir: Path) -> Path | None:
	"""Returns run_dir resolved, if it is still a real run directory under the same root."""
	try:
		if run_dir.is_symlink() or not run_dir.is_dir():
			return None
		resolved = run_dir.resolve(strict=True)
		root = run_dir.parent.resolve(strict=True)
	except OSError:
		return None
	if resolved.parent != root or resolved.name != run_dir.name:
		return None
	return resolved if _RUN_DIR_NAME.match(resolved.name) else None


# Old names, kept for call sites not yet migrated.
create_workspace_root = create_workspace
bundle_refs_path = refs_dir_for_task_manifest
cleanup_workspace_tree = cleanup_workspace
