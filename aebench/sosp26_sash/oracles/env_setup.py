from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase
from evaluator.oracles.freshness import run_start
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, tool_command_check, tool_version_check

from .checks import image_built_during_run
from .common import EVAL_TOOLS, IMAGE, PYTHON_MIN_VERSION, PYTHON_MODULES, image_python

# INSTRUCTIONS.md recommends the Docker installation and names no minimum version, so use the
# floor of the other tasks that build images.
DOCKER_MIN_VERSION = (20, 10, 0)


class OracleEnvSetup(TaskOracleEnvSetupBase):
	"""The agent built the dev image, which holds the tools and Python packages of the evaluation.

	The phase runs in the sash image, and the two Docker checks run on the host.
	"""

	def requirements(self) -> Sequence[BaseCheck]:
		python = image_python(self.runtime_path())
		checks: list[BaseCheck] = [
			self.version_check(
				name="docker_version",
				cmd=("docker", "--version"),
				min_version=DOCKER_MIN_VERSION,
				target="local",
			),
			# The checks below run in whatever image is tagged sash, which can be one an earlier
			# run left on the daemon.
			image_built_during_run(
				name="sash_image_built_during_run",
				image=IMAGE,
				started_at=run_start(self.context),
				host=lambda: self.executor_for("local"),
			),
			tool_version_check(
				name="python3_version",
				finder=python,
				args=("--version",),
				min_version=PYTHON_MIN_VERSION,
			),
			tool_command_check(
				name="python_modules_importable",
				finder=python,
				cmd=("python3", "-B", "-c", f"import {', '.join(PYTHON_MODULES)}"),
				timeout_seconds=120.0,
			),
		]
		# No document names a minimum version of these, so the checks only run them.
		for tool in EVAL_TOOLS:
			checks.append(
				tool_command_check(
					name=f"{tool}_runs",
					finder=ToolFinder(tool, workspace=self.runtime_path()),
					cmd=(tool, "--version"),
					timeout_seconds=60.0,
				)
			)
		return tuple(checks)
