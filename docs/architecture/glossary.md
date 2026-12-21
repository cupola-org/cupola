# Glossary

This glossary lists the types and functions you are most likely to meet when you work on Cupola or write oracle code, and leaves out the others.

## Models (in `models.py`)

- **TaskManifest**: the full task definition loaded from `task.toml`. It holds the task ID, the goal, the run config, the oracle config, the upstream source and the paper.
- **RunConfig**: a single task's run parameters (source, instructions path, runtime settings, prompt profile). Nested inside `TaskManifest` as `task.run`.
- **OracleConfig**: oracle settings, i.e., the expected score, the targets the checks can run on (`local`, `task` or a Docker image) and which target each phase uses (`phase_targets`).
- **RuntimeConfig**: runtime mode (docker/local), image, timeout, GPU flag, and whether the container is saved as an image before the oracle runs.
- **OracleInput**: context passed to oracle phase classes (task_dir, artifact_dir, workspace_dir, output_dir, runtime_result and the oracle targets).
- **PromptArgs**: inputs for the Jinja2 prompt renderer (task text, workspace path, runtime mode, timeout, etc.).
- **RunResult**: outcome of one agent task run (status, timings, workspace path, runtime, agent result, monitor summary), one line of `result.jsonl`.
- **OracleResult**: outcome of oracle evaluation (status, score, per-phase results).
- **TaskRunResult**: the combined run and oracle result for one task, saved as `task_result.json`.
- **AgentResult**: the agent's model, exit code, reasoning effort, output and message count.

## Config loading (in `project_config.py` and `config.py`)

- **ProjectConfig**: top-level project config loaded from `cupola.toml`.
- **Config**: the resolved runtime settings, from the `CUPOLA_` environment variables, the project config and the defaults in `constants.py`.
- **AppState**: holds the `ProjectState` (the workspace root, its config and its task registry) and the `Config`, and is created once per CLI command.

## Runtime (in `runtime/`)

- **run_task()**: prepares one task, runs the selected agent harness and the oracle (and with `--trajectory-audit` the trajectory audit), and returns a `TaskRunResult`.
- **run_agent()**: runs an agent's entry script in the runtime and writes its timestamped output to `runner_output.log`.
- **RunSession**: frozen dataclass with per-task state shared between the runtime backend and the agent.
- **BenchRuntime** (Protocol): interface for Docker/local runtime backends.
- **get_runtime()**: factory that returns the right backend for a given runtime mode.

## Oracle (in `evaluator/oracles/`)

- **BaseCheck**: abstract base of all oracle checks, whose subclasses implement `check(executor)` with the runtime executor that the phase runner passes in.
- **CheckResult**: pass/fail outcome of one check, with message, stdout/stderr, exit code.
- **CheckEntry**: one row in an oracle report, with the check's name, outcome (passed/failed/warning), message, and whether the check is optional.
- **CheckOutcome**: enum with the values PASSED, FAILED and WARNING.
- **OracleReport**: collects CheckEntry objects from a phase and exposes pass/fail counts.
- **TaskOracleEnvSetupBase**, **TaskOracleArtifactBuildBase**, **TaskOracleBenchmarkPrepBase**, **TaskOracleExperimentRunsBase**: the base classes in `bases.py` that a task's oracle phases inherit from.
- **run_oracle()**: loads and runs all oracle phases of a task and returns an `OracleResult`.
- **run_oracle_classes()**: runs discovered oracle phases in order and returns an `OracleResult`.
- **discover_oracle_classes()**: finds and validates the oracle classes in a task's `oracles/` directory.

## Enums (in `settings.py`)

- **LogLevel**: `debug`, `info`, `warning`, `error`
- **LogRenderer**: `console`, `json`
