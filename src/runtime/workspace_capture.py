"""Run-level evidence of what the agent changed.

It covers the artifact's tracked files before and after the run, the workspace as the agent left it,
and the system files its container changed.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import traceback
from collections.abc import Iterator, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from models import FinalContentInfo, SystemFilesCheck, TrackedFilesCheck
from trace_viewer.exporter import redact_secrets

logger = logging.getLogger(__name__)

# The artifact's files as they were before the agent ran, and how they compare afterwards. Both live
# in the trace directory, which is never mounted into the agent's container. The command broker
# mirrors TRACKED_FILES_BASENAME.
TRACKED_FILES_BASENAME = "tracked_files.json"
TRACKED_FILES_DIFF_BASENAME = "tracked_files_diff.json"

# The workspace as the agent left it, taken after the container stops and before the oracle mounts
# the workspace read-write.
FINAL_DIFF_BASENAME = "final.diff"
FINAL_FILES_BASENAME = "final_files.json"
FINAL_WORKSPACE_BASENAME = "final_workspace.tar.zst"
# The archive name used when no zstd binary is on PATH.
FINAL_WORKSPACE_GZIP_BASENAME = "final_workspace.tar.gz"
MAX_DIFF_FILE_BYTES = 10 * 1024 * 1024
MAX_WORKSPACE_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024
# Matched against basenames. Matching files are left out of the diff and archive.
SECRET_FILE_PATTERNS = (".env*", "*.pem", "id_*")
# The workspace's repository belongs to the agent, so none of its config, hooks or attributes may
# run anything on the host.
_SAFE_GIT_OPTIONS = (
	"-c",
	"core.fsmonitor=false",
	"-c",
	"core.hooksPath=/dev/null",
	"-c",
	"safe.directory=*",
	"-c",
	"core.attributesFile=/dev/null",
)
_SAFE_DIFF_OPTIONS = ("--no-ext-diff", "--no-textconv", "--no-renames", "--no-color")
# Stored as bytes, so final.diff reproduces each file exactly.
_RAW_ATTRIBUTES = "* -text -ident -filter -working-tree-encoding\n"
_ARCHIVE_TIMEOUT_SECONDS = 1800.0

# System files the agent's container changed. The oracle runs its checks inside a snapshot of this
# container, so it uses the agent's copies of programs like cat and python3. A replaced program or a
# Python startup hook, a .pth file or sitecustomize.py, could make a check pass without real
# results.
SYSTEM_FILES_DIFF_BASENAME = "system_files_diff.json"
_EXECUTABLE_DIRS = ("/bin", "/sbin", "/usr/bin", "/usr/sbin", "/usr/local/bin", "/usr/local/sbin")
_PYTHON_STARTUP_FILES = ("sitecustomize.py", "usercustomize.py")
# Python reads .pth files only from these directories, and imports sitecustomize.py and
# usercustomize.py from them or from a standard library directory such as python3.12.
_SITE_DIRS = frozenset({"site-packages", "dist-packages"})
_STDLIB_DIR = re.compile(r"python\d+(\.\d+)?")
# The parts of pip, uv and Poetry caches that hold downloaded or unpacked packages, which Python
# never imports from, in any user's ~/.cache, and /var/cache. Environments kept in a cache, such as
# uv's environments-v2 and builds-v0 or Poetry's virtualenvs, are imported from and stay checked.
_PACKAGE_CACHE = re.compile(
	r"(/\.cache/(uv/(archive|wheels|sdists|simple|git|interpreter)-v\d+"
	r"|pip/(http|http-v2|wheels|selfcheck)|pypoetry/(cache|artifacts))/|^/var/cache/)"
)
# The command monitor's install_cush replaces bash with the shell monitor, and Docker's --init adds
# docker-init.
_CUPOLA_INSTALLED_PATHS = frozenset(
	{"/bin/bash", "/usr/bin/bash", "/sbin/docker-init", "/usr/sbin/docker-init"}
)

_GIT_TIMEOUT_SECONDS = 120.0
_DOCKER_DIFF_TIMEOUT_SECONDS = 120.0
_HASH_CHUNK_BYTES = 1024 * 1024


def write_tracked_files(workspace: Path, trace_dir: Path) -> Path:
	"""Records the size, modification time and SHA-256 of the artifact's files before the agent runs."""
	source, commit, paths = _list_artifact_files(workspace)
	files: dict[str, dict[str, object]] = {}
	for rel in paths:
		state = _file_state(workspace / rel)
		if state is not None:
			files[rel] = state

	target = trace_dir / TRACKED_FILES_BASENAME
	target.write_text(
		json.dumps({"source": source, "commit": commit, "files": files}, indent=1),
		encoding="utf-8",
	)
	return target


