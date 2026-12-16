from __future__ import annotations
from collections.abc import Sequence

from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.bases import TaskOracleEnvSetupBase

class OracleEnvSetup(TaskOracleEnvSetupBase):
    def requirements(self) -> Sequence[BaseCheck]:
        """Returns the checks on the tools the CapybaraKV and CapybaraNS builds and scripts need.

        python3 must be at least 3.10, cargo at least 1.75 and scons at least 4.0. A Dafny.dll must
        exist under the home directory. The check that /mnt/pmem is mounted is optional.
        """
        return (
            # python3 is needed for the line-counting and plotting scripts. The supported OSes,
            # Ubuntu 22.04 and Debian Bookworm, ship Python 3.10 or newer.
            self.version_check(
                name="python3_version",
                cmd=("python3", "--version"),
                min_version=(3, 10, 0),
            ),
            
            # cargo and rustc are needed for CapybaraKV. setup.sh mentions issues with Cargo 1.82.0
            # and edition 2024, so the artifact assumes a fairly recent Rust toolchain.
            self.version_check(
                name="cargo_version",
                cmd=("cargo", "--version"),
                min_version=(1, 75, 0),
            ),
            
            # scons is the build system for CapybaraNS. SCons 4.0.0 and newer is the standard for
            # Python 3.
            self.version_check(
                name="scons_version",
                cmd=("scons", "--version"),
                min_version=(4, 0, 0),
            ),

            # dafny is needed to verify CapybaraNS.
            self.command_check(
                name="dafny_exists",
                cmd=("bash", "-c", "find ~ -name Dafny.dll -type f 2>/dev/null | grep -q 'Dafny.dll'"),
                timeout_seconds=30.0,
            ),
            
            # Check that the PM device, such as /mnt/pmem/, is mounted, since the performance
            # benchmarks need it.
            self.command_check(
                name="pmem_mounted",
                cmd=("mountpoint", "-q", "/mnt/pmem"),
                timeout_seconds=5.0,
                optional=True,
            ),
        )
