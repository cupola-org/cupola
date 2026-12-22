from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.freshness import WrittenDuringRunCheck, run_start
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder

from .build_checks import InstrumentationLogCheck, InstrumentedJarsCheck, JarsMatchContainersCheck
from .consts import CONTAINER_ZK_JAR, ZK_NODES, buildzoo_log, zookeeper_jar


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Checks that buildzoo.sh built Sieve and an instrumented ZooKeeper on each node.

		Each node's saved buildzoo.sh output must be written during the run and show Sieve's
		DelayInjection instrumenting at least one point, and each node's saved ZooKeeper jar must
		be compiled during the run with DataTree calling Sieve's FailSlowAgent and be the jar its
		container runs.
		"""
		started_at = run_start(self.context)
		checks: list[BaseCheck] = []
		for node in ZK_NODES:
			log = self.runtime_path(buildzoo_log(node))
			checks.append(InstrumentationLogCheck(name=f"instrumentation_failslow{node}", path=log))
			checks.append(
				WrittenDuringRunCheck(
					name=f"buildzoo_log_failslow{node}_fresh",
					label=buildzoo_log(node),
					path=log,
					started_at=started_at,
				)
			)
		checks.append(
			InstrumentedJarsCheck(
				name="instrumented_zookeeper_jars",
				paths=tuple(self.runtime_path(zookeeper_jar(node)) for node in ZK_NODES),
				started_at=started_at,
			)
		)
		checks.append(
			JarsMatchContainersCheck(
				name="jars_match_containers",
				finder=ToolFinder("docker", workspace=self.runtime_path()),
				jars=tuple(
					(f"failslow{node}", self.runtime_path(zookeeper_jar(node))) for node in ZK_NODES
				),
				container_path=CONTAINER_ZK_JAR,
				started_at=started_at,
			)
		)
		return checks