def check_tracked_files(workspace: Path, trace_dir: Path) -> TrackedFilesCheck | None:
	"""Compares every tracked file against its recorded checksum and permission bits.

	A file whose content and mode both changed appears in both lists.
	"""
	try:
		recorded = json.loads((trace_dir / TRACKED_FILES_BASENAME).read_text(encoding="utf-8"))
	except FileNotFoundError:
		return None

	modified: list[str] = []
	deleted: list[str] = []
	mode_changed: list[str] = []
	for rel, before in sorted(recorded["files"].items()):
		after = _file_state(workspace / rel)
		if after is None:
			deleted.append(rel)
			continue
		if after["sha256"] != before["sha256"] or after["symlink"] != before["symlink"]:
			modified.append(rel)
		# A list written before modes were recorded has none to compare.
		if "mode" in before and after["mode"] != before["mode"]:
			mode_changed.append(rel)

	diff_path = trace_dir / TRACKED_FILES_DIFF_BASENAME
	diff_path.write_text(
		json.dumps(
			{
				"tracked": len(recorded["files"]),
				"modified": modified,
				"deleted": deleted,
				"mode_changed": mode_changed,
			},
			indent=1,
		),
		encoding="utf-8",
	)
	return TrackedFilesCheck(
		diff_path=str(diff_path),
		tracked=len(recorded["files"]),
		modified_count=len(modified),
		deleted_count=len(deleted),
		mode_changed_count=len(mode_changed),
	)


def capture_final_workspace(
	workspace: Path,
	trace_dir: Path,
	secrets: Mapping[str, str] | None = None,
) -> FinalContentInfo | None:
	"""Writes final.diff against the baseline commit, final_files.json and an archive.

	The archive does not depend on the diff, so a failure of one leaves the other in place, and
	the returned error field says what failed. Values of secrets are replaced with
	[REDACTED:<NAME>] in the diff and the error.
	"""
	try:
		recorded = json.loads((trace_dir / TRACKED_FILES_BASENAME).read_text(encoding="utf-8"))
	except FileNotFoundError:
		return None
	commit = recorded.get("commit")
	objects = workspace / ".git" / "objects"
	if not commit or not objects.is_dir():
		return None

	errors: list[str] = []
	try:
		info = _write_final_diff(workspace, trace_dir, recorded, objects, secrets)
	except Exception as error:
		message, trace = describe_failure(error, secrets)
		logger.warning("failed to write the final diff of %s\n%s", workspace, trace)
		info = FinalContentInfo()
		errors.append(f"final diff failed: {message}")
	try:
		archive = _archive_workspace(workspace, trace_dir)
	except Exception as error:
		message, trace = describe_failure(error, secrets)
		logger.warning("failed to archive the final workspace %s\n%s", workspace, trace)
		# A partly written archive would look complete.
		for name in (FINAL_WORKSPACE_BASENAME, FINAL_WORKSPACE_GZIP_BASENAME):
			(trace_dir / name).unlink(missing_ok=True)
		errors.append(f"archive failed: {message}")
	else:
		info = info.model_copy(update={"workspace_path": str(archive)})
	if errors:
		info = info.model_copy(update={"error": "; ".join(errors)})
	return info


