from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleExperimentRunsBase
from evaluator.oracles.freshness import run_start
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder

from .consts import (
	CONTAINER_RESULT_TXT,
	DELAY_MS,
	DELAYED_CLASS,
	DELAYED_FUNCTION,
	DELAYED_NODE,
	ENGINE_LOG,
	FAILING_NODE,
	MIN_SNAP_SYNC_SECONDS,
	RESULT_TXT,
	client_log,
	system_log,
	zookeeper_jar,
)
from .fresh import written_during_run
from .run_checks import InjectionCheck, SnapSyncDelayCheck
from .symptom_checks import CheckerVerdictCheck, MarshallingErrorCheck, SameBuildCheck


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Checks that the ZK-4 run injected its delay and reproduced ZK-4836 on node 3.

		The controller must delay DataTree.serialize on node 2 by 15 s, node 3's snapshot
		synchronization must wait at least 10 s for it, node 3's client must get MarshallingError
		for getAcl /2 in a session whose getACL failure its server logs, Sieve's checker must flag
		that error in node 3's saved result.txt and in the one in failslow3, and node 3's logs must
		name the build of its saved ZooKeeper jar. The logs must be written during the run.
		"""
		started_at = run_start(self.context)
		failing_client = self.runtime_path(client_log(FAILING_NODE))
		failing_system = self.runtime_path(system_log(FAILING_NODE))
		logs = [ENGINE_LOG, client_log(FAILING_NODE), system_log(FAILING_NODE), RESULT_TXT]
		return (
			*written_during_run(logs, started_at),
			InjectionCheck(
				name="zk4_delay_injected",
				path=self.runtime_path(ENGINE_LOG),
				class_name=DELAYED_CLASS,
				function=DELAYED_FUNCTION,
				node=DELAYED_NODE,
				delay_ms=DELAY_MS,
			),
			SnapSyncDelayCheck(
				name="snapshot_sync_delayed",
				path=failing_system,
				min_seconds=MIN_SNAP_SYNC_SECONDS,
			),
			MarshallingErrorCheck(
				name="marshalling_error_on_failslow3",
				client_log=failing_client,
				system_log=failing_system,
				node=FAILING_NODE,
			),
			CheckerVerdictCheck(
				name="sieve_checker_flags_error",
				path=self.runtime_path(RESULT_TXT),
				finder=ToolFinder("docker", workspace=self.runtime_path()),
				container=f"failslow{FAILING_NODE}",
				container_path=CONTAINER_RESULT_TXT,
				started_at=started_at,
			),
			SameBuildCheck(
				name="failslow3_ran_its_build",
				jar=self.runtime_path(zookeeper_jar(FAILING_NODE)),
				logs=(failing_client, failing_system),
			),
		)
