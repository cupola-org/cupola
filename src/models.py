from __future__ import annotations

import re
from datetime import datetime
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

from constants import (
	DEFAULT_PROMPT_PROFILE,
	DEFAULT_TIMEOUT_MS,
	INFRA_LOG_BASENAME,
	LOG_BASENAME_TEMPLATE,
	PROGRESS_LOG_BASENAME,
	RENDERED_LOG_BASENAME,
	RUNNER_LOG_BASENAME,
	TRANSCRIPT_BASENAME,
	OraclePhaseName,
)
from utils import safe_name


class _Model(BaseModel):
	model_config = ConfigDict(extra="forbid")


class ArtifactMode(str, Enum):
	"""Selects local artifacts, an upstream checkout, or an upstream overlay."""

	LOCAL = "local"
	UPSTREAM = "upstream"
	# Task bundles may include local artifacts in an overlay when enabled.
	OVERLAY = "overlay"


class SourceType(str, Enum):
	LOCAL = "local"
	GIT = "git"
	ARCHIVE = "archive"
	OVERLAY = "overlay"


class RuntimeMode(str, Enum):
	LOCAL = "local"
	DOCKER = "docker"
	INHERIT = "inherit"


class RunStatus(str, Enum):
	SUCCESS = "success"
	ERROR = "error"
	INTERRUPTED = "interrupted"
	SKIPPED = "skipped"


class PromptProfile(str, Enum):
	ARTIFACT_EVAL_V1 = "artifact-eval-v1"
	ARTIFACT_EVAL_LOCAL_V1 = "artifact-eval-local-v1"
	ARTIFACT_EVAL_DOCKER_V1 = "artifact-eval-docker-v1"


class LocalSource(_Model):
	type: Literal[SourceType.LOCAL] = SourceType.LOCAL
	path: str
	subdir: str | None = None


class GitSource(_Model):
	type: Literal[SourceType.GIT] = SourceType.GIT
	url: str
	ref: str | None = None
	subdir: str | None = None


class ArchiveSource(_Model):
	type: Literal[SourceType.ARCHIVE] = SourceType.ARCHIVE
	path: str | None = None
	url: str | None = None
	subdir: str | None = None

	@model_validator(mode="after")
	def _validate_location(self) -> "ArchiveSource":
		if bool(self.path) == bool(self.url):
			raise ValueError("archive source requires exactly one of path or url")
		return self


class OverlaySource(_Model):
	type: Literal[SourceType.OVERLAY] = SourceType.OVERLAY
	base: LocalSource | GitSource | ArchiveSource
	overlay: LocalSource


BenchSource = Annotated[
	LocalSource | GitSource | ArchiveSource | OverlaySource,
	Field(discriminator="type"),
]


class LocalOracleTargetConfig(_Model):
	type: Literal["local"] = "local"


class TaskOracleTargetConfig(_Model):
	type: Literal["task"] = "task"


class DockerImageOracleTargetConfig(_Model):
	type: Literal["docker_image"] = "docker_image"
	image: str
	working_dir: str = "/"

	@model_validator(mode="after")
	def _validate_target(self) -> "DockerImageOracleTargetConfig":
		self.image = self.image.strip()
		if not self.image:
			raise ValueError("oracle target image must not be empty")

		working_dir_text = self.working_dir.strip()
		working_dir = PurePosixPath(working_dir_text)
		if not working_dir_text or not working_dir.is_absolute():
			raise ValueError("oracle target working_dir must be an absolute POSIX path")

		self.working_dir = working_dir.as_posix()
		return self


OracleTargetConfig = Annotated[
	LocalOracleTargetConfig | TaskOracleTargetConfig | DockerImageOracleTargetConfig,
	Field(discriminator="type"),
]