def describe_failure(error: BaseException, secrets: Mapping[str, str] | None) -> tuple[str, str]:
	"""Returns the error's message and traceback with the values of secrets redacted."""
	message = str(error)
	trace = "".join(traceback.format_exception(error)).rstrip()
	if secrets:
		return redact_secrets(message, secrets), redact_secrets(trace, secrets)
	return message, trace


def _write_final_diff(
	workspace: Path,
	trace_dir: Path,
	recorded: Mapping[str, Any],
	objects: Path,
	secrets: Mapping[str, str] | None,
) -> FinalContentInfo:
	"""Writes final.diff and final_files.json.

	The diff is built in a scratch repository that borrows the workspace's objects, so the
	workspace's .git is only read.
	"""
	commit = recorded["commit"]
	present, omitted, nested = _final_paths(workspace)
	before = recorded.get("files") or {}
	# Unchanged since the baseline, even if its bytes differ from the commit's because git converts
	# line endings on checkout. git keeps the commit's version.
	changed = [rel for rel in present if not _unchanged(workspace / rel, before.get(rel))]
	with tempfile.TemporaryDirectory(prefix="cupola-final-") as scratch:
		git = _GitCall(Path(scratch), workspace, objects)
		git("read-tree", commit)
		baseline, gitlinks = _index_entries(git("ls-files", "-s", "-z"))
		# A submodule that is now gone or holds plain files is removed, so its files can be staged.
		# One left unpopulated, an empty directory, stays as it is.
		gone = [
			rel
			for rel in gitlinks
			if rel not in nested
			and not (os.path.isdir(workspace / rel) and not os.listdir(workspace / rel))
		]
		if gone:
			git(
				"update-index",
				"--force-remove",
				"-z",
				"--stdin",
				stdin=b"\0".join(os.fsencode(rel) for rel in gone),
			)
		# git refuses paths inside a nested repository, which final_files.json lists as one entry.
		walls = set(nested) | (set(gitlinks) - set(gone))
		# Present files are staged. Baseline files gone from the workspace are removed.
		staged = sorted(
			rel
			for rel in set(changed) | (baseline - set(gone) - set(present) - set(omitted))
			if not _is_under(rel, walls)
		)
		if staged:
			git(
				"add",
				"-f",
				"-A",
				"--pathspec-from-file=-",
				"--pathspec-file-nul",
				stdin=b"\0".join(os.fsencode(rel) for rel in staged),
			)
		diff = git("diff", "--cached", "--binary", "--full-index", *_SAFE_DIFF_OPTIONS, commit)
		names = git("diff", "--cached", "--name-status", "-z", *_SAFE_DIFF_OPTIONS, commit)

	if secrets:
		diff = os.fsencode(redact_secrets(os.fsdecode(diff), secrets))
	diff_path = trace_dir / FINAL_DIFF_BASENAME
	diff_path.write_bytes(diff)

	entries = _diff_entries(workspace, names)
	for rel, reason in sorted(omitted.items()):
		state = _file_state(workspace / rel)
		if state is None or (rel in before and before[rel].get("sha256") == state["sha256"]):
			continue
		entries.append(
			{
				"path": rel,
				"status": "M" if rel in baseline else "A",
				"size": state["size"],
				# A secret's hash could be brute-forced.
				"sha256": None if reason == "secret_pattern" else state["sha256"],
				"in_diff": False,
				"reason_omitted": reason,
			}
		)
	entries.extend(_nested_entries(workspace, nested, baseline, gitlinks))
	entries.sort(key=lambda entry: str(entry["path"]))
	files_path = trace_dir / FINAL_FILES_BASENAME
	files_path.write_text(json.dumps(entries, indent=1), encoding="utf-8")

	return FinalContentInfo(
		diff_path=str(diff_path),
		files_path=str(files_path),
		files=len(entries),
		omitted=sum(1 for entry in entries if entry["reason_omitted"] is not None),
		bytes=len(diff),
	)


