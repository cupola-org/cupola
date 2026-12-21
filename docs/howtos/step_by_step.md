# A step-by-step guide to install and run Cupola from scratch

This guide has three parts, namely (1) setting up a new Linux machine (steps 1 to 5), (2) validating, building and running a task (steps 6 to 8, of which only step 8 needs agent credentials), and (3) reading what the run left behind, such as the oracle's verdict, the agent's log and every shell command the agent ran (step 9), while step 10 outlines how to add a task of your own. The commands are written for Ubuntu 26.04 (Linux 7.0), where Cupola was tested, and other distributions should work with their own package manager. The examples come from `asplos25_einsum_ir`, in which the agent builds a tensor-contraction library and runs its benchmarks in about 10 minutes.

Run every command from a shell on the machine, and leave out `sudo` on an image that does not have it, such as a Docker container that runs as root.

## 1. Install the system packages

Cupola needs `git` to fetch the repository, and `curl` to install `uv`:

```bash
sudo apt-get update
sudo apt-get install -y git curl ca-certificates
```

On a distribution without `apt-get`, install the same three packages with its own package manager. Check that `git --version` prints `git version 2.43.0` or newer.

## 2. Install Docker

Agents run in Docker containers, but only building the agent image (step 7) and running a task (step 8) need Docker. You can do steps 3 to 6 first and come back to this step.

