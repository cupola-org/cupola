# Oracle

The oracle grades the agent's work: after the agent exits, it inspects the workspace and runs programmatic checks that score how much of the artifact the agent reproduced.

## 1. How it works

Each task has an `oracles/` directory of Python modules that define its checks. The oracle discovers the concrete oracle classes in that directory, one per phase, instantiates each with a shared `OracleInput`, calls its `report()` method to get a pass or fail result, and adds the phase results up into an `OracleResult` with a numeric score. It runs after the agent has finished and never interacts with the agent.

## 2. Class hierarchy

```
BaseCheck                        (abstract, in oracles/reporting.py)
    ├── Check                    (wraps a function, in oracles/reporting.py)
    ├── VersionCheck             (this and the rest in oracles/checks.py)
    ├── EnvVarCheck
    ├── PathCheck
    ├── CommandCheck
    ├── TextFileEqualityCheck
    ├── MinMatchingEntryCountCheck
    ├── ListSimilarityCheck
    ├── ElementwiseEqualityCheck
    ├── ElementwiseSimilarityThresholdCheck
    ├── WrittenDuringRunCheck    (this and the next two in oracles/freshness.py)
    ├── FilesWrittenDuringRunCheck
    ├── NoShippedCopiesCheck
    └── ... (custom checks for specific tasks)

_OraclePhaseBase                 (abstract, in oracles/bases.py)
    └── _TaskOracleBase          (path and check helpers)
            ├── TaskOracleEnvSetupBase           # inherit from these
            │       └── OracleEnvSetup           # your concrete class
            ├── TaskOracleArtifactBuildBase
            │       └── OracleArtifactBuild
            ├── TaskOracleBenchmarkPrepBase
            │       └── OracleBenchmarkPrep
            └── TaskOracleExperimentRunsBase
                    └── OracleExperimentRuns
```

Your phase classes inherit from the four `TaskOracleXxxBase` classes (exported by `evaluator.oracles`), each of which sets its phase and inherits from `_TaskOracleBase` the path helpers (`self.workspace_path(...)`, `self.artifact_path(...)`, etc.) and the check helpers (`self.version_check(...)`, `self.command_check(...)`, etc.).

## 3. OracleInput

Each phase class is instantiated with an `OracleInput` (in `src/models.py`) that holds the run's directories and targets.

- `task_dir`: the task directory, where `task.toml` lives
- `artifact_dir`: the task's vendored artifact directory (`task_dir/artifact/`)
- `workspace_dir`: where the agent worked (the temporary workspace)
- `output_dir`: where the run's outputs go
- `artifact_mode`: the task's `artifact_mode` from the `[upstream]` table of `task.toml`, `upstream` when left out, as in `task.toml`
- `oracle_targets`, `oracle_phase_targets`: the targets that checks can run in and each phase's default target, from the `[oracle]` table of `task.toml`
- `host_docker`: the task's `artifact_requirements.docker`, which mounts in the container of the `task` target the Docker socket the agent's container had, the run's own daemon's, or the host's for a task with `host_docker = true` and for a rescore
- `runtime_result`: the result of the agent run (`None` when the oracle runs on its own)

`_TaskOracleBase` resolves these paths once and has helpers that build paths under them:

```python
self.workspace_path()              # workspace_dir
self.workspace_path("src")         # workspace_dir / "src"
self.artifact_path("data")         # artifact_dir / "data"
self.ref_path("timings.ref.json")  # task_dir / "refs" / "timings.ref.json"
self.task_path("oracles")          # task_dir / "oracles"
self.output_path("results.json")   # output_dir / "results.json"
```

`artifact_path()` raises `RuntimeError` unless the task's `artifact_mode` is `local` or `overlay`, since an upstream task has no artifact in `artifact_dir`.

## 4. Phase discovery

The discovery system (`oracles/discovery.py`) imports every `.py` file from the task's `oracles/` directory, finds concrete subclasses of the four base classes, and sorts them by priority:

