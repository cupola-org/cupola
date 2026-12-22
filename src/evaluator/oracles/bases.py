"""Base classes and helpers for evaluation oracles."""

from __future__ import annotations

import abc
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import cast

from constants import (
	DEFAULT_ORACLE_CHECK_TIMEOUT,
	REFS_DIRNAME,
	OraclePhaseName,
)
from models import (
	ArtifactMode,
	OracleInput,
)

from .checks import (
	CommandCheck,
	EnvMatchMode,
	EnvVarCheck,
	MinMatchingEntryCountCheck,
	PathCheck,
	PathKind,
	TextFileEqualityCheck,
	VersionCheck,
	compute_similarity,
	elementwise_equal,
	elementwise_similarity_scores,
	elementwise_similarity_threshold,
)
from .oracle_checks_runtime import (
	OraclePath,
	OracleRuntimeRegistry,
	RuntimeCheckExecutor,
	RuntimePath,
	check_path_exists,
	check_path_is_dir,
	check_path_is_file,
	check_read_file_text,
	run_check_process_capture,
)
from .process import ProcResult
from .reporting import (
	BaseCheck,
	Check,
	OracleReport,
	build_oracle_report,
	log_oracle_report,
)


class _OraclePhaseBase(abc.ABC):
	"""Defines the common lifecycle of an oracle phase.

	Subclasses provide checks through requirements. The base class evaluates those checks and builds
	an evaluation report.
	"""

	phase_label: OraclePhaseName

	def __init__(
		self,
		*,
		context: OracleInput,
		logger: logging.Logger,
	) -> None:
		"""Initializes an oracle phase.

		Args:
			context: Paths and runtime state for the oracle run.
			logger: Receives check results and diagnostics.
		"""
		self._context = context
		self._logger = logger

	@property
	def context(self) -> OracleInput:
		"""Returns the invocation context for this phase."""
		return self._context

	@property
	def logger(self) -> logging.Logger:
		"""Returns the logger used by this phase."""
		return self._logger

	@property
	def phase_display_label(self) -> str:
		"""Returns a human-readable label for this phase."""
		return self.phase_label.value.replace(
			"_",
			" ",
		).title()

	@abc.abstractmethod
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks evaluated by this phase."""
		raise NotImplementedError

	@property
	@abc.abstractmethod
	def executor(self) -> RuntimeCheckExecutor:
		"""Returns the executor used by checks in this phase."""
		raise NotImplementedError

	def report(self) -> OracleReport:
		"""Evaluates this phase and returns its structured report."""
		return build_oracle_report(
			logger=self._logger,
			requirements=self.requirements,
			executor=self.executor,
		)

	def run(self, *, verbose: bool = False) -> bool:
		"""Evaluates and logs this phase.

		Args:
			verbose: Also log the checks that pass.

		Returns:
			True when all required checks pass.
		"""
		report = self.report()
		return log_oracle_report(
			self._logger,
			label=self.phase_display_label,
			report=report,
			verbose=verbose,
		)


class _TaskOracleBase(_OraclePhaseBase):
	"""Provides normalized task paths and target-aware check helpers."""

	def __init__(
		self,
		*,
		context: OracleInput,
		logger: logging.Logger,
	) -> None:
		"""Initializes shared state for a task's oracle phase.

		Args:
			context: Paths and runtime state for the oracle run.
			logger: Receives check results and diagnostics.

		Raises:
			RuntimeError: If the runtime registry is not initialized.
			TypeError: If the phase class does not use OraclePhaseName.
		"""
		super().__init__(
			context=context,
			logger=logger,
		)

		# Normalize host paths once. strict=False allows paths for outputs and build products that
		# do not exist yet.
		self._task_dir = Path(context.task_dir).expanduser().resolve(strict=False)
		self._artifact_dir = Path(context.artifact_dir).expanduser().resolve(strict=False)
		self._artifact_mode = context.artifact_mode
		self._workspace_dir = Path(context.workspace_dir).expanduser().resolve(strict=False)
		self._output_dir = Path(context.output_dir).expanduser().resolve(strict=False)
		self._refs_dir = (self._task_dir / REFS_DIRNAME).expanduser().resolve(strict=False)

		self._runtime_registry = cast(
			OracleRuntimeRegistry | None,
			context.runtime_registry,
		)
		if self._runtime_registry is None:
			raise RuntimeError("oracle runtime registry is not initialized")

		if not isinstance(self.phase_label, OraclePhaseName):
			raise TypeError(f"{type(self).__name__}.phase_label must be an OraclePhaseName")

		self._default_target_name = context.oracle_phase_targets.target_for_phase(self.phase_label)

	@property
	def default_target_name(self) -> str:
		"""Returns the configured default target for this phase."""
		return self._default_target_name

	def executor_for(
		self,
		target: str | None = None,
	) -> RuntimeCheckExecutor:
		"""Returns the phase's default executor, or the named target's executor.

		None selects the target configured for this phase. An unknown target name raises KeyError
		from the runtime registry.
		"""

		registry = self._runtime_registry
		if registry is None:
			raise RuntimeError("oracle runtime registry is not initialized")

		target_name = self._default_target_name if target is None else target
		return registry.executor_for(target_name)

	@property
	def executor(self) -> RuntimeCheckExecutor:
		"""Returns the phase's default runtime executor."""
		return self.executor_for()

	def _check_for_target(self, check: BaseCheck, target: str | None) -> BaseCheck:
		"""Uses the phase executor unless a check names a target."""
		if target is None:
			return check
		return Check(
			name=check.name,
			optional=check.optional,
			fn=lambda _phase_executor: check.check(self.executor_for(target)),
		)

	def task_path(self, *parts: str | Path) -> Path:
		"""Returns a host path relative to the task directory."""
		return self._task_dir.joinpath(*parts) if parts else self._task_dir

	def artifact_path(self, *parts: str | Path) -> Path:
		"""Returns a host path relative to the task's local artifact directory.

		Only tasks with artifact_mode "local" or "overlay" keep their artifact there. An upstream
		task's artifact is checked out into the workspace instead.

		Raises:
			RuntimeError: If the task's artifact_mode is "upstream".
		"""
		if self._artifact_mode not in (ArtifactMode.LOCAL, ArtifactMode.OVERLAY):
			raise RuntimeError(
				f'artifact_path() needs artifact_mode = "local" or "overlay", but this task uses '
				f'artifact_mode = "{self._artifact_mode.value}", so {self._artifact_dir} does not '
				"hold its artifact. Use workspace_path() for the workspace on the host, or "
				"runtime_path() for a path in the target that runs the check."
			)
		return self._artifact_dir.joinpath(*parts) if parts else self._artifact_dir

	def workspace_path(self, *parts: str | Path) -> Path:
		"""Returns a host path relative to the task workspace."""
		return self._workspace_dir.joinpath(*parts) if parts else self._workspace_dir

	def output_path(self, *parts: str | Path) -> Path:
		"""Returns a host path relative to the oracle output directory."""
		return self._output_dir.joinpath(*parts) if parts else self._output_dir

	def ref_path(self, *parts: str | Path) -> Path:
		"""Returns a host path relative to the reference directory."""
		return self._refs_dir.joinpath(*parts) if parts else self._refs_dir

	def runtime_path(
		self,
		*parts: str | PurePosixPath,
	) -> RuntimePath:
		"""Returns a path native to the target executing an operation.

		Relative paths are resolved against the selected target's runtime working directory.
		Absolute paths remain absolute in that target.
		"""
		return RuntimePath.from_parts(*parts)

	def version_check(
		self,
		*,
		name: str,
		cmd: Sequence[str],
		min_version: tuple[int, int, int] | None = None,
		max_version: tuple[int, int, int] | None = None,
		version_regex: str | None = None,
		timeout_seconds: float = DEFAULT_ORACLE_CHECK_TIMEOUT,
		optional: bool = False,
		target: str | None = None,
	) -> BaseCheck:
		"""Creates a target-aware command version check."""
		check = VersionCheck(
			name=name,
			optional=optional,
			cmd=cmd,
			min_version=min_version,
			max_version=max_version,
			version_regex=version_regex,
			timeout_seconds=timeout_seconds,
		)
		return self._check_for_target(check, target)

	def env_var_check(
		self,
		*,
		name: str,
		env_var: str,
		expected: str,
		match_mode: EnvMatchMode = EnvMatchMode.EXACT,
		optional: bool = False,
		target: str | None = None,
	) -> BaseCheck:
		"""Creates a target-aware environment variable check."""
		check = EnvVarCheck(
			name=name,
			optional=optional,
			env_var=env_var,
			expected=expected,
			match_mode=match_mode,
		)
		return self._check_for_target(check, target)

	def path_check(
		self,
		*,
		name: str,
		path: OraclePath,
		kind: PathKind = PathKind.ANY,
		optional: bool = False,
		target: str | None = None,
	) -> BaseCheck:
		"""Creates a target-aware filesystem path check."""
		check = PathCheck(
			name=name,
			optional=optional,
			path=path,
			kind=kind,
		)
		return self._check_for_target(check, target)

	def command_check(
		self,
		*,
		name: str,
		cmd: str | Sequence[str],
		cwd: OraclePath | None = None,
		timeout_seconds: float,
		env: Mapping[str, str] | None = None,
		use_shell: bool = False,
		signature: str | None = None,
		stdin_text: str | None = None,
		optional: bool = False,
		target: str | None = None,
	) -> BaseCheck:
		"""Creates a target-aware command execution check."""
		check = CommandCheck(
			name=name,
			optional=optional,
			cmd=cmd,
			cwd=cwd,
			timeout_seconds=timeout_seconds,
			env={} if env is None else env,
			use_shell=use_shell,
			signature=signature,
			stdin_text=stdin_text,
		)
		return self._check_for_target(check, target)

	def text_file_equal(
		self,
		*,
		name: str,
		observed_path: OraclePath,
		reference_path: OraclePath,
		optional: bool = False,
		target: str | None = None,
	) -> BaseCheck:
		"""Creates a target-aware text-file equality check."""
		check = TextFileEqualityCheck(
			name=name,
			optional=optional,
			observed_path=observed_path,
			reference_path=reference_path,
		)
		return self._check_for_target(check, target)

	def min_matching_entry_count_check(
		self,
		*,
		name: str,
		directory: OraclePath,
		pattern: str,
		min_count: int = 1,
		optional: bool = False,
		target: str | None = None,
	) -> BaseCheck:
		check = MinMatchingEntryCountCheck(
			name=name,
			optional=optional,
			directory=directory,
			pattern=pattern,
			min_count=min_count,
		)
		return self._check_for_target(check, target)

	def read_text(
		self,
		path: OraclePath,
		*,
		encoding: str = "utf-8",
		target: str | None = None,
	) -> str:
		"""Reads a text file through the selected target."""
		return check_read_file_text(
			path,
			encoding=encoding,
			executor=self.executor_for(target),
		)

	def path_exists(
		self,
		path: OraclePath,
		*,
		target: str | None = None,
	) -> bool:
		"""Returns whether a path exists in the selected target."""
		return check_path_exists(
			path,
			executor=self.executor_for(target),
		)

	def is_file(
		self,
		path: OraclePath,
		*,
		target: str | None = None,
	) -> bool:
		"""Returns whether a path is a regular file in the target."""
		return check_path_is_file(
			path,
			executor=self.executor_for(target),
		)

	def is_dir(
		self,
		path: OraclePath,
		*,
		target: str | None = None,
	) -> bool:
		"""Returns whether a path is a directory in the target."""
		return check_path_is_dir(
			path,
			executor=self.executor_for(target),
		)

	def run_command(
		self,
		*,
		cmd: str | Sequence[str],
		cwd: OraclePath | None = None,
		env: Mapping[str, str] | None = None,
		timeout_seconds: float,
		use_shell: bool = False,
		target: str | None = None,
	) -> ProcResult:
		"""Runs a command through the selected target."""
		return run_check_process_capture(
			cmd=cmd,
			cwd=cwd,
			env=env,
			timeout_seconds=timeout_seconds,
			use_shell=use_shell,
			executor=self.executor_for(target),
		)


class TaskOracleEnvSetupBase(_TaskOracleBase):
	"""Base class for environment setup oracles."""

	phase_label = OraclePhaseName.ENV_SETUP


class TaskOracleArtifactBuildBase(_TaskOracleBase):
	"""Base class for artifact build oracles."""

	phase_label = OraclePhaseName.ARTIFACT_BUILD


class TaskOracleBenchmarkPrepBase(_TaskOracleBase):
	"""Base class for benchmark preparation oracles."""

	phase_label = OraclePhaseName.BENCHMARK_PREP


class TaskOracleExperimentRunsBase(_TaskOracleBase):
	"""Base class for experiment execution and result validation oracles."""

	phase_label = OraclePhaseName.EXPERIMENT_RUNS

	# Common similarity helpers for raw data series.
	similarity = staticmethod(compute_similarity)
	elementwise_equal = staticmethod(elementwise_equal)
	elementwise_similarity_scores = staticmethod(elementwise_similarity_scores)
	elementwise_similarity_threshold = staticmethod(elementwise_similarity_threshold)