Install Docker with [Docker's guide for Ubuntu](https://docs.docker.com/engine/install/ubuntu/), or the [guide for your distribution](https://docs.docker.com/engine/install/). Cupola calls `docker` without `sudo`, so add your user to the `docker` group:

```bash
sudo usermod -aG docker "$USER"
newgrp docker
```

The group only applies to shells started after `usermod`, so `newgrp docker` starts a shell that has it, and you continue the guide in that shell. Disconnecting and connecting again over SSH (or logging out and back in) has the same effect for every new shell, but inside `tmux` run `tmux kill-server` first, since its sessions keep the old groups. Then check that `docker run --rm hello-world` prints `Hello from Docker!`.

## 3. Install uv

[uv](https://docs.astral.sh/uv/) installs Cupola's Python dependencies, and Python itself:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
```

The installer puts `uv` in `$HOME/.local/bin`, and the second line adds that directory to your `PATH` in the current shell, which new shells do on their own. Check that `uv --version` prints `uv 0.12.23` or newer.

## 4. Clone Cupola and install its dependencies

```bash
git clone https://github.com/cupola-org/cupola.git
cd cupola
export CUPOLA_ROOT="$PWD"
export CUPOLA_TASK_RUNS="$HOME/.cache/cupola/task-runs"
uv sync --python 3.12
```

The two `export` lines set variables that the rest of this guide uses, namely `$CUPOLA_ROOT`, the repository root, and `$CUPOLA_TASK_RUNS`, the directory where Cupola saves its runs (the `task_runs_dir` setting, `$HOME/.cache/cupola/task-runs` by default). Cupola does not read them, so set them again whenever you open a new shell.

Without `--python 3.12`, `uv` may pick a newer Python for which some dependencies (e.g., `pydantic-core`) have no prebuilt packages yet, so it tries to compile them and the installation fails with `linker 'cc' not found`. Once `.venv` holds Python 3.12, later `uv sync` and `uv run` commands keep using it.

Check that `uv run python --version` prints `Python 3.12`, followed by a patch number.

## 5. Run sanity checks

Print Cupola's help and list the agent harnesses:

```bash
uv run cupola --help
uv run cupola task --help
uv run cupola agent list
```

The first command prints the subcommands:

```text
usage: cupola [-h] {init,task,agent,trace,console,log,audit-trace} ...

Cupola benchmark, task, and runtime CLI.

positional arguments:
  {init,task,agent,trace,console,log,audit-trace}
    init                Initialize a Cupola workspace.
    task                Task workflows.
    agent               Agent harness workflows.
    trace               Export and view agent traces.
    console             Open Cupola full screen: a prompt over the agent's
                        live trace and output.
    log                 Print a log file, or list a directory's files.
    audit-trace         Audit a shell monitor's commands.jsonl trace.

options:
  -h, --help            show this help message and exit
```

Every subcommand takes `--help`, which lists its options, and `agent list` prints each agent harness under `agents/` with the credential it needs. Since `agent list` only reads and checks each harness's `agent.toml`, it does not tell you whether that credential is set.

Every command in this guide runs through `uv run`, but you can type `cupola` alone once you activate the environment with `source .venv/bin/activate`. Either way, run the commands from the repository root, since Cupola finds its tasks by walking up from the current directory until it reaches `cupola.toml` or `tasks.json`.

## 6. Find and validate (sanity check) a task

Each **task** is a directory under `aebench/`, and `tasks.json` registers the official ones. To list both, run

```bash
uv run cupola task list
```

which prints one task per line, sorted by ID:

```text
asplos24_crocus                      registered    aebench/asplos24_crocus
asplos24_gaia                        registered    aebench/asplos24_gaia
asplos24_morphqpv                    registered    aebench/asplos24_morphqpv
asplos24_rtl_repair                  registered    aebench/asplos24_rtl_repair
asplos25_chassis                     registered    aebench/asplos25_chassis
asplos25_cinnamon                    registered    aebench/asplos25_cinnamon
asplos25_einsum_ir                   registered    aebench/asplos25_einsum_ir
asplos25_golf                        registered    aebench/asplos25_golf
asplos25_icemu                       registered    aebench/asplos25_icemu
asplos25_unizk                       registered    aebench/asplos25_unizk
atc24_calchas                        registered    aebench/atc24_calchas
atc25_koala                          registered    aebench/atc25_koala
atc25_ppipe                          registered    aebench/atc25_ppipe
atc25_sieve                          unregistered  aebench/atc25_sieve
eurosys24_decarbonization_potential  registered    aebench/eurosys24_decarbonization_potential
eurosys24_unison                     registered    aebench/eurosys24_unison
eurosys25_depsurf                    registered    aebench/eurosys25_depsurf
eurosys25_egwalker                   registered    aebench/eurosys25_egwalker
eurosys25_sebs_flow                  registered    aebench/eurosys25_sebs_flow
eurosys25_visualinux                 unregistered  aebench/eurosys25_visualinux
eurosys25_wali                       registered    aebench/eurosys25_wali
osdi24_anvil                         registered    aebench/osdi24_anvil
osdi24_eet                           registered    aebench/osdi24_eet
osdi24_kondo                         registered    aebench/osdi24_kondo
osdi24_pcs                           registered    aebench/osdi24_pcs
osdi25_basilisk                      registered    aebench/osdi25_basilisk
osdi25_bpftime                       registered    aebench/osdi25_bpftime
osdi25_verified_storage              unregistered  aebench/osdi25_verified_storage
sosp23_acto                          registered    aebench/sosp23_acto
sosp24_wasabi                        registered    aebench/sosp24_wasabi
```

The second column says whether `tasks.json` registers the task, but you can still validate and run an `unregistered` task, which is only a directory under `aebench/`, by its ID or its path. With `--validate`, `task list` also validates every task and prints `valid` or `invalid` in a column before the directory.

Then validate a task by its ID:

```bash
uv run cupola task validate asplos25_einsum_ir
```

The command prints:

```text
Task is valid: $CUPOLA_ROOT/aebench/asplos25_einsum_ir
```

Validation loads the task's `task.toml` and imports its oracles, so it needs neither Docker nor credentials. A few tasks do not validate on `main` yet, and [Tasks that do not validate](../../README.md#83-tasks-that-do-not-validate) in the README lists them.

## 7. Build the agent image

Build the Docker image that agents run in:

```bash
docker build -t agent-env:latest .
```

The image is about 9 GB, and the first build takes several minutes. A run uses the image as it was last built, so rebuild it after every `git pull`. If the build fails with `permission denied while trying to connect to the docker API`, your shell is not in the `docker` group yet, and step 2 shows how to fix it.

## 8. Run the task

A run needs the credential of one agent harness, and [Agents](../../README.md#24-agents) in the README lists the harnesses with their credentials. For Claude Code (the `claude` harness), export an Anthropic API key:

```bash
export ANTHROPIC_API_KEY=...
```

Then run the task:

```bash
uv run cupola task run asplos25_einsum_ir \
  --agent claude \
  --model claude-opus-5-5
```

`cupola task monitor` takes the same options, and also records every shell command the agent runs, its file events and what it changed, as [run_benchmark.md](run_benchmark.md) describes. The output below comes from `task monitor` with Claude Code on a Claude subscription, `--agent claude_non_api`.

Before the agent starts, Cupola prints the run's **output directory**, a new directory under `$CUPOLA_TASK_RUNS` named after the task and the start time:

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

The commands below use the newest run's output directory, which you can keep in a shell variable:

```bash
RUN=$(ls -d "$CUPOLA_TASK_RUNS"/asplos25_einsum_ir/2*/ | tail -1)
ls "$RUN"
```

The output directory holds the following files.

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

### 9.1 Display the task execution summary

Start with the report, which lists the status, the timings, the agent and the model, and, for a `task monitor` run, what the monitors recorded:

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

### 9.2 Display oracle's verdict

`oracle_result.json` shows the status of each of the four phases and, when a phase fails, the check that failed:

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

To score the run again, for example after changing an oracle, pass its run directory to `--run`:

```bash
uv run cupola task oracle --run "$RUN"
```

The checks run in the image Cupola saved when the agent stopped, the same environment as the run's own oracle. The result goes into the run directory as a new file, and the run's own `oracle_result.json` stays as it is:

```text
...
Image: run-snapshots:59dc3219724e
Oracle status: success
Saved: $CUPOLA_TASK_RUNS/asplos25_einsum_ir/2026-12-12_09-04-06_567275/oracle_rescore_20261215T000047Z.json
Score: 4/4
```

Since rescoring needs that image, you cannot rescore a run made with `--delete-image` or one whose image you removed with `docker rmi`, and [Rescore a run](run_benchmark.md#rescore-a-run) shows the error you then see.

### 9.3 Display the agent's trajectory

`cupola log` prints a run's files. Given only a file name, it reads that file from the newest run, and `--format agent` prints the agent's log as one line per tool call or message:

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

With `task monitor`, the monitor directory printed at the end of the run holds what changed in the workspace and the container, and every shell command the agent ran, in `commands.jsonl`. To print the commands:

```bash
uv run cupola log commands.jsonl
```

To see every tool call, its output and the oracle's verdict per phase, export the run as a website and open `http://127.0.0.1:8766` in a browser:

```bash
uv run cupola trace export "$RUN" \
  --output-dir /tmp/cupola-traces
uv run cupola trace serve /tmp/cupola-traces --port 8766
```

[view_agent_trace.md](view_agent_trace.md) explains the website and how to open it from a remote machine.

## 10. Add your own task

A task is a directory under `aebench/` with the following contents.

- `task.toml` names where to fetch the artifact, sets the runtime and holds the goal that the agent sees, which states the paper's claim, the expected outputs and their expected variation but never mentions the oracle or its thresholds.
- `refs/` holds the reference results that the oracle compares against (e.g., `refs/workloads.ref.json` for `asplos25_einsum_ir`), which you produce by running the artifact yourself or take from the paper.
- `oracles/` holds one Python class per phase (`env_setup`, `artifact_build`, `benchmark_prep`, `experiment_runs`), each built on Cupola's oracle base classes and checks.

Cupola writes the starting files for you:

```bash
uv run cupola task init --blank --id my-task --target-dir aebench/my-task
uv run cupola task validate aebench/my-task
```

Then fill in `task.toml`, add the reference data to `refs/`, implement each phase's checks, and register the task in `tasks.json`. [add_task.md](add_task.md) walks through each of these steps, and `aebench/osdi24_kondo/` is a complete example.