```
ENV_SETUP (100) ARTIFACT_BUILD (200) BENCHMARK_PREP (300) EXPERIMENT_RUNS (400)
```

Each of the four phases needs exactly one concrete class, so a missing phase or a second class for the same phase raises `OracleLoadError`, as does an `oracles/` directory with no Python modules. While the modules load, the task directory is first on `sys.path`, so oracle modules can use relative imports (e.g., `from .common import find_repo_root`), and one task's oracle modules never replace another's.

## 5. How a phase runs

For each discovered phase, `run_oracle_classes()` in `oracles/execution.py` instantiates the class with `cls(context=context, logger=logger)` and calls its `report()`, which runs `build_oracle_report()`. That function calls `requirements()` to get the phase's checks, runs `check.check(executor)` on each one with the phase's executor and returns an `OracleReport` with one `CheckEntry` per check. The phase passes if `report().ok` is true, i.e., if no required check failed, while a phase that raises an exception fails. Every phase runs by default, but with `--oracle-fail-fast` evaluation stops at the first failed phase and the remaining phases are marked `PENDING`.

## 6. Check classes

A check is a frozen dataclass that inherits from `BaseCheck` and verifies one thing. You return a phase's checks from `requirements()`, and the base class runs them. Every check has a `name`, unique within its phase (e.g., `"rustc"`, `"dataset_file_exists"`), and an `optional` flag, which makes a failure of the check a warning that does not fail the phase.

A check's `check(executor: RuntimeCheckExecutor)` method returns a `CheckResult`. Custom checks and callables must use that executor for filesystem, environment and process access, so they run in the phase's target and never on the evaluator host by mistake. The check helpers of the phase classes (`self.version_check(...)`, `self.path_check(...)`, etc.) build checks that use the phase's executor, unless you pass `target=` to run one in another target.

`CheckResult` has the following fields.

- `ok`: whether the check passed
- `message`: human-readable description
- `stdout`, `stderr`: captured output (for command-based checks)
- `returncode`: process exit code
- `timed_out`: whether a timeout was hit
- `cwd`: the directory the command ran in

### Built-in check types

The built-in checks are in `oracles/checks.py`, and any phase can use any of them.

| Check | What it does |
| --- | --- |
| `VersionCheck` | runs a command (e.g., `rustc --version`), picks the version out of its output, fails if it is below `min_version` or above `max_version` and names the program and the version it found in its message (e.g., `rustc version 1.75.0 satisfies >= 1.70.0`) |
| `EnvVarCheck` | checks that an environment variable matches `expected` (`EnvMatchMode` exact, contains or regex) |
| `PathCheck` | checks that a path exists and, with `kind` (`PathKind`), that it is a file or a directory |
| `CommandCheck` | runs a command with a timeout and fails on a nonzero exit, or if `signature` is set and the output does not contain it, which it finds even when the saved output is truncated, and gives the command `stdin_text` as its input if you set it (e.g., `(exit)\n` for a server that reads commands), so you need no shell to pipe it |
| `TextFileEqualityCheck` | checks that two text files are equal |
| `MinMatchingEntryCountCheck` | fails if fewer than `min_count` entries of a directory match a glob pattern |
| `ListSimilarityCheck` | compares observed and reference number sequences with Pearson correlation (the default) or another `SimilarityMetric` (cosine, Jaccard, min-max) and fails below `min_similarity` |
| `ElementwiseEqualityCheck` | checks that two number sequences are equal at every position |
| `ElementwiseSimilarityThresholdCheck` | checks that every pair of elements has a similarity of at least `threshold` |

