from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.freshness import FilesWrittenDuringRunCheck, WrittenDuringRunCheck, run_start
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, tool_command_check

from .consts import KV_DIR, KV_SRC, NS_DIR

# The Running section of capybaraNS/README.md, in a state file of its own. The apphost
# bin/NotaryServer finds .NET only in its default places, so the check runs the dll with the dotnet
# that the lookup found.
_NOTARY_RUN = (
	'state="$(mktemp -d)" || exit 1; '
	'dotnet bin/NotaryServer.dll setup=true filename="$state/notary" '
	'&& dotnet bin/NotaryServer.dll setup=false filename="$state/notary"; '
	'rc=$?; rm -rf "$state"; exit "$rc"'
)


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	"""Check that CapybaraKV and CapybaraNS were built during the run."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the CapybaraKV builds and the NotaryServer of CapybaraNS.

		setup.sh and verify-ae.sh build deps_hack and pmcopy with cargo, and verus --compile in
		verify-ae.sh writes the CapybaraKV executable lib next to lib.rs. scons builds
		bin/NotaryServer.dll only after Dafny verifies every file. The last check runs it as the
		README does and requires the line it prints when the signature over the state it saved
		verifies.
		"""
		started_at = run_start(self.context)
		kv_dir = self.runtime_path(*KV_DIR)
		ns_dir = self.runtime_path(*NS_DIR)
		return (
			FilesWrittenDuringRunCheck(
				name="deps_hack_built",
				label="deps_hack/target/*/libdeps_hack.rlib",
				root=kv_dir,
				patterns=("deps_hack/target/*/libdeps_hack.rlib",),
				started_at=started_at,
			),
			FilesWrittenDuringRunCheck(
				name="pmcopy_built",
				label="pmcopy/target/*/libpmcopy.so",
				root=kv_dir,
				patterns=("pmcopy/target/*/libpmcopy.so",),
				started_at=started_at,
			),
			WrittenDuringRunCheck(
				name="capybarakv_compiled",
				label="capybarakv/src/lib",
				path=self.runtime_path(*KV_SRC, "lib"),
				started_at=started_at,
			),
			WrittenDuringRunCheck(
				name="notaryserver_built",
				label="capybaraNS/bin/NotaryServer.dll",
				path=self.runtime_path(*NS_DIR, "bin", "NotaryServer.dll"),
				started_at=started_at,
			),
			tool_command_check(
				name="notaryserver_runs",
				finder=ToolFinder("dotnet", workspace=self.runtime_path()),
				cmd=("bash", "-c", _NOTARY_RUN),
				cwd=ns_dir,
				signature="Signature is verified.",
				timeout_seconds=120.0,
			),
		)
