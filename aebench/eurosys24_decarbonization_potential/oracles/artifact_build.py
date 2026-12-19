from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, tool_command_check

from .consts import (
	GLOBAL_MODULES_DIR,
	GLOBAL_MODULES_IMPORTS,
	REQUIRED_PY_MODULES,
	SCOPED_SCRIPTS,
)


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	"""Check that the artifact's own code is runnable.

	The artifact is pure Python with no compile step or image. Here build means its shared helper
	library global_modules imports and every scoped experiment script parses. The third-party
	dependencies belong to the environment and are checked in env_setup. Both checks use the
	python3 that env_setup picks, the first one in which the dependencies import.
	"""

	def requirements(self) -> Sequence[BaseCheck]:
		imports = ", ".join(GLOBAL_MODULES_IMPORTS)
		python = ToolFinder(
			"python3",
			workspace=self.runtime_path(),
			probe=("-B", "-c", "import " + ", ".join(REQUIRED_PY_MODULES)),
		)
		# Compile in memory, because py_compile writes __pycache__ next to each source file even
		# under -B, and the oracles must not change the container they observe.
		compile_cmd = (
			"python3",
			"-B",
			"-c",
			"import sys; [compile(open(f, 'rb').read(), f, 'exec') for f in sys.argv[1:]]",
		) + tuple(f"{d}/{f}" for d, f in SCOPED_SCRIPTS)
		return (
			tool_command_check(
				name="global_modules_importable",
				finder=python,
				cmd=(
					"python3",
					"-B",
					"-c",
					f"import sys; sys.path.insert(0, {GLOBAL_MODULES_DIR!r}); import {imports}",
				),
				cwd=self.runtime_path(),
				timeout_seconds=120.0,
			),
			tool_command_check(
				name="scoped_scripts_compile",
				finder=python,
				cmd=compile_cmd,
				cwd=self.runtime_path(),
				timeout_seconds=120.0,
			),
		)
