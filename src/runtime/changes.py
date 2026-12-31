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
import threading
import traceback
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any

from evaluator.oracles.oracle_checks_runtime import OraclePath
from evaluator.oracles.tool_lookup import tool_search_dirs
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
# An untracked directory, one that holds no file of the starting commit, is one entry of
# final_files.json and stays out of the diff when the files it would add to the diff number more
# than MAX_DIRECTORY_FILES or total more than MAX_DIRECTORY_BYTES. Such a directory is usually a
# build tree, a virtual environment or a download, which makes the diff huge and slow to build.
MAX_DIRECTORY_FILES = 10_000
MAX_DIRECTORY_BYTES = 512 * 1024 * 1024
MAX_WORKSPACE_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024
# At most this many changed files of a nested repository are listed in final_files.json.
MAX_NESTED_CHANGED_PATHS = 100
# Repositories nested in a nested repository have their files checked down to this many levels below
# the workspace. Deeper ones are compared by their HEAD only.
MAX_NESTED_DEPTH = 5
# The default names of SSH keys, private ones and the .pub that goes with each.
_SSH_KEY_NAMES = ("id_rsa", "id_dsa", "id_ecdsa", "id_ecdsa_sk", "id_ed25519", "id_ed25519_sk")
# Matched against basenames. Matching files are left out of the diff and archive, except a .pem file
# that holds only certificates, such as the CA bundle pip and certifi ship, which is public.
SECRET_FILE_PATTERNS = (
	".env*",
	"*.pem",
	*_SSH_KEY_NAMES,
	*(f"{name}.pub" for name in _SSH_KEY_NAMES),
)
_PEM_LABEL = re.compile(rb"-----BEGIN ([A-Z0-9 ]+)-----")
_PUBLIC_PEM_LABELS = frozenset({b"CERTIFICATE", b"TRUSTED CERTIFICATE", b"X509 CRL"})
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
# The tool lookup never globs under /opt, but tasks look for tool suites there, as rtl_repair does
# for /opt/oss/oss-cad-suite/bin, so the bin directories one and two levels under /opt count too.
_OPT = PurePosixPath("/opt")
_TMP = PurePosixPath("/tmp")
_DIR_PATTERNS = ("*", ".[!.]*")
_OPT_BIN_PATTERNS = (
	*(f"{d}/bin" for d in _DIR_PATTERNS),
	*(f"{a}/{b}/bin" for a in _DIR_PATTERNS for b in _DIR_PATTERNS),
)
# Caps the docker cp calls, each about 40 ms, and the length of the executables list.
_MAX_VENV_CHECKS = 64
_MAX_PROGRAM_FILES = 1000
_STAT_WORKERS = 8
_STAT_TIMEOUT_SECONDS = 30.0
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
# git stages about 7,000 small files or 30 MB of random bytes a second. The final diff allows its
# git calls several times that long on top of _GIT_TIMEOUT_SECONDS, up to the cap.
_GIT_SECONDS_PER_FILE = 0.001
_GIT_BYTES_PER_SECOND = 8 * 1024 * 1024
_MAX_GIT_TIMEOUT_SECONDS = 1800.0
_DOCKER_DIFF_TIMEOUT_SECONDS = 120.0
_HASH_CHUNK_BYTES = 1024 * 1024
_OBJECT_ID = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")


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


