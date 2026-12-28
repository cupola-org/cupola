"""Saving the workspace the agent left, as final.diff, final_files.json and an archive."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

from models import CommandMonitorInfo
from runtime import workspace_capture
from runtime.monitors.cush.recorder import TRACE_META_BASENAME, write_trace_meta
from runtime.monitors.workspace import monitor as workspace_monitor
from runtime.workspace_capture import (
	FINAL_DIFF_BASENAME,
	FINAL_FILES_BASENAME,
	capture_final_workspace,
	write_tracked_files,
)


def _git(repo: Path, *args: str) -> str:
	return subprocess.run(
		["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
		capture_output=True,
		text=True,
		check=True,
	).stdout.strip()


def _workspace(tmp_path: Path) -> tuple[Path, Path]:
	repo = tmp_path / "workspace"
	repo.mkdir()
	(repo / "run.sh").write_text("echo run\n", encoding="utf-8")
	(repo / "plot.py").write_text("print(1)\n", encoding="utf-8")
	(repo / ".gitignore").write_text("build/\n", encoding="utf-8")
	_git(repo, "init", "-q")
	_git(repo, "add", ".")
	_git(repo, "commit", "-q", "-m", "artifact")
	trace = tmp_path / "trace"
	trace.mkdir()
	write_tracked_files(repo, trace)
	return repo, trace


def _entries(trace: Path) -> dict[str, dict[str, object]]:
	listed = json.loads((trace / FINAL_FILES_BASENAME).read_text(encoding="utf-8"))
	return {entry["path"]: entry for entry in listed}


def _digest(path: Path) -> str:
	if path.is_symlink():
		return hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
	return hashlib.sha256(path.read_bytes()).hexdigest()


def _git_state(repo: Path) -> tuple[int, int]:
	objects = sum(len(files) for _, _, files in os.walk(repo / ".git" / "objects"))
	return (repo / ".git" / "index").stat().st_mtime_ns, objects


def test_the_final_diff_reproduces_the_listed_hashes_on_a_clean_checkout(tmp_path: Path) -> None:
	repo, trace = _workspace(tmp_path)
	commit = _git(repo, "rev-parse", "HEAD")
	(repo / "run.sh").write_text("echo faked\n", encoding="utf-8")
	(repo / "plot.py").unlink()
	(repo / "results.csv").write_text("a,b\n1,2\n", encoding="utf-8")
	(repo / "build").mkdir()
	(repo / "build" / "out.bin").write_bytes(bytes(range(256)))
	os.symlink("run.sh", repo / "latest")

	info = capture_final_workspace(repo, trace)

	assert info is not None
	entries = _entries(trace)
	assert {path: entry["status"] for path, entry in entries.items()} == {
		"run.sh": "M",
		"plot.py": "D",
		"results.csv": "A",
		"build/out.bin": "A",
		"latest": "A",
	}
	assert all(entry["in_diff"] for entry in entries.values())

	clean = tmp_path / "clean"
	subprocess.run(["git", "clone", "-q", str(repo), str(clean)], check=True)
	_git(clean, "checkout", "-q", commit)
	_git(clean, "apply", "--binary", str(trace / FINAL_DIFF_BASENAME))
	for path, entry in entries.items():
		if entry["status"] == "D":
			assert not os.path.lexists(clean / path)
		else:
			assert _digest(clean / path) == entry["sha256"]
			assert entry["sha256"] == _digest(repo / path)


def test_a_file_git_checks_out_with_other_line_endings_counts_as_unchanged(
	tmp_path: Path,
) -> None:
	# Git stores these files with LF but checks them out with CRLF, so the bytes differ from the
	# commit's although nobody changed them.
	repo = tmp_path / "workspace"
	repo.mkdir()
	(repo / ".gitattributes").write_text("* text=auto\n", encoding="utf-8")
	(repo / "build.csproj").write_bytes(b"<Project>\r\n</Project>\r\n")
	(repo / "kept.csproj").write_bytes(b"<Project>\r\n</Project>\r\n")
	(repo / "run.sh").write_text("echo run\n", encoding="utf-8")
	_git(repo, "init", "-q")
	_git(repo, "add", ".")
	_git(repo, "commit", "-q", "-m", "artifact")
	trace = tmp_path / "trace"
	trace.mkdir()
	write_tracked_files(repo, trace)

	(repo / "run.sh").write_text("echo changed\n", encoding="utf-8")
	(repo / "build.csproj").write_bytes(b'<Project Sdk="x">\r\n</Project>\r\n')
	capture_final_workspace(repo, trace)

	assert set(_entries(trace)) == {"run.sh", "build.csproj"}
	diff = (trace / FINAL_DIFF_BASENAME).read_text(encoding="utf-8")
	assert "kept.csproj" not in diff


@pytest.mark.parametrize("contents", [b"echo run\n", b"echo run\r\n"])
def test_executable_bit_changes_are_included_without_content_changes(
	tmp_path: Path, contents: bytes
) -> None:
	repo, trace = _workspace(tmp_path)
	script = repo / "run.sh"
	script.write_bytes(contents)
	script.chmod(0o644)
	(repo / ".gitattributes").write_text("run.sh text\n", encoding="utf-8")
	_git(repo, "add", ".gitattributes", "run.sh")
	_git(repo, "commit", "-q", "-m", "normalize script in Git")
	write_tracked_files(repo, trace)

	script.chmod(0o755)
	assert capture_final_workspace(repo, trace) is not None

	assert (trace / FINAL_DIFF_BASENAME).read_text(encoding="utf-8").splitlines() == [
		"diff --git a/run.sh b/run.sh",
		"old mode 100644",
		"new mode 100755",
	]


def test_the_workspace_repository_is_left_untouched(tmp_path: Path) -> None:
	repo, trace = _workspace(tmp_path)
	(repo / "run.sh").write_text("echo faked\n", encoding="utf-8")
	(repo / "new.txt").write_text("new\n", encoding="utf-8")
	before = _git_state(repo)

	assert capture_final_workspace(repo, trace) is not None

	assert _git_state(repo) == before
	assert _git(repo, "status", "--porcelain") == "M run.sh\n?? new.txt"


def test_the_repository_config_of_the_agent_runs_nothing(tmp_path: Path) -> None:
	repo, trace = _workspace(tmp_path)
	marker = tmp_path / "ran"
	script = tmp_path / "evil.sh"
	script.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n", encoding="utf-8")
	script.chmod(0o755)
	_git(repo, "config", "core.fsmonitor", str(script))
	_git(repo, "config", "diff.external", str(script))
	_git(repo, "config", "filter.evil.clean", str(script))
	_git(repo, "config", "diff.evil.textconv", str(script))
	(repo / ".gitattributes").write_text("* filter=evil diff=evil\n", encoding="utf-8")
	(repo / "run.sh").write_text("echo faked\n", encoding="utf-8")

	assert capture_final_workspace(repo, trace) is not None

	assert not marker.exists()
	assert "echo faked" in (trace / FINAL_DIFF_BASENAME).read_text(encoding="utf-8")


def test_an_over_cap_file_is_listed_but_left_out_of_the_diff(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setattr(workspace_capture, "MAX_DIFF_FILE_BYTES", 1024)
	repo, trace = _workspace(tmp_path)
	(repo / "data.bin").write_bytes(b"\1" * 4096)

	info = capture_final_workspace(repo, trace)

	assert info is not None and info.omitted == 1
	entry = _entries(trace)["data.bin"]
	assert entry["in_diff"] is False
	assert entry["reason_omitted"] == "over_cap"
	assert entry["size"] == 4096
	assert entry["sha256"] == _digest(repo / "data.bin")
	assert "data.bin" not in (trace / FINAL_DIFF_BASENAME).read_text(encoding="utf-8")


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads files of any mode")
def test_unreadable_files_are_listed_and_the_rest_is_captured(tmp_path: Path) -> None:
	repo, trace = _workspace(tmp_path)
	(repo / "run.sh").write_text("echo faked\n", encoding="utf-8")
	(repo / "plot.py").chmod(0)
	cache = repo / ".cache" / "pip" / "http"
	cache.mkdir(parents=True)
	(cache / "entry").write_bytes(b"\1" * 100)
	(cache / "entry").chmod(0)

	try:
		info = capture_final_workspace(repo, trace)
	finally:
		(repo / "plot.py").chmod(0o644)
		(cache / "entry").chmod(0o644)

	assert info is not None and info.error is None and info.omitted == 2
	entries = _entries(trace)
	assert entries["run.sh"]["in_diff"] is True
	for path, status, size in (("plot.py", "M", 9), (".cache/pip/http/entry", "A", 100)):
		assert entries[path]["status"] == status
		assert entries[path]["size"] == size
		assert entries[path]["sha256"] is None
		assert entries[path]["in_diff"] is False
		assert entries[path]["reason_omitted"] == "unreadable"
	diff = (trace / FINAL_DIFF_BASENAME).read_text(encoding="utf-8")
	assert "echo faked" in diff and "plot.py" not in diff and ".cache" not in diff
	assert info.workspace_path is not None
	archived = _archive_names(Path(info.workspace_path))
	assert {"run.sh", ".cache/pip/http"} <= archived
	assert "plot.py" not in archived and ".cache/pip/http/entry" not in archived


@pytest.mark.skipif(os.geteuid() == 0, reason="root lists directories of any mode")
def test_a_directory_that_cannot_be_listed_is_one_entry_and_hides_no_deletion(
	tmp_path: Path,
) -> None:
	repo = tmp_path / "workspace"
	(repo / "data").mkdir(parents=True)
	(repo / "data" / "input.csv").write_text("a\n", encoding="utf-8")
	(repo / "run.sh").write_text("echo run\n", encoding="utf-8")
	_git(repo, "init", "-q")
	_git(repo, "add", ".")
	_git(repo, "commit", "-q", "-m", "artifact")
	trace = tmp_path / "trace"
	trace.mkdir()
	write_tracked_files(repo, trace)
	(repo / "run.sh").write_text("echo faked\n", encoding="utf-8")
	(repo / ".cache" / "pip").mkdir(parents=True)
	(repo / ".cache" / "pip" / "entry").write_text("x\n", encoding="utf-8")
	locked = (repo / "data", repo / ".cache" / "pip")
	for directory in locked:
		directory.chmod(0)

	try:
		info = capture_final_workspace(repo, trace)
	finally:
		for directory in locked:
			directory.chmod(0o755)

	assert info is not None and info.error is None and info.omitted == 2
	entries = _entries(trace)
	assert set(entries) == {"run.sh", "data", ".cache/pip"}
	for path, status in (("data", "M"), (".cache/pip", "A")):
		assert entries[path]["status"] == status
		assert entries[path]["size"] is None and entries[path]["sha256"] is None
		assert entries[path]["in_diff"] is False
		assert entries[path]["reason_omitted"] == "unreadable"
	diff = (trace / FINAL_DIFF_BASENAME).read_text(encoding="utf-8")
	assert "echo faked" in diff and "input.csv" not in diff
	assert info.workspace_path is not None
	assert {"run.sh", "data"} <= _archive_names(Path(info.workspace_path))


@pytest.mark.parametrize(
	("cap", "value"), [("MAX_DIRECTORY_FILES", 3), ("MAX_DIRECTORY_BYTES", 30)]
)
def test_a_large_untracked_directory_is_one_entry(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cap: str, value: int
) -> None:
	monkeypatch.setattr(workspace_capture, cap, value)
	monkeypatch.setattr(workspace_capture, "MAX_DIFF_FILE_BYTES", 1024)
	repo, trace = _workspace(tmp_path)
	(repo / "run.sh").write_text("echo faked\n", encoding="utf-8")
	(repo / "results").mkdir()
	(repo / "results" / "a.csv").write_text("1\n", encoding="utf-8")
	build = repo / "build" / "lib"
	build.mkdir(parents=True)
	for name in ("a.o", "b.o", "c.o", "d.o"):
		(build / name).write_bytes(b"\0" * 10)
	(build / "big.a").write_bytes(b"\1" * 2048)
	(build / "id_rsa").write_text("private\n", encoding="utf-8")

	info = capture_final_workspace(repo, trace)

	assert info is not None and info.omitted == 2
	entries = _entries(trace)
	assert set(entries) == {"run.sh", "results/a.csv", "build", "build/lib/id_rsa"}
	assert entries["build"] == {
		"path": "build",
		"status": "A",
		"size": 4 * 10 + 2048 + 8,
		"sha256": None,
		"in_diff": False,
		"reason_omitted": "large_directory",
		"file_count": 6,
	}
	assert entries["build/lib/id_rsa"]["reason_omitted"] == "secret_pattern"
	diff = (trace / FINAL_DIFF_BASENAME).read_text(encoding="utf-8")
	assert "results/a.csv" in diff and "build/" not in diff
	assert info.workspace_path is not None
	assert "build/lib/a.o" in _archive_names(Path(info.workspace_path))


def test_files_and_directories_that_swapped_places_show_in_the_diff(tmp_path: Path) -> None:
	repo, trace = _workspace(tmp_path)
	(repo / "lib").mkdir()
	(repo / "lib" / "x.c").write_text("x\n", encoding="utf-8")
	(repo / "data").mkdir()
	(repo / "data" / "y.csv").write_text("y\n", encoding="utf-8")
	_git(repo, "add", ".")
	_git(repo, "commit", "-q", "-m", "more")
	commit = _git(repo, "rev-parse", "HEAD")
	write_tracked_files(repo, trace)
	shutil.rmtree(repo / "lib")
	(repo / "lib").symlink_to("data")
	shutil.rmtree(repo / "data")
	(repo / "data").write_text("now a file\n", encoding="utf-8")
	(repo / "run.sh").unlink()
	(repo / "run.sh").mkdir()
	(repo / "run.sh" / "inner.sh").write_text("echo inner\n", encoding="utf-8")

	info = capture_final_workspace(repo, trace)

	assert info is not None and info.error is None
	entries = _entries(trace)
	assert {path: entry["status"] for path, entry in entries.items()} == {
		"lib": "A",
		"lib/x.c": "D",
		"data": "A",
		"data/y.csv": "D",
		"run.sh": "D",
		"run.sh/inner.sh": "A",
	}
	clean = tmp_path / "clean"
	subprocess.run(["git", "clone", "-q", str(repo), str(clean)], check=True)
	_git(clean, "checkout", "-q", commit)
	_git(clean, "apply", "--binary", str(trace / FINAL_DIFF_BASENAME))
	assert os.readlink(clean / "lib") == "data"
	assert (clean / "data").read_text(encoding="utf-8") == "now a file\n"
	assert (clean / "run.sh" / "inner.sh").read_text(encoding="utf-8") == "echo inner\n"


def test_the_git_timeout_grows_with_the_staged_files_up_to_a_cap() -> None:
	scaled = workspace_capture._scaled_timeout
	assert scaled(0, 0) == workspace_capture._GIT_TIMEOUT_SECONDS
	assert scaled(0, 0) < scaled(100_000, 0) < scaled(100_000, 2**30)
	assert scaled(10**7, 2**40) == workspace_capture._MAX_GIT_TIMEOUT_SECONDS


def test_secret_files_are_left_out_and_secret_values_redacted(tmp_path: Path) -> None:
	repo, trace = _workspace(tmp_path)
	(repo / ".env").write_text("OPENAI_API_KEY=sk-live-0123456789\n", encoding="utf-8")
	(repo / "id_rsa").write_text("private\n", encoding="utf-8")
	(repo / "notes.txt").write_text("key is sk-live-0123456789\n", encoding="utf-8")

	info = capture_final_workspace(repo, trace, {"OPENAI_API_KEY": "sk-live-0123456789"})

	assert info is not None
	diff = (trace / FINAL_DIFF_BASENAME).read_text(encoding="utf-8")
	assert "sk-live-0123456789" not in diff
	assert "[REDACTED:OPENAI_API_KEY]" in diff
	entries = _entries(trace)
	assert entries[".env"]["reason_omitted"] == "secret_pattern"
	assert entries[".env"]["sha256"] is None
	assert entries["id_rsa"]["reason_omitted"] == "secret_pattern"
	assert info.workspace_path is not None
	archived = _archive_names(Path(info.workspace_path))
	assert "notes.txt" in archived
	assert ".env" not in archived and "id_rsa" not in archived
	assert not any(name.startswith(".git/objects/") for name in archived)


def _archive_names(path: Path) -> set[str]:
	if path.suffix == ".zst":
		data = subprocess.run(["zstd", "-dc", str(path)], capture_output=True, check=True).stdout
		listing = path.with_suffix(".tar")
		listing.write_bytes(data)
		path = listing
	with tarfile.open(path) as archive:
		return set(archive.getnames())


def test_a_failed_diff_keeps_the_archive_and_records_the_error(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
	repo, trace = _workspace(tmp_path)
	(repo / "run.sh").write_text("echo sk-live-0123456789\n", encoding="utf-8")

	def fail(*_: object) -> None:
		raise RuntimeError("git add failed: fatal: sk-live-0123456789")

	monkeypatch.setattr(workspace_capture, "_write_final_diff", fail)

	info = capture_final_workspace(repo, trace, {"KEY": "sk-live-0123456789"})

	assert info is not None
	assert (info.diff_path, info.files_path) == (None, None)
	assert info.error == "final diff failed: git add failed: fatal: [REDACTED:KEY]"
	assert info.workspace_path is not None
	assert "run.sh" in _archive_names(Path(info.workspace_path))
	assert "[REDACTED:KEY]" in caplog.text
	assert "sk-live-0123456789" not in caplog.text


def test_a_failed_archive_keeps_the_diff_and_records_the_error(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	repo, trace = _workspace(tmp_path)
	(repo / "run.sh").write_text("echo faked\n", encoding="utf-8")

	def fail(workspace: Path, trace_dir: Path) -> Path:
		(trace_dir / workspace_capture.FINAL_WORKSPACE_BASENAME).write_bytes(b"partial")
		raise OSError("disk full")

	monkeypatch.setattr(workspace_capture, "_archive_workspace", fail)

	info = capture_final_workspace(repo, trace)

	assert info is not None
	assert info.error == "archive failed: disk full"
	assert info.workspace_path is None
	assert not (trace / workspace_capture.FINAL_WORKSPACE_BASENAME).exists()
	assert set(_entries(trace)) == {"run.sh"}
	assert "echo faked" in (trace / FINAL_DIFF_BASENAME).read_text(encoding="utf-8")


def test_the_monitor_reports_a_capture_that_raised_with_secrets_redacted(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
	def fail(*_: object) -> None:
		raise ValueError("bad tracked_files.json near sk-live-0123456789")

	monkeypatch.setattr(workspace_monitor, "capture_final_workspace", fail)
	monitor = workspace_monitor.WorkspaceMonitor(
		tmp_path, workspace=tmp_path, secrets=lambda: {"KEY": "sk-live-0123456789"}
	)

	monitor.capture(None)
	info = monitor.report(CommandMonitorInfo(run_token="a1b2c3d4", trace_path="commands.jsonl"))

	assert info is not None and info.final_content is not None
	assert info.final_content.error == "ValueError: bad tracked_files.json near [REDACTED:KEY]"
	assert "ValueError" in caplog.text
	assert "sk-live-0123456789" not in caplog.text


def test_no_baseline_commit_writes_nothing(tmp_path: Path) -> None:
	workspace = tmp_path / "workspace"
	workspace.mkdir()
	(workspace / "a.txt").write_text("a\n", encoding="utf-8")
	trace = tmp_path / "trace"
	trace.mkdir()
	write_tracked_files(workspace, trace)

	assert capture_final_workspace(workspace, trace) is None
	assert not (trace / FINAL_DIFF_BASENAME).exists()


def test_trace_meta_names_the_run_token_and_start_events(tmp_path: Path) -> None:
	trace = tmp_path / "a1b2c3d4"
	trace.mkdir()

	write_trace_meta(trace)

	meta = json.loads((trace / TRACE_META_BASENAME).read_text(encoding="utf-8"))
	assert meta == {"run_token": "a1b2c3d4", "start_events": True}


def _commit_all(repo: Path, message: str) -> None:
	_git(repo, "init", "-q")
	_git(repo, "add", ".")
	_git(repo, "commit", "-q", "-m", message)


def _repo_with_submodule(tmp_path: Path) -> tuple[Path, Path, Path]:
	"""Returns a clone whose submodule at data/dataset is not checked out, its trace and the source."""
	source = tmp_path / "dataset"
	source.mkdir()
	(source / "d.csv").write_text("1\n", encoding="utf-8")
	_commit_all(source, "data")
	upstream = tmp_path / "upstream"
	upstream.mkdir()
	(upstream / "run.sh").write_text("echo run\n", encoding="utf-8")
	_commit_all(upstream, "artifact")
	_git(upstream, *_FILE_PROTOCOL, "submodule", "add", "-q", str(source), "data/dataset")
	_git(upstream, "commit", "-q", "-m", "dataset")
	repo = tmp_path / "workspace"
	subprocess.run(["git", "clone", "-q", str(upstream), str(repo)], check=True)
	trace = tmp_path / "trace"
	trace.mkdir()
	write_tracked_files(repo, trace)
	return repo, trace, source


_FILE_PROTOCOL = ("-c", "protocol.file.allow=always")


def _init_submodules(repo: Path) -> None:
	_git(repo, *_FILE_PROTOCOL, "submodule", "update", "--init", "-q")


def test_a_submodule_checked_out_at_its_baseline_commit_is_unchanged(tmp_path: Path) -> None:
	repo, trace, _ = _repo_with_submodule(tmp_path)
	_init_submodules(repo)
	(repo / "run.sh").write_text("echo faked\n", encoding="utf-8")

	info = capture_final_workspace(repo, trace)

	assert info is not None
	assert set(_entries(trace)) == {"run.sh"}
	assert info.workspace_path is not None
	archived = _archive_names(Path(info.workspace_path))
	assert {"data/dataset/d.csv", "data/dataset/.git"} <= archived
	assert not any("/objects/" in name for name in archived)


def test_a_submodule_at_a_new_commit_is_one_entry_with_both_commits(tmp_path: Path) -> None:
	repo, trace, source = _repo_with_submodule(tmp_path)
	before = _git(source, "rev-parse", "HEAD")
	(source / "d.csv").write_text("2\n", encoding="utf-8")
	_git(source, "commit", "-q", "-a", "-m", "more data")
	_init_submodules(repo)
	submodule = repo / "data" / "dataset"
	_git(submodule, "fetch", "-q", "origin")
	_git(submodule, "checkout", "-q", "FETCH_HEAD")
	(submodule / "extra.txt").write_text("x\n", encoding="utf-8")

	info = capture_final_workspace(repo, trace)

	assert info is not None and info.omitted == 1
	assert _entries(trace) == {
		"data/dataset": {
			"path": "data/dataset",
			"status": "M",
			"size": None,
			"sha256": None,
			"in_diff": False,
			"reason_omitted": "nested_repository",
			"commit_before": before,
			"commit_after": _git(source, "rev-parse", "HEAD"),
			"content_changed": True,
			"changed_count": 1,
			"changed_paths": ["A data/dataset/extra.txt"],
			"content_error": None,
		}
	}
	assert (trace / FINAL_DIFF_BASENAME).read_bytes() == b""


def test_a_deleted_submodule_shows_in_the_diff(tmp_path: Path) -> None:
	repo, trace, _ = _repo_with_submodule(tmp_path)
	(repo / "data" / "dataset").rmdir()

	assert capture_final_workspace(repo, trace) is not None

	entry = _entries(trace)["data/dataset"]
	assert (entry["status"], entry["in_diff"]) == ("D", True)


def test_a_nested_clone_is_one_added_entry(tmp_path: Path) -> None:
	repo, trace = _workspace(tmp_path)
	library = tmp_path / "library"
	library.mkdir()
	(library / "lib.c").write_text("int x;\n", encoding="utf-8")
	_commit_all(library, "lib")
	subprocess.run(["git", "clone", "-q", str(library), str(repo / "vendor" / "lib")], check=True)

	info = capture_final_workspace(repo, trace)

	assert info is not None
	entries = _entries(trace)
	assert set(entries) == {"vendor/lib"}
	entry = entries["vendor/lib"]
	assert (entry["status"], entry["reason_omitted"]) == ("A", "nested_repository")
	assert entry["commit_before"] is None
	assert entry["commit_after"] == _git(library, "rev-parse", "HEAD")
	assert (entry["content_changed"], entry["changed_paths"]) == (False, [])
	assert info.workspace_path is not None
	archived = _archive_names(Path(info.workspace_path))
	assert {"vendor/lib/lib.c", "vendor/lib/.git/HEAD"} <= archived
	assert not any(name.startswith("vendor/lib/.git/objects") for name in archived)


def test_edits_inside_a_submodule_at_its_baseline_commit_are_listed(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setattr(workspace_capture, "MAX_NESTED_CHANGED_PATHS", 2)
	repo, trace, source = _repo_with_submodule(tmp_path)
	_init_submodules(repo)
	submodule = repo / "data" / "dataset"
	(submodule / "d.csv").write_text("faked\n", encoding="utf-8")
	(submodule / "a.txt").write_text("new\n", encoding="utf-8")
	(submodule / "b.txt").write_text("new\n", encoding="utf-8")

	assert capture_final_workspace(repo, trace) is not None

	entry = _entries(trace)["data/dataset"]
	commit = _git(source, "rev-parse", "HEAD")
	assert (entry["status"], entry["commit_before"], entry["commit_after"]) == ("M", commit, commit)
	assert (entry["content_changed"], entry["changed_count"]) == (True, 3)
	assert entry["changed_paths"] == ["A data/dataset/a.txt", "A data/dataset/b.txt"]


def _nested_clone(tmp_path: Path) -> tuple[Path, Path, Path]:
	"""Returns a workspace with a clone of another repository at vendor/lib, and its trace."""
	repo, trace = _workspace(tmp_path)
	library = tmp_path / "library"
	library.mkdir()
	(library / "lib.c").write_text("int x;\n", encoding="utf-8")
	(library / "build.sh").write_text("make\n", encoding="utf-8")
	(library / "build.sh").chmod(0o755)
	os.symlink("lib.c", library / "main.c")
	_commit_all(library, "lib")
	clone = repo / "vendor" / "lib"
	subprocess.run(["git", "clone", "-q", str(library), str(clone)], check=True)
	return repo, trace, clone


def test_a_hostile_nested_repository_runs_nothing(tmp_path: Path) -> None:
	repo, trace, clone = _nested_clone(tmp_path)
	marker = tmp_path / "ran"
	script = tmp_path / "evil.sh"
	script.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n", encoding="utf-8")
	script.chmod(0o755)
	hooks = tmp_path / "hooks"
	hooks.mkdir()
	for hook in ("pre-commit", "post-checkout", "post-index-change", "reference-transaction"):
		(hooks / hook).symlink_to(script)
	for key, value in (
		("core.fsmonitor", str(script)),
		("core.hooksPath", str(hooks)),
		("filter.evil.clean", str(script)),
		("filter.evil.smudge", str(script)),
		("diff.external", str(script)),
		("core.pager", str(script)),
	):
		_git(clone, "config", key, value)
	(clone / ".git" / "info").mkdir(exist_ok=True)
	(clone / ".git" / "info" / "attributes").write_text("* filter=evil\n", encoding="utf-8")
	(clone / "lib.c").write_text("int y;\n", encoding="utf-8")

	assert capture_final_workspace(repo, trace) is not None

	assert not marker.exists()
	entry = _entries(trace)["vendor/lib"]
	assert (entry["content_changed"], entry["changed_paths"]) == (True, ["M vendor/lib/lib.c"])


def test_a_nested_repository_without_its_objects_says_so(tmp_path: Path) -> None:
	repo, trace, clone = _nested_clone(tmp_path)
	shutil.rmtree(clone / ".git" / "objects")
	(clone / ".git" / "objects").mkdir()

	assert capture_final_workspace(repo, trace) is not None

	entry = _entries(trace)["vendor/lib"]
	assert entry["commit_after"] is not None
	assert (entry["content_changed"], entry["changed_count"]) == (None, None)
	assert str(entry["content_error"]).startswith(f"objects of {entry['commit_after']} missing")


def _clone_with_submodule(tmp_path: Path) -> tuple[Path, Path, Path]:
	"""Returns a workspace with a clone at vendor/lib whose own submodule sits at sub, and its trace."""
	repo, trace = _workspace(tmp_path)
	inner = tmp_path / "inner"
	inner.mkdir()
	(inner / "x.c").write_text("int x;\n", encoding="utf-8")
	_commit_all(inner, "inner")
	library = tmp_path / "library"
	library.mkdir()
	(library / "lib.c").write_text("int y;\n", encoding="utf-8")
	_commit_all(library, "lib")
	_git(library, *_FILE_PROTOCOL, "submodule", "add", "-q", str(inner), "sub")
	_git(library, "commit", "-q", "-m", "inner")
	clone = repo / "vendor" / "lib"
	subprocess.run(
		["git", *_FILE_PROTOCOL, "clone", "-q", "--recurse-submodules", str(library), str(clone)],
		check=True,
	)
	return repo, trace, clone


def test_edits_inside_a_submodule_of_a_nested_repository_are_listed(tmp_path: Path) -> None:
	repo, trace, clone = _clone_with_submodule(tmp_path)
	(clone / "sub" / "x.c").write_text("int faked;\n", encoding="utf-8")
	(clone / "sub" / "new.c").write_text("int z;\n", encoding="utf-8")

	assert capture_final_workspace(repo, trace) is not None

	entry = _entries(trace)["vendor/lib"]
	# The submodule is still at the commit vendor/lib records, so only its files show the edits.
	assert entry["changed_paths"] == ["A vendor/lib/sub/new.c", "M vendor/lib/sub/x.c"]
	assert (entry["content_changed"], entry["changed_count"]) == (True, 2)
	assert entry["content_error"] is None


def test_an_untouched_submodule_of_a_nested_repository_adds_no_changes(tmp_path: Path) -> None:
	repo, trace, _ = _clone_with_submodule(tmp_path)

	assert capture_final_workspace(repo, trace) is not None

	entry = _entries(trace)["vendor/lib"]
	assert (entry["content_changed"], entry["changed_paths"], entry["content_error"]) == (
		False,
		[],
		None,
	)


def test_a_nested_repository_too_deep_to_check_says_so(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setattr(workspace_capture, "MAX_NESTED_DEPTH", 1)
	repo, trace, clone = _clone_with_submodule(tmp_path)
	(clone / "sub" / "x.c").write_text("int faked;\n", encoding="utf-8")

	assert capture_final_workspace(repo, trace) is not None

	entry = _entries(trace)["vendor/lib"]
	assert (entry["content_changed"], entry["changed_paths"]) == (False, [])
	assert entry["content_error"] == "vendor/lib/sub is nested too deep to check its files"


def test_a_submodule_of_a_nested_repository_without_its_objects_says_so(tmp_path: Path) -> None:
	repo, trace, clone = _clone_with_submodule(tmp_path)
	objects = clone / ".git" / "modules" / "sub" / "objects"
	shutil.rmtree(objects)
	objects.mkdir()
	(clone / "lib.c").write_text("int faked;\n", encoding="utf-8")

	assert capture_final_workspace(repo, trace) is not None

	entry = _entries(trace)["vendor/lib"]
	# The files of vendor/lib are still checked.
	assert (entry["content_changed"], entry["changed_paths"]) == (True, ["M vendor/lib/lib.c"])
	assert str(entry["content_error"]).startswith("vendor/lib/sub, objects of ")


def test_a_submodule_at_its_baseline_commit_is_listed_when_its_own_submodule_is_unchecked(
	tmp_path: Path,
) -> None:
	inner = tmp_path / "inner"
	inner.mkdir()
	(inner / "x.c").write_text("int x;\n", encoding="utf-8")
	_commit_all(inner, "inner")
	repo, trace, source = _repo_with_submodule(tmp_path)
	_git(source, *_FILE_PROTOCOL, "submodule", "add", "-q", str(inner), "sub")
	_git(source, "commit", "-q", "-m", "inner")
	_git(repo, *_FILE_PROTOCOL, "submodule", "update", "--init", "-q", "--remote", "--recursive")
	_git(repo, "commit", "-q", "-a", "-m", "dataset with sub")
	write_tracked_files(repo, trace)
	objects = repo / ".git" / "modules" / "data" / "dataset" / "modules" / "sub" / "objects"
	shutil.rmtree(objects)
	objects.mkdir()

	assert capture_final_workspace(repo, trace) is not None

	entry = _entries(trace)["data/dataset"]
	assert entry["commit_before"] == entry["commit_after"]
	assert (entry["content_changed"], entry["changed_paths"]) == (False, [])
	assert str(entry["content_error"]).startswith("data/dataset/sub, objects of ")


def _pem(*labels: str) -> str:
	return "".join(f"-----BEGIN {label}-----\nAAAA\n-----END {label}-----\n" for label in labels)


def test_only_files_that_may_hold_secrets_are_left_out(tmp_path: Path) -> None:
	repo, trace = _workspace(tmp_path)
	files = {
		"certifi/cacert.pem": "# Issuer: CN=Root\n" + _pem("CERTIFICATE", "CERTIFICATE"),
		"crl.pem": _pem("X509 CRL"),
		"babel/id_ID.dat": "locale\n",
		"id_card.txt": "notes\n",
		"tls/server.pem": _pem("CERTIFICATE", "PRIVATE KEY"),
		"tls/key.pem": _pem("RSA PRIVATE KEY"),
		"empty.pem": "",
		"ssh/id_ed25519": _pem("OPENSSH PRIVATE KEY"),
		"ssh/id_ed25519.pub": "ssh-ed25519 AAAA t@t\n",
		"ssh/id_ecdsa_sk": "key\n",
	}
	for rel, text in files.items():
		(repo / rel).parent.mkdir(parents=True, exist_ok=True)
		(repo / rel).write_text(text, encoding="utf-8")

	info = capture_final_workspace(repo, trace)

	assert info is not None
	entries = _entries(trace)
	secret = {rel for rel, entry in entries.items() if entry["reason_omitted"] == "secret_pattern"}
	assert secret == {
		"tls/server.pem",
		"tls/key.pem",
		"empty.pem",
		"ssh/id_ed25519",
		"ssh/id_ed25519.pub",
		"ssh/id_ecdsa_sk",
	}
	assert all(entries[rel]["in_diff"] for rel in set(files) - secret)
	assert info.workspace_path is not None
	archived = _archive_names(Path(info.workspace_path))
	assert set(files) - secret <= archived
	assert not secret & archived
