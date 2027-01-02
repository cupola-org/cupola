"""A thin bridge between the runtime and oracle execution in the evaluator."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Protocol

from evaluator.oracles.execution import run_oracle
from models import OracleFailureMode, OracleResult, OracleStatus, RunResult


class OracleRunner(Protocol):
	def execute(
		self,
		task_dir: Path,
		*,
		runtime_result: Any,
		output_dir: Path,
		task: Any | None = None,
		workspace_dir: Path | None = None,
		runtime_session: Any | None = None,
		runtime_backend: Any | None = None,
		failure_mode: OracleFailureMode = OracleFailureMode.CONTINUE,
	) -> OracleResult: ...


class DirectOracleRunner:
	def execute(
		self,
		task_dir: Path,
		*,
		runtime_result: Any,
		output_dir: Path,
		task: Any | None = None,
		workspace_dir: Path | None = None,
		runtime_session: Any | None = None,
		runtime_backend: Any | None = None,
		failure_mode: OracleFailureMode = OracleFailureMode.CONTINUE,
	) -> OracleResult:
		return run_oracle(
			task_dir,
			runtime_result=runtime_result,
			output_dir=output_dir,
			task=task,
			workspace_dir=workspace_dir,
			runtime_session=runtime_session,
			runtime_backend=runtime_backend,
			failure_mode=failure_mode,
		)


class SubprocessOracleRunner:
	"""Runs oracles in a subprocess.

	This runner cannot pass live runtime or session objects. Use DirectOracleRunner for checks that
	need the running runtime backend, such as checks inside the container.
	"""

	def execute(
		self,
		task_dir: Path,
		*,
		runtime_result: Any,
		output_dir: Path,
		task: Any | None = None,
		workspace_dir: Path | None = None,
		runtime_session: Any | None = None,
		runtime_backend: Any | None = None,
		failure_mode: OracleFailureMode = OracleFailureMode.CONTINUE,
	) -> OracleResult:
		"""Runs the oracle in a child Python process and returns its result.

		The arguments go to the child in a JSON context file, and the child writes the result to a
		JSON file. It drops task, runtime_session and runtime_backend, as the class docstring says.
		If the child exits nonzero or writes no result, the result has status ERROR and score 0.
		"""
		_ = task, runtime_session, runtime_backend
		task_root = task_dir.resolve()

		with tempfile.TemporaryDirectory(prefix="ae_oracle_") as tmpdir:
			tmp_root = Path(tmpdir)
			context_path = tmp_root / "context.json"
			result_path = tmp_root / "oracle.json"
			_write_worker_context(
				context_path,
				task_root=task_root,
				output_dir=output_dir,
				runtime_result=runtime_result,
				workspace_dir=workspace_dir,
				failure_mode=failure_mode,
			)
			proc = subprocess.run(
				_worker_command(context_path, result_path),
				capture_output=True,
				text=True,
				check=False,
			)
			if proc.returncode != 0:
				return OracleResult(
					status=OracleStatus.ERROR,
					score=0,
					summary="Oracle subprocess failed.",
					error=(proc.stderr or proc.stdout).strip(),
				)
			if not result_path.is_file():
				return OracleResult(
					status=OracleStatus.ERROR,
					score=0,
					summary="Oracle subprocess did not write a result file.",
					error="missing oracle result output",
				)
			return OracleResult.model_validate_json(result_path.read_text(encoding="utf-8"))


def _write_worker_context(
	path: Path,
	*,
	task_root: Path,
	output_dir: Path,
	runtime_result: Any,
	workspace_dir: Path | None,
	failure_mode: OracleFailureMode,
) -> None:
	runtime_payload = (
		runtime_result.model_dump(mode="json")
		if hasattr(runtime_result, "model_dump")
		else runtime_result
	)
	payload = {
		"task_dir": str(task_root),
		"output_dir": str(output_dir.resolve()),
		"runtime_result": runtime_payload,
		"workspace_dir": None if workspace_dir is None else str(workspace_dir.resolve()),
		"failure_mode": OracleFailureMode(failure_mode).value,
	}
	path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _worker_command(context_path: Path, result_path: Path) -> list[str]:
	return [
		sys.executable,
		"-m",
		"runtime.oracle_runner",
		"--worker",
		"--task-file",
		str(context_path),
		"--result-file",
		str(result_path),
	]


def _worker() -> int:
	import argparse

	parser = argparse.ArgumentParser(description="Run a Cupola oracle worker")
	parser.add_argument("--worker", action="store_true")
	parser.add_argument("--task-file", required=True)
	parser.add_argument("--result-file", required=True)
	args = parser.parse_args()

	payload = json.loads(Path(args.task_file).read_text(encoding="utf-8"))
	result = run_oracle(
		Path(payload["task_dir"]).resolve(),
		runtime_result=RunResult.model_validate(payload["runtime_result"]),
		output_dir=Path(payload["output_dir"]).resolve(),
		workspace_dir=(
			None
			if payload.get("workspace_dir") is None
			else Path(payload["workspace_dir"]).resolve()
		),
		failure_mode=OracleFailureMode(payload.get("failure_mode", OracleFailureMode.CONTINUE)),
	)
	Path(args.result_file).write_text(
		json.dumps(result.model_dump(mode="json"), indent=2), encoding="utf-8"
	)
	return 0


if __name__ == "__main__":
	raise SystemExit(_worker())
