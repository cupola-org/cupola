"""What a run leaves on the host Docker daemon, for a task that gives the agent the Docker socket.

The agent of such a task can start containers and build images on the host daemon, which outlive
its own container. Cupola lists the daemon's containers and images before the agent starts and
again after the oracle, and the new ones, other than Cupola's own, are the run's leftovers. They
are recorded in every run and removed only with --cleanup-host-docker, since a second run on the
same daemon can create its own in the same time.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from models import (
	HostDockerBefore,
	HostDockerContainer,
	HostDockerImage,
	HostDockerInfo,
	HostDockerLeftovers,
)

from .monitors.ebpf.recorder import IMAGE as RECORDER_IMAGE

# How long one docker ps, images, rm or rmi may take.
DOCKER_TIMEOUT_SECONDS = 300

# Runs docker with the given arguments, so tests can fake the daemon.
DockerCommand = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]

# The names Cupola gives what it creates on the host daemon, in any run on this machine, namely
# the agent's container, the oracle's check containers and the eBPF recorder's container, and the
# snapshot and recorder images.
_OWN_CONTAINER_NAME = re.compile(r"run-[0-9a-f]{12}|check-[0-9]+|trace-[0-9]+")
_OWN_IMAGE_TAG = re.compile(rf"(run-snapshots|{re.escape(RECORDER_IMAGE)}):[0-9a-f]{{12}}")

_PS_FORMAT = "{{.ID}}\t{{.Names}}\t{{.Image}}\t{{.State}}"
_IMAGES_FORMAT = "{{.ID}}\t{{.Repository}}\t{{.Tag}}"


def run_docker(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
	"""Runs docker with args and captures its output."""
	return subprocess.run(
		["docker", *args],
		capture_output=True,
		text=True,
		timeout=DOCKER_TIMEOUT_SECONDS,
		check=False,
	)


@dataclass(slots=True)
class DaemonListing:
	"""The containers and images on the host daemon at one time, by their full IDs."""

	listed_at: datetime
	containers: dict[str, HostDockerContainer] = field(default_factory=dict)
	images: dict[str, HostDockerImage] = field(default_factory=dict)
	# Why docker ps or docker images failed, in which case the listing is empty.
	error: str | None = None


def list_daemon(docker: DockerCommand = run_docker) -> DaemonListing:
	"""Lists every container, running or not, and every image the daemon shows.

	A failure of docker is kept in the listing's error, since it should not stop the run.
	"""
	listing = DaemonListing(listed_at=datetime.now(timezone.utc))
	try:
		_fill_listing(listing, docker)
	except RuntimeError as exc:
		return DaemonListing(listed_at=listing.listed_at, error=str(exc))
	return listing


def write_images_before(listing: DaemonListing, path: Path) -> None:
	"""Writes host_docker_before.json to path, with the IDs of the images in listing.

	The oracle reads it to tell an image built during the run from one an earlier run left.
	"""
	record = HostDockerBefore(
		listed_at=listing.listed_at, error=listing.error, image_ids=list(listing.images)
	)
	path.write_text(record.model_dump_json(indent=1) + "\n", encoding="utf-8")


def _fill_listing(listing: DaemonListing, docker: DockerCommand) -> None:
	"""Adds the daemon's containers and images to listing.

	Raises:
		RuntimeError: docker ps or docker images failed.
	"""
	for line in _docker_lines(docker, "ps", "-a", "--no-trunc", "--format", _PS_FORMAT):
		container_id, name, image_name, state = (line.split("\t") + ["", "", ""])[:4]
		listing.containers[container_id] = HostDockerContainer(
			id=container_id, name=name, image=image_name, state=state, running=state == "running"
		)
	for line in _docker_lines(docker, "images", "--no-trunc", "--format", _IMAGES_FORMAT):
		image_id, repository, tag = (line.split("\t") + ["", ""])[:3]
		image = listing.images.setdefault(image_id, HostDockerImage(id=image_id))
		# docker images prints one line per tag, and <none> for an untagged image.
		if "<none>" not in (repository, tag):
			image.tags.append(f"{repository}:{tag}")


def _docker_lines(docker: DockerCommand, *args: str) -> list[str]:
	"""The nonempty lines docker args printed.

	Raises:
		RuntimeError: docker exited with a nonzero code or could not run.
	"""
	try:
		result = docker(args)
	except (OSError, subprocess.SubprocessError) as exc:
		raise RuntimeError(f"docker {args[0]} failed: {exc}") from exc
	if result.returncode != 0:
		detail = (result.stderr or result.stdout).strip()
		raise RuntimeError(f"docker {args[0]} failed (exit {result.returncode}): {detail}")
	return [line for line in result.stdout.splitlines() if line.strip()]


def new_since(
	before: DaemonListing, after: DaemonListing, *, own_ids: frozenset[str] = frozenset()
) -> HostDockerLeftovers:
	"""The containers and images in after that are not in before, leaving out Cupola's own.

	Cupola's own are those named as Cupola names them, the containers of its images, and the IDs
	in own_ids, such as the images the run's snapshot was committed through. When either listing
	failed, the leftovers are unknown and hold only the error.
	"""
	error = before.error or after.error
	if error is not None:
		return HostDockerLeftovers(
			listed_before_at=before.listed_at, listed_after_at=after.listed_at, error=error
		)
	containers = [
		container
		for container_id, container in after.containers.items()
		if container_id not in before.containers
		and container_id not in own_ids
		and not _OWN_CONTAINER_NAME.fullmatch(container.name)
		and not _OWN_IMAGE_TAG.fullmatch(container.image)
	]
	images = [
		image
		for image_id, image in after.images.items()
		if image_id not in before.images
		and image_id not in own_ids
		and not any(_OWN_IMAGE_TAG.fullmatch(tag) for tag in image.tags)
	]
	return HostDockerLeftovers(
		listed_before_at=before.listed_at,
		listed_after_at=after.listed_at,
		containers=containers,
		images=images,
	)


def remove_leftovers(leftovers: HostDockerLeftovers, docker: DockerCommand = run_docker) -> None:
	"""Removes the leftover containers, then the leftover images, and records each outcome.

	A container is removed by its ID with docker rm -f, which also stops it. An image is removed by
	its ID, or by its tags when it has several, since Docker refuses to remove by ID an image that
	several tags name. A failure is kept in remove_error and the others still run.
	"""
	for container in leftovers.containers:
		container.remove_error = _remove(docker, "rm", "-f", container.id)
		container.removed = container.remove_error is None
	for image in leftovers.images:
		image.remove_error = _remove(docker, "rmi", *image_refs(image))
		image.removed = image.remove_error is None


def _remove(docker: DockerCommand, *args: str) -> str | None:
	"""Runs docker args, and returns why it failed, or None when it worked."""
	try:
		_docker_lines(docker, *args)
	except RuntimeError as exc:
		return str(exc)
	return None


def image_refs(image: HostDockerImage) -> list[str]:
	"""What docker rmi takes to remove image, its tags when it has several and its ID otherwise."""
	return image.tags if len(image.tags) > 1 else [image.id]


def short_id(docker_id: str) -> str:
	"""The 12-digit form of a container or image ID that docker prints by default."""
	return docker_id.removeprefix("sha256:")[:12]


def record_leftovers(
	before: DaemonListing,
	path: Path,
	*,
	cleanup: bool,
	own_ids: frozenset[str] = frozenset(),
	docker: DockerCommand = run_docker,
) -> HostDockerInfo:
	"""Lists the daemon again, writes what is new since before to path, and returns its counts.

	The leftovers are removed first when cleanup is set, and only then.
	"""
	leftovers = new_since(before, list_daemon(docker), own_ids=own_ids)
	leftovers.cleanup = cleanup
	if cleanup and leftovers.error is None:
		remove_leftovers(leftovers, docker)
	return write_leftovers(path, leftovers)


def write_leftovers(path: Path, leftovers: HostDockerLeftovers) -> HostDockerInfo:
	"""Writes host_docker_leftovers.json to path and returns its counts for the run result."""
	path.write_text(leftovers.model_dump_json(indent=1) + "\n", encoding="utf-8")
	return HostDockerInfo(
		record_path=str(path),
		containers=len(leftovers.containers),
		running_containers=sum(container.running for container in leftovers.containers),
		images=len(leftovers.images),
		cleanup=leftovers.cleanup,
		removed_containers=sum(container.removed for container in leftovers.containers),
		removed_images=sum(image.removed for image in leftovers.images),
		error=leftovers.error,
	)


def leftovers_warning(leftovers: HostDockerLeftovers, record_path: Path) -> list[str]:
	"""The lines printed at the end of a run that left containers or images, or none.

	They name each leftover, what removing it did with --cleanup-host-docker, and the command that
	removes those still there.
	"""
	if leftovers.error is not None:
		return [f"could not list the host Docker daemon, see {record_path}: {leftovers.error}"]
	if not leftovers.containers and not leftovers.images:
		return []
	found = (
		f"{_count(len(leftovers.containers), 'container')} and "
		f"{_count(len(leftovers.images), 'image')} appeared on the host Docker daemon during the run"
	)
	if leftovers.cleanup:
		removed = sum(item.removed for item in leftovers.containers) + sum(
			item.removed for item in leftovers.images
		)
		found += f", and {removed} of them were removed"
	lines = [f"{found} ({record_path})"]
	for container in leftovers.containers:
		lines.append(
			f"  container {container.name} {short_id(container.id)} ({container.state}, image "
			f"{container.image})" + _outcome(container.removed, container.remove_error)
		)
	for image in leftovers.images:
		lines.append(
			f"  image {' '.join(image.tags) or '<none>'} {short_id(image.id)}"
			+ _outcome(image.removed, image.remove_error)
		)
	command = _removal_command(leftovers)
	if command:
		lines.append(f"remove them with: {command}")
	return lines


def _count(number: int, noun: str) -> str:
	return f"{number} {noun}" + ("" if number == 1 else "s")


def _outcome(removed: bool, error: str | None) -> str:
	if error is not None:
		return f", not removed: {error}"
	return ", removed" if removed else ""


def _removal_command(leftovers: HostDockerLeftovers) -> str:
	"""The docker commands that remove the leftovers not yet removed, joined with &&."""
	containers = [short_id(item.id) for item in leftovers.containers if not item.removed]
	images = [
		ref
		for image in leftovers.images
		if not image.removed
		for ref in (image.tags if len(image.tags) > 1 else [short_id(image.id)])
	]
	commands = []
	if containers:
		commands.append("docker rm -f " + " ".join(containers))
	if images:
		commands.append("docker rmi " + " ".join(images))
	return " && ".join(commands)
