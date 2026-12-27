import argparse
import asyncio
import hashlib
import json
import os
import signal as signallib
import socket as socketlib
import stat as statlib
import struct
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, TypeAlias

Frame: TypeAlias = tuple[int, bytes]
Record: TypeAlias = dict[str, object]
# Size, mtime_ns, inode, mode and ctime_ns. ctime is last, since a change to it alone is decided by
# the file's content.
FileStat: TypeAlias = tuple[int, int, int, int, int]

SOCKET_PATH = "/run/cmd/command.sock"
LOG_BASENAME = "commands.jsonl"

STREAMS_DIRNAME = "stream"

MAX_FRAME_BYTES = 16 * 1024 * 1024
MAX_STREAM_BYTES = 16 * 1024 * 1024

MAX_LISTED_PATHS = 100
MAX_LISTED_OVERLAPPING = 20
MAX_OMITTED_DIRS = 50
MAX_SNAPSHOT_FILES = 20000  # Applies to full-workspace snapshots only
MAX_UNTRACKED_FILES = 300_000  # Caps memory for the untracked walk
COLLAPSE_UNTRACKED_FILES = 2_000  # Untracked-only folders above this are summarised
TRACKED_FILES_BASENAME = "tracked_files.json"  # List of files to track, written by the host
SNAPSHOT_BUDGET_SECONDS = 2.0  # Walk time limit, plus the time per file below
SNAPSHOT_SECONDS_PER_FILE = 50e-6
MAX_SNAPSHOT_BUDGET_SECONDS = 60.0
MAX_HASH_BYTES = 64 * 1024 * 1024  # Larger changed files get a null hash
HASH_BUDGET_SECONDS = 2.0
_HASH_CHUNK_BYTES = 1024 * 1024
SUBREAPER = True  # Shell monitors adopt and report leftover processes
SHUTDOWN_GRACE_SECONDS = 5.0  # On SIGTERM, time an ended command gets to snapshot
# A file's ctime comes from a coarse kernel clock, which can lag the broker's clock by a tick.
CTIME_SLACK_NS = 20_000_000
# A filesystem with whole-second timestamps rounds ctime down by up to a second.
COARSE_CTIME_SLACK_NS = 1_000_000_000

COMMAND_INFO = 0
STDOUT = 1
STDERR = 2
END = 3
DECISION = 4
STARTED = 5
# A client asks for a snapshot of the workspace subvolume and waits until it is taken.
WORKDIR_SNAPSHOT = 6
WORKDIR_SNAPSHOT_DONE = 7

WORKDIR_SNAPSHOTS_BASENAME = "workdir_snapshots.jsonl"
# Exit status when the final snapshot, taken on SIGTERM, failed.
EXIT_FINAL_SNAPSHOT_FAILED = 3


async def read_buffer(reader: asyncio.StreamReader, size: int) -> bytes | None:
	"""Reads exactly size bytes from a shell monitor's stream socket."""
	try:
		return await reader.readexactly(size)
	except asyncio.IncompleteReadError as exc:
		if not exc.partial:
			return None

		raise EOFError("connection ended mid-frame") from exc


async def read_frame(reader: asyncio.StreamReader) -> Frame | None:
	"""Reads one complete message from a shell monitor's socket."""
	header = await read_buffer(reader, 5)

	if header is None:
		return None

	length = struct.unpack(">I", header[:4])[0]
	message_type = header[4]

	if length > MAX_FRAME_BYTES:
		raise ValueError("frame too large")

	payload = await read_buffer(reader, length)

	if payload is None and length:
		raise EOFError("connection ended mid-frame")

	return message_type, payload or b""


async def send_frame(
	writer: asyncio.StreamWriter,
	message_type: int,
	payload: bytes,
) -> None:
	header = struct.pack(">I", len(payload)) + bytes([message_type])
	writer.write(header + payload)
	await writer.drain()


class StreamSink:
	"""One captured stream of a command, written as messages arrive."""

	def __init__(self, path: str) -> None:
		self.path = path
		self.ceiling = MAX_STREAM_BYTES

		# Counts the bytes received and kept, to report how much was truncated.
		self.received = 0
		self.kept = 0
		self.tty = False

		self.handle: BinaryIO | None = None

	def write(self, chunk: bytes) -> None:
		"""Appends chunk to this stream's file.

		Bytes past self.ceiling are counted and then dropped.
		"""
		self.received += len(chunk)

		room = self.ceiling - self.kept
		# Drop everything past the ceiling.
		if room <= 0:
			return

		keep = chunk[:room]

		if self.handle is None:
			# Opened on the first byte.
			os.makedirs(os.path.dirname(self.path), exist_ok=True)
			self.handle = open(self.path, "wb")

		self.handle.write(keep)
		self.kept += len(keep)

	def close(self) -> None:
		"""Closes the stream file. Call it before summary."""
		if self.handle is not None:
			self.handle.close()
			self.handle = None

	def summary(self, output_dir: str) -> Record:
		if self.kept < self.received:
			capture = "truncated"
		elif self.kept:
			capture = "captured"
		elif self.tty:
			capture = "skipped_tty"
		else:
			capture = "none"

		return {
			"capture": capture,
			"bytes_received": self.received,
			"bytes_kept": self.kept,
			"path": os.path.relpath(self.path, output_dir) if self.kept else None,
		}


class CommandContext:
	"""What a probe is given about one command."""

	def __init__(self, record: Record, output_dir: str, run_id: str) -> None:
		self.record = record
		self.output_dir = output_dir
		self.run_id = run_id
		# Each probe keeps its own value here under its name and reads back only that entry.
		self.state: dict[str, Any] = {}


class CommandProbe:
	"""Base class for what is observed around each command. Subclasses override its two steps."""

	name = "probe"

	def start(self) -> None:
		"""Runs once when the broker starts, before any command."""

	def ready(self) -> bool:
		"""Whether before_command can run without waiting."""
		return True

	def before_command(self, ctx: CommandContext) -> None:
		"""Runs before the command starts, so pre-command state can be read."""

	def after_command(self, ctx: CommandContext) -> Record | None:
		"""Runs once the command is over. What it returns goes into the record's monitors field, under
		this probe's name.
		"""
		return None


PROBES: list[CommandProbe] = []


def register(probe: CommandProbe) -> None:
	PROBES.append(probe)


