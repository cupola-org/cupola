from __future__ import annotations
from collections.abc import Sequence

from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.bases import TaskOracleBenchmarkPrepBase

class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
    def requirements(self) -> Sequence[BaseCheck]:
        return (
            # Copies the failslow jar out of the failslow4 container with docker cp to check that it
            # exists. The author notes that this jar guarantees reproduce_zk4_server.sh ran
            # successfully.
            self.command_check(
                name="engine_started",
                cwd=self.workspace_path(),
                cmd=("sh", "-c", "docker cp failslow4:/failslow/target/failslow-1.0-SNAPSHOT-jar-with-dependencies.jar - > /dev/null"),
                timeout_seconds=30.0,
            ),
        )