from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase
from evaluator.oracles.freshness import WrittenDuringRunCheck, run_start
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, tool_command_check

from .consts import BUILD_IMAGE_LOG, CONTAINERS, IMAGE_TAG, NETWORK
from .env_checks import ContainersCheck, ImageBuildLogCheck


class OracleEnvSetup(TaskOracleEnvSetupBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Checks the image build and the four containers of the README's Getting Started section.

		The Docker daemon must answer, the saved build output must show xx/failslow:0.1 tagged
		during the run, and failslow1 to failslow4 must exist on the run's Docker daemon, created
		during the run from that image on Sieve_net.
		"""
		docker = ToolFinder("docker", workspace=self.runtime_path())
		started_at = run_start(self.context)
		return (
			tool_command_check(
				name="docker_daemon",
				finder=docker,
				cmd=("docker", "version", "--format", "{{.Server.Version}}"),
				timeout_seconds=60.0,
			),
			ImageBuildLogCheck(
				name="image_build_log",
				path=self.runtime_path(BUILD_IMAGE_LOG),
			),
			WrittenDuringRunCheck(
				name="image_build_log_fresh",
				label=BUILD_IMAGE_LOG,
				path=self.runtime_path(BUILD_IMAGE_LOG),
				started_at=started_at,
			),
			ContainersCheck(
				name="sieve_containers",
				finder=docker,
				names=CONTAINERS,
				image=IMAGE_TAG,
				network=NETWORK,
				started_at=started_at,
			),
		)