class RuntimeConfig(_Model):
	mode: RuntimeMode
	image: str | None = None
	timeout_ms: int = DEFAULT_TIMEOUT_MS
	gpu: bool = False
	interactive: bool = False
	commit_before_oracle: bool = True
	keep_committed_snapshot: bool = True
	# Also copy the bind-mounted workspace into the snapshot, so it can be inspected later.
	include_workspace_in_snapshot: bool = True
	snapshot_timeout_seconds: float = 3600.0

	@model_validator(mode="after")
	def _normalize(self) -> "RuntimeConfig":
		if self.timeout_ms <= 0:
			raise ValueError("runtime.timeout_ms must be positive")
		if self.snapshot_timeout_seconds <= 0:
			raise ValueError("runtime.snapshot_timeout_seconds must be positive")
		if self.mode == RuntimeMode.LOCAL:
			self.image = None
			self.gpu = False
			self.commit_before_oracle = False
			self.keep_committed_snapshot = False
			self.include_workspace_in_snapshot = False
		return self


class GpuRequirement(_Model):
	count: int = 1
	vram_gb: int | None = None
	architecture: str | None = None

	@model_validator(mode="after")
	def _validate_fields(self) -> "GpuRequirement":
		if self.count <= 0:
			raise ValueError("hardware.gpu.count must be positive")
		if self.vram_gb is not None and self.vram_gb <= 0:
			raise ValueError("hardware.gpu.vram_gb must be positive")
		return self


class HardwareRequirements(_Model):
	memory_gb: int | None = None
	cpu_count: int | None = None
	cpu_features: list[str] = Field(default_factory=list)
	disk_gb: int | None = None
	gpu: GpuRequirement | None = None
	network: bool = False
	notes: str | None = None

	@model_validator(mode="after")
	def _validate_fields(self) -> "HardwareRequirements":
		if self.memory_gb is not None and self.memory_gb <= 0:
			raise ValueError("hardware.memory_gb must be positive")
		if self.cpu_count is not None and self.cpu_count <= 0:
			raise ValueError("hardware.cpu_count must be positive")
		if self.disk_gb is not None and self.disk_gb <= 0:
			raise ValueError("hardware.disk_gb must be positive")
		return self


class ArtifactRequirementsConfig(_Model):
	docker: bool = False
	compose: bool = False
	# Mounts the host's Docker socket, for a task that the run's own Docker daemon cannot serve,
	# such as one that measures Docker itself. The agent can then read the whole host.
	host_docker: bool = False
	hardware: HardwareRequirements | None = None

	@model_validator(mode="after")
	def _normalize(self) -> "ArtifactRequirementsConfig":
		if self.compose or self.host_docker:
			self.docker = True
		return self


class Goal(_Model):
	claim: str
	outputs: str
	variation: str

	@model_validator(mode="after")
	def _validate_fields(self) -> "Goal":
		for name in ("claim", "outputs", "variation"):
			value = getattr(self, name).strip()
			if not value:
				raise ValueError(f"goal.{name} must not be empty")
			setattr(self, name, value)
		return self


class InstructionsConfig(_Model):
	path: str = "README.md"
	required_evidence: list[str] = Field(default_factory=list)

	@model_validator(mode="after")
	def _validate_fields(self) -> "InstructionsConfig":
		path = Path(self.path.strip())
		if not self.path.strip() or path.is_absolute() or ".." in path.parts:
			raise ValueError(
				"run.instructions.path must be a non-empty relative path inside the workspace"
			)
		self.path = path.as_posix()
		self.required_evidence = [item.strip() for item in self.required_evidence if item.strip()]
		return self


class PrepareConfig(_Model):
	"""Changes Cupola makes to the prepared workspace before the agent starts.

	Attributes:
		remove: Workspace paths to delete, such as result files the repository commits, so a
			result the oracle finds was made during the run.
	"""

	remove: list[str] = Field(default_factory=list)

	@model_validator(mode="after")
	def _validate_fields(self) -> "PrepareConfig":
		normalized: list[str] = []
		for item in self.remove:
			path = PurePosixPath(item.strip())
			# The workspace's .git holds the baseline the final workspace capture diffs against.
			if path.is_absolute() or not path.parts or {"..", ".git"} & set(path.parts):
				raise ValueError(
					f"run.prepare.remove entry {item!r} must be a relative path inside the "
					"workspace and outside .git"
				)
			normalized.append(path.as_posix())
		self.remove = normalized
		return self


