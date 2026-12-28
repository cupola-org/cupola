from __future__ import annotations
from collections.abc import Sequence

from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.bases import TaskOracleArtifactBuildBase
from evaluator.oracles.checks import PathKind

class OracleArtifactBuild(TaskOracleArtifactBuildBase):
    def requirements(self) -> Sequence[BaseCheck]:
        return (
            # 1. Check for the compiled kernel binary, vmlinux.
            self.path_check(
                name="vmlinux_exists",
                path=self.workspace_path("kernel", "vmlinux"),
                kind=PathKind.FILE,
            ),
            # 2. Check for the compiled boot image, bzImage.
            self.path_check(
                name="bzImage_exists",
                path=self.workspace_path("kernel", "arch", "x86", "boot", "bzImage"),
                kind=PathKind.FILE,
            ),
        )