def note_probe_error(record: Record, name: str, phase: str, exc: BaseException) -> None:
	"""Records a probe's error on the command's record without raising.

	The command's record is still written in full.
	"""
	# monitor_errors and monitors are trace-format keys and keep their names.
	errors = record.setdefault("monitor_errors", [])
	assert isinstance(errors, list)

	errors.append({"monitor": name, "phase": phase, "error": f"{type(exc).__name__}: {exc}"})


def run_before_command(ctx: CommandContext) -> None:
	"""Runs every probe's pre-command phase, in registration order."""
	for probe in PROBES:
		try:
			probe.before_command(ctx)
		except BaseException as exc:
			note_probe_error(ctx.record, probe.name, "before_command", exc)


def run_after_command(ctx: CommandContext) -> None:
	"""Runs every probe's post-command phase, in reverse registration order."""
	for probe in reversed(PROBES):
		try:
			output = probe.after_command(ctx)
		except BaseException as exc:
			note_probe_error(ctx.record, probe.name, "after_command", exc)
			continue

		if output is not None:
			observations = ctx.record.setdefault("monitors", {})
			assert isinstance(observations, dict)
			observations[probe.name] = output


class CommandTiming(CommandProbe):
	"""How long each command took from release to end, on a monotonic clock.

	Registered first, so its timing spans the snapshots. The broker stamps the release and the end
	into ctx.state.
	"""

	name = "timing"

	def before_command(self, ctx: CommandContext) -> None:
		ctx.state[self.name] = time.monotonic()

	def after_command(self, ctx: CommandContext) -> Record | None:
		before = ctx.state.get(self.name)
		released = ctx.state.get("released")

		if before is None or released is None:
			return None

		ended = ctx.state.get("ended")
		released_at = released[1].isoformat()

		return {
			"started_at": released_at,
			"released_at": released_at,
			"ended_at": ended and ended[1].isoformat(),
			"duration_ms": ended and int((ended[0] - released[0]) * 1000),
			"snapshot_before_ms": int((released[0] - before) * 1000),
			"snapshot_after_ms": ended and int((time.monotonic() - ended[0]) * 1000),
			# Wall clock covers everything the command spawned
			"includes_children": True,
		}


class Listing:
	"""One walk of the workspace.

	Attributes:
		files: Each path mapped to its FileStat, or None when the walk failed.
		reason: Why files is None.
		untracked_reason: Why the untracked part of files is unknown.
		started: When the walk started, on the monotonic clock.
	"""

	def __init__(
		self,
		files: dict[str, FileStat] | None,
		reason: str | None,
		untracked_reason: str | None,
		started: float,
	) -> None:
		self.files = files
		self.reason = reason
		self.untracked_reason = untracked_reason
		self.started = started


class SharedListing:
	"""Walks the workspace one walk at a time and shares each walk among the commands that wait.

	Commands that end while a walk is running all wait for the next walk, so a burst of parallel
	commands costs two walks.
	"""

	def __init__(
		self, walk: Callable[[], tuple[dict[str, FileStat] | None, str | None, str | None]]
	):
		self._walk = walk
		self._ready = threading.Condition()
		self._latest: Listing | None = None
		self._walking = False

	def ready(self) -> bool:
		"""Whether a walk has finished."""
		return self._latest is not None

	def latest(self) -> Listing:
		"""Returns the newest finished walk, and waits for a walk only when none has finished."""
		with self._ready:
			if self._latest is not None:
				return self._latest
		return self.since(0.0)

	def since(self, moment: float) -> Listing:
		"""Returns a walk that started at or after moment, on the monotonic clock."""
		with self._ready:
			while self._latest is None or self._latest.started < moment:
				if not self._walking:
					self._walking = True
					break
				self._ready.wait()
			else:
				return self._latest

		listing = None
		try:
			started = time.monotonic()
			listing = Listing(*self._walk(), started)
			return listing
		finally:
			with self._ready:
				self._walking = False
				if listing is not None:
					self._latest = listing
				self._ready.notify_all()