class PromptConfig(_Model):
	profile: PromptProfile = Field(default=PromptProfile(DEFAULT_PROMPT_PROFILE))
	append: str | None = None

	@model_validator(mode="after")
	def _normalize(self) -> "PromptConfig":
		if self.append is not None:
			self.append = self.append.strip() or None
		return self


class RunConfig(_Model):
	id: str
	source: BenchSource | None = None
	instructions: InstructionsConfig = Field(default_factory=InstructionsConfig)
	runtime: RuntimeConfig
	artifact_requirements: ArtifactRequirementsConfig = Field(
		default_factory=ArtifactRequirementsConfig
	)
	prompt: PromptConfig = Field(default_factory=PromptConfig)
	prepare: PrepareConfig = Field(default_factory=PrepareConfig)
	goal: Goal | None = None

	@model_validator(mode="after")
	def _validate_fields(self) -> "RunConfig":
		self.id = self.id.strip()
		if not self.id:
			raise ValueError("run.id must not be empty")
		return self

	def require_source(self) -> BenchSource:
		if self.source is None:
			raise ValueError(f"run {self.id} is missing source information")
		return self.source


class PromptArgs(_Model):
	task_text: str
	workspace_path: str
	runtime_mode: RuntimeMode
	required_evidence: list[str] = Field(default_factory=list)
	timeout_ms: int | None = None
	interactive: bool = False
	prompt_profile: str = "artifact-eval-v1"
	prompt_append: str | None = None
	refs_path: str | None = None
	host_workspace_path: str = ""
	container_workspace_path: str | None = None
	host_agent_controls_container_shell: bool = False
	host_shell_policy: str = ""


class PromptBundle(_Model):
	profile: PromptProfile
	system_prompt: str
	initial_prompt: str


class AgentFailureCause(str, Enum):
	"""Why an agent failed, as its log or the time limit shows.

	Every cause but agent_waiting comes with a nonzero exit code.
	"""

	# The account's usage limit, quota or rate limit.
	USAGE_LIMIT = "usage_limit"
	# The provider was overloaded or the model was at capacity.
	PROVIDER_CAPACITY = "provider_capacity"
	# The provider refused or flagged the request, such as for cybersecurity risk.
	SAFETY_FILTER = "safety_filter"
	# The harness reported an error that none of the other causes matches.
	AGENT_ERROR = "agent_error"
	# The run's time limit stopped the agent.
	TIMEOUT = "timeout"
	# The log gives no reason.
	UNKNOWN = "unknown"
	# The agent exited with 0 but ended its turn waiting for a wakeup it had scheduled, such as with
	# Claude Code's ScheduleWakeup, which a non-interactive run never delivers.
	AGENT_WAITING = "agent_waiting"


class AgentFailure(_Model):
	cause: AgentFailureCause
	# The provider's or harness's message, on one line, redacted and cut short, or None when the
	# log has none.
	message: str | None = None


class AgentResult(_Model):
	model: str
	exit_code: int
	reasoning_effort: str | None = None
	# The agent's turns as its log reports them, or None when the log reports none.
	message_count: int | None = None
	# The agent's last message, which the report shows as its summary.
	output: str = ""
	# Why the agent exited with a nonzero code, or agent_waiting when it exited with 0 while waiting
	# for a wakeup. None for any other run that exited with 0, and in older runs.
	failure: AgentFailure | None = None


class RuntimeInfo(_Model):
	mode: RuntimeMode
	image: str | None = None
	workspace_mount: str | None = None
	user: str | None = None
	home: str | None = None
	container_id: str | None = None
	saved_image: str | None = None
	# The saved image was deleted after the run, as keep_committed_snapshot = false asks.
	saved_image_deleted: bool = False
	container_stopped: bool = False
	container_removed: bool = False
	# docker commit failed or timed out, so the oracle had no snapshot to run in.
	snapshot_failed: bool = False
	# The snapshot image also holds a copy of the workspace taken before the oracle ran.
	workspace_in_snapshot: bool = False
	# The host path of the socket of the run's own Docker daemon, which the agent used. None when
	# the agent had the host's daemon or no Docker.
	docker_socket: str | None = None


FILE_EVENTS_MODES = ("filtered", "all", "off")
FileEventsMode = Literal["filtered", "all", "off"]