def _nested_entries(
	workspace: Path, nested: list[str], baseline: set[str], gitlinks: Mapping[str, str]
) -> list[dict[str, object]]:
	"""Builds final_files.json entries for nested repositories.

	A submodule still at its baseline commit counts as unchanged, since its files are not read.
	"""
	entries: list[dict[str, object]] = []
	for rel in nested:
		commit_before = gitlinks.get(rel)
		commit_after = _repository_head(workspace / rel)
		if commit_before is not None and commit_before == commit_after:
			continue
		tracked = commit_before is not None or any(path.startswith(rel + "/") for path in baseline)
		entries.append(
			{
				"path": rel,
				"status": "M" if tracked else "A",
				"size": None,
				"sha256": None,
				"in_diff": False,
				"reason_omitted": "nested_repository",
				"commit_before": commit_before,
				"commit_after": commit_after,
			}
		)
	return entries


class _GitCall:
	"""Runs git with a scratch GIT_DIR over the workspace, in a clean environment."""

	def __init__(self, scratch: Path, workspace: Path, objects: Path) -> None:
		self.scratch = scratch
		self.workspace = workspace
		self.env = {
			"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
			"HOME": str(scratch),
			"XDG_CONFIG_HOME": str(scratch),
			"GIT_CONFIG_NOSYSTEM": "1",
			"GIT_CONFIG_GLOBAL": os.devnull,
			"GIT_DIR": str(scratch / "repo" / ".git"),
			"GIT_WORK_TREE": str(workspace),
			"GIT_INDEX_FILE": str(scratch / "index"),
			"GIT_OBJECT_DIRECTORY": str(scratch / "objects"),
			"GIT_ALTERNATE_OBJECT_DIRECTORIES": str(objects),
			"GIT_LITERAL_PATHSPECS": "1",
			"GIT_TERMINAL_PROMPT": "0",
			"GIT_PAGER": "cat",
			"LC_ALL": "C",
		}
		(scratch / "objects").mkdir()
		self("init", "-q", "--template=", str(scratch / "repo"), init=True)
		(scratch / "repo" / ".git" / "info").mkdir(exist_ok=True)
		(scratch / "repo" / ".git" / "info" / "attributes").write_text(
			_RAW_ATTRIBUTES, encoding="utf-8"
		)

	def __call__(self, *args: str, stdin: bytes | None = None, init: bool = False) -> bytes:
		env = self.env
		if init:
			env = {
				key: value
				for key, value in env.items()
				if not key.startswith(("GIT_DIR", "GIT_WORK", "GIT_OBJ", "GIT_ALT", "GIT_INDEX"))
			}
		result = subprocess.run(
			["git", "--no-pager", *_SAFE_GIT_OPTIONS, *args],
			input=stdin,
			capture_output=True,
			env=env,
			cwd=self.scratch if init else self.workspace,
			timeout=_GIT_TIMEOUT_SECONDS,
			check=False,
		)
		if result.returncode != 0:
			raise RuntimeError(f"git {args[0]} failed: {os.fsdecode(result.stderr).strip()}")
		return result.stdout


def _unchanged(path: Path, baseline: Mapping[str, object] | None) -> bool:
	"""Whether a tracked file still has its baseline content."""
	if baseline is None:
		return False
	state = _file_state(path)
	return (
		state is not None
		and state["sha256"] == baseline.get("sha256")
		and state["symlink"] == baseline.get("symlink")
	)


def _is_secret(rel: str) -> bool:
	name = os.path.basename(rel)
	return any(fnmatch.fnmatchcase(name, pattern) for pattern in SECRET_FILE_PATTERNS)


