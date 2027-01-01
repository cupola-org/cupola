"""Runs oracle phases and saves their results."""

from __future__ import annotations

import json
import logging
import traceback
from pathlib import Path
from typing import Any, Sequence

from constants import ORACLE_RESULT_FILENAME
from models import (
	OracleCheckResult,
	OracleCheckStatus,
	OracleFailureMode,
	OracleInput,
	OraclePhaseResult,
	OracleResult,
	OracleStatus,
)

from .. import artifact_dir_for
from ..loader import load_task_spec
from .discovery import (
	DiscoveredOracleClass,
	discover_oracle_classes_in_scope,
	oracle_import_scope,
	oracle_root_for,
)
from .oracle_checks_runtime import (
	OracleRuntimeRegistry,
	build_oracle_runtime_registry,
)
from .reporting import OracleReport, log_oracle_report

_SKIPPED_PHASE_SUMMARY = "skipped because a previous phase failed"

# Keeps oracle_result.json small when a check returns a long log as its message.
MAX_CHECK_MESSAGE_CHARS = 2000
_TRUNCATED_SUFFIX = " ... [truncated]"


def _truncate_message(message: str) -> str:
	"""Shortens a check message to at most MAX_CHECK_MESSAGE_CHARS characters."""
	if len(message) <= MAX_CHECK_MESSAGE_CHARS:
		return message
	return message[: MAX_CHECK_MESSAGE_CHARS - len(_TRUNCATED_SUFFIX)] + _TRUNCATED_SUFFIX


def _check_results_from_report(report: OracleReport) -> list[OracleCheckResult]:
	"""Converts the entries of a check report into check results."""
	return [
		OracleCheckResult(
			name=entry.name,
			status=OracleCheckStatus(entry.outcome.value),
			optional=entry.optional,
			message=_truncate_message(entry.message),
		)
		for entry in report.results
	]


def _phase_result_from_report(
	name: str,
	report: OracleReport,
) -> OraclePhaseResult:
	"""Converts a check report into a phase result."""
	status = OracleStatus.SUCCESS if report.ok else OracleStatus.ERROR
	summary = "all checks passed" if report.ok else "one or more checks failed"
	return OraclePhaseResult(
		phase=name,
		status=status,
		summary=summary,
		checks=_check_results_from_report(report),
	)


def run_oracle_classes(
	context: OracleInput,
	*,
	classes: Sequence[DiscoveredOracleClass],
	failure_mode: OracleFailureMode | str = OracleFailureMode.CONTINUE,
) -> OracleResult:
	"""Runs the discovered oracle phases in their configured order.

	An unexpected exception in a phase becomes that phase's result and does not stop the loop. In
	fail-fast mode, the phases after the first failure are recorded as pending.

	Args:
		context: Paths and runtime state shared by all phases.
		classes: Phase classes in run order.
		failure_mode: Whether evaluation stops after the first failed phase.

	Returns:
		The aggregate oracle result.
	"""
	mode = OracleFailureMode(failure_mode)
	results: list[OraclePhaseResult] = []
	failed_phases: list[str] = []

	for index, definition in enumerate(classes):
		logger = logging.getLogger(f"oracle.{definition.name}")

		try:
			instance = definition.cls(
				context=context,
				logger=logger,
			)
			report = instance.report()
			log_oracle_report(
				logger,
				label=definition.name,
				report=report,
				verbose=False,
			)
			phase_result = _phase_result_from_report(
				definition.name,
				report,
			)
		except Exception as exc:
			# Keep an aggregate result even when a phase raises.
			phase_result = OraclePhaseResult(
				phase=definition.name,
				status=OracleStatus.ERROR,
				summary="phase raised an unexpected exception",
				error=f"{type(exc).__name__}: {exc}",
			)

		results.append(phase_result)
		if phase_result.status != OracleStatus.SUCCESS:
			failed_phases.append(definition.name)

		if phase_result.status != OracleStatus.SUCCESS and mode == OracleFailureMode.FAIL_FAST:
			# Pending entries keep the full list of phases in the result.
			results.extend(_pending_phase_result(pending.name) for pending in classes[index + 1 :])
			break

	score = sum(1 for result in results if result.status == OracleStatus.SUCCESS)
	overall_status = OracleStatus.SUCCESS if score == len(classes) else OracleStatus.ERROR

	return OracleResult(
		status=overall_status,
		score=score,
		summary=f"Passed {score}/{len(classes)} phases.",
		phases=results,
		error=(
			None if score == len(classes) else f"oracle failed phases: {', '.join(failed_phases)}"
		),
	)


def _pending_phase_result(name: str) -> OraclePhaseResult:
	"""Creates the result for a phase skipped by fail-fast execution."""
	return OraclePhaseResult(
		phase=name,
		status=OracleStatus.PENDING,
		summary=_SKIPPED_PHASE_SUMMARY,
	)