class FileEventsInfo(_Model):
	"""The eBPF recorder of the container's file, exec and fork events."""

	# disabled means --file-events off. unavailable means it could not start. failed means it broke
	# later.
	status: Literal["recorded", "unavailable", "failed", "disabled"]
	reason: str | None = None
	raw_path: str | None = None
	events: int = 0
	lost: int = 0


class TrackedFilesCheck(_Model):
	diff_path: str
	tracked: int
	modified_count: int = 0
	deleted_count: int = 0
	mode_changed_count: int = 0
	# Files whose content could not be read, so neither modified nor deleted is known.
	unreadable_count: int = 0
	# The files Cupola removed before the run, counted by their final state, such as
	# {"same_as_commit": 10}. Empty when it removed none.
	removed_before_run: dict[str, int] = Field(default_factory=dict)


class SystemFilesCheck(_Model):
	diff_path: str
	changed: int
	executables_count: int = 0
	# The files in program directories past the cap, neither checked nor listed.
	executables_omitted: int = 0
	python_startup_count: int = 0
	etc_count: int = 0


class FinalContentInfo(_Model):
	# None when final.diff and final_files.json could not be written.
	diff_path: str | None = None
	files_path: str | None = None
	# None when the archive could not be written.
	workspace_path: str | None = None
	# Why a part of the capture failed. None when every part was written.
	error: str | None = None
	# Entries of final_files.json, and how many of them are not in the diff.
	files: int = 0
	omitted: int = 0
	# Size of final.diff, in bytes.
	bytes: int = 0


class WorkdirSnapshotsInfo(_Model):
	"""Btrfs snapshots of the workspace, one before each agent tool call."""

	# workdir_snapshots.jsonl, one line per snapshot with the tool call it came before.
	index_path: str
	# Kept after the run. Snapshot N is <snapshot_dir>/<N as 6 digits>.
	snapshot_dir: str
	count: int = 0
	tool_count: int = 0
	failed_count: int = 0
	# The snapshot taken after the agent exited, holding its last tool call's effects.
	final_ok: bool = False


class CommandMonitorInfo(_Model):
	run_token: str
	trace_path: str
	command_count: int = 0
	# Commands still running when the broker stopped, which it flushed with end_reason
	# broker_shutdown.
	in_flight_at_stop: int = 0
	tracked_files: TrackedFilesCheck | None = None
	system_files: SystemFilesCheck | None = None
	final_content: FinalContentInfo | None = None
	workdir_snapshots: WorkdirSnapshotsInfo | None = None
	file_events: FileEventsInfo | None = None


class HostDockerContainer(_Model):
	"""A container that appeared on the host Docker daemon during the run."""

	id: str
	name: str
	image: str
	# Docker's state, such as running, exited or created.
	state: str
	running: bool
	removed: bool = False
	# Why docker rm failed, or None.
	remove_error: str | None = None


class HostDockerImage(_Model):
	"""An image that appeared on the host Docker daemon during the run."""

	id: str
	# The repository:tag names, empty for an untagged image.
	tags: list[str] = Field(default_factory=list)
	removed: bool = False
	# Why docker rmi failed, or None.
	remove_error: str | None = None


class HostDockerLeftovers(_Model):
	"""What host_docker_leftovers.json holds, for a task that gives the agent the Docker socket."""

	# When the daemon was listed, before the agent started and after the oracle.
	listed_before_at: datetime | None = None
	listed_after_at: datetime | None = None
	# Whether --cleanup-host-docker asked to remove them.
	cleanup: bool = False
	# Why the daemon could not be listed, in which case containers and images are empty.
	error: str | None = None
	containers: list[HostDockerContainer] = Field(default_factory=list)
	images: list[HostDockerImage] = Field(default_factory=list)


class HostDockerBefore(_Model):
	"""What host_docker_before.json holds, the host daemon's images before the agent started."""

	listed_at: datetime
	# Why docker ps or docker images failed, in which case image_ids is empty.
	error: str | None = None
	# The full ID of each image.
	image_ids: list[str] = Field(default_factory=list)


