# Cupola overview

Cupola evaluates AI agents on *artifact evaluation* (AE) tasks: given the source code and instructions from a peer-reviewed paper, can an agent reproduce the paper's key results?

## 1. Tasks

The unit of work in Cupola is called a **task**. Each task is a directory (sometimes called a bundle) that packages everything needed to evaluate one research artifact:

```plaintext
aebench/eurosys25_egwalker/
├── task.toml          # task config: identity, source, runtime, oracle config
├── refs/              # reference data (checksums, expected results, etc.)
│   ├── datasets.ref.json
│   └── timings.ref.json
└── oracles/           # evaluation logic, one file per phase
    ├── __init__.py    # makes oracles/ a Python package
    ├── env_setup.py
    ├── artifact_build.py
    ├── benchmark_prep.py
    └── experiment_runs.py
```

`task.toml` is the central configuration file. It declares the task ID, where to fetch the artifact from (git URL, local path, or archive), runtime parameters (Docker image, timeout), and oracle settings.

## 2. The four evaluation phases

Every task uses the same four-phase structure, always in this order.

1. **env_setup** -- required tools and their versions, environment variables, directory structure
2. **artifact_build** -- build commands succeed, expected binaries or modules are present
3. **benchmark_prep** -- datasets downloaded, checksums match, instrumentation hooks work
4. **experiment_runs** -- experiments ran and produce results within tolerance of the reference

Each phase that passes scores one point. Every task must implement all four phases, so the expected score is 4. By default every phase runs even if an earlier one fails. Pass `--oracle-fail-fast` to skip the remaining phases (marked `PENDING`) after the first failure, which is useful because you can't build without the environment, can't run experiments without the build, and so on.

## 3. How a task run works

When you run a task, Cupola performs these steps:

```
CLI
  │
  ▼
run_task()
  ├── load task.toml → TaskManifest
  ├── prepare workspace (clone repo / copy files / extract archive)
  ├── build prompt (system prompt + task instructions)
  ├── start DockerRuntime or LocalRuntime
  ├── run_agent() → run selected shell harness → AgentResult
  ├── stop and optionally commit the Docker container
  └── DirectOracleRunner.execute() → run four oracle phases → OracleResult
        └── write task_result.json
```

The agent reads the file selected by `run.instructions.path`. It installs dependencies, builds the artifact, downloads data, and runs experiments in the workspace. After the agent exits, the oracle inspects the workspace and scores the result.

## 4. Source layout

```plaintext
src/
├── cli.py                    # CLI entry point (the cupola command)
├── models.py                 # all shared Pydantic models
├── config.py                 # resolved runtime settings
├── project_config.py         # project/workspace/user config loading from TOML
├── constants.py              # file-name templates, defaults
├── settings.py               # logging enum definitions
├── prompting.py              # Jinja2 prompt template rendering
├── sources.py                # workspace setup (git clone, copy, archive extract)
├── task_loader.py            # instruction text loading + goal injection
├── utils.py                  # safe_name, process_start
├── log.py                    # logging config
├── log_view.py               # prints a log file, and the lines added to it later
├── console.py                # full screen command line above a timeline of the newest or a chosen run
├── git.py                    # git bundle / checkout / cache helpers
│
├── runtime/                  # task execution layer
│   ├── task_runner.py        # prepares and runs one task, then starts the oracle
│   ├── agent_runner.py       # prepares credentials and runs a shell harness
│   ├── agents.py             # agent discovery and agent.toml validation
│   ├── agent_support/        # entry script and output timestamper shared by all agents
│   ├── monitors/             # monitors that record what the agent does during a run
│   ├── oracle_runner.py      # in-process and subprocess oracle runners
│   ├── oracle_rescore.py     # rescores a finished run in its saved image
│   ├── backend.py            # Docker and local runtime backends
│   ├── btrfs.py              # btrfs subvolumes and read-only snapshots
│   ├── session.py            # RunSession: shared state for one task run
│   ├── workspace.py          # temp workspace creation and cleanup
│   ├── workspace_capture.py  # what the agent changed in the workspace and container
│   ├── tasks.py              # builds a task's run config from its task.toml
│   └── reporting.py          # output paths, report writing
│
├── evaluator/                # oracle layer
│   ├── loader.py             # load and validate task.toml → TaskManifest
│   ├── registry.py           # workspace setup and the task registry
│   ├── authoring/            # helpers that create and validate task bundles
│   └── oracles/
│       ├── discovery.py      # discovers concrete oracle classes in a task
│       ├── execution.py      # instantiates + runs phases, produces OracleResult
│       ├── bases.py          # TaskOracleXxxBase classes with path helpers
│       ├── checks.py                  # check classes that task oracles use
│       ├── oracle_checks_runtime.py   # local, active session, and Docker modes for checks
│       ├── process.py                 # runs check commands and captures their output
│       └── reporting.py               # BaseCheck, CheckResult, OracleReport, report logging
│
├── trace_viewer/             # cupola trace export, follow, and serve
│
└── trajectory_audit/         # cupola audit-trace
```

## 5. Configuration

The workspace is discovered by walking up from the current working directory until `cupola.toml` or `tasks.json` is found. Settings are resolved from several layers. Later layers take priority over earlier ones.

1. **`tasks.json`** -- task registry (which tasks exist and where they live)
2. **`cupola.toml`** -- workspace-level config (checked into the repo)
3. **`~/.config/cupola/config.toml`** -- user config (per developer machine)
4. **Environment variables** -- override anything at runtime

| Variable | What it does |
|---|---|
| `ANTHROPIC_API_KEY` | API key for the `claude` harness |
| `CODEX_API_KEY` or `OPENAI_API_KEY` | API key for the `codex` harness |
| `CLAUDE_CODE_OAUTH_TOKEN` | subscription token for the `claude_non_api` harness |
| `CUPOLA_DEFAULT_TIMEOUT_MS` | per-task timeout in milliseconds |
| `CUPOLA_EPHEMERAL_WORKSPACE_ROOT` | where to create temp workspaces (default `/tmp/workspaces`) |
| `CUPOLA_PRESERVE_FAILED_WORKSPACE` | keep workspace on failure (`true`/`false`) |
| `CUPOLA_DEFAULT_DOCKER_IMAGE` | default Docker image for Docker-mode tasks |