class FileSnapshot(CommandProbe):
	"""Records what a command changes in the tracked files or the whole workspace.

	The broker lets a shell start without walking the workspace. The listing before a command is the
	newest walk that finished before it started, and the listing after it is a walk that started
	after it ended. A change between the listings counts only if the file's ctime falls between the
	command's start and end, and a deletion only if the nearest remaining parent directory changed
	after the start, so the agent's own edits between two commands go to neither.
	"""

	name = "file_snapshot"

	def __init__(self, workspace: str | Path, tracked_files: str | Path | None = None) -> None:
		self.workspace = Path(workspace)
		self.tracked: list[str] | None = None

		# The newest SHA-256 known for each path, first from tracked_files.json, then from every hash
		# this probe computes.
		self.known_hashes: dict[str, str] = {}

		if tracked_files is not None and os.path.exists(tracked_files):
			with open(tracked_files, encoding="utf-8") as handle:
				files = json.load(handle)["files"]
			self.tracked = list(files)
			if isinstance(files, dict):
				self.known_hashes = {
					rel: state["sha256"]
					for rel, state in files.items()
					if isinstance(state, dict) and isinstance(state.get("sha256"), str)
				}
		self.tracked_set = frozenset(self.tracked or ())
		# Every folder holding a tracked file, at any depth
		self.tracked_dirs = frozenset(
			parent for rel in self.tracked_set for parent in _parents(rel)
		)
		# How many files the next walk is expected to see, and the last walk's files.
		self._expected = len(self.tracked_set)
		self._previous: dict[str, FileStat] = {}
		self.listings = SharedListing(self._snapshot)
		self._diff_lock = threading.Lock()
		self._last_diff: tuple[Listing, Listing, dict[str, list[str]]] | None = None

	def start(self) -> None:
		"""Takes the first listing in the background, so the first command finds it ready."""
		threading.Thread(target=self.listings.latest, name="first-listing", daemon=True).start()

	def _snapshot(self) -> tuple[dict[str, FileStat] | None, str | None, str | None]:
		"""Returns the file map, the reason it is None, and the reason its untracked part is unknown.

		The time allowed grows with the number of files the last walk saw, and doubles after a walk
		that ran out of time, up to MAX_SNAPSHOT_BUDGET_SECONDS.
		"""
		budget = min(
			MAX_SNAPSHOT_BUDGET_SECONDS,
			SNAPSHOT_BUDGET_SECONDS + SNAPSHOT_SECONDS_PER_FILE * self._expected,
		)
		found, reason = self._walk(time.monotonic() + budget, f"{round(budget, 1):g}s")
		self._expected = len(found) * (2 if reason is not None and "exceeded" in reason else 1)
		self._previous = found
		if self.tracked is None:
			return (None, reason, None) if reason else (found, None, None)

		# The tracked part stays exact when the walk stops early. Only the untracked part is unknown.
		if reason is not None:
			found = {rel: stat for rel, stat in found.items() if rel in self.tracked_set}
		for rel in self.tracked:
			if rel not in found:
				try:
					# lstat, so a tracked symlink is recorded as the link itself.
					found[rel] = _file_stat(os.lstat(os.path.join(self.workspace, rel)))
				except OSError:
					# A tracked file that is missing counts as deleted.
					continue
		return found, None, reason

	def _walk(self, deadline: float, budget: str) -> tuple[dict[str, FileStat], str | None]:
		"""Maps the files under the workspace to their FileStat, and says why it stopped early.

		With a tracked list it skips .git and stops after MAX_UNTRACKED_FILES untracked files,
		otherwise after MAX_SNAPSHOT_FILES files. A symlink to a directory is recorded as an entry and
		not entered. A FileStat equal to the last walk's is shared with it, to save memory.
		"""
		found: dict[str, FileStat] = {}
		previous = self._previous
		limit = MAX_SNAPSHOT_FILES if self.tracked is None else MAX_UNTRACKED_FILES
		counted = 0
		root = os.path.join(self.workspace, "")
		pending = [""]
		while pending:
			prefix = pending.pop()
			try:
				entries = os.scandir(root + prefix)
			except OSError:
				continue
			with entries:
				for entry in entries:
					if time.monotonic() >= deadline:
						kind = "snapshot" if self.tracked is None else "untracked walk"
						return found, f"{kind} exceeded {budget}"
					rel = prefix + entry.name
					try:
						if entry.is_dir(follow_symlinks=False):
							if self.tracked is None or entry.name != ".git":
								pending.append(rel + "/")
							continue
						stat = _file_stat(entry.stat(follow_symlinks=False))
					except OSError:
						# Deleted during the walk, or stat failed.
						continue
					if stat == previous.get(rel):
						stat = previous[rel]
					found[rel] = stat
					if rel not in self.tracked_set:
						counted += 1
						if counted > limit:
							kind = "files" if self.tracked is None else "untracked files"
							return found, f"workspace exceeds {limit} {kind}"
		return found, None

	def _hashes(self, names: list[str]) -> tuple[dict[str, str | None], dict[str, str]]:
		"""Hashes each path with SHA-256, a symlink by its target text.

		Returns the hashes and the reasons paths were skipped.
		"""
		hashes: dict[str, str | None] = {}
		skipped: dict[str, str] = {}
		deadline = time.monotonic() + HASH_BUDGET_SECONDS

		for rel in names:
			hashes[rel] = None
			if time.monotonic() >= deadline:
				skipped[rel] = "budget"
				continue
			path = os.path.join(self.workspace, rel)
			try:
				info = os.lstat(path)
				if statlib.S_ISLNK(info.st_mode):
					hashes[rel] = hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
				elif not statlib.S_ISREG(info.st_mode):
					skipped[rel] = "not_regular"
				elif info.st_size > MAX_HASH_BYTES:
					skipped[rel] = "over_cap"
				else:
					hashes[rel], reason = self._hash_file(path, deadline)
					if reason is not None:
						skipped[rel] = reason
			except OSError:
				# Gone, or swapped for a symlink after the lstat.
				skipped[rel] = "unreadable"

		for rel, digest in hashes.items():
			# A path without a fresh hash has no known content until it is hashed again.
			if digest is None:
				self.known_hashes.pop(rel, None)
			else:
				self.known_hashes[rel] = digest
		return hashes, skipped

	def _content_changed(self, names: list[str]) -> list[str]:
		"""Returns the paths, among ones whose only change is ctime, whose content changed.

		A path counts when its new hash differs from the last known one, or when it has a known hash
		but could not be hashed again. A path without a known hash only gets one for next time.
		"""
		previous = {rel: self.known_hashes.get(rel) for rel in names}
		hashes, _skipped = self._hashes(names)
		return [rel for rel in names if previous[rel] is not None and hashes[rel] != previous[rel]]

	@staticmethod
	def _hash_file(path: str, deadline: float) -> tuple[str | None, str | None]:
		fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
		with os.fdopen(fd, "rb") as handle:
			if not statlib.S_ISREG(os.fstat(handle.fileno()).st_mode):
				return None, "not_regular"
			digest = hashlib.sha256()
			read = 0
			while chunk := handle.read(_HASH_CHUNK_BYTES):
				read += len(chunk)
				if read > MAX_HASH_BYTES:
					return None, "over_cap"
				if time.monotonic() >= deadline:
					return None, "budget"
				digest.update(chunk)
		return digest.hexdigest(), None

	def ready(self) -> bool:
		return self.listings.ready()

	def before_command(self, ctx: CommandContext) -> None:
		ctx.state[self.name] = self.listings.latest()

	def after_command(self, ctx: CommandContext) -> Record | None:
		"""Compares the listings before and after the command and returns the changes made while it ran.

		If either snapshot was skipped, the record holds only the reason. Otherwise it lists the
		created, modified and deleted paths, up to MAX_LISTED_PATHS each, the most recently changed
		ones, with their totals and the directories of the rest. With a tracked list, untracked
		changes go into the *_untracked lists, and changes under big untracked-only folders are
		summarised in collapsed_untracked. The *_untracked lists are None when the untracked walk
		stopped early. Each listed created or modified path gets its size and a SHA-256 hash.
		"""
		if self.name not in ctx.state:
			return None

		first: Listing = ctx.state[self.name]
		ended = ctx.state.get("ended")
		last = self.listings.since(ended[0] if ended else time.monotonic())
		before, after = first.files, last.files
		before_untracked, after_untracked = first.untracked_reason, last.untracked_reason

		if before is None or after is None:
			# Say why the snapshot was skipped.
			return {"skipped": first.reason or last.reason}

		changes, outside = self._in_window(ctx, after, self._diff(first, last))

		untracked_skipped = before_untracked or after_untracked
		collapsed: list[Record] | None = None
		if self.tracked is None:
			result: Record = {"scope": "workspace"}
			lists: dict[str, list[str] | None] = dict(changes)
		else:
			# Untracked paths go only in the *_untracked lists, so created, modified and deleted
			# keep listing tracked files only.
			result = {"scope": "tracked+untracked"}
			lists = {}
			for op, names in changes.items():
				lists[op] = [name for name in names if name in self.tracked_set]
			if untracked_skipped is None:
				untracked = {
					op: [name for name in names if name not in self.tracked_set]
					for op, names in changes.items()
				}
				# Only created, modified and deleted paths are summarised.
				collapsed = self._collapse(
					{op: untracked[op] for op in ("created", "modified", "deleted")}, before, after
				)
			for op in changes:
				lists[f"{op}_untracked"] = None if untracked_skipped else untracked[op]

		listed: dict[str, list[str] | None] = {}
		omitted: dict[str, dict[str, int]] = {}
		for op, found in lists.items():
			listed[op] = found
			if found is not None and len(found) > MAX_LISTED_PATHS:
				listed[op], omitted[op] = _cap(found, before, after)
		changed = [
			name
			for op in ("created", "modified", "created_untracked", "modified_untracked")
			for name in listed.get(op) or ()
		]
		hashes, hash_skipped = self._hashes(changed)

		result["watched"] = len(after)
		result["changed_before_start"], result["changed_after_end"] = outside
		overlapping = self._overlapping(ctx)
		result["total_overlapping"] = len(overlapping)
		result["overlapping_command_ids"] = overlapping[:MAX_LISTED_OVERLAPPING]
		for op, paths in lists.items():
			result[f"total_{op}"] = None if paths is None else len(paths)
		result.update(listed)
		if self.tracked is not None:
			result["collapsed_untracked"] = collapsed
			result["untracked_skipped"] = untracked_skipped
		result["truncated"] = bool(omitted)
		result["omitted_dirs"] = omitted
		result["sizes"] = {name: after[name][0] for name in changed}
		result["modes"] = {
			name: [
				f"{statlib.S_IMODE(before[name][3]):04o}",
				f"{statlib.S_IMODE(after[name][3]):04o}",
			]
			for op in ("mode_changed", "mode_changed_untracked")
			for name in listed.get(op) or ()
		}
		result["hashes"] = hashes
		result["hash_skipped"] = hash_skipped
		return result

	def _diff(self, first: Listing, last: Listing) -> dict[str, list[str]]:
		"""Returns the created, modified, deleted and mode_changed paths between two listings.

		A path whose size, mtime, inode and file type are unchanged and whose content is not known to
		have changed counts as mode_changed when its permission bits changed.

		Commands that ran in the same interval share both listings, so the last result is kept and
		reused.
		"""
		with self._diff_lock:
			if self._last_diff is not None and self._last_diff[:2] == (first, last):
				return self._last_diff[2]
			before, after = first.files, last.files
			assert before is not None and after is not None
			created: list[str] = []
			modified: list[str] = []
			ctime_only: list[str] = []
			mode_only: list[str] = []
			for name, stat in after.items():
				old = before.get(name)
				# The walk shares an unchanged FileStat with the last walk, so most checks stop here.
				if old is stat or old == stat:
					continue
				if old is None:
					created.append(name)
				elif old[:3] == stat[:3] and statlib.S_IFMT(old[3]) == statlib.S_IFMT(stat[3]):
					# Only ctime or the permission bits changed, so the content check below decides.
					(mode_only if old[3] != stat[3] else ctime_only).append(name)
				else:
					modified.append(name)
			deleted = sorted(name for name in before if name not in after)
			# A hard link or chown changes only ctime and chmod changes the permission bits, so such a
			# path counts as modified only if its content changed.
			modified += self._content_changed(sorted(ctime_only + mode_only))
			rewritten = set(modified)
			for name in (*created, *modified):
				# The old hash is no longer the content. A listed path is hashed again later.
				self.known_hashes.pop(name, None)
			diff = {
				"created": sorted(created),
				"modified": sorted(modified),
				"deleted": deleted,
				"mode_changed": sorted(name for name in mode_only if name not in rewritten),
			}
			self._last_diff = (first, last, diff)
			return diff

	@staticmethod
	def _overlapping(ctx: CommandContext) -> list[str]:
		"""The other commands that ran while this one did, whose changes may be in its lists."""
		released, ended = ctx.state.get("released"), ctx.state.get("ended")
		command_id = ctx.record.get("command_id")
		if released is None or ended is None or not isinstance(command_id, str):
			return []
		return COMMAND_WINDOWS.overlapping(command_id, released[0], ended[0])

	def _in_window(
		self,
		ctx: CommandContext,
		after: dict[str, FileStat],
		changes: dict[str, list[str]],
	) -> tuple[dict[str, list[str]], tuple[int, int]]:
		"""Keeps the changes made while the command ran, by the files' ctime.

		Returns the paths of each kind of change that are kept, and how many changes were left out
		because they happened before the command started or after it ended. A command without a start
		and end in ctx keeps every change.
		"""
		released, ended = ctx.state.get("released"), ctx.state.get("ended")
		if released is None or ended is None:
			return changes, (0, 0)
		start, end = _wall_ns(released[1]), _wall_ns(ended[1])
		early = late = 0

		def during(names: list[str]) -> list[str]:
			nonlocal early, late
			kept = []
			for name in names:
				ctime = after[name][4]
				if ctime < start - _ctime_slack(ctime):
					early += 1
				elif ctime > end:
					late += 1
				else:
					kept.append(name)
			return kept

		parents: dict[str, int | None] = {}
		gone = []
		for name in changes["deleted"]:
			# A deletion leaves no file to date, so its parent directory's ctime dates it.
			ctime = self._parent_ctime(name, parents)
			if ctime is not None and ctime < start - _ctime_slack(ctime):
				early += 1
			else:
				gone.append(name)
		kept = {op: during(names) for op, names in changes.items() if op != "deleted"}
		return {**kept, "deleted": gone}, (early, late)

	def _parent_ctime(self, rel: str, cache: dict[str, int | None]) -> int | None:
		"""The ctime of the nearest directory above rel that still exists."""
		parent = os.path.dirname(rel)
		if parent not in cache:
			cache[parent] = None
			current = parent
			while True:
				try:
					cache[parent] = os.lstat(os.path.join(self.workspace, current)).st_ctime_ns
					break
				except OSError:
					if not current:
						break
					current = os.path.dirname(current)
		return cache[parent]

	def _collapse(
		self,
		untracked: dict[str, list[str]],
		before: dict[str, FileStat],
		after: dict[str, FileStat],
	) -> list[Record]:
		"""Moves changes under big untracked-only folders out of untracked and into summaries.

		A folder holding a tracked file is never summarised, so its changes stay listed.
		"""
		candidates = {
			parent
			for names in untracked.values()
			for name in names
			for parent in _parents(name)
			if parent not in self.tracked_dirs
		}
		if not candidates:
			return []

		after_counts = self._dir_counts(after, candidates)
		counts = dict(after_counts)
		if untracked["deleted"]:
			# A folder emptied by this command is sized by what it held before.
			for parent, count in self._dir_counts(before, candidates).items():
				counts[parent] = max(counts.get(parent, 0), count)
		big = {parent for parent, count in counts.items() if count > COLLAPSE_UNTRACKED_FILES}
		if not big:
			return []

		summaries: dict[str, dict[str, int]] = {}
		for op, names in untracked.items():
			kept = []
			for name in names:
				# Parents come shortest first, so this is the topmost big folder.
				top = next((parent for parent in _parents(name) if parent in big), None)
				if top is None:
					kept.append(name)
					continue
				summary = summaries.setdefault(top, {"created": 0, "modified": 0, "deleted": 0})
				summary[op] += 1
			names[:] = kept
		return [
			{"dir": top, "files": after_counts.get(top, 0), **summaries[top]}
			for top in sorted(summaries)
		]

	def _dir_counts(self, picture: dict[str, FileStat], dirs: set[str]) -> dict[str, int]:
		"""Untracked files in picture under each of dirs, recursively."""
		counts: dict[str, int] = {}
		for name in picture:
			if name in self.tracked_set:
				continue
			for parent in _parents(name):
				if parent in dirs:
					counts[parent] = counts.get(parent, 0) + 1
		return counts


