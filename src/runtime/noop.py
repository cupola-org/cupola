"""Runs tasks with the noop harness, which does no work, and tabulates which oracle phases pass.

This measures the oracle, not an agent. A phase that passes when nothing was done checks something
the workspace already had. The scores never fail the command, only a run that could not happen
does.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from config import AppState
from constants import NOOP_AGENT, NOOP_SUMMARY_ROOT, ORACLE_RESULT_FILENAME, OraclePhaseName
from evaluator.authoring.validate import validate_task_bundle
from evaluator.loader import load_task_spec
from evaluator.registry import TaskListing, list_tasks
from models import RunOptions, RuntimeMode
from project_config import ProjectState

from .task_runner import run_task
from .tasks import run_config_from_manifest

# The model run_metadata.json records. The noop harness never reads it.
NOOP_MODEL = "none"
NOOP_SUMMARY_FILENAME = "noop_summary.csv"
PHASES = tuple(phase.value for phase in OraclePhaseName)
_PHASE_LABELS = ("ev", "ab", "bp", "er")
_NAME_WIDTH = 20
_ERROR_CELL = "er"


@dataclass(frozen=True)
class NoopRow:
	"""One task's noop run.

	Attributes:
		task: The task id.
		scores: 1 or 0 for each of PHASES, or None when the run could not happen.
		error: Why the run could not happen, None when it did.
		output_dir: The run directory, None when the run stopped before it was made.
	"""

	task: str
	scores: tuple[int, ...] | None
	error: str | None = None
	output_dir: Path | None = None

	@property
	def total(self) -> int | None:
		return None if self.scores is None else sum(self.scores)


def phase_scores(oracle_result_path: Path) -> tuple[int, ...]:
	"""Returns 1 for each of PHASES that passed in an oracle_result.json, and 0 for the others.

	A phase the file does not list, e.g. after the oracle itself failed, scores 0.
	"""
	result = json.loads(oracle_result_path.read_text(encoding="utf-8"))
	passed = {
		phase.get("phase") for phase in result.get("phases", []) if phase.get("status") == "success"
	}
	return tuple(int(phase in passed) for phase in PHASES)


def render_table(rows: Sequence[NoopRow]) -> str:
	"""Renders the rows as the screen table, with the reasons for failed runs below it.

	Names are cut to 20 characters and right-justified, phase cells are 2 wide, the total is 5
	wide, and columns are two spaces apart. A run that could not happen shows er in every cell.
	"""
	lines = ["  ".join([f"{'task':>{_NAME_WIDTH}}", *_PHASE_LABELS, f"{'total':>5}"])]
	for row in rows:
		cells = (
			[str(score) for score in row.scores]
			if row.scores is not None
			else [_ERROR_CELL] * len(PHASES)
		)
		total = _ERROR_CELL if row.total is None else str(row.total)
		lines.append(
			"  ".join(
				[
					f"{row.task[:_NAME_WIDTH]:>{_NAME_WIDTH}}",
					*(f"{c:>2}" for c in cells),
					f"{total:>5}",
				]
			)
		)
	failed = [row for row in rows if row.error is not None]
	if failed:
		lines.append("")
		lines.extend(f"{row.task}: {row.error}" for row in failed)
	return "\n".join(lines) + "\n"


def write_summary_csv(rows: Sequence[NoopRow], path: Path) -> None:
	"""Writes the rows with full task names, and empty cells and error as the total for a failed run."""
	path.parent.mkdir(parents=True, exist_ok=True)
	with path.open("w", encoding="utf-8", newline="") as handle:
		writer = csv.writer(handle, lineterminator="\n")
		writer.writerow(["task", *PHASES, "total"])
		for row in rows:
			if row.scores is None:
				writer.writerow([row.task, *([""] * len(PHASES)), "error"])
			else:
				writer.writerow([row.task, *row.scores, row.total])


def summary_path(started: datetime) -> Path:
	"""Returns ~/.cache/cupola/noop/<start time>/noop_summary.csv, the time named like a run directory.

	It is outside the task-runs directory, so nothing that lists runs takes noop for a task.
	"""
	stamp = started.astimezone(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S_%f")
	return Path(NOOP_SUMMARY_ROOT).expanduser() / stamp / NOOP_SUMMARY_FILENAME


def noop_options(task_dir: Path, *, keep_image: bool) -> RunOptions:
	"""The options of a noop run, as for a monitored run of a real agent.

	The monitors run when the task runs in Docker, since they cannot watch a local run. The host
	and its Docker daemon are allowed, since no agent code runs. The run's image is deleted unless
	keep_image is set, and the workspace always is.
	"""
	task = load_task_spec(task_dir)
	docker = run_config_from_manifest(task_dir, task).runtime.mode == RuntimeMode.DOCKER
	return RunOptions(
		agent_type=NOOP_AGENT,
		model_name=NOOP_MODEL,
		allow_unsafe_local=True,
		allow_host_docker=True,
		cleanup_workspace=True,
		delete_image=not keep_image,
		monitor_commands=docker,
	)


def run_noop(
	context: AppState,
	task_id: str,
	task_dir: Path,
	*,
	keep_image: bool = False,
	on_output_dir: Callable[[Path], None] | None = None,
) -> NoopRow:
	"""Runs one task with the noop harness and reads its phase scores from oracle_result.json.

	A run that raises, or that ends without an oracle_result.json, could not happen, and the row
	keeps the reason. An interrupt is raised again.
	"""
	try:
		options = noop_options(task_dir, keep_image=keep_image)
		result = run_task(context, task_dir, options=options, on_output_dir=on_output_dir)
	except Exception as exc:
		# Any failure ends this run only, so a sweep over every task goes on.
		return NoopRow(task_id, None, error=_first_line(f"{type(exc).__name__}: {exc}"))
	output_dir = Path(result.output_dir)
	oracle_result = output_dir / ORACLE_RESULT_FILENAME
	if not oracle_result.is_file():
		reason = result.runtime_result.error or "the oracle did not run"
		return NoopRow(task_id, None, error=_first_line(reason), output_dir=output_dir)
	return NoopRow(task_id, phase_scores(oracle_result), output_dir=output_dir)


def split_valid_tasks(state: ProjectState) -> tuple[list[TaskListing], list[str]]:
	"""Returns the tasks cupola task list --validate marks valid, and the ids of the others."""
	valid: list[TaskListing] = []
	invalid: list[str] = []
	for listing in list_tasks(state):
		if validate_task_bundle(listing.path).ok:
			valid.append(listing)
		else:
			invalid.append(listing.task_id)
	return valid, invalid


def _first_line(text: str) -> str:
	return text.strip().splitlines()[0] if text.strip() else text
