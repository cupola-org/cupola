# Running the tests

## 1. Prerequisites

The test suite uses [pytest](https://docs.pytest.org/), which is one of the project's dev dependencies, so install them with [uv](https://docs.astral.sh/uv/):

```bash
uv sync --dev
```

All commands below assume you are running from the repository root (the directory with `pyproject.toml`).

## 2. Running the stable suite

The unit and functional tests need neither Docker nor a Rust toolchain, and they are the tests that every pull request runs, next to the `ruff` and `mypy` checks that the [README](../../README.md) lists:

```bash
uv run python -m pytest tests/unit tests/functional
```

The run takes a few seconds and ends with a line such as `585 passed in 14.26s`, where the count grows as tests are added and one test is skipped on a machine without `node`. To list every test in all three tiers without running them:

```bash
uv run python -m pytest --collect-only -q
```

The integration tier needs more, since some of its tests use Docker, `cargo` or a btrfs workspace root, and skip themselves when these are missing ([section 4](#integration-tests) lists them).

Some useful flags:
```bash
uv run python -m pytest -v             # show each test as it runs
uv run python -m pytest -x --tb=short  # stop on first failure, compact traceback
```

## 3. Test layout

```plaintext
tests/
├── conftest.py               # adds src/ to sys.path
├── identity_names.py         # the project's names, which nothing that reaches the agent may contain
├── fixtures/
│   └── trajectory_audit/     # sample commands.jsonl traces for the trajectory audit
├── unit/                     # one module or function at a time, about 40 files
├── functional/               # one component against the real filesystem, no agents or Docker
│   ├── test_aggregation.py   # benchmark result aggregation and markdown
│   └── test_prompting.py     # Jinja2 prompt rendering
└── integration/              # several components together
    ├── conftest.py           # puts src/ on PYTHONPATH and the stub tools first on PATH
    ├── .fakebin/             # stub rustc, cargo, node and make that print a version
    ├── cush/                 # builds cush with cargo and drives it with a fake broker
    ├── mock-task/
    │   ├── fixture/          # self-contained workspace (cupola.toml, tasks.json, a task, a mock agent)
    │   └── test_mock_task_e2e.py  # four-phase oracle execution
    └── test_*.py             # oracle runners, task runs, monitors, console and Docker tests
```

## 4. Running individual tiers

### Unit tests

Unit tests check one module or function at a time, with Docker and the agent CLIs replaced by stubs, so the whole tier runs in seconds, although many tests write files under `tmp_path` and a few run `git` or `node`.

```bash
uv run python -m pytest tests/unit/
```

| Files | What they cover |
|---|---|
| `test_discovery.py`, `test_scoring.py`, `test_requirements.py`, `test_oracle_*.py` | finding oracle classes, scoring phases in `fail_fast` and `continue` mode, the check classes, the oracle runtimes and rescoring with `--run` |
| `test_loader.py`, `test_task_*.py`, `test_runtime_tasks.py`, `test_goals.py` | loading, validating, listing and resolving tasks, the run config built from `task.toml`, and the goal of every task under `aebench/` |
| `test_agent*.py`, `test_cli_*.py`, `test_dockerfile.py` | the built-in harnesses and their credentials, the CLI's help and errors, and what the agent image contains |
| `test_monitor*.py`, `test_file_events.py`, `test_tracked_files.py`, `test_system_files.py`, `test_final_workspace.py`, `test_snapshot_retention.py` | the monitors, file events, what the agent changed and the Docker snapshot kept after the run |
| `test_console.py`, `test_log_view.py`, `test_trace_*.py`, `test_trajectory_audit.py` | `cupola console`, `cupola log`, the trace viewer, `cupola trace follow` and `cupola audit-trace` |
| `test_workspace*.py`, `test_git_workspace_checkout.py`, `test_project_config.py`, `test_old_variables.py` | creating and cleaning up workspaces, git checkouts, the workspace config, and variables named for the old framework |

### Functional tests

Functional tests exercise a whole component against the real filesystem, with stub oracle classes and model objects built in the test, so they need no agents or Docker.

```bash
uv run python -m pytest tests/functional/
```

| File | What it covers |
|---|---|
| `test_prompting.py` | `build_prompt_bundle`: profile resolution, workspace path, timeout, required evidence and `prompt_append` |
| `test_aggregation.py` | benchmark summarization: pass ratios, phase scores, JSONL output, markdown |

### Integration tests

Integration tests run several real components together, most of them with the self-contained mock task in `tests/integration/mock-task/fixture/`, copied to a temporary directory when a test changes it. A test whose requirement is missing skips itself.

```bash
uv run python -m pytest tests/integration/
```

| File | What it covers | Needs |
|---|---|---|
| `test_oracle_executor.py` | `run_oracle`: phase execution, failure reporting, result output | nothing more |
| `test_oracle_runner.py` | `DirectOracleRunner` and `SubprocessOracleRunner`, on a valid and an empty workspace | nothing more |
| `mock-task/test_mock_task_e2e.py` | the four oracle phases of the mock task and its result file | nothing more |
| `test_task_runner.py` | whole task runs with the mock agent, with the Docker runtime replaced by a fake | nothing more |
| `test_file_events_runner.py` | that a monitored run records file events and always stops the recorder, with fakes | nothing more |
| `test_run_metadata.py`, `test_run_metadata_follow.py` | `run_metadata.json`, and how `cupola trace follow` reads it | nothing more |
| `test_console_runs.py` | that a run typed in the console keeps going after the console quits | nothing more |
| `test_monitoring_broker.py` | the broker supervisor driving the real `broker.py` over a unix socket | nothing more |
| `test_workdir_snapshots.py` | the broker's snapshot requests, the Claude hook client and the hook | a btrfs workspace root, `CUPOLA_BTRFS_WORKSPACE_ROOT`, for some tests |
| `cush/` | what cush reports to the broker about a command and the process around it | `cargo` |
| `test_docker_backend.py`, `test_monitoring_docker.py`, `test_oracle_rescore.py`, `test_noop.py` | the Docker runtime, the shell monitor in a real container, rescoring a run in a saved image, and `cupola task noop --all` on the mock task in Docker | Docker and the `agent-env:latest` image |
| `test_file_events_kernel.py` | the eBPF recorder against a real container, and what each `--file-events` mode keeps | Docker, privileged containers, the recorder image (which the first monitored run builds) and `ubuntu:26.04` |

[Workdir snapshots](run_benchmark.md#workdir-snapshots) explains how to set up a btrfs workspace root.

## 5. Running a single file or test

```bash
uv run python -m pytest tests/unit/test_discovery.py
uv run python -m pytest tests/unit/test_discovery.py::test_discovers_all_four_oracle_classes
uv run python -m pytest -k "fail_fast"
```

## 6. Markers

`pyproject.toml` declares five markers, which `-m` selects, e.g., `-m sanity` runs only the sanity tests and `-m "not cush"` leaves out the tests that build cush.

| Marker | Meaning |
|---|---|
| `sanity` | fast, no external services, on `test_oracle_runner.py`, `test_monitoring_broker.py` and `test_workdir_snapshots.py` |
| `cush` | builds the cush binary with `cargo` and drives it, on the tests in `tests/integration/cush/` |
| `docker_sanity` | needs Docker, an API key and the agent image, but no test uses it yet |
| `bundle_ci` | validates the official bundles, but no test uses it yet |
| `bundle_deep` | deep, non-blocking oracle probes of the official bundles, but no test uses it yet |

## 7. How source code is found

`pyproject.toml` puts `src/` on `sys.path`:
```toml
[tool.pytest.ini_options]
pythonpath = [".", "src"]
testpaths = ["tests"]
```

The integration conftest also puts `src/` on `PYTHONPATH`, so that child processes spawned by `SubprocessOracleRunner` can import the evaluator modules, and puts the stub tools in `tests/integration/.fakebin/` first on `PATH`, for the integration tests only.

You do not need `pip install -e .` to run the tests, since `uv sync --dev` already installs the project in editable mode, next to its runtime and test dependencies.

## 8. Adding new tests

A test of one module or function goes under `tests/unit/`, with `tmp_path` for any files it writes, and a test of a whole component against the real filesystem goes under `tests/functional/`, with real model objects and stub oracles but no network or Docker. A test of several components together goes under `tests/integration/`, where it builds its fixture tasks under `tmp_path`, or passes a `TaskManifest` straight to the oracle runners so that it does not depend on `load_task_spec`. If it needs Docker, `cargo` or another tool, it should skip itself when the tool is missing, as `test_docker_backend.py` does, and if it is fast and needs no external services, mark it with `@pytest.mark.sanity`.