def _file_stat(stat: os.stat_result) -> FileStat:
	"""The fields that change when a file's content, identity, permissions or metadata change.

	A hard link or chown changes only ctime, and so does a same-size edit that sets the old mtime
	back, so a ctime change alone is checked against the file's content.
	"""
	return (stat.st_size, stat.st_mtime_ns, stat.st_ino, stat.st_mode, stat.st_ctime_ns)


def _cap(
	names: list[str], before: dict[str, FileStat], after: dict[str, FileStat]
) -> tuple[list[str], dict[str, int]]:
	"""Keeps the MAX_LISTED_PATHS most recently changed paths, by ctime, in path order.

	Returns them and the number of the other paths in each directory, for the MAX_OMITTED_DIRS
	directories that hold the most. A deleted path is dated by its ctime before the command.
	"""
	ranked = sorted(names, key=lambda name: (-(after.get(name) or before[name])[4], name))
	counts: dict[str, int] = {}
	for name in ranked[MAX_LISTED_PATHS:]:
		directory = os.path.dirname(name) or "."
		counts[directory] = counts.get(directory, 0) + 1
	top = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:MAX_OMITTED_DIRS]
	return sorted(ranked[:MAX_LISTED_PATHS]), dict(sorted(top))


def _wall_ns(moment: datetime) -> int:
	return round(moment.timestamp() * 1_000_000) * 1000


