from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from evaluator.oracles import execution as oracle_execution
from evaluator.oracles.discovery import DiscoveredOracleClass
from evaluator.oracles.reporting import CheckEntry, CheckOutcome, OracleReport
from models import (
	OracleCheckStatus,
	OracleConfig,
	OracleFailureMode,
	OracleInput,
	OracleStatus,
)
from models import OracleResult as RealOracleResult


@dataclass
class PhaseResult:
	phase: str
	status: OracleStatus
	summary: str = ""
	error: str | None = None
	checks: list[str] | None = None


@dataclass
class OracleResult:
	status: OracleStatus
	score: int | None = None
	summary: str = ""
	phases: list[PhaseResult] = None
	error: str | None = None


class DummyReport:
	def __init__(self, ok: bool, label: str):
		self.ok = ok
		self.results = [CheckEntry(name=label, outcome=CheckOutcome.PASSED, message="ok")]


class DummyPhase:
	def __init__(self, context, logger, *, ok: bool, label: str):
		self.context = context
		self.logger = logger
		self._ok = ok
		self._label = label

	def report(self):
		return DummyReport(self._ok, self._label)


class PassingPhase(DummyPhase):
	def __init__(self, context, logger):
		super().__init__(context, logger, ok=True, label="pass")


class FailingPhase(DummyPhase):
	def __init__(self, context, logger):
		super().__init__(context, logger, ok=False, label="fail")


class RuntimeErrorPhase(DummyPhase):
	def __init__(self, context, logger):
		raise RuntimeError("boom")


def _context(tmp_path: Path) -> OracleInput:
	oracle_config = OracleConfig()

	return OracleInput(
		task_dir=tmp_path,
		artifact_dir=tmp_path / "artifact",
		workspace_dir=tmp_path / "workspace",
		output_dir=tmp_path / "output",
		oracle_targets=oracle_config.targets,
		oracle_phase_targets=oracle_config.phase_targets,
		runtime_registry=None,
	)


def _classes(*phase_classes):
	keys = [
		("env_setup",),
		("artifact_build",),
		("benchmark_prep",),
		("experiment_runs",),
	]
	return [
		DiscoveredOracleClass(key=key, priority=index, cls=cls)
		for index, (key, cls) in enumerate(zip(keys, phase_classes, strict=True), start=1)
	]


def test_score_all_oracles_pass(monkeypatch, tmp_path: Path) -> None:
	monkeypatch.setattr(oracle_execution, "OraclePhaseResult", PhaseResult)
	monkeypatch.setattr(oracle_execution, "OracleResult", OracleResult)

	result = oracle_execution.run_oracle_classes(
		_context(tmp_path),
		classes=_classes(PassingPhase, PassingPhase, PassingPhase, PassingPhase),
		failure_mode=OracleFailureMode.FAIL_FAST,
	)

	assert result.status == OracleStatus.SUCCESS
	assert result.score == 4
	assert [phase.status for phase in result.phases] == [
		OracleStatus.SUCCESS,
		OracleStatus.SUCCESS,
		OracleStatus.SUCCESS,
		OracleStatus.SUCCESS,
	]


def test_score_partial_oracles_pass_in_continue_mode(monkeypatch, tmp_path: Path) -> None:
	monkeypatch.setattr(oracle_execution, "OraclePhaseResult", PhaseResult)
	monkeypatch.setattr(oracle_execution, "OracleResult", OracleResult)

	result = oracle_execution.run_oracle_classes(
		_context(tmp_path),
		classes=_classes(PassingPhase, FailingPhase, PassingPhase, PassingPhase),
		failure_mode=OracleFailureMode.CONTINUE,
	)

	assert result.status == OracleStatus.ERROR
	assert result.score == 3
	assert [phase.status for phase in result.phases] == [
		OracleStatus.SUCCESS,
		OracleStatus.ERROR,
		OracleStatus.SUCCESS,
		OracleStatus.SUCCESS,
	]


