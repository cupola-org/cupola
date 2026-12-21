from __future__ import annotations
from collections.abc import Sequence

from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.bases import TaskOracleArtifactBuildBase

class OracleArtifactBuild(TaskOracleArtifactBuildBase):
    def requirements(self) -> Sequence[BaseCheck]:
        """Returns the checks on the Docker image, network and container files the Sieve build creates.
        """
        return (
            # Checks with docker image inspect that the xx/failslow:0.1 Docker image was built.
            self.command_check(
                name="docker_image_exists",
                cwd=self.workspace_path(),
                cmd=("docker", "image", "inspect", "xx/failslow:0.1"),
                timeout_seconds=30.0,
            ),
            # Checks that the Sieve_net Docker network exists.
            self.command_check(
                name="docker_network_exists",
                cwd=self.workspace_path(),
                cmd=("docker", "network", "inspect", "Sieve_net"),
                timeout_seconds=30.0,
            ),
            # Copies failslow-1.0-SNAPSHOT-jar-with-dependencies.jar out of the failslow1 container
            # with docker cp to check that it exists.
            self.command_check(
                name="sieve_jar_exists",
                cwd=self.workspace_path(),
                cmd=("sh", "-c", "docker cp failslow1:/failslow/target/failslow-1.0-SNAPSHOT-jar-with-dependencies.jar - > /dev/null"),
                timeout_seconds=30.0,
            ),
            # Copies apache-zookeeper-3.10.0-SNAPSHOT-bin.tar.gz out of the failslow1 container with
            # docker cp to check that it exists.
            self.command_check(
                name="zookeeper_archive_exists",
                cwd=self.workspace_path(),
                cmd=("sh", "-c", "docker cp failslow1:/apache-zookeeper-3.10.0-SNAPSHOT-bin.tar.gz - > /dev/null"),
                timeout_seconds=30.0,
            ),
            # Copies zoo.json out of the failslow1 container with docker cp to check that it exists.
            self.command_check(
                name="zoo_json_exists",
                cwd=self.workspace_path(),
                cmd=("sh", "-c", "docker cp failslow1:/failslow/zoo.json - > /dev/null"),
                timeout_seconds=30.0,
            ),
            # Copies zooTOP2IO.json out of the failslow1 container with docker cp to check that it
            # exists.
            self.command_check(
                name="zoo_top2io_json_exists",
                cwd=self.workspace_path(),
                cmd=("sh", "-c", "docker cp failslow1:/failslow/zooTOP2IO.json - > /dev/null"),
                timeout_seconds=30.0,
            ),
        )