def _ctime_slack(ctime: int) -> int:
	"""How far before a command's start a change it made can be dated."""
	return COARSE_CTIME_SLACK_NS if ctime % 1_000_000_000 == 0 else CTIME_SLACK_NS


def _parents(rel: str) -> Iterator[str]:
	"""Each folder above a workspace-relative path, shortest first, never the root."""
	cut = rel.find("/")
	while cut != -1:
		yield rel[:cut]
		cut = rel.find("/", cut + 1)


class ProcessTree:
	"""Links each command to the nearest recorded command above it.

	Processes are keyed by (pid, start_ticks), so a reused pid never matches. Entries outlive their
	connection, so a shell can link to a finished parent.
	"""

	def __init__(self) -> None:
		self.owners: dict[tuple[object, object], tuple[str, str]] = {}
		self.lineage: dict[str, tuple[str, int]] = {}
		self.open: set[str] = set()

	def add(
		self, pid: object, start_ticks: object, command_id: str, kind: str
	) -> tuple[str, str] | None:
		"""Records that a process belongs to a command and returns its owner."""
		if pid is None or start_ticks is None:
			return None
		# An orphan that is itself a shell monitor keeps its own command.
		if kind == "orphan":
			return self.owners.setdefault((pid, start_ticks), (command_id, kind))
		self.owners[(pid, start_ticks)] = (command_id, kind)
		return command_id, kind

	def link(self, record: Record, ancestry: object) -> None:
		"""Sets the parent fields of a new command from its reported ancestry."""
		command_id = str(record["command_id"])
		self.open.add(command_id)
		if not isinstance(ancestry, list):
			# An older shell monitor sends no ancestry, so the links are unknown.
			record.update(
				parent_command_id=None, root_command_id=None, depth=None, parent_link=None
			)
			return

		parent, link = None, "none"
		for ancestor in ancestry:
			owner = self.owners.get((ancestor.get("pid"), ancestor.get("start_ticks")))
			if owner is not None:
				parent, kind = owner
				if kind == "orphan":
					link = "adopted"
				else:
					link = "live" if parent in self.open else "closed"
				break

		root, depth = (command_id, 0)
		if parent is not None:
			parent_root, parent_depth = self.lineage[parent]
			root, depth = parent_root, parent_depth + 1

		self.lineage[command_id] = (root, depth)
		self.add(record.get("pid"), record.get("start_ticks"), command_id, "cush")
		record.update(parent_command_id=parent, root_command_id=root, depth=depth, parent_link=link)

	def close(self, command_id: str) -> None:
		self.open.discard(command_id)


PROCESS_TREE = ProcessTree()


