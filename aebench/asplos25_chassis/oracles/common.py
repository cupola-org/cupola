from __future__ import annotations

from evaluator.oracles.oracle_checks_runtime import (
	OraclePath,
	RuntimeCheckExecutor,
	run_check_process_capture,
)
from evaluator.oracles.tool_lookup import ToolFinder, python_probe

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