When the upstream repository commits the outputs that the oracle compares with `refs/`, the comparison passes before the agent runs anything. For such outputs, list them in `[run.prepare] remove` of `task.toml` (see [Adding a task](../howtos/add_task.md)) and add a `WrittenDuringRunCheck` (in `oracles/freshness.py`), which fails if the file was last modified before the agent started (`runtime_result.started_at`), e.g., after the agent restored it from git. It reads the modification time in whole seconds and fails when the oracle runs without a run result, and since a `touch` of the file also passes it, it shows only that the file changed during the run. `FilesWrittenDuringRunCheck` applies the same test to every file that matches a glob, such as a matrix of results or a set of built binaries, with one `stat` for all of them, and also fails when fewer files match than you expect. When the artifact ships its outputs in an archive or a second repository, a `NoShippedCopiesCheck` fails if any output is byte for byte a shipped copy, given the SHA-256 of each shipped file, which you compute once and keep in `refs/`.

### Tools outside the default PATH

An agent may install a tool where a reviewer would accept it but where a bare command on the default PATH does not find it, e.g., a project venv in `<workspace>/.venv` or .NET in `~/.dotnet`. `oracles/tool_lookup.py` finds such tools through the check's executor. It searches these locations in order, and the first one that holds the tool wins:

1. the default PATH, and if you pass a `probe` or a version range (see below), every other directory on PATH that holds the tool, in PATH order, e.g., `/usr/bin/python3`, which has the packages that apt installs, after the base image's `/usr/local/bin/python3`
2. `<workspace>/.venv/bin` and `<workspace>/venv/bin`
3. the `bin` directory of every venv one level under the workspace, which it recognizes by its `pyvenv.cfg` file whatever its name
4. `~/.dotnet`, `~/.cargo/bin` and `~/.local/bin`
5. `/usr/local/dotnet`, `/usr/share/dotnet`, `/usr/local/share/dotnet` and `/opt/dotnet`
6. the venvs one level under HOME, then two levels under HOME (e.g., a venv the agent moved into a directory of its own), then the same for `/tmp`
7. the Python installs that agents make outside venvs, first conda and its relatives (`bin` and then `envs/*/bin` of `~/miniconda3`, `~/anaconda3`, `~/miniforge3`, `~/mambaforge` and `/opt/conda`, in this order), then pyenv's `~/.pyenv/versions/*/bin`, then the Pythons that uv installed in `~/.local/share/uv/python/*/bin`
8. the matches of any extra glob patterns you give for a task