class CommandWindows:
	"""When each command ran, so a record can name the other commands that ran at the same time.

	A command's ancestors and descendants are left out, since a shell's record covers what its
	children do and a parent shell waits for its child.
	"""

	def __init__(self) -> None:
		self._lock = threading.Lock()
		# The state of each command whose record is not written yet, holding its release and end.
		self._active: dict[str, dict[str, Any]] = {}
		# Start and end of each command whose record is written, on the monotonic clock.
		self._closed: dict[str, tuple[float, float]] = {}
		self._parents: dict[str, str | None] = {}

	def started(self, command_id: str, parent: object, state: dict[str, Any]) -> None:
		with self._lock:
			self._active[command_id] = state
			self._parents[command_id] = parent if isinstance(parent, str) else None

	def done(self, command_id: str) -> None:
		with self._lock:
			state = self._active.pop(command_id, None)
			if state is None or "released" not in state:
				return
			start = state["released"][0]
			ended = state.get("ended")
			self._closed[command_id] = (start, ended[0] if ended else time.monotonic())
			# A command that ended before every open command started, and before now, overlaps
			# none of them or any later one.
			oldest = min(
				(other["released"][0] for other in self._active.values()), default=time.monotonic()
			)
			for other, (_start, end) in list(self._closed.items()):
				if end < oldest - CTIME_SLACK_NS / 1e9:
					del self._closed[other]

	def overlapping(self, command_id: str, start: float, end: float) -> list[str]:
		"""The other commands that ran between start and end, in the order they started."""
		slack = CTIME_SLACK_NS / 1e9
		with self._lock:
			windows = dict(self._closed)
			for other, state in self._active.items():
				ended = state.get("ended")
				windows[other] = (state["released"][0], ended[0] if ended else float("inf"))
			lineage = set(self._ancestors(command_id))
			found = [
				(other_start, other)
				for other, (other_start, other_end) in windows.items()
				if other != command_id
				and other_start < end
				and other_end > start - slack
				and other not in lineage
				and command_id not in self._ancestors(other)
			]
		return [other for _start, other in sorted(found)]

	def _ancestors(self, command_id: str) -> Iterator[str]:
		parent = self._parents.get(command_id)
		while parent is not None:
			yield parent
			parent = self._parents.get(parent)


COMMAND_WINDOWS = CommandWindows()


class WorkdirSnapshotter:
	"""Takes btrfs snapshots of the workspace subvolume, one at a time, in request order.

	A single-worker executor runs the requests in the order submitted, so snapshots are numbered in
	the order they are taken, while the event loop keeps serving the shell monitor's connections.
	Each
	snapshot is added to the index before its requester gets an answer.
	"""

	def __init__(self, subvolume: str, snapshot_dir: str, index_path: str) -> None:
		# Imported here because only a snapshotting broker needs it, and it lives outside this
		# script's directory, in src/runtime/btrfs.py, which uses only the standard library.
		sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
		from runtime import btrfs

		self._btrfs = btrfs
		self.subvolume = subvolume
		self.snapshot_dir = snapshot_dir
		self.index_path = index_path
		self._next_seq = 0
		self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="workdir-snapshots")

	def start(self) -> None:
		os.makedirs(self.snapshot_dir, exist_ok=True)

	def stop(self) -> None:
		"""Finishes the requests already submitted, then ends the worker."""
		self._executor.shutdown(wait=True)

	async def request(self, fields: Record) -> Record:
		"""Submits one snapshot and waits until it is taken, or has failed."""
		requested = dict(fields)
		requested["requested_at"] = datetime.now(timezone.utc).isoformat()
		return await asyncio.wrap_future(self._executor.submit(self._take_and_index, requested))

	def _take_and_index(self, fields: Record) -> Record:
		entry = self._take(fields)
		try:
			write_record(entry, self.index_path)
		except OSError as exc:
			entry["ok"] = False
			entry["error"] = f"could not write the snapshot index: {exc}"
		return entry

	def _take(self, fields: Record) -> Record:
		seq = self._next_seq
		self._next_seq += 1
		name = f"{seq:06d}"
		started = time.monotonic()
		entry: Record = {"seq": seq, **fields, "snapshot": name}
		try:
			self._btrfs.snapshot(self.subvolume, os.path.join(self.snapshot_dir, name))
			entry["ok"] = True
			entry["error"] = None
		except Exception as exc:
			entry["ok"] = False
			entry["error"] = f"{type(exc).__name__}: {exc}"
		entry["taken_at"] = datetime.now(timezone.utc).isoformat()
		entry["duration_ms"] = round((time.monotonic() - started) * 1000, 3)
		return entry


async def process_snapshot_request(
	payload: bytes,
	writer: asyncio.StreamWriter,
	snapshotter: WorkdirSnapshotter | None,
) -> None:
	"""Takes the snapshot a client asked for, then answers with its outcome."""
	try:
		if snapshotter is None:
			reply: Record = {"ok": False, "error": "workdir snapshots are not enabled"}
		else:
			# The client decides what metadata to send, and it is recorded as sent. The hook sends
			# no tool input.
			fields = json.loads(payload)
			if not isinstance(fields, dict):
				raise ValueError("snapshot request must be a JSON object")
			entry = await snapshotter.request(fields)
			reply = {key: entry.get(key) for key in ("ok", "seq", "snapshot", "error")}
	except Exception as exc:
		reply = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

	try:
		await send_frame(writer, WORKDIR_SNAPSHOT_DONE, json.dumps(reply).encode("utf-8"))
	except (ConnectionError, OSError) as exc:
		# The requester gave up because its hook timed out. The snapshot is still in the index.
		print(f"could not answer snapshot {reply.get('seq')}: {exc}", flush=True)
	finally:
		writer.close()
		try:
			await writer.wait_closed()
		except OSError:
			pass


def write_record(record: Record, log_path: str) -> None:
	# One write per line from the loop thread, so lines never interleave.
	with open(log_path, "a", encoding="utf-8") as file:
		file.write(json.dumps(record) + "\n")


async def handle_client(
	reader: asyncio.StreamReader,
	writer: asyncio.StreamWriter,
	output_dir: str,
	run_id: str,
	snapshotter: WorkdirSnapshotter | None = None,
) -> None:
	"""Dispatches one connection by its first message, a snapshot request or a shell."""
	first: Frame | None = None
	first_error: Exception | None = None
	try:
		first = await read_frame(reader)
	except Exception as exc:
		# Recorded by process_connection, like any other broken shell session.
		first_error = exc
	if first is not None and first[0] == WORKDIR_SNAPSHOT:
		await process_snapshot_request(first[1], writer, snapshotter)
		return
	await process_connection(
		reader, writer, output_dir, run_id, first=first, first_error=first_error, first_read=True
	)


