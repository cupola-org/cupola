# Step by Step: From a New Machine to a Scored Run

This guide takes you from a new Ubuntu 24.04 machine to a scored run of one task, and shows where to find the results, the oracle's verdict and what the agent did. Steps 1 to 6 need no agent credentials. The examples come from a run of `asplos25_einsum_ir`, which builds a tensor-contraction library and runs its benchmarks in about 10 minutes.

Run every command from a shell on the machine. On an image without `sudo`, such as a Docker container that runs as root, leave out `sudo`.

## 1. Install the system packages

Cupola needs `git` to fetch the repository, and `curl` to install `uv`:

```bash
sudo apt-get update
sudo apt-get install -y git curl ca-certificates
```

Check that `git --version` prints `git version 2.43.0` or newer.

## 2. Install Docker

Agents run in Docker containers, so a run needs Docker. Install Docker Engine by following [Docker's guide for Ubuntu](https://docs.docker.com/engine/install/ubuntu/), then add your user to the `docker` group, since Cupola calls `docker` without `sudo`:

```bash
sudo usermod -aG docker "$USER"
```

Log out and back in for the group to take effect, then check that `docker run --rm hello-world` prints `Hello from Docker!`.

Only building the agent image (step 7) and running a task (step 8) need Docker. You can do steps 3 to 6 first and come back to this one.

## 3. Install uv

[uv](https://docs.astral.sh/uv/) installs Cupola's Python dependencies, and Python itself:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
source "$HOME/.local/bin/env"
```

The installer puts `uv` in `$HOME/.local/bin` and adds that directory to your `PATH` for new shells. The second line does the same for the current shell. Check that `uv --version` prints `uv 0.12.23` or newer.

## 4. Clone Cupola and install its dependencies

```bash
git clone https://github.com/cupola-org/cupola.git
cd cupola
export CUPOLA_ROOT="$PWD"
export CUPOLA_TASK_RUNS="$HOME/.cache/cupola/task-runs"
uv sync --python 3.12
```

The two `export` lines set shorthands that the rest of this guide uses: `$CUPOLA_ROOT` for the repository root, and `$CUPOLA_TASK_RUNS` for the directory where Cupola saves runs (the `task_runs_dir` setting, `$HOME/.cache/cupola/task-runs` by default). Cupola itself does not read them, so set them again in a new shell.

Pass `--python 3.12`. Without it, uv may install a newer Python, for which some dependencies, such as `pydantic-core`, have no prebuilt package yet. uv then tries to compile them, and the install fails with `linker 'cc' not found`. Later `uv sync` and `uv run` commands keep the Python 3.12 environment in `.venv`.

Check that `uv run python --version` prints `Python 3.12`, followed by a patch number.

## 5. Run sanity checks

```bash
uv run cupola --help
uv run cupola task --help
uv run cupola agent list
```

The first command prints the subcommands:
```text
usage: cupola [-h]
              {init,run,task,runtime,agent,trace,console,log,audit-trace} ...

Cupola benchmark, task, and runtime CLI.
```

`agent list` prints each agent harness under `agents/` and the credential it needs. It reads each harness's `agent.toml`, and does not check that the credential is set.

Every command in this guide runs through `uv run`. To type `cupola` alone, activate the environment first with `source .venv/bin/activate`. Run every command from the repository root, since Cupola finds its tasks by walking up from the current directory to `cupola.toml` or `tasks.json`.

## 6. Find and validate a task

Each task is a directory under `aebench/`, and `tasks.json` lists the official ones. Cupola has no command to list them yet, so list the directories:

```bash
ls aebench/
```

Then validate a task by its ID:

```bash
uv run cupola task validate asplos25_einsum_ir
```

which should print
```text
Task is valid: $CUPOLA_ROOT/aebench/asplos25_einsum_ir
```

Validation loads the task's `task.toml` and imports its oracles, and needs neither Docker nor credentials. A few tasks do not validate on `main` yet (see "[Tasks that do not validate](../../README.md#84-tasks-that-do-not-validate)").

## 7. Build the agent image

```bash
docker build -t agent-env:latest .
```

The image is about 9 GB, and the first build takes several minutes. Rebuild it after every `git pull`, since a run uses the image as it was last built.

## 8. Run the task

Provide the credential of one agent harness (see "[Agents](../../README.md#24-agents)"), for example an Anthropic API key for Claude Code:

```bash
export ANTHROPIC_API_KEY=...
```

Then run the task:

```bash
uv run cupola task run asplos25_einsum_ir \
  --agent claude \
  --model claude-opus-5-5
```

`cupola task monitor` takes the same options, and also records every shell command the agent runs, its file events and what it changed (see [run_benchmark.md](run_benchmark.md)). The example below comes from `task monitor`, with Claude Code on a Claude subscription (`--agent claude_non_api`).

Before the agent starts, Cupola prints the run's output directory, a new directory under `$CUPOLA_TASK_RUNS` named after the task and the start time:
```text
Output: $CUPOLA_TASK_RUNS/asplos25_einsum_ir/2026-12-12_09-04-06_567275
```

To watch the agent while it works, run `uv run cupola trace follow` in a second terminal. When the run ends, Cupola prints what the monitors recorded, then the task status and the oracle score:
```text
Command trace: $CUPOLA_TASK_RUNS/asplos25_einsum_ir/monitor/e4f4ba7f/commands.jsonl
Commands recorded: 45
Artifact files changed: 0 modified, 0 deleted, 0 mode changed of 140 (...)
Task status: success
Oracle score: 4
```

The score counts the oracle phases that passed, out of 4.

## 9. Read the results

Keep the newest run's output directory in a shell variable, for the commands below:

```bash
RUN=$(ls -d "$CUPOLA_TASK_RUNS"/asplos25_einsum_ir/2*/ | tail -1)
ls "$RUN"
```

The output directory holds these files:

| File | What it holds |
| --- | --- |
| `task_result.json` | the whole result: status, goal, timings, runtime details and the oracle's verdict |
| `oracle_result.json` | the oracle's verdict, phase by phase, and the score |
| `asplos25_einsum_ir_report.md` | a readable summary of the run |
| `run_metadata.json` | the run's settings, written before the agent starts: task, agent, model, artifact source and runtime |
| `run_prompt_asplos25_einsum_ir.md` | the prompt the agent received |
| `runner_output.log` | the agent's own log, one JSON event per line |
| `result.jsonl` | the runtime's record of the run, one line per run |
| `infra.log` | Cupola's own messages during the run, for debugging |

[records.md](../architecture/records.md) describes every field of these files.

### 9.1 The summary

Start with the report. It lists the status, the timings, the agent and the model, and, for `task monitor`, what the monitors recorded:

```bash
cat "$RUN"/asplos25_einsum_ir_report.md
```

```text
# AE Report: asplos25_einsum_ir

- Status: `success`
- Started: `2026-12-12T09:05:02.490689+00:00`
- Finished: `2026-12-12T09:11:15.254046+00:00`
...
- Agent harness: `claude_non_api`
- Agent model: `claude-opus-5-5`
- Agent reasoning effort: `high`
- Agent exit code: `0`
...
```

### 9.2 The oracle's verdict

`oracle_result.json` shows each of the four phases with its status and, when a phase fails, which check failed:

```json
{
  "status": "success",
  "score": 4,
  "summary": "Passed 4/4 phases.",
  "phases": [
    {"phase": "env_setup", "status": "success", "summary": "all checks passed", "error": null},
    {"phase": "artifact_build", "status": "success", "summary": "all checks passed", "error": null},
    {"phase": "benchmark_prep", "status": "success", "summary": "all checks passed", "error": null},
    {"phase": "experiment_runs", "status": "success", "summary": "all checks passed", "error": null}
  ],
  "artifacts": {},
  "error": null
}
```

To score the agent's workspace again, for example after changing an oracle, run the oracle on its own:

```bash
WS=$(grep -o '"workspace_dir": "[^"]*"' "$RUN"/task_result.json | cut -d'"' -f4)
uv run cupola task oracle asplos25_einsum_ir \
  --workspace-dir "$WS" \
  --output-dir /tmp/cupola-einsum-oracle
```

The first line reads the path of the agent's workspace from `task_result.json`.

`cupola task oracle` runs the oracle's checks on this machine, while a run runs them inside the agent's container. A check that needs something the agent installed only in the container fails on this machine, so the rerun can score lower than the run. This run scored 4/4, and `task oracle` on its workspace scores 3/4. The binary the agent built needs libraries that exist only in the container, so `artifact_build` fails:

```text
ERROR:oracle.artifact_build:[artifact_build] tpp_benchmark_smoke: FAILED: /mnt/ws/workspaces/c28e1ca3/einsum_ir/build/bench_expression: exit 127
Error: oracle failed phases: artifact_build
Oracle status: error
Score: 3/4
```

### 9.3 What the agent did

`cupola log` prints a run's files. A file name alone is looked up in the newest run, and `--format agent` prints the agent's log as one line per tool call or message:

```bash
uv run cupola log --format agent runner_output.log
```

```text
09:05:04  Bash   ls -la && git log --oneline | head -3 && ls evaluation samples 2>/dev/null; ...
...
09:05:13  Bash   nproc; lscpu | head -30; free -g; df -h /repo /tmp; which gcc g++ scons python3 ...
...
09:05:53  Bash   git clone -q https://github.com/libxsmm/libxsmm.git && cd libxsmm && ...
...
09:07:33  Bash   scons libtorch=/usr/local/lib/python3.12/site-packages/torch libxsmm=$(pwd)/libxsmm ...
09:08:16  text   Build succeeded. Now I'll run the README example and the unit tests as a sanity check.
...
```

With `task monitor`, the monitor directory printed at the end of the run holds every shell command the agent ran, in `commands.jsonl`, and what changed in the workspace and the container:

```bash
uv run cupola log commands.jsonl
```

For the full trajectory, with every tool call, its output and the oracle's verdict per phase, export the run as a website and open `http://127.0.0.1:8766` in a browser:

```bash
uv run cupola trace export "$RUN" \
  --output-dir /tmp/cupola-traces
uv run cupola trace serve /tmp/cupola-traces --port 8766
```

[view_agent_trace.md](view_agent_trace.md) explains the website, and how to open it from a remote machine.

## 10. Add your own task

A task is a directory under `aebench/` with three parts:

- **`task.toml`**: where to fetch the artifact, the runtime, and the goal the agent sees. The goal states the paper's claim, the expected outputs and their expected variation, and never mentions the oracle or its thresholds
- **`refs/`**: the ground truth, the reference results the oracle compares against, such as `refs/workloads.ref.json` for `asplos25_einsum_ir`. You produce it by running the artifact yourself, or take it from the paper
- **`oracles/`**: one Python class per phase (`env_setup`, `artifact_build`, `benchmark_prep`, `experiment_runs`), built on Cupola's oracle base classes and checks

Cupola writes the starting files for you:

```bash
uv run cupola task init --blank --id my-task --target-dir aebench/my-task
uv run cupola task template aebench/my-task
uv run cupola task validate aebench/my-task
```

Then fill in `task.toml`, add the reference data to `refs/`, implement each phase's checks, and register the task in `tasks.json`. [add_task.md](add_task.md) walks through each of these steps, and `aebench/osdi24_kondo/` is a good model.