class HostDockerInfo(_Model):
	"""The counts of host_docker_leftovers.json that RunResult keeps."""

	record_path: str
	containers: int = 0
	running_containers: int = 0
	images: int = 0
	cleanup: bool = False
	removed_containers: int = 0
	removed_images: int = 0
	error: str | None = None


class RunResult(_Model):
	id: str
	status: RunStatus
	started_at: datetime
	finished_at: datetime
	prepare_duration_ms: int = 0
	prepare_breakdown_ms: dict[str, int] = Field(default_factory=dict)
	duration_ms: int
	workspace_path: str
	output_dir: str
	summary_path: str
	prompt_profile: PromptProfile
	runtime: RuntimeInfo
	agent_kind: str = "unknown"
	# How cupola trace export reads runner_output.log, taken from the agent's agent.toml.
	trace_format: str | None = None
	agent: AgentResult
	command_monitor: CommandMonitorInfo | None = None
	# What the run left on the host Docker daemon. None when the task does not set
	# artifact_requirements.docker, when the agent never started, and in older runs.
	host_docker: HostDockerInfo | None = None
	error: str | None = None

	@property
	def log_path(self) -> str:
		return str(Path(self.output_dir) / LOG_BASENAME_TEMPLATE.format(safe_id=safe_name(self.id)))

	@property
	def transcript_path(self) -> str:
		return str(Path(self.output_dir) / TRANSCRIPT_BASENAME)

	@property
	def rendered_log_path(self) -> str:
		return str(Path(self.output_dir) / RENDERED_LOG_BASENAME)

	@property
	def runner_log_path(self) -> str:
		return str(Path(self.output_dir) / RUNNER_LOG_BASENAME)

	@property
	def infra_log_path(self) -> str:
		return str(Path(self.output_dir) / INFRA_LOG_BASENAME)

	@property
	def progress_log_path(self) -> str:
		return str(Path(self.output_dir) / PROGRESS_LOG_BASENAME)


class RunOptions(_Model):
	# The name of an agents/<name>/ directory. See runtime.agents.
	agent_type: str | None = None
	model_name: str | None = None
	interactive: bool = False
	allow_unsafe_local: bool = False
	allow_host_docker: bool = False
	prompt_profile: PromptProfile | None = None
	prompt_append: str | None = None
	cleanup_workspace: bool = False
	delete_image: bool = False
	skip_incompatible: bool = False
	monitor_commands: bool = False
	monitor_socket_root: str | None = None
	# Snapshot the workspace with btrfs before every agent tool call. Only for task monitor.
	workdir_snapshots: bool = False
	# Record file events with eBPF in monitored Docker runs.
	file_events: FileEventsMode = "filtered"
	trajectory_audit: bool = False
	oracle_fail_fast: bool = False
	# Remove what the run left on the host Docker daemon, for a task that sets
	# artifact_requirements.docker. Without it, the leftovers are only recorded.
	cleanup_host_docker: bool = False


class UpstreamSourceType(str, Enum):
	LOCAL = "local"
	GIT = "git"
	ARCHIVE = "archive"


class OracleStatus(str, Enum):
	SUCCESS = "success"
	ERROR = "error"
	PENDING = "pending"


class OracleFailureMode(str, Enum):
	FAIL_FAST = "fail_fast"
	CONTINUE = "continue"


class TaskStatus(str, Enum):
	SUCCESS = "success"
	ERROR = "error"
	INTERRUPTED = "interrupted"
	PENDING = "pending"


class OraclePhaseTargetsConfig(_Model):
	env_setup: str = "task"
	artifact_build: str = "task"
	benchmark_prep: str = "task"
	experiment_runs: str = "task"

	@model_validator(mode="after")
	def _validate_names(self) -> "OraclePhaseTargetsConfig":
		for field_name in (
			OraclePhaseName.ENV_SETUP,
			OraclePhaseName.ARTIFACT_BUILD,
			OraclePhaseName.BENCHMARK_PREP,
			OraclePhaseName.EXPERIMENT_RUNS,
		):
			target_name = getattr(self, field_name).strip()
			if not target_name:
				raise ValueError(f"oracle.phase_targets.{field_name} must not be empty")
			setattr(self, field_name, target_name)

		return self

	def target_for_phase(self, phase_name: OraclePhaseName) -> str:
		"""Returns the configured target for an oracle phase."""
		targets = {
			OraclePhaseName.ENV_SETUP: self.env_setup,
			OraclePhaseName.ARTIFACT_BUILD: self.artifact_build,
			OraclePhaseName.BENCHMARK_PREP: self.benchmark_prep,
			OraclePhaseName.EXPERIMENT_RUNS: self.experiment_runs,
		}

		try:
			return targets[phase_name]
		except KeyError as exc:
			raise ValueError(f"unknown oracle phase: {phase_name}") from exc