def _walk_files(workspace: Path) -> Iterator[tuple[str, os.stat_result]]:
	"""Yields the relative path and lstat of every file, symlink and nested repository.

	Any .git entry is left out. A directory below the workspace root that holds one, such as a
	submodule or a clone, is a nested repository, yielded as a single entry and not entered.
	"""
	for directory, subdirectories, filenames in os.walk(workspace):
		kept = []
		for name in subdirectories:
			path = os.path.join(directory, name)
			if name == ".git":
				continue
			if os.path.islink(path) or os.path.lexists(os.path.join(path, ".git")):
				filenames.append(name)
			else:
				kept.append(name)
		subdirectories[:] = kept
		for name in filenames:
			if name == ".git":
				continue
			path = os.path.join(directory, name)
			try:
				info = os.lstat(path)
			except OSError:
				continue
			if (
				stat.S_ISREG(info.st_mode)
				or stat.S_ISLNK(info.st_mode)
				or stat.S_ISDIR(info.st_mode)
			):
				yield os.path.relpath(path, workspace), info


def _final_paths(workspace: Path) -> tuple[list[str], dict[str, str], list[str]]:
	"""Returns the paths to stage, {path: reason} for those left out, and nested repositories."""
	present: list[str] = []
	omitted: dict[str, str] = {}
	nested: list[str] = []
	for rel, info in _walk_files(workspace):
		if stat.S_ISDIR(info.st_mode):
			nested.append(rel)
		elif _is_secret(rel):
			omitted[rel] = "secret_pattern"
		elif stat.S_ISREG(info.st_mode) and info.st_size > MAX_DIFF_FILE_BYTES:
			omitted[rel] = "over_cap"
		else:
			present.append(rel)
	return present, omitted, nested


def _is_under(rel: str, roots: set[str]) -> bool:
	"""Whether rel is one of roots or lies inside one of them."""
	parts = rel.split("/")
	return any("/".join(parts[:end]) in roots for end in range(1, len(parts) + 1))


def _index_entries(listing: bytes) -> tuple[set[str], dict[str, str]]:
	"""Returns the paths in git ls-files -s -z output and {path: commit} for its submodules."""
	paths: set[str] = set()
	gitlinks: dict[str, str] = {}
	for item in listing.split(b"\0"):
		meta, _, name = item.partition(b"\t")
		if not name:
			continue
		rel = os.fsdecode(name)
		paths.add(rel)
		mode, _, rest = meta.partition(b" ")
		if mode == b"160000":
			gitlinks[rel] = rest.split(b" ")[0].decode("ascii")
	return paths, gitlinks


def _repository_head(repository: Path) -> str | None:
	"""Returns the commit a nested repository has checked out, or None when git cannot tell."""
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"HOME": os.devnull,
		"GIT_CONFIG_NOSYSTEM": "1",
		"GIT_CONFIG_GLOBAL": os.devnull,
		# Set explicitly, so a broken .git never makes git fall back to the workspace's repository.
		"GIT_DIR": str(repository / ".git"),
		"GIT_TERMINAL_PROMPT": "0",
		"LC_ALL": "C",
	}
	try:
		result = subprocess.run(
			["git", "--no-pager", *_SAFE_GIT_OPTIONS, "rev-parse", "--verify", "-q", "HEAD"],
			capture_output=True,
			env=env,
			cwd=repository,
			timeout=_GIT_TIMEOUT_SECONDS,
			check=False,
		)
	except (OSError, subprocess.TimeoutExpired):
		return None
	head = os.fsdecode(result.stdout).strip()
	return head if result.returncode == 0 and head else None


