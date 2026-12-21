"""The git metadata of a workspace checked out from the host's git cache.

The agent can read the checkout's .git directory, so it must not point at the cache, whose path
names the benchmark. History, branches and objects stay usable by the artifact's own scripts.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from models import GitSource, RunConfig, RuntimeConfig, RuntimeMode
from runtime.workspace import create_workspace
from sources import prepare_workspace


def _git(*args: str, cwd: Path) -> str:
	return subprocess.run(
		["git", *args], cwd=cwd, capture_output=True, text=True, check=True
	).stdout.strip()


@dataclass(frozen=True)
class _Project:
	upstream: Path
	task_toml: Path
	cache_root: Path
	workspaces: Path
	first: str
	second: str


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Project:
	# No user config or global git config from the host.
	monkeypatch.setenv("HOME", str(tmp_path / "home"))
	monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
	for name, value in {
		"GIT_AUTHOR_NAME": "a",
		"GIT_AUTHOR_EMAIL": "a@example.com",
		"GIT_COMMITTER_NAME": "a",
		"GIT_COMMITTER_EMAIL": "a@example.com",
	}.items():
		monkeypatch.setenv(name, value)

	upstream = tmp_path / "upstream"
	upstream.mkdir()
	_git("init", "-q", "-b", "main", cwd=upstream)
	(upstream / "run.sh").write_text("echo one\n", encoding="utf-8")
	_git("add", "run.sh", cwd=upstream)
	_git("commit", "-q", "-m", "one", cwd=upstream)
	first = _git("rev-parse", "HEAD", cwd=upstream)
	(upstream / "run.sh").write_text("echo two\n", encoding="utf-8")
	_git("commit", "-q", "-am", "two", cwd=upstream)
	second = _git("rev-parse", "HEAD", cwd=upstream)

	task_dir = tmp_path / "project" / "aebench" / "demo"
	task_dir.mkdir(parents=True)
	cache_root = tmp_path / "cache" / "cupola" / "git"
	(tmp_path / "project" / "cupola.toml").write_text(
		f'[cache.git]\nroot = "{cache_root}"\n', encoding="utf-8"
	)
	(task_dir / "task.toml").write_text('id = "demo"\n', encoding="utf-8")
	return _Project(
		upstream=upstream,
		task_toml=task_dir / "task.toml",
		cache_root=cache_root,
		workspaces=tmp_path / "workspaces",
		first=first,
		second=second,
	)


def _checkout(project: _Project, ref: str | None) -> Path:
	task = RunConfig(
		id="demo",
		source=GitSource(url=str(project.upstream), ref=ref),
		runtime=RuntimeConfig(mode=RuntimeMode.DOCKER),
	)
	return prepare_workspace(task, project.task_toml, project.workspaces)


def _files_mentioning(git_dir: Path, needle: bytes) -> list[str]:
	return [
		str(path.relative_to(git_dir))
		for path in sorted(git_dir.rglob("*"))
		if path.is_file() and needle in path.read_bytes()
	]


@pytest.mark.parametrize("pinned", [True, False])
def test_the_checkout_does_not_reveal_the_git_cache(project: _Project, pinned: bool) -> None:
	checkout = _checkout(project, project.first if pinned else None)

	assert (project.cache_root / "repos").is_dir()
	assert _files_mentioning(checkout / ".git", str(project.cache_root).encode()) == []
	assert _files_mentioning(checkout / ".git", b"/repos/") == []
	assert not (checkout / ".git" / "objects" / "info" / "alternates").exists()


def test_origin_is_the_upstream_url(project: _Project) -> None:
	checkout = _checkout(project, None)

	assert _git("remote", cwd=checkout) == "origin"
	assert _git("remote", "get-url", "origin", cwd=checkout) == str(project.upstream)


def test_the_checkout_keeps_its_commit_history_and_branches(
	project: _Project,
) -> None:
	checkout = _checkout(project, project.first)

	assert _git("rev-parse", "HEAD", cwd=checkout) == project.first
	assert (checkout / "run.sh").read_text(encoding="utf-8") == "echo one\n"
	assert _git("status", "--porcelain", cwd=checkout) == ""
	assert _git("rev-parse", "main", cwd=checkout) == project.second
	assert _git("rev-parse", "origin/main", cwd=checkout) == project.second
	assert _git("log", "--format=%s", "main", cwd=checkout).splitlines() == ["two", "one"]
	_git("fsck", "--no-progress", "--no-dangling", cwd=checkout)


def test_objects_the_cache_borrows_are_copied_into_the_checkout(
	project: _Project, tmp_path: Path
) -> None:
	_checkout(project, None)
	(repo_store,) = (project.cache_root / "repos").glob("*/repo")
	# Turn the cache into one that borrows its objects from a pool inside the cache.
	pool = project.cache_root / "pool"
	_git("init", "-q", "--bare", str(pool), cwd=tmp_path)
	_git("repack", "-a", "-d", "-q", cwd=repo_store)
	for pack in (repo_store / ".git" / "objects" / "pack").iterdir():
		pack.rename(pool / "objects" / "pack" / pack.name)
	(repo_store / ".git" / "objects" / "info" / "alternates").write_text(
		f"{pool / 'objects'}\n", encoding="utf-8"
	)

	checkout = _checkout(project, None)

	assert not (checkout / ".git" / "objects" / "info" / "alternates").exists()
	assert _files_mentioning(checkout / ".git", str(project.cache_root).encode()) == []
	for pack in (pool / "objects" / "pack").iterdir():
		pack.unlink()
	assert _git("log", "--format=%s", cwd=checkout).splitlines() == ["two", "one"]
	_git("fsck", "--no-progress", "--no-dangling", cwd=checkout)


def test_origin_keeps_no_credentials_from_the_upstream_url(
	project: _Project, tmp_path: Path
) -> None:
	url = "https://user:secret-token@example.com/demo.git"
	# Serves the URL from the local upstream, so the test needs no network.
	(tmp_path / "home").mkdir(exist_ok=True)
	(tmp_path / "home" / ".gitconfig").write_text(
		f'[url "{project.upstream}"]\n\tinsteadOf = {url}\n', encoding="utf-8"
	)
	task = RunConfig(
		id="demo",
		source=GitSource(url=url),
		runtime=RuntimeConfig(mode=RuntimeMode.DOCKER),
	)

	checkout = prepare_workspace(task, project.task_toml, project.workspaces)

	assert _git("config", "--get", "remote.origin.url", cwd=checkout) == (
		"https://example.com/demo.git"
	)
	assert _files_mentioning(checkout / ".git", b"secret-token") == []


def test_the_checkout_is_the_workspace_itself(project: _Project) -> None:
	"""The workspace directory may be a btrfs subvolume, so it is filled in place and never replaced."""
	task = RunConfig(
		id="demo",
		source=GitSource(url=str(project.upstream)),
		runtime=RuntimeConfig(mode=RuntimeMode.DOCKER),
	)
	workspace = create_workspace(task, project.workspaces)
	inode = workspace.stat().st_ino

	checkout = prepare_workspace(task, project.task_toml, workspace)

	assert checkout == workspace and workspace.name == "upstream"
	assert workspace.stat().st_ino == inode
	assert _git("rev-parse", "--show-toplevel", cwd=checkout) == str(workspace.resolve())
	assert (checkout / "run.sh").read_text(encoding="utf-8") == "echo two\n"
