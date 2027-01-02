from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleBenchmarkPrepBase
from evaluator.oracles.freshness import run_start
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder

from .consts import (
	CONTAINER_SYSTEM_LOG,
	ENGINE_LOG,
	ZK_NODES,
	client_log,
	system_log,
	zookeeper_jar,
)
from .fresh import written_during_run
from .run_checks import ClusterFormedCheck, ContainerClustersCheck, EngineStartedCheck
from .symptom_checks import SameBuildCheck


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Checks that the ZK-4 injection controller and the three-node ZooKeeper cluster came up.

		The saved reproduce_zk4_server.sh output must show the controller serving and starting a
		trial, the saved system logs of failslow1 to failslow3 must show each node joining a
		cluster with a leader and name the build of the node's saved ZooKeeper jar, and each
		container's own system.log must show its node in the cluster. The saved logs must be
		written during the run.
		"""
		started_at = run_start(self.context)
		logs = [ENGINE_LOG]
		for node in ZK_NODES:
			logs.extend((client_log(node), system_log(node)))
		return (
			*written_during_run(logs, started_at),
			EngineStartedCheck(name="engine_started", path=self.runtime_path(ENGINE_LOG)),
			ClusterFormedCheck(
				name="zookeeper_cluster_formed",
				paths=tuple(self.runtime_path(system_log(node)) for node in ZK_NODES),
			),
			ContainerClustersCheck(
				name="cluster_ran_in_containers",
				finder=ToolFinder("docker", workspace=self.runtime_path()),
				containers=tuple(f"failslow{node}" for node in ZK_NODES),
				container_path=CONTAINER_SYSTEM_LOG,
				started_at=started_at,
			),
			*(
				SameBuildCheck(
					name=f"failslow{node}_ran_its_build",
					jar=self.runtime_path(zookeeper_jar(node)),
					logs=(self.runtime_path(system_log(node)),),
				)
				for node in ZK_NODES
			),
		)