def _resolve_workspace_dir(
	*,
	task_root: Path,
	artifact_dir: Path,
	runtime_result: Any,
	explicit_workspace_dir: Path | None,
) -> Path:
	"""Resolves the workspace the oracle phases use.

	It uses the workspace the caller passes, else the workspace the task runtime recorded, else the
	task's artifact directory when present, else the task root.

	Args:
		task_root: Root directory of the task.
		artifact_dir: Expected artifact directory of the task.
		runtime_result: Task result that may record a workspace path.
		explicit_workspace_dir: Workspace the caller passes.

	Returns:
		The resolved workspace path.
	"""
	if explicit_workspace_dir is not None:
		return explicit_workspace_dir.expanduser().resolve(strict=False)

	runtime_workspace = (
		None if runtime_result is None else getattr(runtime_result, "workspace_path", None)
	)
	if runtime_workspace:
		return Path(str(runtime_workspace)).expanduser().resolve(strict=False)

	if artifact_dir.exists():
		return artifact_dir

	return task_root


def run_oracle(
	task_dir: Path,
	*,
	runtime_result: Any,
	output_dir: Path,
	task: Any = None,
	workspace_dir: Path | None = None,
	runtime_session: Any | None = None,
	runtime_backend: Any | None = None,
	failure_mode: OracleFailureMode = OracleFailureMode.CONTINUE,
) -> OracleResult:
	"""Loads and runs all oracle phases of a task.

	Closing the runtime registry closes every target executor made during the run, and a failure to
	close is only logged. A failure to write the final result is also only logged, and the result is
	still returned to the caller.

	Args:
		task_dir: Root directory of the task.
		runtime_result: Result of the task runtime, when there is one.
		output_dir: Directory for oracle output.
		task: Loaded task specification, or None to load it from disk.
		workspace_dir: Workspace override.
		runtime_session: Active runtime session for oracle checks.
		runtime_backend: Backend of that session.
		failure_mode: Whether evaluation stops after the first failed phase.

	Returns:
		The aggregate oracle result.
	"""
	task_root = task_dir.resolve()
	out_dir = output_dir.resolve()
	out_dir.mkdir(parents=True, exist_ok=True)

	runtime_registry: OracleRuntimeRegistry | None = None

	try:
		spec = task or load_task_spec(task_root)
		if spec.oracle is None:
			raise RuntimeError(f"task {spec.id!r} does not define an oracle configuration")

		artifact_dir = artifact_dir_for(task_root)
		resolved_workspace_dir = _resolve_workspace_dir(
			task_root=task_root,
			artifact_dir=artifact_dir,
			runtime_result=runtime_result,
			explicit_workspace_dir=workspace_dir,
		)

		context = OracleInput(
			task_dir=task_root,
			artifact_dir=artifact_dir,
			workspace_dir=resolved_workspace_dir,
			output_dir=out_dir,
			artifact_mode=spec.upstream.artifact_mode,
			oracle_targets=spec.oracle.targets,
			oracle_phase_targets=spec.oracle.phase_targets,
			needs_docker=spec.run.artifact_requirements.docker,
			host_docker=spec.run.artifact_requirements.host_docker,
			runtime_result=runtime_result,
			runtime_session=runtime_session,
			runtime_backend=runtime_backend,
		)

		# Build one registry for this oracle run. It creates each executor when first needed.
		runtime_registry = build_oracle_runtime_registry(context)
		context.runtime_registry = runtime_registry

		oracle_root = oracle_root_for(task_root)
		with oracle_import_scope(
			task_root,
			oracle_root.name,
		):
			classes = discover_oracle_classes_in_scope(
				task_root,
				oracle_root,
			)
			result = run_oracle_classes(
				context,
				classes=classes,
				failure_mode=failure_mode,
			)
	except Exception as exc:
		# Report setup, discovery, and run failures as an OracleResult, so callers never see the
		# exception.
		traceback_text = traceback.format_exc()
		result = OracleResult(
			status=OracleStatus.ERROR,
			score=0,
			summary="Oracle evaluation failed.",
			error=(f"{type(exc).__name__}: {exc}\n{traceback_text}"),
		)
	finally:
		if runtime_registry is not None:
			try:
				runtime_registry.close()
			except Exception:
				# Cleanup failures must not replace the evaluation result.
				logging.getLogger(__name__).exception("failed to close oracle runtime registry")

	try:
		(out_dir / ORACLE_RESULT_FILENAME).write_text(
			json.dumps(
				result.model_dump(mode="json"),
				indent=2,
			),
			encoding="utf-8",
		)
	except Exception:
		# The caller still gets the in-memory result when writing the file fails.
		logging.getLogger(__name__).exception(
			"failed to write oracle result file to %s",
			out_dir,
		)

	return result