def check_tracked_files(
	workspace: Path, trace_dir: Path, removed_before_run: Sequence[str] = ()
) -> TrackedFilesCheck | None:
	"""Compares every tracked file against its recorded checksum and permission bits.

	A file whose content and mode both changed appears in both lists. A file Cupola cannot read is
	listed as unreadable, with a mode change if its permission bits changed. The files Cupola
	removed before the run are missing from the recorded list, so each is compared with the commit
	instead.
	"""
	try:
		recorded = json.loads((trace_dir / TRACKED_FILES_BASENAME).read_text(encoding="utf-8"))
	except FileNotFoundError:
		return None

	modified: list[str] = []
	deleted: list[str] = []
	mode_changed: list[str] = []
	unreadable: list[str] = []
	for rel, before in sorted(recorded["files"].items()):
		path = workspace / rel
		try:
			info = os.lstat(path)
		except (FileNotFoundError, NotADirectoryError):
			deleted.append(rel)
			continue
		except OSError:
			# A directory on its path cannot be searched, so nothing is known of it.
			unreadable.append(rel)
			continue
		if _is_unreadable(path, info):
			# Its content cannot be compared, but its permission bits can.
			unreadable.append(rel)
			if "mode" in before and stat.S_IMODE(info.st_mode) != before["mode"]:
				mode_changed.append(rel)
			continue
		after = _file_state(path)
		if after is None:
			deleted.append(rel)
			continue
		if after["sha256"] != before["sha256"] or after["symlink"] != before["symlink"]:
			modified.append(rel)
		# A list written before modes were recorded has none to compare.
		if "mode" in before and after["mode"] != before["mode"]:
			mode_changed.append(rel)
	removed = _removed_states(workspace, recorded.get("commit"), removed_before_run)

	diff_path = trace_dir / TRACKED_FILES_DIFF_BASENAME
	diff_path.write_text(
		json.dumps(
			{
				"tracked": len(recorded["files"]),
				"modified": modified,
				"deleted": deleted,
				"mode_changed": mode_changed,
				"unreadable": unreadable,
				"removed_before_run": removed,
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
		unreadable_count=len(unreadable),
		removed_before_run=dict(sorted(Counter(removed.values()).items())),
	)


def _removed_states(
	workspace: Path, commit: str | None, removed_before_run: Sequence[str]
) -> dict[str, str]:
	"""Returns the final state of each file Cupola removed before the run, keyed by its path.

	Each of the commit's files at or under a removed path is absent, same_as_commit or
	differs_from_commit. A removed path the commit holds no file at, or any removed path when the
	commit cannot be read, is absent or present.
	"""
	if not removed_before_run:
		return {}
	tree: dict[str, tuple[str, str]] = {}
	objects = workspace / ".git" / "objects"
	if commit and objects.is_dir():
		try:
			with tempfile.TemporaryDirectory(prefix="cupola-removed-") as scratch:
				git = _GitCall(Path(scratch), workspace, objects)
				tree = _tree_entries(git("ls-tree", "-r", "-z", "--full-tree", commit))
		except (OSError, RuntimeError, subprocess.SubprocessError):
			logger.warning("failed to list commit %s of %s", commit, workspace, exc_info=True)
	states: dict[str, str] = {}
	for root in removed_before_run:
		inside = [rel for rel in tree if rel == root or rel.startswith(root + "/")]
		for rel in inside or [root]:
			path = workspace / rel
			try:
				info = os.lstat(path)
			except OSError:
				states[rel] = "absent"
				continue
			if rel not in tree or commit is None:
				states[rel] = "present"
			elif _object_of(workspace, path, info, len(commit))[1] == tree[rel][1]:
				states[rel] = "same_as_commit"
			else:
				states[rel] = "differs_from_commit"
	return dict(sorted(states.items()))


def capture_final_workspace(
	workspace: Path,
	trace_dir: Path,
	secrets: Mapping[str, str] | None = None,
	removed_before_run: Sequence[str] = (),
) -> FinalContentInfo | None:
	"""Writes final.diff against the baseline commit, final_files.json and an archive.

	The archive does not depend on the diff, so a failure of one leaves the other in place, and
	the returned error field says what failed. Values of secrets are replaced with
	[REDACTED:<NAME>] in the diff and the error. Cupola deleted the removed_before_run paths before
	the agent started, so their absence is left out of the diff, and a file the agent wrote there
	again shows only where it differs from the commit.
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
		info = _write_final_diff(
			workspace, trace_dir, recorded, objects, secrets, set(removed_before_run)
		)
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
	removed_before_run: set[str],
) -> FinalContentInfo:
	"""Writes final.diff and final_files.json.

	The diff is built in a scratch repository that borrows the workspace's objects, so the
	workspace's .git is only read.
	"""
	commit = recorded["commit"]
	sizes, omitted, nested, unlisted = _final_paths(workspace)
	# Nothing is known of the files inside a directory that cannot be listed.
	hidden = set(unlisted)
	present = [rel for rel in sizes if rel not in omitted]
	before = recorded.get("files") or {}
	with tempfile.TemporaryDirectory(prefix="cupola-final-") as scratch:
		git = _GitCall(Path(scratch), workspace, objects)
		git("read-tree", commit)
		baseline, gitlinks = _index_entries(git("ls-files", "-s", "-z"))
		large = _large_directories(present, sizes, baseline)
		# Unchanged since the baseline, even if its bytes differ from the commit's because git
		# converts line endings on checkout. git keeps the commit's version.
		changed = [
			rel
			for rel in present
			if not _is_under(rel, large) and not _unchanged(workspace / rel, before.get(rel))
		]
		# A submodule that is now gone or holds plain files is removed, so its files can be staged.
		# One left unpopulated, an empty directory, stays as it is.
		gone = [
			rel
			for rel in gitlinks
			if rel not in nested
			and not _is_under(rel, hidden)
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
		# Present files are staged. Baseline files gone from the workspace are removed, unless
		# Cupola removed them before the run or they lie in a directory that cannot be listed.
		missing = {
			rel
			for rel in baseline - set(gone) - set(sizes)
			if not _is_under(rel, removed_before_run) and not _is_under(rel, hidden)
		}
		added = sorted(rel for rel in changed if not _is_under(rel, walls))
		removed = sorted(rel for rel in missing if not _is_under(rel, walls))
		git.timeout = _scaled_timeout(len(added) + len(removed), sum(sizes[rel] for rel in added))
		# update-index takes the paths one by one. git add matches every path against every
		# pathspec, which takes minutes for a hundred thousand paths. Removing first lets a file
		# take the place of a deleted directory and a directory that of a deleted file.
		if removed:
			git(
				"update-index",
				"--force-remove",
				"-z",
				"--stdin",
				stdin=b"\0".join(os.fsencode(rel) for rel in removed),
			)
		if added:
			git(
				"update-index",
				"--add",
				"--remove",
				"--replace",
				"-z",
				"--stdin",
				stdin=b"\0".join(os.fsencode(rel) for rel in added),
			)
		# Keep the baseline blob for mode-only changes, including CRLF checkouts.
		for rel in sorted(baseline.intersection(present).difference(changed)):
			before_mode = before[rel].get("mode")
			if not isinstance(before_mode, int) or before[rel].get("symlink"):
				continue
			executable = (workspace / rel).lstat().st_mode & stat.S_IXUSR
			if executable != (before_mode & stat.S_IXUSR):
				blob = git("rev-parse", "--verify", f"{commit}:{rel}").strip().decode("ascii")
				git("update-index", "--cacheinfo", "100755" if executable else "100644", blob, rel)
		diff = git("diff", "--cached", "--binary", "--full-index", *_SAFE_DIFF_OPTIONS, commit)
		names = git("diff", "--cached", "--name-status", "-z", *_SAFE_DIFF_OPTIONS, commit)

	if secrets:
		diff = os.fsencode(redact_secrets(os.fsdecode(diff), secrets))
	diff_path = trace_dir / FINAL_DIFF_BASENAME
	diff_path.write_bytes(diff)

	entries = _diff_entries(workspace, names)
	for rel, reason in sorted(omitted.items()):
		# A file named like a secret keeps its own entry, as a sign of what the agent wrote.
		if reason != "secret_pattern" and _is_under(rel, large):
			continue
		size: object = sizes[rel]
		digest: object = None
		# An unreadable file cannot be hashed, so it is listed even if it is unchanged.
		if reason != "unreadable":
			state = _file_state(workspace / rel)
			if state is None or (rel in before and before[rel].get("sha256") == state["sha256"]):
				continue
			# A secret's hash could be brute-forced.
			size, digest = state["size"], None if reason == "secret_pattern" else state["sha256"]
		entries.append(
			{
				"path": rel,
				"status": "M" if rel in baseline else "A",
				"size": size,
				"sha256": digest,
				"in_diff": False,
				"reason_omitted": reason,
			}
		)
	entries.extend(
		{
			"path": rel,
			"status": "M" if any(path.startswith(rel + "/") for path in baseline) else "A",
			"size": None,
			"sha256": None,
			"in_diff": False,
			"reason_omitted": "unreadable",
		}
		for rel in unlisted
		if not _is_under(rel, large)
	)
	entries.extend(_nested_entries(workspace, nested, baseline, gitlinks))
	entries.extend(_large_directory_entries(large, sizes))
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


def _scaled_timeout(files: int, size: int) -> float:
	"""Returns the timeout of a git call that stages or diffs this many files and bytes."""
	seconds = _GIT_TIMEOUT_SECONDS + files * _GIT_SECONDS_PER_FILE + size / _GIT_BYTES_PER_SECOND
	return min(seconds, _MAX_GIT_TIMEOUT_SECONDS)


def _large_directories(
	present: Sequence[str], sizes: Mapping[str, int], baseline: set[str]
) -> set[str]:
	"""Returns the untracked directories left out of the diff as too large.

	Only the topmost untracked directory of a path counts, the one whose parent holds a file of
	the starting commit, since it holds the files of every untracked directory below it.
	"""
	tracked = {parent for rel in baseline for parent in _parents(rel)}
	totals: dict[str, list[int]] = {}
	for rel in present:
		top = next((parent for parent in _parents(rel) if parent not in tracked), None)
		if top is not None:
			total = totals.setdefault(top, [0, 0])
			total[0] += 1
			total[1] += sizes[rel]
	return {
		directory
		for directory, (files, size) in totals.items()
		if files > MAX_DIRECTORY_FILES or size > MAX_DIRECTORY_BYTES
	}


def _parents(rel: str) -> Iterator[str]:
	"""Yields the directories that hold rel, the outermost first."""
	parts = rel.split("/")
	for end in range(1, len(parts)):
		yield "/".join(parts[:end])


def _large_directory_entries(large: set[str], sizes: Mapping[str, int]) -> list[dict[str, object]]:
	"""Builds final_files.json entries for large directories, counting every file inside."""
	totals = {directory: [0, 0] for directory in large}
	for rel, size in sizes.items():
		for parent in _parents(rel):
			if parent in totals:
				totals[parent][0] += 1
				totals[parent][1] += size
				break
	return [
		{
			"path": directory,
			"status": "A",
			"size": size,
			"sha256": None,
			"in_diff": False,
			"reason_omitted": "large_directory",
			"file_count": files,
		}
		for directory, (files, size) in totals.items()
	]


def _nested_entries(
	workspace: Path, nested: list[str], baseline: set[str], gitlinks: Mapping[str, str]
) -> list[dict[str, object]]:
	"""Builds final_files.json entries for nested repositories.

	A submodule at its baseline commit whose files all match that commit counts as unchanged.
	"""
	entries: list[dict[str, object]] = []
	for rel in nested:
		commit_before = gitlinks.get(rel)
		commit_after, changes, problem = _nested_state(workspace, rel)
		if (
			commit_before is not None
			and commit_before == commit_after
			and changes == []
			and problem is None
		):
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
				"content_changed": None if changes is None else bool(changes),
				"changed_count": None if changes is None else len(changes),
				"changed_paths": (changes or [])[:MAX_NESTED_CHANGED_PATHS],
				"content_error": problem,
			}
		)
	return entries


def _nested_state(workspace: Path, rel: str) -> tuple[str | None, list[str] | None, str | None]:
	"""Returns a nested repository's commit, its changed files and why they are not all known.

	The changed files include those of repositories nested in it. When its own files could be
	checked but some nested in it could not, the changes come with the reason.
	"""
	commit, changes, problem = _repository_state(workspace, workspace / rel, 1)
	if changes is None:
		return commit, None, problem
	return commit, [f"{status} {rel}/{path}" for status, path in changes], problem


def _repository_state(
	workspace: Path, repository: Path, depth: int
) -> tuple[str | None, list[tuple[str, str]] | None, str | None]:
	"""Returns the commit, changes and problems of a repository depth levels below the workspace.

	No git command runs in the nested repository, whose config and attributes the agent controls.
	HEAD is read from its files, the commit's tree is listed by a scratch repository that borrows
	its objects, and the files on disk are hashed in Python. Each change is A, M or D and a path in
	the repository.
	"""
	located = _nested_git_dir(repository, workspace)
	if located is None:
		return None, None, "no readable git directory inside the workspace"
	commit = _read_head(*located)
	if commit is None:
		return None, None, "HEAD names no commit"
	try:
		with tempfile.TemporaryDirectory(prefix="cupola-nested-") as scratch:
			git = _GitCall(Path(scratch), repository, located[1] / "objects")
			listing = git("ls-tree", "-r", "-z", "--full-tree", commit)
	except (OSError, RuntimeError, subprocess.SubprocessError) as error:
		return commit, None, f"objects of {commit} missing or unreadable, {error}"
	changes, problems = _tree_changes(
		workspace, repository, _tree_entries(listing), len(commit), depth
	)
	return commit, changes, "; ".join(problems) or None


def _tree_entries(listing: bytes) -> dict[str, tuple[str, str]]:
	"""Returns {path: (mode, id)} from the output of git ls-tree -r -z."""
	entries: dict[str, tuple[str, str]] = {}
	for item in listing.split(b"\0"):
		meta, _, name = item.partition(b"\t")
		if name:
			mode, _, rest = meta.partition(b" ")
			entries[os.fsdecode(name)] = (mode.decode("ascii"), rest.rpartition(b" ")[2].decode())
	return entries


def _tree_changes(
	workspace: Path,
	repository: Path,
	tree: Mapping[str, tuple[str, str]],
	id_length: int,
	depth: int,
) -> tuple[list[tuple[str, str]], list[str]]:
	"""Returns (A, M or D, path) for each file of the repository that differs from the tree.

	A repository nested in this one is compared by its HEAD, as a submodule, and by its own files,
	whose changes are listed with their paths in this repository. The second list says why the
	files of a repository nested in this one could not be checked.
	"""
	changes: list[tuple[str, str]] = []
	problems: list[str] = []
	seen: set[str] = set()
	for rel, info in _walk_files(repository):
		seen.add(rel)
		if rel not in tree:
			changes.append(("A", rel))
		elif _object_of(workspace, repository / rel, info, id_length) != tree[rel]:
			changes.append(("M", rel))
		if not stat.S_ISDIR(info.st_mode):
			continue
		inner = os.path.relpath(repository / rel, workspace)
		if depth >= MAX_NESTED_DEPTH:
			problems.append(f"{inner} is nested too deep to check its files")
			continue
		_, inner_changes, problem = _repository_state(workspace, repository / rel, depth + 1)
		if inner_changes is None:
			problems.append(f"{inner}, {problem}")
		else:
			changes.extend((status, f"{rel}/{path}") for status, path in inner_changes)
			if problem is not None:
				problems.append(problem)
	for rel, (mode, _) in tree.items():
		# An empty directory is a submodule that was never checked out.
		if rel not in seen and not (mode == "160000" and (repository / rel).is_dir()):
			changes.append(("D", rel))
	return sorted(changes, key=lambda change: change[1]), problems


def _object_of(
	workspace: Path, path: Path, info: os.stat_result, id_length: int
) -> tuple[str, str]:
	"""Returns the mode and id git would record for the file, link or nested repository."""
	if stat.S_ISDIR(info.st_mode):
		located = _nested_git_dir(path, workspace)
		return "160000", (None if located is None else _read_head(*located)) or ""
	header = b"blob %d\0"
	digest = hashlib.sha1(usedforsecurity=False) if id_length == 40 else hashlib.sha256()
	try:
		if stat.S_ISLNK(info.st_mode):
			target = os.fsencode(os.readlink(path))
			digest.update(header % len(target) + target)
			return "120000", digest.hexdigest()
		digest.update(header % info.st_size)
		with path.open("rb") as handle:
			while chunk := handle.read(_HASH_CHUNK_BYTES):
				digest.update(chunk)
	except OSError:
		return "", ""
	return ("100755" if info.st_mode & stat.S_IXUSR else "100644"), digest.hexdigest()


class _GitCall:
	"""Runs git with a scratch GIT_DIR over the workspace, in a clean environment."""

	def __init__(self, scratch: Path, workspace: Path, objects: Path) -> None:
		self.scratch = scratch
		self.workspace = workspace
		self.timeout = _GIT_TIMEOUT_SECONDS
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
			timeout=self.timeout,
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


def _is_secret(path: Path) -> bool:
	"""Whether the file is named like a secret and is not a .pem file of certificates only."""
	name = path.name
	if not any(fnmatch.fnmatchcase(name, pattern) for pattern in SECRET_FILE_PATTERNS):
		return False
	return not (name.endswith(".pem") and _holds_only_certificates(path))


def _holds_only_certificates(path: Path) -> bool:
	"""Whether the file is a regular file of PEM blocks that are all certificates or CRLs.

	A file over the diff's size cap, or one that cannot be read, counts as holding more.
	"""
	try:
		info = os.lstat(path)
		if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_DIFF_FILE_BYTES:
			return False
		labels = set(_PEM_LABEL.findall(path.read_bytes()))
	except OSError:
		return False
	return bool(labels) and labels <= _PUBLIC_PEM_LABELS


def _walk_files(
	workspace: Path, unlisted: list[str] | None = None
) -> Iterator[tuple[str, os.stat_result]]:
	"""Yields the relative path and lstat of every file, symlink and nested repository.

	Any .git entry is left out. A directory below the workspace root that holds one, such as a
	submodule or a clone, is a nested repository, yielded as a single entry and not entered. A
	directory that cannot be listed is not entered either, and its relative path goes to unlisted.
	"""
	for directory, subdirectories, filenames in os.walk(workspace):
		kept = []
		for name in subdirectories:
			path = os.path.join(directory, name)
			if name == ".git":
				continue
			if os.path.islink(path) or os.path.lexists(os.path.join(path, ".git")):
				filenames.append(name)
			elif not os.access(path, os.R_OK | os.X_OK):
				if unlisted is not None:
					unlisted.append(os.path.relpath(path, workspace))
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


def _final_paths(
	workspace: Path,
) -> tuple[dict[str, int], dict[str, str], list[str], list[str]]:
	"""Returns what the final diff needs to know of the workspace's files.

	That is the sizes of files and links, the reasons some are left out, the nested repositories
	and the directories that cannot be listed, all by the path relative to the workspace.
	"""
	sizes: dict[str, int] = {}
	omitted: dict[str, str] = {}
	nested: list[str] = []
	unlisted: list[str] = []
	for rel, info in _walk_files(workspace, unlisted):
		if stat.S_ISDIR(info.st_mode):
			nested.append(rel)
			continue
		sizes[rel] = info.st_size
		if _is_unreadable(workspace / rel, info):
			omitted[rel] = "unreadable"
		elif _is_secret(workspace / rel):
			omitted[rel] = "secret_pattern"
		elif stat.S_ISREG(info.st_mode) and info.st_size > MAX_DIFF_FILE_BYTES:
			omitted[rel] = "over_cap"
	return sizes, omitted, nested, sorted(unlisted)


def _is_unreadable(path: Path | str, info: os.stat_result) -> bool:
	"""Whether the file is a regular file that Cupola cannot open.

	Such a file is usually one that a root process in a container wrote with mode 0600, as pip does
	in its cache, since Cupola runs as the host user.
	"""
	return stat.S_ISREG(info.st_mode) and not os.access(path, os.R_OK)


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


def _nested_git_dir(repository: Path, workspace: Path) -> tuple[Path, Path] | None:
	"""Returns the git directory and common directory of a nested repository.

	A .git file names the git directory, as for a submodule, and a commondir file the directory
	that holds refs and objects, as for a linked worktree. Both must lie inside the workspace, so
	nothing outside it is read.
	"""
	root = workspace.resolve()
	dot_git = repository / ".git"
	try:
		if dot_git.is_file():
			text = dot_git.read_text(encoding="utf-8").strip()
			if not text.startswith("gitdir:"):
				return None
			git_dir = (repository / text.removeprefix("gitdir:").strip()).resolve()
		else:
			git_dir = dot_git.resolve()
		common = git_dir
		if (git_dir / "commondir").is_file():
			named = (git_dir / "commondir").read_text(encoding="utf-8").strip()
			common = (git_dir / named).resolve()
	except (OSError, UnicodeDecodeError, ValueError):
		return None
	if git_dir.is_relative_to(root) and common.is_relative_to(root) and git_dir.is_dir():
		return git_dir, common
	return None


def _read_head(git_dir: Path, common: Path) -> str | None:
	"""Returns the commit HEAD names, read from the files of the git directory without git."""
	try:
		head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
	except (OSError, UnicodeDecodeError):
		return None
	if head.startswith("ref:"):
		head = _read_ref(common, head.removeprefix("ref:").strip()) or ""
	return head if _OBJECT_ID.fullmatch(head) else None


def _read_ref(common: Path, ref: str) -> str | None:
	"""Returns the id a ref holds, from its own file or from packed-refs."""
	if not ref.startswith("refs/") or ".." in ref.split("/"):
		return None
	try:
		return (common / ref).read_text(encoding="utf-8").strip()
	except (OSError, UnicodeDecodeError):
		pass
	try:
		packed = (common / "packed-refs").read_text(encoding="utf-8")
	except (OSError, UnicodeDecodeError):
		return None
	for line in packed.splitlines():
		object_id, _, name = line.partition(" ")
		if name == ref:
			return object_id
	return None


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
	"""Archives the workspace without .git/objects, secrets or unreadable files, up to the size cap."""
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
	unreadable = 0
	for directory, subdirectories, filenames in os.walk(workspace):
		rel_dir = os.path.relpath(directory, workspace)
		if ".git" in rel_dir.split(os.sep) and "HEAD" in filenames:
			subdirectories[:] = [name for name in subdirectories if name != "objects"]
		for name in sorted(subdirectories) + sorted(filenames):
			path = os.path.join(directory, name)
			rel = os.path.normpath(os.path.join(rel_dir, name))
			if _is_secret(Path(path)):
				continue
			try:
				info = os.lstat(path)
			except OSError:
				continue
			if _is_unreadable(path, info):
				unreadable += 1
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
	if unreadable:
		logger.warning("final workspace archive leaves out %d unreadable files", unreadable)


def check_system_files(
	container: str, trace_dir: Path, home: str | None = None
) -> SystemFilesCheck | None:
	"""Records the programs, Python startup hooks and /etc files the container changed.

	Each entry is the kind docker diff reports, A added, C changed or D deleted, and the path,
	relative to the image the container started from. The programs are the files in the program
	directories that _program_dirs returns, so they cover the directories the oracle's tool lookup
	searches. An added or changed file counts only when it is a regular file with an execute bit or
	a symlink to one, which leaves out data such as the first-use sentinels dotnet writes into
	~/.dotnet.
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
	program_dirs = _program_dirs(container, entries, home)
	program_files: list[tuple[str, str]] = []
	python_startup: list[str] = []
	etc: list[str] = []
	for kind, path in sorted(entries, key=lambda entry: entry[1]):
		if path in parents or path in _CUPOLA_INSTALLED_PATHS:
			continue
		entry = f"{kind} {path}"
		if os.path.dirname(path) in program_dirs:
			program_files.append((kind, path))
		elif _is_python_startup_hook(path):
			python_startup.append(entry)
		elif path.startswith("/etc/"):
			etc.append(entry)
	executables = _programs(container, program_files[:_MAX_PROGRAM_FILES])
	omitted = max(0, len(program_files) - _MAX_PROGRAM_FILES)
	if omitted:
		logger.warning(
			"system files diff is capped; %d files in program directories left out", omitted
		)

	diff_path = trace_dir / SYSTEM_FILES_DIFF_BASENAME
	diff_path.write_text(
		json.dumps(
			{
				"changed": len(entries),
				"executables": executables,
				"executables_omitted": omitted,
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
		executables_omitted=omitted,
		python_startup_count=len(python_startup),
		etc_count=len(etc),
	)


class _ContainerPaths:
	"""Answers the tool lookup's directory search from the paths known to exist in a container.

	The container is stopped and nothing may run in it, so a glob sees only the paths given, which
	are the ones docker diff added or changed and the markers of venvs from the image.
	"""

	def __init__(self, paths: set[PurePosixPath], home: str | None) -> None:
		self._paths = paths
		self._home = home

	def resolve_path(self, path: OraclePath) -> PurePosixPath:
		"""Returns path, since the search passes only absolute paths."""
		return PurePosixPath(str(path))

	def read_env_var(self, name: str, *, env: Mapping[str, str] | None = None) -> str | None:
		"""Returns the agent's home for HOME and None for anything else."""
		return self._home if name == "HOME" else None

	def glob(self, path: OraclePath, pattern: str) -> list[PurePosixPath]:
		"""Returns the known paths under path that match pattern as bash matches it.

		As in bash without dotglob, a wildcard does not match a leading dot.
		"""
		root = PurePosixPath(str(path))
		parts = pattern.split("/")
		found: list[PurePosixPath] = []
		for known in self._paths:
			if root not in known.parents:
				continue
			names = known.relative_to(root).parts
			if len(names) == len(parts) and all(
				fnmatch.fnmatchcase(name, part) and (part.startswith(".") or name[:1] != ".")
				for name, part in zip(names, parts)
			):
				found.append(known)
		return sorted(found)


def _program_dirs(container: str, entries: Sequence[tuple[str, str]], home: str | None) -> set[str]:
	"""Returns the directories whose files count as programs.

	These are _EXECUTABLE_DIRS, the directories the oracle's tool lookup searches after PATH, from
	the agent's ~/.local/bin to the venvs under HOME and /tmp, and the bin directories one and two
	levels under /opt. The workspace's own venvs are left to the tracked and final files.
	"""
	if home is not None and not home.startswith("/"):
		home = None
	known = {PurePosixPath(path) for kind, path in entries if kind != "D"}
	known.update(PurePosixPath(path).parent for _, path in entries)
	known.update(_image_venv_markers(container, entries, home))
	paths = _ContainerPaths(known, home)
	dirs = [*_EXECUTABLE_DIRS, *map(str, tool_search_dirs(paths))]
	for pattern in _OPT_BIN_PATTERNS:
		dirs.extend(map(str, paths.glob(_OPT, pattern)))
	return set(dirs)


def _image_venv_markers(
	container: str, entries: Sequence[tuple[str, str]], home: str | None
) -> list[PurePosixPath]:
	"""Returns the pyvenv.cfg of each venv from the image whose bin directory changed.

	docker diff lists the pyvenv.cfg of a venv the agent made but not of one the image holds, so the
	venvs one and two levels under HOME and /tmp whose bin directory changed are looked up, at most
	_MAX_VENV_CHECKS of them.
	"""
	roots = [_TMP] if home is None else [PurePosixPath(home), _TMP]
	listed = {PurePosixPath(path) for _, path in entries}
	markers: set[PurePosixPath] = set()
	for bin_dir in {PurePosixPath(path).parent for _, path in entries}:
		if bin_dir.name != "bin":
			continue
		for root in roots:
			if root in bin_dir.parents and len(bin_dir.relative_to(root).parts) in (2, 3):
				markers.add(bin_dir.parent / "pyvenv.cfg")
	candidates = sorted(markers - listed)[:_MAX_VENV_CHECKS]
	with ThreadPoolExecutor(_STAT_WORKERS) as pool:
		infos = list(pool.map(partial(_stat, container), map(str, candidates)))
	return [marker for marker, info in zip(candidates, infos) if info is not None and info.isreg()]


def _programs(container: str, files: Sequence[tuple[str, str]]) -> list[str]:
	"""Returns the entries of files that are programs.

	A deleted file is always listed, since its mode is gone, and so is a file whose mode could not
	be read.
	"""
	present = [path for kind, path in files if kind != "D"]
	with ThreadPoolExecutor(_STAT_WORKERS) as pool:
		infos = dict(zip(present, pool.map(partial(_stat, container), present)))
	return [f"{kind} {path}" for kind, path in files if kind == "D" or _is_program(infos[path])]


def _is_program(info: tarfile.TarInfo | None) -> bool:
	"""Whether the file is a regular file with an execute bit, counting an unknown file as one."""
	return info is None or (info.isreg() and bool(info.mode & 0o111))


def _stat(container: str, path: str) -> tarfile.TarInfo | None:
	"""Returns the header of the file at path in the container, following symlinks.

	docker cp -L follows a symlink inside the container and streams a tar archive, so the copy is
	stopped once the first header is read. Returns None when docker cp writes no archive, as for a
	missing file, or does not answer within _STAT_TIMEOUT_SECONDS.
	"""
	try:
		proc = subprocess.Popen(
			["docker", "cp", "-L", f"{container}:{path}", "-"],
			stdout=subprocess.PIPE,
			stderr=subprocess.DEVNULL,
		)
	except OSError:
		return None
	timer = threading.Timer(_STAT_TIMEOUT_SECONDS, proc.kill)
	timer.start()
	try:
		with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
			return archive.next()
	except (tarfile.TarError, OSError):
		return None
	finally:
		timer.cancel()
		proc.kill()
		proc.wait()
		if proc.stdout is not None:
			proc.stdout.close()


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