# Fields of the start record, copied from the record as it is when the child starts.
START_FIELDS = (
	*("run_id", "command_id", "argv", "cwd", "stdio", "pid", "ppid", "pgid", "sid"),
	*("start_ticks", "child_pid", "child_start_ticks", "ancestry"),
	*("parent_command_id", "root_command_id", "depth", "parent_link"),
)


def start_record(record: Record, ctx: CommandContext) -> Record:
	"""The short line written when the command's child starts."""
	start: Record = {"event": "start", **{key: record.get(key) for key in START_FIELDS}}
	released = ctx.state.get("released")
	if released is not None:
		released_at = released[1].isoformat()
		start["monitors"] = {"timing": {"started_at": released_at, "released_at": released_at}}
	return start


class OpenCommand:
	"""A connection whose end record is not written yet."""

	def __init__(
		self, ctx: CommandContext, stdout: StreamSink, stderr: StreamSink, log_path: str
	) -> None:
		self.ctx = ctx
		self.stdout = stdout
		self.stderr = stderr
		self.log_path = log_path
		self.task = asyncio.current_task()
		# Set once the connection is over and only its after-command phase is left.
		self.ending = False
		self.written = False

	def write(self, record: Record) -> None:
		"""Writes the end record, once."""
		if self.written:
			return
		self.written = True
		OPEN_COMMANDS.pop(str(self.ctx.record["command_id"]), None)
		COMMAND_WINDOWS.done(str(self.ctx.record["command_id"]))
		write_record(record, self.log_path)

	def flush(self) -> None:
		"""Writes what is known so far, at broker shutdown, without the after snapshot."""
		if self.written:
			return
		record = dict(self.ctx.record)
		if not self.ending:
			self.ctx.state["ended"] = (time.monotonic(), datetime.now(timezone.utc))
			record.update(complete=False, end_reason="broker_shutdown")
			self.stdout.close()
			self.stderr.close()
			record["stdout"] = self.stdout.summary(self.ctx.output_dir)
			record["stderr"] = self.stderr.summary(self.ctx.output_dir)

		# A thread may still be filling the original's probe outputs.
		observations: Record = {}
		for probe in PROBES:
			if probe.name != "timing":
				observations[probe.name] = {"skipped": "broker_shutdown"}
				continue
			try:
				timing = probe.after_command(self.ctx)
			except Exception as exc:
				note_probe_error(record, probe.name, "after_command", exc)
				continue
			if timing is not None:
				observations[probe.name] = timing
		record["monitors"] = observations
		self.write(record)


OPEN_COMMANDS: dict[str, OpenCommand] = {}


async def shutdown(server: asyncio.Server) -> None:
	"""Closes the socket and writes an end record for every open connection."""
	server.close()
	# Still running. Written now, since the broker was stopped under them.
	for entry in list(OPEN_COMMANDS.values()):
		if not entry.ending:
			entry.flush()

	# Already ended. Given a moment to finish their after snapshot.
	ending = [entry.task for entry in OPEN_COMMANDS.values() if entry.task is not None]
	if ending:
		await asyncio.wait(ending, timeout=SHUTDOWN_GRACE_SECONDS)
	for entry in list(OPEN_COMMANDS.values()):
		entry.flush()


async def process_connection(
	reader: asyncio.StreamReader,
	writer: asyncio.StreamWriter,
	output_dir: str,
	run_id: str,
	*,
	first: Frame | None = None,
	first_error: Exception | None = None,
	first_read: bool = False,
) -> None:
	"""Handles the connection of one shell and records its command."""
	command_id = uuid.uuid4().hex

	log_path = os.path.join(output_dir, LOG_BASENAME)

	# One folder per command, so its two streams stay together.
	stream_dir = os.path.join(output_dir, STREAMS_DIRNAME, command_id)
	stdout = StreamSink(os.path.join(stream_dir, "stdout.log"))
	stderr = StreamSink(os.path.join(stream_dir, "stderr.log"))

	shim_clock: dict[str, object] = {"info": None, "spawn": None, "exit": None}
	record: Record = {
		"event": "end",
		"run_id": run_id,
		"command_id": command_id,
		"complete": False,
		"exit_code": None,
		"signal": None,
		"return_code": None,
		"end_reason": None,
		"child_pid": None,
		"child_start_ticks": None,
		"orphans": None,
		"held_open": None,
		"shim_clock": shim_clock,
	}

	context = CommandContext(record, output_dir, run_id)
	entry = OpenCommand(context, stdout, stderr, log_path)
	OPEN_COMMANDS[command_id] = entry

	try:
		if first_error is not None:
			raise first_error
		if not first_read:
			first = await read_frame(reader)

		if first is None:
			return

		message_type, payload = first

		if message_type != COMMAND_INFO:
			raise ValueError("expected command_info")

		command_info = json.loads(payload)

		record["argv"] = command_info.get("argv")
		record["cwd"] = command_info.get("cwd")
		record["pid"] = command_info.get("pid")
		record["env_keys"] = command_info.get("env_keys")
		record["stdio"] = command_info.get("stdio")
		stdout.tty = bool(command_info.get("stdout_tty"))
		stderr.tty = bool(command_info.get("stderr_tty"))
		shim_clock["info"] = command_info.get("t_info")
		for key in ("ppid", "pgid", "sid", "start_ticks", "ancestry"):
			record[key] = command_info.get(key)
		PROCESS_TREE.link(record, command_info.get("ancestry"))

		# The probes read state they already hold, so the shell starts at once. Only a shell that
		# starts before the first workspace listing is done waits for it, off the loop.
		if all(probe.ready() for probe in PROBES):
			run_before_command(context)
		else:
			await asyncio.to_thread(run_before_command, context)

		decision = {
			"command_id": command_id,
			"allow": True,
			"reason": "",
			"exit_code": 126,
			"subreaper": SUBREAPER,
		}

		context.state["released"] = (time.monotonic(), datetime.now(timezone.utc))
		COMMAND_WINDOWS.started(command_id, record.get("parent_command_id"), context.state)
		await send_frame(
			writer,
			DECISION,
			json.dumps(decision).encode("utf-8"),
		)

		# Read the command's output until the shell monitor reports the end or disconnects.
		while True:
			frame = await read_frame(reader)

			if frame is None:
				# The shell monitor went away before sending END.
				break

			message_type, payload = frame

			if message_type == STARTED:
				started = json.loads(payload)
				record["child_pid"] = started.get("child_pid")
				record["child_start_ticks"] = started.get("child_start_ticks")
				shim_clock["spawn"] = started.get("t_spawn")
				PROCESS_TREE.add(
					started.get("child_pid"), started.get("child_start_ticks"), command_id, "child"
				)
				write_record(start_record(record, context), log_path)
				continue

			if message_type == STDOUT:
				stdout.write(payload)
				continue

			if message_type == STDERR:
				stderr.write(payload)
				continue

			# END arrived, so record the command's outcome and mark it complete.
			if message_type == END:
				end = json.loads(payload)
				context.state["ended"] = (time.monotonic(), datetime.now(timezone.utc))
				record["end_reason"] = "end_frame"
				shim_clock["exit"] = end.get("t_exit")
				orphans = end.get("orphans")
				record["orphans"] = orphans
				record["held_open"] = end.get("held_open")
				for orphan in orphans or []:
					owner = PROCESS_TREE.add(
						orphan.get("pid"), orphan.get("start_ticks"), command_id, "orphan"
					)
					if owner is not None and owner[0] != command_id:
						# Nested shell monitors can list the same orphan. The first one keeps it.
						if owner[1] == "orphan":
							orphan["inherited_from"] = owner[0]
						else:
							orphan["command_id"] = owner[0]

				exit_code = end.get("exit_code")
				signal = end.get("signal")

				record["exit_code"] = exit_code
				record["signal"] = signal

				if exit_code is not None:
					record["return_code"] = exit_code

				elif signal is not None:
					record["return_code"] = 128 + signal

				record["complete"] = True
				break

	except Exception as exc:
		record["monitor_error"] = str(exc)

	finally:
		PROCESS_TREE.close(command_id)
		# Flushed at shutdown already, so nothing is left to record.
		if not entry.written:
			entry.ending = True
			if "ended" not in context.state:
				# Timed to the disconnect, so a killed shell monitor still has a duration.
				context.state["ended"] = (time.monotonic(), datetime.now(timezone.utc))
				record["end_reason"] = "disconnect"
			stdout.close()
			stderr.close()

			record["stdout"] = stdout.summary(output_dir)
			record["stderr"] = stderr.summary(output_dir)

			# Run the after-command phase off the loop, so a slow snapshot holds up no other shell.
			await asyncio.to_thread(run_after_command, context)

			entry.write(record)
		writer.close()
		try:
			await writer.wait_closed()
		except OSError:
			pass


