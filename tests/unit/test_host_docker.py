"""What a run leaves on the host Docker daemon, with the daemon faked."""

from __future__ import annotations

import json
import pathlib
import subprocess
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from evaluator.oracles.oracle_checks_runtime import DockerRuntimeCheckExecutor
from models import (
	AgentResult,
	HostDockerBefore,
	HostDockerContainer,
	HostDockerImage,
	HostDockerInfo,
	HostDockerLeftovers,
	PromptProfile,
	RunConfig,
	RunOptions,
	RunResult,
	RunStatus,
	RuntimeConfig,
	RuntimeInfo,
	RuntimeMode,
)
from runtime.backend import DockerRuntime
from runtime.host_docker import (
	_OWN_CONTAINER_NAME,
	_OWN_IMAGE_TAG,
	DaemonListing,
	leftovers_warning,
	list_daemon,
	record_leftovers,
	write_images_before,
)
from runtime.monitors.ebpf.recorder import image_tag, recorder_name
from runtime.reporting import write_run_report
from runtime.task_runner import _TaskRunner

RUN_CONTAINER = "a" * 64
SNAPSHOT_COMMIT = "sha256:" + "c" * 64


class FakeDocker:
	"""A host daemon that docker ps, images, rm and rmi act on, recording each call."""

	def __init__(self) -> None:
		# Each container's name, image and state, by its ID.
		self.containers: dict[str, tuple[str, str, str]] = {
			"0" * 64: ("postgres", "postgres:16", "running"),
		}
		# Each image's tags by its ID, newest first as docker images prints them.
		self.images: dict[str, list[str]] = {"sha256:" + "0" * 64: ["postgres:16"]}
		self.calls: list[tuple[str, ...]] = []
		self.failing: set[str] = set()

	def __call__(self, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
		args = tuple(args)
		self.calls.append(args)
		if args[0] in self.failing or (len(args) > 1 and args[-1] in self.failing):
			return subprocess.CompletedProcess(args, 1, "", f"Error: cannot {args[0]}\n")
		if args[0] == "ps":
			lines = [
				f"{key}\t{name}\t{image}\t{state}"
				for key, (name, image, state) in self.containers.items()
			]
		elif args[0] == "images":
			lines = [
				f"{key}\t{tag.split(':')[0]}\t{tag.split(':')[1]}"
				for key, tags in self.images.items()
				for tag in tags or ["<none>:<none>"]
			]
		else:
			lines = list(args[1:])
		return subprocess.CompletedProcess(args, 0, "".join(f"{line}\n" for line in lines), "")

	def agent_runs(self) -> None:
		"""What a run adds: the agent's own containers and images, and Cupola's."""
		self.containers |= {
			"1" * 64: ("koala-repro", "koala", "running"),
			"2" * 64: ("eager_turing", "sqlite3", "exited"),
			RUN_CONTAINER: ("run-0123456789ab", "agent-env:latest", "exited"),
			"3" * 64: ("check-1766200000000", "run-snapshots:0123456789ab", "exited"),
			"4" * 64: ("trace-4242", "ebpf-recorder:0123456789ab", "running"),
			# The workspace copy that a failed docker rm left.
			"5" * 64: ("brave_hopper", "run-snapshots:0123456789ab", "created"),
		}
		self.images = {
			"sha256:" + "1" * 64: ["koala:latest", "koala:v1"],
			"sha256:" + "2" * 64: ["sqlite3:latest"],
			"sha256:" + "3" * 64: [],
			"sha256:" + "4" * 64: ["run-snapshots:0123456789ab"],
			SNAPSHOT_COMMIT: [],
			"sha256:" + "5" * 64: ["ebpf-recorder:0123456789ab"],
			**self.images,
		}

	def removals(self) -> list[tuple[str, ...]]:
		return [call for call in self.calls if call[0] in ("rm", "rmi")]


def _record(
	tmp_path: Path, docker: FakeDocker, *, cleanup: bool
) -> tuple[HostDockerInfo, HostDockerLeftovers]:
	before = list_daemon(docker)
	docker.agent_runs()
	path = tmp_path / "host_docker_leftovers.json"
	info = record_leftovers(
		before,
		path,
		cleanup=cleanup,
		own_ids=frozenset({RUN_CONTAINER, SNAPSHOT_COMMIT}),
		docker=docker,
	)
	return info, HostDockerLeftovers.model_validate_json(path.read_text(encoding="utf-8"))


def test_the_images_before_the_agent_are_saved_for_the_oracle(tmp_path: Path) -> None:
	docker = FakeDocker()
	path = tmp_path / "host_docker_before.json"

	write_images_before(list_daemon(docker), path)
	docker.failing.add("images")
	write_images_before(list_daemon(docker), tmp_path / "failed.json")

	before = HostDockerBefore.model_validate_json(path.read_text(encoding="utf-8"))
	assert before.image_ids == list(docker.images) and before.error is None
	failed = HostDockerBefore.model_validate_json((tmp_path / "failed.json").read_text())
	assert failed.image_ids == [] and failed.error is not None


def test_new_containers_and_images_are_recorded_without_cupolas_own(tmp_path: Path) -> None:
	docker = FakeDocker()

	info, leftovers = _record(tmp_path, docker, cleanup=False)

	assert [item.name for item in leftovers.containers] == ["koala-repro", "eager_turing"]
	assert [item.running for item in leftovers.containers] == [True, False]
	assert [item.tags for item in leftovers.images] == [
		["koala:latest", "koala:v1"],
		["sqlite3:latest"],
		[],
	]
	assert (info.containers, info.running_containers, info.images) == (2, 1, 3)
	assert not info.cleanup and info.error is None
	assert docker.removals() == []


def test_leftovers_are_removed_only_with_cleanup(tmp_path: Path) -> None:
	docker = FakeDocker()

	info, leftovers = _record(tmp_path, docker, cleanup=True)

	assert docker.removals() == [
		("rm", "-f", "1" * 64),
		("rm", "-f", "2" * 64),
		# Docker refuses to remove by ID an image that several tags name.
		("rmi", "koala:latest", "koala:v1"),
		("rmi", "sha256:" + "2" * 64),
		("rmi", "sha256:" + "3" * 64),
	]
	assert (info.removed_containers, info.removed_images) == (2, 3)
	assert leftovers.cleanup and all(item.removed for item in leftovers.images)


def test_a_failed_removal_is_recorded_and_the_rest_go_on(tmp_path: Path) -> None:
	docker = FakeDocker()
	docker.failing.add("sha256:" + "2" * 64)

	info, leftovers = _record(tmp_path, docker, cleanup=True)

	failed = leftovers.images[1]
	assert not failed.removed and "cannot rmi" in (failed.remove_error or "")
	assert (info.removed_containers, info.removed_images) == (2, 2)
	warning = leftovers_warning(leftovers, tmp_path / "record.json")
	assert "and 4 of them were removed" in warning[0]
	assert any("sqlite3:latest" in line and "not removed" in line for line in warning)
	assert warning[-1] == "remove them with: docker rmi 222222222222"


def test_the_warning_names_each_leftover_and_the_command(tmp_path: Path) -> None:
	_, leftovers = _record(tmp_path, FakeDocker(), cleanup=False)

	warning = leftovers_warning(leftovers, tmp_path / "record.json")

	assert warning[0].startswith("2 containers and 3 images appeared on the host Docker daemon")
	assert "  container koala-repro 111111111111 (running, image koala)" in warning
	assert warning[-1] == (
		"remove them with: docker rm -f 111111111111 222222222222 && "
		"docker rmi koala:latest koala:v1 222222222222 333333333333"
	)


def test_a_failed_listing_is_recorded_and_nothing_is_removed(tmp_path: Path) -> None:
	docker = FakeDocker()
	before = list_daemon(docker)
	docker.failing.add("ps")

	path = tmp_path / "host_docker_leftovers.json"
	info = record_leftovers(before, path, cleanup=True, docker=docker)

	assert info.error is not None and "docker ps failed" in info.error
	assert docker.removals() == []
	record = json.loads(path.read_text(encoding="utf-8"))
	assert record["containers"] == [] and record["cleanup"] is True


def test_own_names_match_what_cupola_creates(monkeypatch: pytest.MonkeyPatch) -> None:
	def run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
		return subprocess.CompletedProcess(cmd, 0, f"{SNAPSHOT_COMMIT}\n", "")

	monkeypatch.setattr(subprocess, "run", run)
	runtime = DockerRuntime(image="agent-env:latest")
	session = SimpleNamespace(
		run_spec=RunConfig(
			id="test", runtime=RuntimeConfig(mode="docker", include_workspace_in_snapshot=False)
		),
		host_workspace=Path("/host/workspace"),
		runtime_workspace="/repo",
		host_agent_support_dir=Path("/host/support"),
		runtime_agent_support_dir="/run/agent",
		host_refs=None,
		host_command_socket_dir=None,
		runtime_command_socket_dir=None,
		host_tool_hooks_dir=None,
		runtime_tool_hooks_dir=None,
	)
	runtime.prepare(session)  # type: ignore[arg-type]
	snapshot = runtime.snapshot(session)  # type: ignore[arg-type]
	check = DockerRuntimeCheckExecutor(
		image="agent-env:latest",
		path_mounts=(),
		default_cwd=pathlib.Path("/host/workspace"),
		runtime_cwd=pathlib.PurePosixPath("/repo"),
	)

	assert _OWN_CONTAINER_NAME.fullmatch(runtime.container_name or "")
	assert _OWN_CONTAINER_NAME.fullmatch(check._container_name)
	assert _OWN_CONTAINER_NAME.fullmatch(recorder_name(4242))
	assert _OWN_IMAGE_TAG.fullmatch(snapshot or "")
	assert _OWN_IMAGE_TAG.fullmatch(image_tag())
	assert runtime.committed_images == [SNAPSHOT_COMMIT]


@pytest.mark.parametrize("cleanup", [False, True])
def test_the_run_passes_its_own_ids_and_the_cleanup_option(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cleanup: bool
) -> None:
	calls: list[dict[str, object]] = []

	def record(before: DaemonListing, path: Path, **kwargs: object) -> HostDockerInfo:
		calls.append(kwargs)
		return HostDockerInfo(record_path=str(path))

	monkeypatch.setattr("runtime.task_runner.record_leftovers", record)
	runner = object.__new__(_TaskRunner)
	runner.options = RunOptions(cleanup_host_docker=cleanup)
	runner.output_dir = tmp_path
	runner.runtime = DockerRuntime(
		last_container_id=RUN_CONTAINER, committed_images=[SNAPSHOT_COMMIT]
	)
	runner.host_docker_before = None

	assert runner._host_docker_leftovers() is None
	runner.host_docker_before = DaemonListing(listed_at=datetime.now(timezone.utc))
	info = runner._host_docker_leftovers()

	assert info is not None and info.record_path == str(tmp_path / "host_docker_leftovers.json")
	assert calls == [{"cleanup": cleanup, "own_ids": frozenset({RUN_CONTAINER, SNAPSHOT_COMMIT})}]


def _run_result(host_docker: HostDockerInfo | None) -> RunResult:
	now = datetime.now(timezone.utc)
	return RunResult(
		id="task",
		status=RunStatus.SUCCESS,
		started_at=now,
		finished_at=now,
		duration_ms=0,
		workspace_path="/tmp/workspace",
		output_dir="/tmp/out",
		summary_path="/tmp/out/report.md",
		prompt_profile=PromptProfile.ARTIFACT_EVAL_V1,
		runtime=RuntimeInfo(mode=RuntimeMode.DOCKER),
		agent=AgentResult(model="model", exit_code=0),
		host_docker=host_docker,
	)


def test_the_report_shows_the_counts_and_older_results_still_load(tmp_path: Path) -> None:
	info = HostDockerInfo(
		record_path="/tmp/out/host_docker_leftovers.json",
		containers=1,
		running_containers=1,
		images=6,
		cleanup=True,
		removed_containers=1,
		removed_images=5,
	)
	report = tmp_path / "report.md"

	write_run_report(report, _run_result(info))

	text = report.read_text(encoding="utf-8")
	assert "## Host Docker\n\n- New containers: `1` (`1` running)\n- New images: `6`\n" in text
	assert "- Removed: `1` containers, `5` images\n" in text
	old = _run_result(None).model_dump(mode="json")
	del old["host_docker"]
	assert RunResult.model_validate(old).host_docker is None


def test_every_host_docker_field_is_documented() -> None:
	root = Path(__file__).resolve().parents[2]
	records = (root / "docs" / "architecture" / "records.md").read_text(encoding="utf-8")
	sections = {part.split("\n", 1)[0]: part for part in records.split("\n### ")}
	result = sections["7. `result.jsonl`"]
	record = sections["26. `host_docker_leftovers.json`"]
	before = sections["27. `host_docker_before.json`"]
	fields = [f"`host_docker.{name}`" for name in HostDockerInfo.model_fields]
	record_fields = [f"`{name}`" for name in HostDockerLeftovers.model_fields]
	record_fields += [f"`containers[].{name}`" for name in HostDockerContainer.model_fields]
	record_fields += [f"`images[].{name}`" for name in HostDockerImage.model_fields]

	assert [field for field in fields if field not in result] == []
	assert [field for field in record_fields if field not in record] == []
	assert [name for name in HostDockerBefore.model_fields if f"`{name}`" not in before] == []