def test_score_zero_when_all_oracles_fail_in_continue_mode(monkeypatch, tmp_path: Path) -> None:
	monkeypatch.setattr(oracle_execution, "OraclePhaseResult", PhaseResult)
	monkeypatch.setattr(oracle_execution, "OracleResult", OracleResult)

	result = oracle_execution.run_oracle_classes(
		_context(tmp_path),
		classes=_classes(FailingPhase, FailingPhase, FailingPhase, FailingPhase),
		failure_mode=OracleFailureMode.CONTINUE,
	)

	assert result.status == OracleStatus.ERROR
	assert result.score == 0
	assert all(phase.status == OracleStatus.ERROR for phase in result.phases)


def test_fail_fast_marks_remaining_oracles_pending(monkeypatch, tmp_path: Path) -> None:
	monkeypatch.setattr(oracle_execution, "OraclePhaseResult", PhaseResult)
	monkeypatch.setattr(oracle_execution, "OracleResult", OracleResult)

	result = oracle_execution.run_oracle_classes(
		_context(tmp_path),
		classes=_classes(FailingPhase, PassingPhase, PassingPhase, PassingPhase),
		failure_mode=OracleFailureMode.FAIL_FAST,
	)

	assert result.status == OracleStatus.ERROR
	assert result.score == 0
	assert [phase.status for phase in result.phases] == [
		OracleStatus.ERROR,
		OracleStatus.PENDING,
		OracleStatus.PENDING,
		OracleStatus.PENDING,
	]


def test_requirements_exception_is_captured(monkeypatch, tmp_path: Path) -> None:
	monkeypatch.setattr(oracle_execution, "OraclePhaseResult", PhaseResult)
	monkeypatch.setattr(oracle_execution, "OracleResult", OracleResult)

	result = oracle_execution.run_oracle_classes(
		_context(tmp_path),
		classes=_classes(RuntimeErrorPhase, PassingPhase, PassingPhase, PassingPhase),
		failure_mode=OracleFailureMode.FAIL_FAST,
	)

	assert result.status == OracleStatus.ERROR
	assert result.phases[0].error == "RuntimeError: boom"
	assert [phase.status for phase in result.phases] == [
		OracleStatus.ERROR,
		OracleStatus.PENDING,
		OracleStatus.PENDING,
		OracleStatus.PENDING,
	]


class MixedChecksPhase:
	def __init__(self, context, logger):
		self.context = context

	def report(self) -> OracleReport:
		return OracleReport(
			results=(
				CheckEntry(name="builds", outcome=CheckOutcome.PASSED, message="ok"),
				CheckEntry(name="speedup", outcome=CheckOutcome.FAILED, message="x" * 5000),
				CheckEntry(
					name="docs", outcome=CheckOutcome.WARNING, message="missing", optional=True
				),
			)
		)


def test_phase_result_keeps_each_check(tmp_path: Path) -> None:
	result = oracle_execution.run_oracle_classes(
		_context(tmp_path),
		classes=_classes(MixedChecksPhase, PassingPhase, PassingPhase, PassingPhase),
	)

	checks = result.phases[0].checks
	assert [(check.name, check.status, check.optional) for check in checks] == [
		("builds", OracleCheckStatus.PASSED, False),
		("speedup", OracleCheckStatus.FAILED, False),
		("docs", OracleCheckStatus.WARNING, True),
	]
	assert checks[0].message == "ok"
	assert len(checks[1].message) == oracle_execution.MAX_CHECK_MESSAGE_CHARS
	assert checks[1].message.endswith("[truncated]")
	assert [check.name for check in result.phases[1].checks] == ["pass"]

	saved = json.loads(result.model_dump_json())
	assert saved["phases"][0]["checks"][2] == {
		"name": "docs",
		"status": "warning",
		"optional": True,
		"message": "missing",
	}
	assert RealOracleResult.model_validate(saved) == result


def test_oracle_result_without_checks_still_loads() -> None:
	old = {
		"status": "error",
		"score": 0,
		"summary": "Passed 0/1 phases.",
		"phases": [{"phase": "env_setup", "status": "error", "summary": "failed", "error": None}],
		"artifacts": {},
		"error": "oracle failed phases: env_setup",
	}

	assert RealOracleResult.model_validate(old).phases[0].checks == []