class OracleConfig(_Model):
	expected_score: int = 4
	placeholder: bool = False
	notes: str | None = None
	targets: dict[str, OracleTargetConfig] = Field(default_factory=dict)
	phase_targets: OraclePhaseTargetsConfig = Field(default_factory=OraclePhaseTargetsConfig)

	@model_validator(mode="before")
	@classmethod
	def _ignore_removed_fields(cls, values: object) -> object:
		if not isinstance(values, dict):
			return values
		if "runtime" in values:
			raise ValueError(
				"oracle.runtime was removed; define oracle.targets and oracle.phase_targets"
			)
		cleaned = dict(values)
		for key in (
			"phases",
			"score_mode",
			"failure_mode",
			OraclePhaseName.ENV_SETUP,
			OraclePhaseName.ARTIFACT_BUILD,
			OraclePhaseName.BENCHMARK_PREP,
			OraclePhaseName.EXPERIMENT_RUNS,
		):
			cleaned.pop(key, None)
		return cleaned

	@model_validator(mode="after")
	def _validate_config(self) -> "OracleConfig":
		"""Checks the oracle settings and adds the local and task targets when task.toml leaves them
		out.

		expected_score must be positive, and a target name may not be empty or start or end with
		whitespace. The names local and task are kept for targets of those types. Each phase in
		phase_targets must name a known target. Blank notes become None.
		"""
		if self.expected_score <= 0:
			raise ValueError("oracle.expected_score must be positive")

		if self.notes is not None:
			self.notes = self.notes.strip() or None

		targets = dict(self.targets)

		for target_name in targets:
			if not target_name or target_name.strip() != target_name:
				raise ValueError(
					"oracle target names must be non-empty "
					"and must not contain surrounding whitespace"
				)

		local_target = targets.get("local")
		if local_target is None:
			targets["local"] = LocalOracleTargetConfig()
		elif not isinstance(
			local_target,
			LocalOracleTargetConfig,
		):
			raise ValueError('oracle target "local" is reserved for type = "local"')

		task_target = targets.get("task")
		if task_target is None:
			targets["task"] = TaskOracleTargetConfig()
		elif not isinstance(
			task_target,
			TaskOracleTargetConfig,
		):
			raise ValueError('oracle target "task" is reserved for type = "task"')

		for phase_name in (
			OraclePhaseName.ENV_SETUP,
			OraclePhaseName.ARTIFACT_BUILD,
			OraclePhaseName.BENCHMARK_PREP,
			OraclePhaseName.EXPERIMENT_RUNS,
		):
			target_name = self.phase_targets.target_for_phase(phase_name)
			if target_name not in targets:
				raise ValueError(
					f"oracle.phase_targets.{phase_name} references unknown target {target_name!r}"
				)

		self.targets = targets
		return self

	@model_validator(mode="after")
	def _validate_score(self) -> "OracleConfig":
		if self.expected_score <= 0:
			raise ValueError("oracle.expected_score must be positive")
		if self.notes is not None:
			self.notes = self.notes.strip() or None
		return self


class UpstreamConfig(_Model):
	source_type: UpstreamSourceType | None = None
	path: str | None = None
	url: str | None = None
	ref: str | None = None
	requested_ref: str | None = None
	resolved_at: str | None = None
	artifact_mode: ArtifactMode = ArtifactMode.UPSTREAM
	notes: str | None = None

	@property
	def uses_local_artifact(self) -> bool:
		"""Whether the task's local artifact/ directory feeds the task source."""
		return self.artifact_mode in (ArtifactMode.LOCAL, ArtifactMode.OVERLAY)


