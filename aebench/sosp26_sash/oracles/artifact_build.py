from __future__ import annotations

import json
from collections.abc import Sequence

from evaluator.oracles import CaseOracleArtifactBuildBase
from evaluator.oracles.oracle_checks_runtime import RuntimeCheckExecutor, run_check_process_capture
from evaluator.oracles.reporting import BaseCheck, Check, CheckResult

from .common import MAIN_CSV, MWE_DIR, load_ref_rows

# The dev image (`docker build --target dev -t sash .`) holds SaSh's
# dependencies in /app/.venv but not the project itself: INSTRUCTIONS.md mounts
# the checkout at /app. The oracle target mounts the workspace at /workspace
# instead, so import SaSh from its sources there. This runs the analyzer without
# writing to the workspace (no `uv run` / `uv tool install`).
_PYTHON = "/app/.venv/bin/python"
_ENV = {"PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1"}

# `sash` exits 1 whenever it reports issues, so drive cli_main directly, use the
# JSON formatter (no ANSI colors), and decide pass/fail on the report contents.
_RUN_SASH = "from sash.main import cli_main; cli_main()"


class OracleArtifactBuild(CaseOracleArtifactBuildBase):
	"""Inside the agent-built `sash` image, SaSh runs and reproduces the minimal example."""

	def _mwe(self, name: str, script: str) -> BaseCheck:
		path = self.workspace_path(MWE_DIR, script)
		src = self.workspace_path("src")
		reference = load_ref_rows(self.ref_path(), MAIN_CSV)[f"{MWE_DIR}/{script}"]
		expected = sorted(r for r in reference["actual_results"].split(";") if r)

		def run(executor: RuntimeCheckExecutor) -> CheckResult:
			proc = run_check_process_capture(
				cmd=(_PYTHON, "-c", _RUN_SASH, "--json", str(executor.resolve_path(path))),
				cwd=None,
				env={**_ENV, "PYTHONPATH": str(executor.resolve_path(src))},
				timeout_seconds=600.0,
				executor=executor,
			)
			issues = json.loads(proc.stdout)["issues"]
			reported = sorted({f"L{i['line']}:{i['code']}" for i in issues})
			message = f"{script}: reported {reported}, reference {expected}"
			if reported != expected:
				return CheckResult.failure(message, stdout=proc.stdout, stderr=proc.stderr)
			return CheckResult.success(message)

		return Check(name=name, fn=run)

	def requirements(self) -> Sequence[BaseCheck]:
		return (
			self.command_check(
				name="python_deps_importable",
				cmd=(_PYTHON, "-c", "import z3, libdash, shasta, pash_annotations"),
				timeout_seconds=120.0,
			),
			# Artifact Functional: the buggy script warns about moving a deleted path...
			self._mwe("mwe_buggy_matches_reference", "posix.sh"),
			# ...and the fixed version no longer does.
			self._mwe("mwe_fixed_matches_reference", "fixed.sh"),
		)
