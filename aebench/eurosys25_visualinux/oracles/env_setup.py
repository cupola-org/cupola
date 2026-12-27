from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import PathKind, TaskOracleEnvSetupBase
from evaluator.oracles.freshness import WrittenDuringRunCheck, run_start
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, tool_command_check, tool_version_check

# The modules that visualinux-gdb.py imports when gdb loads it, namely those in
# scripts/build/py-requirements.txt and requests, which visualinux/core.py imports.
_GDB_PYTHON_MODULES = ("typing_extensions", "dotenv", "lark", "tinydb", "openai", "requests")

# Runs in the Python that gdb embeds, which needs 3.10 or newer, as README.md says.
_GDB_PYTHON_SCRIPT = (
	"python import sys; assert sys.version_info >= (3, 10), sys.version; "
	f"import {', '.join(_GDB_PYTHON_MODULES)}"
)

# The kernel build tools that scripts/build/Dockerfile installs besides gcc and make.
_KERNEL_BUILD_TOOLS = ("flex", "bison", "bc")

# Where nvm installs Node.js, which scripts/build/node_install.sh uses.
_NVM_NODE_PATTERNS = ("~/.nvm/versions/node/*/bin",)


class OracleEnvSetup(TaskOracleEnvSetupBase):
	"""Check the debugger, emulator, toolchain and kernel source that README.md sets up."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks of gdb's Python, QEMU, Node.js, the kernel build tools and kernel/.

		Visualinux runs inside gdb, so the Python modules must import in the Python that gdb
		embeds, which can differ from the python3 on PATH. gdb -batch reads the gdbinit files, so
		a sys.path set there counts. tar keeps the modification times of the kernel tarball, so
		the freshness check reads the time of the kernel directory itself, which changes when
		scripts/build/get-kernel.sh copies .config into it or the build writes there.
		"""
		workspace = self.runtime_path()
		gdb = ToolFinder("gdb", workspace=workspace, probe=("-batch", "-ex", _GDB_PYTHON_SCRIPT))
		checks: list[BaseCheck] = [
			tool_command_check(
				name="gdb_python_modules",
				finder=gdb,
				cmd=("gdb", "-batch", "-ex", _GDB_PYTHON_SCRIPT),
				timeout_seconds=60.0,
			),
			tool_command_check(
				name="qemu-system-x86_64",
				finder=ToolFinder("qemu-system-x86_64", workspace=workspace),
				cmd=("qemu-system-x86_64", "--version"),
				timeout_seconds=30.0,
			),
			tool_version_check(
				name="node",
				finder=ToolFinder(
					"node",
					workspace=workspace,
					extra_patterns=_NVM_NODE_PATTERNS,
					probe=("--version",),
					probe_min_version=(18, 0, 0),
				),
				args=("--version",),
				min_version=(18, 0, 0),
			),
		]
		for tool in _KERNEL_BUILD_TOOLS:
			checks.append(
				tool_command_check(
					name=tool,
					finder=ToolFinder(tool, workspace=workspace),
					cmd=(tool, "--version"),
					timeout_seconds=30.0,
				)
			)
		checks += [
			self.path_check(
				name="kernel_source_tree",
				path=self.runtime_path("kernel", "Makefile"),
				kind=PathKind.FILE,
			),
			WrittenDuringRunCheck(
				name="kernel_source_from_run",
				label="kernel source tree kernel/",
				path=self.runtime_path("kernel"),
				started_at=run_start(self.context),
			),
		]
		return tuple(checks)