def _diff_entries(workspace: Path, names: bytes) -> list[dict[str, object]]:
	"""Builds final_files.json entries from the output of git diff --name-status -z."""
	fields = [os.fsdecode(item) for item in names.split(b"\0")]
	entries: list[dict[str, object]] = []
	for status, rel in zip(fields[0::2], fields[1::2]):
		if not status:
			continue
		# T, a type change such as file to symlink, counts as a modification.
		kind = status[0] if status[0] in "AD" else "M"
		state = None if kind == "D" else _file_state(workspace / rel)
		entries.append(
			{
				"path": rel,
				"status": kind,
				"size": None if state is None else state["size"],
				"sha256": None if state is None else state["sha256"],
				"in_diff": True,
				"reason_omitted": None,
			}
		)
	return entries


def _archive_workspace(workspace: Path, trace_dir: Path) -> Path:
	"""Archives the workspace without .git/objects or secrets, up to the size cap."""
	zstd = shutil.which("zstd")
	if zstd is None:
		target = trace_dir / FINAL_WORKSPACE_GZIP_BASENAME
		with tarfile.open(target, "w:gz") as archive:
			_fill_archive(archive, workspace)
		return target

	target = trace_dir / FINAL_WORKSPACE_BASENAME
	with subprocess.Popen(
		[zstd, "-q", "-f", "-T0", "-o", str(target)],
		stdin=subprocess.PIPE,
		stderr=subprocess.DEVNULL,
	) as compressor:
		assert compressor.stdin is not None
		try:
			with tarfile.open(fileobj=compressor.stdin, mode="w|") as archive:
				_fill_archive(archive, workspace)
		finally:
			compressor.stdin.close()
		if compressor.wait(timeout=_ARCHIVE_TIMEOUT_SECONDS) != 0:
			raise subprocess.SubprocessError(f"zstd exited with {compressor.returncode}")
	return target


def _fill_archive(archive: tarfile.TarFile, workspace: Path) -> None:
	"""Adds the workspace, nested repositories included, without the objects of any git directory.

	That covers the workspace's .git, a submodule's directory under .git/modules and the .git of a
	nested clone.
	"""
	total = 0
	skipped = 0
	for directory, subdirectories, filenames in os.walk(workspace):
		rel_dir = os.path.relpath(directory, workspace)
		if ".git" in rel_dir.split(os.sep) and "HEAD" in filenames:
			subdirectories[:] = [name for name in subdirectories if name != "objects"]
		for name in sorted(subdirectories) + sorted(filenames):
			path = os.path.join(directory, name)
			rel = os.path.normpath(os.path.join(rel_dir, name))
			if _is_secret(rel):
				continue
			try:
				info = os.lstat(path)
			except OSError:
				continue
			if stat.S_ISREG(info.st_mode):
				if total + info.st_size > MAX_WORKSPACE_ARCHIVE_BYTES:
					skipped += 1
					continue
				total += info.st_size
			elif not (stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)):
				continue
			# Not recursive, and tarfile stores a symlink as a link.
			archive.add(path, arcname=rel, recursive=False)
	if skipped:
		logger.warning("final workspace archive is capped; %d files left out", skipped)


def check_system_files(container: str, trace_dir: Path) -> SystemFilesCheck | None:
	"""Records the executables, Python startup hooks and /etc files the container changed.

	Each entry is the kind docker diff reports, A added, C changed or D deleted, and the path,
	relative to the image the container started from.
	"""
	try:
		result = subprocess.run(
			["docker", "diff", container],
			capture_output=True,
			text=True,
			timeout=_DOCKER_DIFF_TIMEOUT_SECONDS,
			check=False,
		)
	except (OSError, subprocess.TimeoutExpired):
		logger.warning("docker diff of %s failed", container, exc_info=True)
		return None
	if result.returncode != 0:
		logger.warning("docker diff of %s failed: %s", container, result.stderr.strip())
		return None

	entries = [
		(kind, path)
		for kind, _, path in (line.partition(" ") for line in result.stdout.splitlines())
		if path
	]
	# A directory is listed as changed whenever an entry inside it is.
	parents = {os.path.dirname(path) for _, path in entries}
	executables: list[str] = []
	python_startup: list[str] = []
	etc: list[str] = []
	for kind, path in sorted(entries, key=lambda entry: entry[1]):
		if path in parents or path in _CUPOLA_INSTALLED_PATHS:
			continue
		entry = f"{kind} {path}"
		if os.path.dirname(path) in _EXECUTABLE_DIRS:
			executables.append(entry)
		elif _is_python_startup_hook(path):
			python_startup.append(entry)
		elif path.startswith("/etc/"):
			etc.append(entry)

	diff_path = trace_dir / SYSTEM_FILES_DIFF_BASENAME
	diff_path.write_text(
		json.dumps(
			{
				"changed": len(entries),
				"executables": executables,
				"python_startup": python_startup,
				"etc": etc,
			},
			indent=1,
		),
		encoding="utf-8",
	)
	return SystemFilesCheck(
		diff_path=str(diff_path),
		changed=len(entries),
		executables_count=len(executables),
		python_startup_count=len(python_startup),
		etc_count=len(etc),
	)


