from __future__ import annotations

from enum import Enum


class OraclePhaseName(str, Enum):
	"""Identifies a supported oracle evaluation phase."""

	ENV_SETUP = "env_setup"
	ARTIFACT_BUILD = "artifact_build"
	BENCHMARK_PREP = "benchmark_prep"
	EXPERIMENT_RUNS = "experiment_runs"


DEFAULT_TIMEOUT_MS: int = 345_600_000
DEFAULT_DOCKER_IMAGE: str = "agent-env:latest"
DEFAULT_PROMPT_PROFILE: str = "artifact-eval-v1"
# The harness that does no work, for cupola task noop. Benchmark summaries leave its runs out.
NOOP_AGENT: str = "noop"
# Where cupola task noop --all writes its summaries, next to the default task-runs directory.
NOOP_SUMMARY_ROOT: str = "~/.cache/cupola/noop"
DEFAULT_OUTPUTS_DIR: str = "./outputs"
# Agents can see workspace paths, since a task that uses docker mounts the workspace at its host
# path. So the default root must not name the benchmark.
DEFAULT_EPHEMERAL_WORKSPACE_ROOT: str = "/tmp/workspaces"
DEFAULT_MONITOR_SOCKET_ROOT_DIR: str = "/tmp/run-sockets"

TASK_MANIFEST_FILENAME: str = "task.toml"
ORACLE_RESULT_FILENAME: str = "oracle_result.json"

ARTIFACT_DIRNAME: str = "artifact"
ORACLE_DIRNAME: str = "oracles"
REFS_DIRNAME: str = "refs"
# Output file, relative to the workspace, that the starter oracles of a new task compare.
DEFAULT_EXPECTED_OUTPUT_PATH: str = "results/output.txt"

DEFAULT_ORACLE_CHECK_TIMEOUT: float = 5.0
DEFAULT_ORACLE_BUILD_TIMEOUT: float = 60.0
SUBPROCESS_WAIT_TIMEOUT: float = 5.0

PROMPT_BASENAME_TEMPLATE = "run_prompt_{safe_id}.md"
LOG_BASENAME_TEMPLATE = "run_log_{safe_id}.log"
REPORT_BASENAME_TEMPLATE = "run_report_{safe_id}.md"
# What a run is, written to its output directory before the agent starts.
RUN_METADATA_BASENAME = "run_metadata.json"
# What a run left on the host Docker daemon, written after the oracle for a task that uses Docker.
HOST_DOCKER_LEFTOVERS_BASENAME = "host_docker_leftovers.json"
# The images on the host Docker daemon before the agent started, for the oracle of a task that uses
# Docker.
HOST_DOCKER_BEFORE_BASENAME = "host_docker_before.json"
TRANSCRIPT_BASENAME = "agent_transcript.jsonl"
RENDERED_LOG_BASENAME = "agent_rendered.log"
RUNNER_LOG_BASENAME = "runner_output.log"
INFRA_LOG_BASENAME = "infra.log"
PROGRESS_LOG_BASENAME = "progress.log"
TOOL_OUTPUT_DIRNAME = "artifacts/tool-output"
MONITOR_DIRNAME = "monitor"
LIVE_EVENT_DIRNAME = ".cupola-live"
LIVE_TRANSCRIPT_BASENAME = "agent_events.jsonl"
LIVE_RENDERED_BASENAME = "agent_rendered.log"

DEFAULT_TASK_TEMPLATE = (
	"You are asked to follow the artifact instructions in {file_path} to set up, install, "
	"build, and reproduce the results for this repository inside the benchmark-provided "
	"execution environment. Execute all required verification steps and complete the task "
	"without skipping long-running commands."
)

LOG_OUTPUT_TRUNCATE_BYTES = 50_000
# The longest agent summary result.jsonl and the report keep, in characters.
AGENT_SUMMARY_MAX_CHARS = 8_000
# The longest provider message an agent failure keeps, in characters.
AGENT_FAILURE_MESSAGE_MAX_CHARS = 300
DISPLAY_TOOL_OUTPUT_INLINE_BYTES = 32 * 1024
DISPLAY_TOOL_OUTPUT_HEAD_LINES = 20
DISPLAY_TOOL_OUTPUT_TAIL_LINES = 20
