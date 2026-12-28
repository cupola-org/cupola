from __future__ import annotations
from collections.abc import Sequence

from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.bases import TaskOracleEnvSetupBase
from evaluator.oracles.checks import (
    VersionCheck,
)


class OracleEnvSetup(TaskOracleEnvSetupBase):
    def requirements(self) -> Sequence[BaseCheck]:
        return (
            VersionCheck(
                name="docker",
                cmd=("docker", "--version"),
                min_version=(20, 10, 0),
                
            ),
        )
