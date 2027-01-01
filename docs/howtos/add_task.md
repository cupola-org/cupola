# Adding a task

This guide shows how to add a research artifact to Cupola as a task bundle, with its `task.toml`, the reference data in `refs/` and the oracle code for all four phases.

## 1. What is a task bundle?

A task bundle is a self-contained directory with everything Cupola needs to evaluate an agent against one research artifact:

```plaintext
aebench/venue24_paperid/
├── task.toml              # manifest: identity, source, runtime, oracle
├── refs/                  # reference outputs the oracle checks against
│   ├── datasets.ref.json
│   └── results.ref.json
└── oracles/               # evaluation logic, one file per phase
    ├── __init__.py        # makes oracles/ a Python package
    ├── common.py          # shared helpers (not a phase itself)
    ├── env_setup.py
    ├── artifact_build.py
    ├── benchmark_prep.py
    └── experiment_runs.py
```

> [!NOTE]
> A bundle may also have an `artifact/` directory, which holds a local copy of the artifact when `[upstream]` sets `artifact_mode = "local"`, or files laid over the upstream checkout when it sets `artifact_mode = "overlay"`. To check an oracle against a workspace that you prepared yourself, you do not need it: point `cupola task oracle` at the workspace with `--workspace-dir` (see [section 7](#7-test-the-oracle-standalone)).

## 2. Scaffold the bundle

Use `cupola task init` to create a starter bundle:

```bash
uv run cupola task init --blank \
  --id venue24_paperid \
  --target-dir aebench/venue24_paperid
```

`--id` is the task ID, by convention `<venue><year>_<shortname>` (e.g., `osdi24_kondo`), and `--target-dir` is the directory to create, `aebench/<id>` by default, which must be new or empty. Instead of `--blank` you can pass the artifact's path or URL, but Cupola only uses its name, as the task ID when `--id` is missing, and ignores `--ref` for now, so either way you fill in the `[upstream]` table by hand. You can also skip the command and create the directory and its `task.toml` yourself.

The command writes a starter `task.toml` with a placeholder goal, empty `artifact/` and `refs/` directories and starter oracles in `oracles/`. `cupola task template <task>` writes the starter oracles into an existing bundle without replacing files that exist, and `cupola task validate <task>` checks that the bundle has `task.toml`, `refs/` and `oracles/` and that they load, which is worth running after each of the following steps.

## 3. Write `task.toml`

`task.toml` is the task's manifest. The example below sets most of its fields, and the fields you leave out take the defaults in `src/models.py` (e.g., `artifact_mode = "upstream"`, a 96-hour timeout, and the `"task"` target for every oracle phase):

```toml
id = "eurosys25_egwalker"

[goal]
claim = "Build eg-walker, stage the referenced datasets, and reproduce the benchmark timing outputs."
outputs = "The built eg-walker binaries, the datasets prepared as the README describes, and results/timings.json from the README's benchmark steps (step2a, step2b, then collect)."
variation = "Absolute timings depend on the hardware."

[run]
id = "eurosys25_egwalker"

[run.instructions]
path = "README.md"
required_evidence = [
  "Save the benchmark stdout to results/table1.txt.",
  "Keep the full experiment log at logs/experiment.log.",
  "Leave generated result files in results/ for the oracle to inspect.",
]

[run.runtime]
mode = "docker"
image = "agent-env:latest"
timeout_ms = 345600000
gpu = false
interactive = false
commit_before_oracle = true
keep_committed_snapshot = true
include_workspace_in_snapshot = true
snapshot_timeout_seconds = 3600.0

[run.artifact_requirements]
docker = false
compose = false

[run.prompt]
profile = "artifact-eval-v1"

[oracle]
expected_score = 4

[oracle.phase_targets]
env_setup = "local"
artifact_build = "task"
benchmark_prep = "task"
experiment_runs = "local"

[upstream]
source_type = "git"
url = "https://github.com/josephg/egwalker-paper.git"
ref = "4d9bef55e4f2e3b3b8b0efe8f91cd35d34ed35a8"
artifact_mode = "upstream"

[paper]
url = "https://example.com/paper.pdf"
sha256 = "0000000000000000000000000000000000000000000000000000000000000000"
title = "Artifact paper title"
```

The following fields need the most thought.
- The three `[goal]` fields are copied into the agent's prompt, so they describe the task and never the grader, which means that you leave out the oracle, reference values, thresholds and pass conditions, and do not tell the agent how to behave (e.g., what to fix or what not to edit). `claim` states what the paper claims and what the task reproduces, `outputs` lists the outputs and the README steps that produce them, and `variation`, which the agent sees as "Expected variation", states facts about variation and scope, such as which results depend on the hardware, which are deterministic and what is outside the task (`"n/a"` when there is nothing to say).
- `run.instructions.required_evidence` lists the exact logs, redirected stdout files, tables or result files that the agent must leave for the oracle, without repeating what `outputs` already lists.
- `run.prepare.remove`, in an optional `[run.prepare]` table, lists workspace paths that Cupola deletes after checking out the artifact and before the agent starts, e.g., `remove = ["results/table1.csv"]` when the repository commits the results the oracle checks, which would otherwise pass without a run. Each path is relative to the workspace and stays in the repository's git history, so the oracle should also check that the file was written during the run (see `WrittenDuringRunCheck` in [Oracle](../architecture/oracle.md)).
- `run.runtime.mode` is `"docker"` for most tasks, since the container isolates the artifact and its dependencies from the host, while `"local"` runs the agent directly on the host, so it suits only small tasks that are safe to run there, and every run of them needs `--allow-unsafe-local`.
- `run.runtime.timeout_ms` should be generous, since large builds and dataset downloads can take hours: the default is 96 hours (`345_600_000`), and 4 hours (`14_400_000`) is enough for most tasks.
- `run.artifact_requirements.docker = true` is for artifacts that build or run their own Docker images, and such a run gets a Docker daemon of its own. Set `host_docker = true` as well only when that daemon cannot serve the artifact, e.g., when it measures Docker itself, and every run of such a task needs `--allow-host-docker` (see [Agent harnesses](add_agent.md#api-authentication)).
- `oracle.phase_targets` chooses where each oracle phase runs checks, namely (1) `"task"` (the default) in the task's runtime, e.g., the agent's container, (2) `"local"` on the host, and (3) a target that you define in an `[oracle.targets.<name>]` table with `type = "docker_image"`, an `image` and an absolute `working_dir` in a container of that image.
- `upstream.ref` should be a full commit hash, since branches move over time and a task that points at a branch stops being reproducible.

## 4. Register the task

Add an entry to `tasks.json`:

```json
{
  "schema_version": 1,
  "tasks_dir": "aebench",
  "tasks": {
    "eurosys25_egwalker": {"path": "aebench/eurosys25_egwalker"},
    "venue24_paperid":    {"path": "aebench/venue24_paperid"}
  }
}
```

With this entry the CLI resolves the task's ID to its path wherever it accepts a task, and `cupola task list` shows the task as registered (a bundle under `aebench/` also resolves by ID without an entry, but the list then shows it as unregistered).

## 5. Prepare reference data

The `refs/` directory holds the ground truth that the oracle checks against, and working it out is often the most laborious part of adding a task. What goes in here depends on the task, but the following patterns are common.
- Dataset manifests with expected file sizes or checksums
- Expected experiment outputs (JSON with numeric results from a correct run)
- Signature strings expected in command output

Run the experiment yourself on the artifact and save the outputs as reference files:

```bash
python run_experiment.py > results.json
cp results.json aebench/venue24_paperid/refs/results.ref.json
```

Commit these files with the bundle, since the oracle reads them from `refs/` whenever it scores a run.

## 6. Implement the oracle

The oracle lives in `oracles/`, where Cupola imports every module and finds each phase by the base class that its class inherits from, so the file names below are a convention, while each of the four phases needs exactly one class (a missing or duplicate phase stops the oracle with an error).

### Base classes

Each phase class inherits from the `TaskOracleXxxBase` class of its phase, which gives it the oracle's context, the task's paths and the check helpers used below.

| File | Inherit from |
|---|---|
| `oracles/env_setup.py` | `TaskOracleEnvSetupBase` |
| `oracles/artifact_build.py` | `TaskOracleArtifactBuildBase` |
| `oracles/benchmark_prep.py` | `TaskOracleBenchmarkPrepBase` |
| `oracles/experiment_runs.py` | `TaskOracleExperimentRunsBase` |

### Path helpers

Inside any oracle class, these methods return host paths:

```python
self.workspace_path()              # where the agent worked
self.workspace_path("src", "app")  # workspace/src/app
self.artifact_path("data")         # the bundle's artifact/data
self.ref_path("results.ref.json")  # aebench/venue24_paperid/refs/results.ref.json
self.output_path("oracle_out.json")  # the oracle's output directory
```

`artifact_path()` works only for tasks with `artifact_mode = "local"` or `"overlay"` and raises an error for an upstream task, whose artifact is in the workspace, so check that one with `workspace_path()` or `runtime_path()`.

### Shared helpers: `oracles/common.py`

Put code shared across phases in `common.py`, which phase modules import with `from .common import ...` and which discovery passes over, since it defines no phase class:

```python
# oracles/common.py
from pathlib import Path

def find_repo_root(workspace_dir: Path) -> Path | None:
    for entry in workspace_dir.iterdir():
        if entry.is_dir() and (entry / ".git").is_dir():
            return entry
    return None
```

### Phase 1: env_setup

Check that required tools are installed at the right versions:

```python
from __future__ import annotations
from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase, PathKind
from evaluator.oracles.reporting import BaseCheck


class OracleEnvSetup(TaskOracleEnvSetupBase):
    def requirements(self) -> Sequence[BaseCheck]:
        return (
            self.version_check(
                name="python3_version",
                cmd=("python3", "--version"),
                min_version=(3, 10, 0),
            ),
            self.path_check(
                name="instructions_exist",
                path=self.workspace_path("README.md"),
                kind=PathKind.FILE,
            ),
        )
```

A bare `python3` or `dotnet` only finds the tools on the default PATH, but agents often install them elsewhere, e.g., into the venv the README asks for or into `~/.dotnet`. For those tools, use the lookup in `evaluator.oracles.tool_lookup`, which also searches venvs in the workspace, HOME and `/tmp`, the usual .NET install directories, `~/.cargo/bin`, `~/.local/bin` and any glob patterns you add, as described in [oracle.md](../architecture/oracle.md#tools-outside-the-default-path):

```python
from evaluator.oracles.tool_lookup import (
    ToolFinder,
    python_probe,
    tool_command_check,
    tool_version_check,
)

python = ToolFinder(
    "python3",
    workspace=self.runtime_path(),
    # use the first python3 from 3.8 to 3.11 that imports both
    probe=python_probe(("numpy", "pandas"), min_version=(3, 8), max_version=(3, 11)),
)
checks = (
    tool_version_check(
        name="python3_version", finder=python, args=("--version",), min_version=(3, 8, 0)
    ),
    tool_command_check(
        name="dep_pandas_importable",
        finder=python,
        cmd=("python3", "-B", "-c", "import pandas"),
        timeout_seconds=120.0,
    ),
)
```

### Phase 2: artifact_build

The build phase usually checks that the expected output files exist (the "verify" mode below), and it can offer a "command" mode, chosen by an environment variable, that runs the build again:

```python
from __future__ import annotations
import os
from collections.abc import Sequence
from pathlib import Path

from evaluator.oracles import TaskOracleArtifactBuildBase, PathKind
from evaluator.oracles.reporting import BaseCheck

_EXPECTED_OUTPUTS = ("build/my-tool", "build/lib/my-lib.so")
_BUILD_MODE_ENV = "AE_MYPAPER_BUILD_MODE"


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
    def requirements(self) -> Sequence[BaseCheck]:
        mode = (os.environ.get(_BUILD_MODE_ENV, "verify") or "verify").strip().lower()

        if mode == "command":
            return (self.command_check(
                name="build_artifact",
                cwd=self.workspace_path(),
                cmd=("make", "-j8", "all"),
                timeout_seconds=3600.0,
            ),)

        return tuple(
            self.path_check(
                name=f"output_{Path(rel).name}",
                path=self.workspace_path(rel),
                kind=PathKind.FILE,
            )
            for rel in _EXPECTED_OUTPUTS
        )
```

### Phase 3: benchmark_prep

Check that datasets were downloaded and any prep tools built:

```python
from __future__ import annotations
from collections.abc import Sequence

from evaluator.oracles import TaskOracleBenchmarkPrepBase, PathKind
from evaluator.oracles.reporting import BaseCheck


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
    def requirements(self) -> Sequence[BaseCheck]:
        return (
            self.path_check(
                name="dataset_dir",
                path=self.workspace_path("data", "my-dataset"),
                kind=PathKind.DIRECTORY,
            ),
            self.path_check(
                name="dataset_file",
                path=self.workspace_path("data", "my-dataset", "train.csv"),
                kind=PathKind.FILE,
            ),
            self.min_matching_entry_count_check(
                name="prepared_result_count",
                directory=self.workspace_path("outputs"),
                pattern="*.json",
                min_count=1,
            ),
        )
```

### Phase 4: experiment_runs

The last phase compares the agent's results with the reference values. The example below reads the results through `self.read_text` and `self.runtime_path`, so the check works wherever the oracle runs (in the agent's container, or in the image Cupola saved when it rescores a run), and reports a missing results file with `path_check` instead of crashing. It then compares the values with `ListSimilarityCheck`, which compares two sequences of floats with a `SimilarityMetric` (`PEARSON` by default, or `COSINE`, `MIN_MAX`, `JACCARD_SET` and `JACCARD_MULTISET`):

```python
from __future__ import annotations
import json
from collections.abc import Sequence

from evaluator.oracles import (
    TaskOracleExperimentRunsBase,
    ListSimilarityCheck,
    PathKind,
    SimilarityMetric,
)
from evaluator.oracles.reporting import BaseCheck


def _values(data: dict[str, dict[str, float]]) -> list[float]:
    return [float(v) for variants in data.values() for v in variants.values()]


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
    def requirements(self) -> Sequence[BaseCheck]:
        results = self.runtime_path("outputs", "results.json")
        if not self.path_exists(results):
            return (self.path_check(name="results_file", path=results, kind=PathKind.FILE),)
        observed = _values(json.loads(self.read_text(results)))
        reference = _values(json.loads(self.read_text(self.ref_path("results.ref.json"))))

        return (
            ListSimilarityCheck(
                name="results_correlation",
                observed=observed,
                reference=reference,
                metric=SimilarityMetric.PEARSON,
                min_similarity=0.75,
            ),
        )
```

> [!NOTE]
> A Pearson correlation of 0.75 is a reasonable starting point for performance benchmarks, while outputs that must match exactly (e.g., classification accuracy) call for `ElementwiseEqualityCheck`.

## 7. Test the oracle standalone

Before running the full pipeline, test the oracle by itself:

```bash
uv run cupola task oracle aebench/venue24_paperid \
  --workspace-dir /path/to/prepared/artifact \
  --output-dir /tmp/cupola-venue24-paperid-oracle
```

The command runs all four phases on this machine against the workspace that you prepared, and writes the results to `--output-dir` (the bundle's `output/` directory by default). Without `--workspace-dir` it uses the task directory itself as the workspace, and to score a finished run again you pass its run directory with `--run` instead.

## 8. Check what passes without an agent

Before you run an agent, run the task with the `noop` harness, which does nothing:

```bash
uv run cupola task noop venue24_paperid
```

The command goes through the full pipeline and prints the phases that passed. A phase that passes here checks only what the workspace or the image already has, such as a result file that the repository commits, so unless that is all the phase should check, change it until it fails here, e.g., by listing the file in `[run.prepare] remove` and adding a `WrittenDuringRunCheck`. [oracle.md](../architecture/oracle.md#10-runs-where-the-agent-does-nothing) describes the command, including `--all`, which runs every task and writes a summary to `~/.cache/cupola/noop/<start time>/noop_summary.csv`.

## 9. Run the full task

After the standalone oracle passes, run the complete agent and oracle pipeline:

```bash
uv run cupola task run venue24_paperid \
  --agent codex_non_api \
  --model gpt-5.5
```

See [Agent harnesses](add_agent.md) for the other harnesses and their credentials.

## 10. Best practices

- Keep `requirements()` deterministic, so that the same workspace always gives the same checks.
- Let the oracle read the workspace and never write to it, so that scoring the same workspace twice gives the same result.
- Give each `command_check` a timeout with room for slower machines, since build times vary a lot between machines.
- Pass `optional=True` for checks that should not fail the phase.
- Give checks descriptive `name` strings (e.g., `"rustc_version"` and not `"check1"`), since the oracle report shows them.
- When an expected file or directory may be missing, check it with `path_check` or a `BaseCheck` subclass of your own that fails with a message naming the path, so the oracle reports the problem and does not crash.