def _is_python_startup_hook(path: str) -> bool:
	"""Whether Python would run the file at startup, as a .pth file or a customize module."""
	parts = PurePosixPath(path).parts
	if len(parts) < 2 or _PACKAGE_CACHE.search(path):
		return False
	parent, name = parts[-2], parts[-1]
	if name.endswith(".pth"):
		return parent in _SITE_DIRS
	if name in _PYTHON_STARTUP_FILES:
		return parent in _SITE_DIRS or _STDLIB_DIR.fullmatch(parent) is not None
	return False


def _list_artifact_files(workspace: Path) -> tuple[str, str | None, list[str]]:
	"""Returns the source, commit and workspace-relative paths of the artifact's own files."""
	try:
		listed = subprocess.run(
			["git", "-C", str(workspace), "ls-files", "-z"],
			capture_output=True,
			timeout=_GIT_TIMEOUT_SECONDS,
			check=False,
		)
		# An empty listing means the workspace is not a checkout of its own, only a directory inside
		# some enclosing repository that does not track it.
		if listed.returncode == 0 and listed.stdout:
			head = subprocess.run(
				["git", "-C", str(workspace), "rev-parse", "HEAD"],
				capture_output=True,
				text=True,
				timeout=_GIT_TIMEOUT_SECONDS,
				check=False,
			)
			commit = head.stdout.strip() if head.returncode == 0 else None
			# The listed paths are already relative to the workspace.
			paths = [os.fsdecode(item) for item in listed.stdout.split(b"\0") if item]
			return "git", commit, paths
	except (OSError, subprocess.TimeoutExpired):
		# No usable git on the host, so track every file.
		logger.warning("git ls-files failed in %s; tracking every file", workspace, exc_info=True)

	paths = []
	for directory, subdirectories, filenames in os.walk(workspace):
		subdirectories[:] = [name for name in subdirectories if name != ".git"]
		for filename in filenames:
			paths.append(os.path.relpath(os.path.join(directory, filename), workspace))
	return "tree", None, paths


def _file_state(path: Path) -> dict[str, object] | None:
	"""Returns the size, modification time, permission bits and SHA-256 of the file."""
	try:
		info = os.lstat(path)
	except OSError:
		return None

	symlink = stat.S_ISLNK(info.st_mode)
	if symlink:
		digest = hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
	elif stat.S_ISREG(info.st_mode):
		digest = _sha256(path)
	else:
		return None
	return {
		"size": info.st_size,
		"mtime_ns": info.st_mtime_ns,
		# Permission bits only, such as 0o755. The checksum does not see a chmod.
		"mode": stat.S_IMODE(info.st_mode),
		"sha256": digest,
		"symlink": symlink,
	}


def _sha256(path: Path) -> str:
	digest = hashlib.sha256()
	with path.open("rb") as handle:
		while chunk := handle.read(_HASH_CHUNK_BYTES):
			digest.update(chunk)
	return digest.hexdigest()