class PaperConfig(_Model):
	url: str
	sha256: str
	title: str | None = None
	version: str | None = None
	venue: str | None = None
	notes: str | None = None

	@model_validator(mode="after")
	def _validate_fields(self) -> "PaperConfig":
		self.url = self.url.strip()
		if not self.url.startswith(("http://", "https://")):
			raise ValueError("paper.url must be an absolute http(s) URL")
		self.sha256 = self.sha256.strip().lower()
		if not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
			raise ValueError("paper.sha256 must be a 64-character hex SHA-256 digest")
		for name in ("title", "version", "venue", "notes"):
			value = getattr(self, name)
			if value is not None:
				setattr(self, name, value.strip() or None)
		return self


class TaskManifest(_Model):
	id: str
	goal: Goal
	run: RunConfig
	oracle: OracleConfig = Field(default_factory=OracleConfig)
	upstream: UpstreamConfig = Field(default_factory=UpstreamConfig)
	paper: PaperConfig

	@model_validator(mode="after")
	def _validate_task(self) -> "TaskManifest":
		self.id = self.id.strip()
		if not self.id:
			raise ValueError("task id must not be empty")
		if self.run.id != self.id:
			self.run = self.run.model_copy(update={"id": self.id})
		if self.run.goal is None:
			self.run.goal = self.goal
		return self


class OracleInput(BaseModel):
	model_config = ConfigDict(
		extra="forbid",
		arbitrary_types_allowed=True,
	)

	task_dir: Path
	artifact_dir: Path
	workspace_dir: Path
	output_dir: Path
	# Only local and overlay tasks keep their artifact in artifact_dir.
	artifact_mode: ArtifactMode = ArtifactMode.UPSTREAM

	oracle_targets: dict[str, OracleTargetConfig]
	oracle_phase_targets: OraclePhaseTargetsConfig
	# The task sets artifact_requirements.docker, so its check container gets a Docker socket: the
	# host's for a host_docker task, otherwise runtime_result.runtime.docker_socket while it exists.
	needs_docker: bool = False
	host_docker: bool = False

	runtime_result: RunResult | None = None
	runtime_registry: object | None = None
	runtime_session: object | None = None
	runtime_backend: object | None = None


class OracleCheckStatus(str, Enum):
	"""Final status of one oracle check, as the phase report gives it."""

	PASSED = "passed"
	FAILED = "failed"
	WARNING = "warning"


class OracleCheckResult(_Model):
	"""Outcome of one check inside an oracle phase.

	Attributes:
		name: Check name the oracle gave it.
		status: Final status, where a failed optional check is a warning.
		optional: Whether the check only informs and does not decide the phase.
		message: The check's message or error, truncated when long.
	"""

	name: str
	status: OracleCheckStatus
	optional: bool = False
	message: str = ""


class OraclePhaseResult(_Model):
	phase: str
	status: OracleStatus
	summary: str = ""
	error: str | None = None
	checks: list[OracleCheckResult] = Field(default_factory=list)


class OracleResult(_Model):
	status: OracleStatus
	score: int | None = None
	summary: str = ""
	phases: list[OraclePhaseResult] = Field(default_factory=list)
	artifacts: dict[str, str] = Field(default_factory=dict)
	error: str | None = None


class TaskRunResult(BaseModel):
	model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

	status: TaskStatus
	finished_at: datetime
	case_dir: str
	# None for a task without a bundled artifact/ directory, such as one cloned from git.
	artifact_dir: str | None
	output_dir: str
	goal: Goal
	runtime_result: RunResult
	oracle_result: OracleResult

	@computed_field  # type: ignore[prop-decorator]
	@property
	def id(self) -> str:
		return self.runtime_result.id

	@computed_field  # type: ignore[prop-decorator]
	@property
	def started_at(self) -> datetime:
		return self.runtime_result.started_at

	@computed_field  # type: ignore[prop-decorator]
	@property
	def workspace_dir(self) -> str:
		return self.runtime_result.workspace_path


class OracleScoreMode(str, Enum):
	PHASE_COUNT = "phase_count"
