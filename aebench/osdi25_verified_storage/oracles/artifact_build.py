from __future__ import annotations

# import os
from collections.abc import Sequence

from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.bases import TaskOracleArtifactBuildBase
from evaluator.oracles.checks import PathKind

# _BUILD_MODE_ENV = "AE_CAPYBARA_BUILD_MODE"

class OracleArtifactBuild(TaskOracleArtifactBuildBase):
    def requirements(self) -> Sequence[BaseCheck]:
        """Returns the checks that the CapybaraKV baselines and CapybaraNS were built.

        The checks look for the pmem-Redis, pmem-RocksDB, Viper wrapper and YCSB build outputs under
        osdi25/capybaraKV/evaluation, and for a NotaryServer executable in osdi25/capybaraNS/bin.
        """
        # mode = (os.environ.get(_BUILD_MODE_ENV, "verify") or "verify").strip().lower()
        # 
        # if mode == "command":
        #     return (
        #         self.command_check(
        #             name="setup_capybarakv",
        #             cwd=self.workspace_path("osdi25", "capybaraKV", "evaluation"),
        #             cmd=("./setup.sh",),
        #             timeout_seconds=1800.0,
        #         ),
        #     )

        return (
            # CapybaraKV build checks. setup.sh compiles several unverified baselines and
            # CapybaraKV. The checks look for the compiled binaries, so they confirm that the build
            # commands in setup.sh, such as make and mvn, succeeded. The source directories alone do
            # not pass.
            
            # pmem-Redis is built with make USE_NVM=yes, setup.sh lines 251 to 252, and puts its
            # main executable in src/redis-server.
            self.path_check(
                name="pmem_redis_exists",
                path=self.workspace_path("osdi25", "capybaraKV", "evaluation", "pmem-redis", "src", "redis-server"),
                kind=PathKind.FILE,
            ),
            # pmem-RocksDB is built with make rocksdbjava, setup.sh lines 245 to 246, and puts the
            # Java JNI native library in java/target/librocksdbjni-linux64.so.
            self.path_check(
                name="pmem_rocksdb_exists",
                path=self.workspace_path("osdi25", "capybaraKV", "evaluation", "pmem-rocksdb", "java", "target", "librocksdbjni-linux64.so"),
                kind=PathKind.FILE,
            ),
            # Viper is built with make all, setup.sh lines 283 to 284. This builds a C++ wrapper
            # around Viper for YCSB, libviper_wrapper.so.
            self.path_check(
                name="viper_exists",
                path=self.workspace_path("osdi25", "capybaraKV", "evaluation", "viper_wrapper", "libviper_wrapper.so"),
                kind=PathKind.FILE,
            ),
            # YCSB is built with mvn -pl ... package, setup.sh lines 257 to 261, and its main
            # executable is bin/ycsb.
            self.path_check(
                name="ycsb_bindings_exist",
                path=self.workspace_path("osdi25", "capybaraKV", "evaluation", "YCSB", "bin", "ycsb"),
                kind=PathKind.FILE,
            ),
            
            # CapybaraNS build checks. The bin/NotaryServer executable, possibly with a .exe suffix,
            # must exist.
            self.command_check(
                name="notaryserver_executable_exists",
                cwd=self.workspace_path("osdi25", "capybaraNS", "bin"),
                cmd=("bash", "-c", "ls NotaryServer* > /dev/null 2>&1"),
                timeout_seconds=5.0,
            ),
        )