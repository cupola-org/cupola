from __future__ import annotations
from collections.abc import Sequence

from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.bases import TaskOracleEnvSetupBase

class OracleEnvSetup(TaskOracleEnvSetupBase):
    def requirements(self) -> Sequence[BaseCheck]:
        return (
            # Checks with docker --version that Docker is 20.10.0 or newer.
            self.version_check(
                name="docker",
                cmd=("docker", "--version"),
                min_version=(20, 10, 0),
            ),
        )