Glob matches are taken in sorted order, with shallower venvs before deeper ones. The lookup never globs under `/opt`, where the evaluator may keep its own venv, so it reaches `/opt` only through the named paths above, the envs in `/opt/conda/envs` (Cupola's own venv is never a conda prefix) or a pattern without wildcards.

When none of these locations holds the tool, or with a probe none passes it, the lookup searches the filesystem with one `find` command in the check's runtime, since the agent may have installed the tool anywhere and only put it on `PATH` for its own commands (e.g., .NET in `/tmp/kondo-dotnet`). The search looks for executable files named exactly like the tool under `/tmp`, `/home`, `/root`, `/usr/local`, `/srv` and the workspace, up to 5 directory levels below each root, for at most 30 seconds. It never enters `/opt`, `/proc`, `/sys`, `/dev` or `/run`, and in a local runtime it also skips Cupola's own checkout and venv. It tries at most the first 16 matches in sorted order, skips a match that fails the probe and uses the first one that passes it, or without a probe the first match, and the check's message says so, e.g., `used dotnet found at /tmp/kondo-dotnet/dotnet by a filesystem search, not on PATH`.

If you pass a `probe`, the location must also run the probe command successfully, which skips a system `python3` that lacks the packages. With `probe_min_version` or `probe_max_version` the version that the probe command prints must also be in range, as in a version check, e.g., `probe=("--version",)` and `probe_min_version=(6, 0, 0)` for .NET 6 or newer. `python_probe(modules, min_version=..., max_version=...)` builds a probe that imports the modules and also checks the Python version, if you give one, so that a venv with the right packages on the wrong Python (e.g., one the agent made for a side check) is not chosen. When no location passes the probe, including the matches of the search, the checks use the first location in the list above so that they report its real error, and with a probe from `python_probe` their message also names the location that came closest and what it lacks, e.g., `no python3 imports all of numpy, pandas, sklearn, matplotlib; closest was /tmp/x/.venv/bin/python3, which lacks matplotlib`.

You build a `ToolFinder` in `requirements()` and pass it to `tool_version_check` or `tool_command_check`, which find the tool once per runtime when the checks run. They replace a first argument equal to the tool's name with the executable they found, put its directory first on `PATH` for a command check (so a script that runs the tool by name finds it too) and name the location they used in the check's message. `tool_command_check` also takes the `env` and `stdin_text` of a `CommandCheck`.

## 7. Scoring

The oracle score is the number of phases that passed, out of the `expected_score` in the `[oracle]` table of `task.toml` (4 by default, as for most tasks). The task's status in `task_result.json` is `success` only when the agent exited with status 0, no step of the run failed and every phase passed, and `error` otherwise, e.g., when the agent reached its time limit, even if all four phases passed. An interrupted run writes no `task_result.json`.

## 8. Running the oracle standalone

`cupola task oracle` scores a task's oracle without running the agent again, which helps while you write or change the oracle:

```bash
cupola task oracle aebench/eurosys25_egwalker --workspace-dir <workspace>
```

It checks the workspace on this machine (the task directory if you leave out `--workspace-dir`) and writes its results to `--output-dir` (the task's `output/` directory by default). With no run result, a `WrittenDuringRunCheck` fails there.

To rescore a finished run, pass its run directory with `--run`. The checks then run in the image Cupola saved when the agent stopped, and the result goes into the run directory as `oracle_rescore_<UTC time>.json` (see [run_benchmark.md](../howtos/run_benchmark.md#rescore-a-run)).

## 9. The `common.py` pattern

The oracle modules of a task often share helper code, which by convention goes in `oracles/common.py` and is imported by each phase module:

```python
# oracles/common.py
from pathlib import Path

def find_repo_root(workspace_dir: Path) -> Path | None:
    for candidate in workspace_dir.iterdir():
        if (candidate / ".git").is_dir():
            return candidate
    return None
```

```python
# oracles/env_setup.py
from .common import find_repo_root
```

`common.py` is not discovered as a phase because it contains no oracle subclass.

## 10. Runs where the agent does nothing

`cupola task noop` runs a task through the normal pipeline with the `noop` harness, whose `agent.sh` does nothing, and so shows which phases of the oracle pass before anyone has done the work. A phase that passes then checks only what the artifact or the image already has, e.g., a result file the repository commits, and it may also pass a run that did not do the work (a false positive).

```bash
uv run cupola task noop eurosys24_decarbonization_potential
uv run cupola task noop --all
```

Each run ends with the phases it passed and its oracle score, as `cupola task run` ends with its score, and writes a normal run directory, with the monitors on for a Docker task as in `cupola task monitor`, deletes its workspace and, unless you pass `--keep-image`, deletes its saved image too. Since no agent code runs, a task that needs the host Docker daemon or runs on this machine runs without `--allow-host-docker` or `--allow-unsafe-local`. With `--all`, the command runs every task that `cupola task list --validate` marks valid, one after another, names the invalid ones it skipped, and prints a table with one row per task and a 1 for each phase that passed (`ev`, `ab`, `bp` and `er` are the four phases in order):

```plaintext
                task  ev  ab  bp  er  total
eurosys24_decarboniz   0   0   1   0      1
```

Task names are cut to 20 characters, and a row of `er` in every column is a run that could not happen, e.g., when the artifact could not be cloned, with the reasons listed below the table. The command also writes the table with full task names to `~/.cache/cupola/noop/<start time>/noop_summary.csv` (see [records.md](records.md#25-noop_summarycsv)) and prints its path. Its exit code is 1 only when a run could not happen, since the scores measure the oracle and not an agent, and benchmark summaries leave out the runs of the `noop` harness for the same reason. You can also run the harness by hand, with `cupola task run <task> --agent noop --model none`.