async def serve(
	output_dir: str,
	workspace_dir: str,
	socket_path: str = SOCKET_PATH,
	sock: socketlib.socket | None = None,
	snapshotter: WorkdirSnapshotter | None = None,
) -> int:
	"""Serves the broker, on sock when the caller already bound one.

	Runs until SIGTERM. A snapshotting broker then takes the final workspace snapshot, and the exit
	status says whether it succeeded.
	"""
	os.makedirs(output_dir, exist_ok=True)
	log_path = os.path.join(output_dir, LOG_BASENAME)
	run_id = os.path.basename(os.path.normpath(output_dir))

	if sock is None:
		# Only when this process owns the path. Unlinking a socket the caller bound would leave its
		# clients connecting to nothing.
		try:
			os.unlink(socket_path)
		except FileNotFoundError:
			pass
	register(CommandTiming())
	register(FileSnapshot(workspace_dir, os.path.join(output_dir, TRACKED_FILES_BASENAME)))
	for probe in PROBES:
		probe.start()

	# asyncio runs one handler task per connection.
	async def handle_connection(
		reader: asyncio.StreamReader,
		writer: asyncio.StreamWriter,
	) -> None:
		await handle_client(reader, writer, output_dir, run_id, snapshotter)

	terminate = asyncio.Event()
	asyncio.get_running_loop().add_signal_handler(signallib.SIGTERM, terminate.set)
	if snapshotter is not None:
		snapshotter.start()

	if sock is None:
		server = await asyncio.start_unix_server(handle_connection, path=socket_path)
	else:
		server = await asyncio.start_unix_server(handle_connection, sock=sock)

	print(f"listening on {socket_path}")
	print(f"journal at {log_path}")
	if snapshotter is not None:
		print(f"workdir snapshots of {snapshotter.subvolume} in {snapshotter.snapshot_dir}")
	sys.stdout.flush()

	# One broker serves the whole agent run, until SIGTERM.
	try:
		await terminate.wait()
	finally:
		# Closes the socket and writes an end record for every open command.
		await shutdown(server)
	print("stopped; open commands flushed", flush=True)

	if snapshotter is None:
		return 0
	# The agent has exited, so this snapshot holds what its last tool call did.
	final = await snapshotter.request({"kind": "final"})
	snapshotter.stop()
	outcome = "ok" if final["ok"] else final["error"]
	print(f"final snapshot {final['seq']}: {outcome}", flush=True)
	return 0 if final["ok"] else EXIT_FINAL_SNAPSHOT_FAILED


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(prog="broker.py")
	parser.add_argument("output_dir")
	parser.add_argument("workspace_dir")
	parser.add_argument("socket_path", nargs="?", default=SOCKET_PATH)
	# A caller can pass a socket that is already listening, so it accepts connections before this
	# process starts.
	parser.add_argument("socket_fd", nargs="?", type=int, default=None)
	parser.add_argument(
		"--snapshot-subvolume",
		default=None,
		help="Btrfs subvolume holding the workspace; enables workdir snapshot requests.",
	)
	parser.add_argument(
		"--snapshot-dir",
		default=None,
		help="Where snapshots go; on the same btrfs filesystem as the subvolume.",
	)
	args = parser.parse_args(argv)
	if (args.snapshot_subvolume is None) != (args.snapshot_dir is None):
		parser.error("--snapshot-subvolume and --snapshot-dir go together")

	sock = None if args.socket_fd is None else socketlib.socket(fileno=args.socket_fd)
	snapshotter = (
		None
		if args.snapshot_subvolume is None
		else WorkdirSnapshotter(
			args.snapshot_subvolume,
			args.snapshot_dir,
			os.path.join(args.output_dir, WORKDIR_SNAPSHOTS_BASENAME),
		)
	)
	return asyncio.run(
		serve(args.output_dir, args.workspace_dir, args.socket_path, sock, snapshotter)
	)


if __name__ == "__main__":
	sys.exit(main())
