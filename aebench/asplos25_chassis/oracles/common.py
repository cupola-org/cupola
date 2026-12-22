from __future__ import annotations

import dataclasses
from collections.abc import Sequence

from evaluator.oracles.checks import CommandCheck
from evaluator.oracles.oracle_checks_runtime import (
	OraclePath,
	RuntimeCheckExecutor,
	run_check_process_capture,
)
from evaluator.oracles.reporting import BaseCheck, CheckResult
from evaluator.oracles.tool_lookup import DEFAULT_PATH, ToolFinder, python_probe

SOURCE_REVISION = "97c216c931dfc7590a0efd792583fe106d80756e"
# The v2.0.2 tag of herbie-fp/herbie, which infra/platforms/baseline.py clones.
BASELINE_REVISION = "4fb7f3e0fb78c49170187b9d865b935bf274cad9"

# Each evaluation target and its target description under src/platforms.
TARGETS = {
	"arith": "arith",
	"arith-fma": "arith-fma",
	"avx": "avx",
	"c": "libm",
	"python": "python3-10",
	"julia": "julia",
	"numpy": "numpy",
	"vdt": "vdt",
	"fdlibm": "fdlibm",
}

PYTHON_MODULES = ("numpy", "matplotlib", "scipy")
PYTHON_MIN_VERSION = (3, 10, 0)

# The machine names that uname -m prints on ARM, which has no AVX target.
_ARM_MACHINES = ("aarch64", "arm64")


def runs_on_arm(executor: RuntimeCheckExecutor) -> bool:
	"""Returns whether the checks run on an ARM machine.

	uname runs through the executor, so in a Docker run it asks the task's container and not the
	host that runs the oracle, which would differ only under emulation.
	"""
	proc = run_check_process_capture(
		cmd=("uname", "-m"), cwd=None, env=None, timeout_seconds=30.0, executor=executor
	)
	return proc.returncode == 0 and proc.stdout.strip() in _ARM_MACHINES


def python_finder(workspace: OraclePath) -> ToolFinder:
	"""Returns a finder for the python3 that imports the evaluation's plotting packages.

	ASPLOS25.md installs them into a venv under .env in the checkout, which the lookup finds by its
	pyvenv.cfg.
	"""
	return ToolFinder(
		"python3",
		workspace=workspace,
		probe=python_probe(PYTHON_MODULES, min_version=PYTHON_MIN_VERSION[:2]),
	)


def racket_finder(workspace: OraclePath) -> ToolFinder:
	"""Returns a finder for racket, which the official installer puts outside the default PATH."""
	return ToolFinder(
		"racket", workspace=workspace, extra_patterns=("/usr/racket/bin", "/opt/racket/bin")
	)


@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class ToolsCommandCheck(BaseCheck):
	"""Runs a command with the directories of several found tools first on PATH.

	The evaluation scripts run python3 and start racket by name, so both must be on PATH. A first
	argument equal to a tool's name becomes the executable that its finder found.
	"""

	finders: Sequence[ToolFinder]
	inner: CommandCheck

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		dirs: list[str] = []
		notes: list[str] = []
		cmd = tuple(self.inner.cmd)
		for finder in self.finders:
			location = finder.locate(executor)
			if location is None:
				return CheckResult.failure(finder.not_found_message(executor))
			notes.append(location.describe())
			if cmd[0] == finder.tool:
				cmd = (location.executable, *cmd[1:])
			if location.directory is not None and location.directory not in dirs:
				dirs.append(location.directory)
		env = dict(self.inner.env)
		if dirs:
			current = executor.read_env_var("PATH") or DEFAULT_PATH
			env["PATH"] = executor.path_separator.join((*dirs, current))
		result = dataclasses.replace(self.inner, cmd=cmd, env=env).check(executor)
		# The command carries a whole script, so the message reports its last line of output and
		# not the command line.
		stdout = (result.stdout or "").strip().splitlines()
		stderr = (result.stderr or "").strip().splitlines()
		if result.timed_out:
			detail = f"timed out after {self.inner.timeout_seconds} seconds"
		elif result.returncode not in (None, 0):
			last = (stderr or stdout or ["no output"])[-1]
			detail = f"exited with {result.returncode}, {last}"
		elif result.ok:
			detail = stdout[-1] if stdout else "no output"
		else:
			detail = result.message
		message = f"{detail} (used {', '.join(notes)})"
		return dataclasses.replace(result, message=message)
