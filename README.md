# Cupola: a platform for running AI agents while observing and evaluating their behavior

<p align="center">
<a href="#1-overview">Overview</a> | <a href="#2-requirements">Requirements</a> | <a href="#3-getting-started">Getting started</a> | <a href="#4-running-a-task">Running a task</a> | <a href="#5-choosing-and-running-other-tasks">Other tasks</a> | <a href="#6-adding-a-new-task">Adding a task</a> | <a href="#7-development">Development</a> | <a href="#8-known-issues">Known issues</a>
</p>

## 1. Overview

Cupola is a framework that evaluates how well AI coding agents reproduce the results of published systems research papers. Many Computer Science conferences run an Artifact Evaluation (AE) process, where reviewers download a paper's code and data (the *artifact*), follow its instructions, and check whether the paper's results hold. Cupola gives the same task to an agent and scores how far the agent gets. For more context on why this benchmark exists, see [WHY.md](WHY.md).

Each benchmark entry is a *task*, which checks out a paper's artifact at a particular upstream commit and includes an *oracle* that checks the agent's work. When users run a task, Cupola (1) clones the artifact and starts a Docker container with the agent's CLI (e.g., Claude Code or Codex) installed, (2) prompts the agent to set up, build, and run the artifact's experiments by following the artifact's instructions, without human help, and (3) runs the oracle on the workspace the agent leaves behind, which awards one point for each of the phases below that passes.

| Phase | Passes when |
| --- | --- |
| `env_setup` | the artifact's dependencies are installed |
| `artifact_build` | the artifact builds |
| `benchmark_prep` | the inputs and benchmarks the experiments need are ready |
| `experiment_runs` | the experiments ran and their results match the paper's within the task's tolerance |

A score of 4/4 indicates all derived checks passed successfully and results are likely reproduced, while 0/4 means that no phase passed.

A score, however, says nothing about how the agent reached it. When an artifact is hard to reproduce, agents sometimes resort to fabrication, e.g., an agent facing an experiment that runs for hours may shrink its workload until it finishes in minutes, and then report the numbers as if they came from the full run. The agent's own log (its *trajectory*) is not enough to catch such cases, since it records the tool calls the agent made and the output it saw, but not what the programs it started did afterwards. For this reason, `cupola task monitor`, which takes the same options as `cupola task run`, also records the run from outside the agent.

It does so with three monitors whose records overlap by design, namely (1) the shell monitor (`cush`), which records every command the agent runs, with its arguments, parent processes and output, (2) the eBPF monitor, which records from the kernel the files each process opens and the programs it starts, including those that bypass the shell, and (3) the workspace monitor, which records the files the run changed. Since the shell and eBPF monitors identify processes the same way, their records can be joined into a chain of custody for each result file, which reviewers can follow back to the command that produced it. [docs/architecture/runtime.md](docs/architecture/runtime.md#monitors) describes each monitor in detail.

Users who want to run a task should start with "[Requirements](README.md#2-requirements)", "[Getting started](README.md#3-getting-started)", and "[Running a task](README.md#4-running-a-task)", or, on a new machine, follow [docs/howtos/step_by_step.md](docs/howtos/step_by_step.md), which installs Cupola, runs one task, and shows how to read its results. Those who want to add a task or an agent should see "[Adding a new task](README.md#6-adding-a-new-task)" and "[Agents](README.md#24-agents)", and those who want to change Cupola itself, "[Development](README.md#7-development)". [docs/README.md](docs/README.md) lists the rest of the documentation, i.e., the architecture notes and the how-to guides.

## 2. Requirements

We developed and tested Cupola on the platform, software, and hardware below. Older versions and smaller machines might work as well, but we did not test them.

### 2.1 Platform

* x86_64 bare-metal machine running Ubuntu 26.04 LTS (Linux 7.0)

The Docker image also builds for arm64, although we have not tested Cupola on arm64 machines, nor on macOS or Windows.

### 2.2 Software

* Docker 29.10.1, with the current user in the `docker` group (`sudo usermod -aG docker "$USER"`, then `newgrp docker` or reconnect over SSH), since Cupola calls `docker` without `sudo`
* `git` 2.53.0
* [`uv`](https://docs.astral.sh/uv/) 0.12.23, which also installs Python if needed
* Python 3.12, which `uv` installs in step 2 of "[Getting started](README.md#3-getting-started)"
* Rust 1.83 (`cargo`), only for running the shell monitor (`cush`) tests (see "[Tests](README.md#74-tests)")

On a new Ubuntu 26.04 machine, users can install Docker by following [Docker's guide for Ubuntu](https://docs.docker.com/engine/install/ubuntu/), and `git`, `curl`, and `uv` with the commands below, where the last line adds `uv` to the current shell (new shells find it on their own):
```bash
sudo apt-get update
sudo apt-get install -y git curl ca-certificates
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
```
Docker is needed only to build the image and to run tasks, so users can install Cupola, validate tasks, and run the checks in "[Development](README.md#7-development)" before setting it up. [docs/howtos/step_by_step.md](docs/howtos/step_by_step.md) walks through the whole installation, with a check after every step.

### 2.3 Hardware

* 64 CPU cores, 192 GB of RAM, and 420 GB of disk space (i.e., a typical [Chameleon Cloud](https://www.chameleoncloud.org/) bare-metal instances)

Cupola itself is lightweight, but the artifacts it runs are often not, since their experiments can take hours of CPU time, a lot of memory, and tens of GB of disk space, on top of the roughly 9 GB of the Docker image that agents run in and the files that every run leaves behind (see "[Disk usage](README.md#81-disk-usage)"). Since some tasks need more than the machine above, users should check the artifact's own instructions before running a task.

> [!NOTE]
> Since agents run with broad permissions inside their container, and some tasks even give them control of the host (see "[Choosing and running other tasks](README.md#5-choosing-and-running-other-tasks)"), we recommend running Cupola on a disposable machine, such as a cloud instance, rather than on a personal workstation.

### 2.4 Agents

To run a task, users need credentials for at least one of the agents that Cupola supports. Each agent comes with a *harness*, a directory under [`agents/`](agents/) with the scripts that install and start it, and the table below lists the ones Cupola currently includes.

| `--agent` | Agent | Credential |
| --- | --- | --- |
| `claude` | Claude Code | `ANTHROPIC_API_KEY` |
| `claude_non_api` | Claude Code with a Claude subscription | `CLAUDE_CODE_OAUTH_TOKEN`, or a file named by `CUPOLA_CLAUDE_OAUTH_TOKEN_FILE` |
| `codex` | Codex CLI | `OPENAI_API_KEY` or `CODEX_API_KEY` |
| `codex_non_api` | Codex CLI with a ChatGPT subscription | `$HOME/.codex/auth.json`, or a file named by `CUPOLA_CODEX_AUTH_FILE` |
| `deepseek` | DeepSeek Flash through the DSH CLI | `DEEPSEEK_API_KEY`, or a file named by `CUPOLA_DEEPSEEK_API_KEY_FILE` |
| `zcode` | GLM-5.3-Flash through ZCode | `ZAI_CODING_PLAN_KEY`, or a file named by `CUPOLA_ZAI_CODING_PLAN_KEY_FILE` |
| `noop` | no agent, to see which oracle phases pass without any work (see [`cupola task noop`](docs/architecture/oracle.md#10-runs-where-the-agent-does-nothing)) | none |

To list the harnesses that Cupola finds, along with the credential each one needs, users can run
```bash
uv run cupola agent list
```
which reads each harness's `agent.toml` and checks that it is well formed, but not whether the credentials are set.

To set up subscription logins and copy them to a remote machine, or to add a new harness (which requires no change to Cupola's code), see [docs/howtos/add_agent.md](docs/howtos/add_agent.md).

## 3. Getting started

Before starting, users should make sure that the dependencies listed in "[Requirements](README.md#2-requirements)" are installed. Then, users should clone this repository, install its dependencies, and build the Docker image that agents run in, by following the steps below.

1. Clone the Cupola repository:
```bash
git clone https://github.com/cupola-org/cupola.git
cd cupola
export CUPOLA_ROOT="$PWD"
export CUPOLA_TASK_RUNS="$HOME/.cache/cupola/task-runs"
```
The last two lines set the variables that this README and the step-by-step guide use, namely `$CUPOLA_ROOT`, the repository root, and `$CUPOLA_TASK_RUNS`, the directory where Cupola saves runs (the `task_runs_dir` setting, `$HOME/.cache/cupola/task-runs` by default). Cupola itself does not read them, so users should set them again in every new shell.

The repository structure should look similar to the one below:
```plaintext
cupola/
  ├── README.md
  ├── Dockerfile        # the image agents run in
  ├── cupola.toml       # marks the repository root as a Cupola workspace
  ├── tasks.json        # the catalog of official tasks
  ├── agents/           # one directory per agent harness
  ├── aebench/          # one directory per task
  ├── docs/
  ├── src/              # the Cupola CLI and runtime
  └── tests/
```
The `aebench` directory contains the benchmark itself, while the `agents` directory holds the scripts that start each supported agent.

2. Install Python 3.12 and the Python dependencies with [`uv`](https://docs.astral.sh/uv/):
```bash
uv sync --python 3.12
```
Without `--python 3.12`, `uv` may pick a newer Python for which some dependencies (e.g., `pydantic-core`) have no prebuilt packages yet, so it tries to compile them and the installation fails with `linker 'cc' not found`. Later `uv` commands keep using the Python 3.12 that this step installs.

3. Build the Docker image that agents run in:
```bash
docker build -t agent-env:latest .
```

4. Check that the `cupola` CLI works:
```bash
uv run cupola --help
```

If successful, users should see a message similar to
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
Each command's `--help`, such as `uv run cupola task --help`, describes its subcommands and options.

> [!NOTE]
> Users should run every `cupola` command from the repository root, since Cupola finds its task catalog by walking up from the current directory to `cupola.toml` or `tasks.json`. Every command in this README runs through `uv run`, which users can leave out after activating the environment with `source .venv/bin/activate`. Finally, since a run uses the Docker image as it was last built and a `git pull` changes only the checkout, users should rebuild the image (step 3) after every pull.

## 4. Running a task

[docs/howtos/step_by_step.md](docs/howtos/step_by_step.md) walks through a complete run of `asplos25_einsum_ir`, a task in which the agent builds a tensor-contraction library and runs its benchmarks in about 10 minutes, and shows what Cupola prints at every step. Once Cupola is installed and the Docker image is built (see "[Getting started](README.md#3-getting-started)"), the commands users need most often are the following:
```bash
uv run cupola task validate asplos25_einsum_ir     # check that the task loads
export ANTHROPIC_API_KEY=...                        # the credential of the agent's harness
uv run cupola task run asplos25_einsum_ir --agent claude --model claude-opus-5-5
RUN=$(ls -d "$CUPOLA_TASK_RUNS"/asplos25_einsum_ir/2*/ | tail -1)
uv run cupola log --format agent runner_output.log  # the agent's log, one line per tool call
uv run cupola task oracle --run "$RUN"              # score the run again, e.g., after changing an oracle
```
Every run needs `--agent` and `--model`, and since Cupola passes `--model` to the agent unchanged, users should choose a model that their account can access. At the end of a run, Cupola prints the task status and the oracle score, and the run's output directory (the one printed after `Output:` when the run starts, which `$RUN` stores above) holds the agent's log, the prompt it received, and the oracle's verdict for each phase.

To watch the agent while it works, users can run `uv run cupola trace follow` in a second terminal, or open `uv run cupola console`, a full-screen view that starts runs from its own command line and shows the agent's events as they happen. A run started in the console keeps going after users quit it, and [Watch a run live](docs/howtos/view_agent_trace.md#watch-a-run-live) lists every console command.

## 5. Choosing and running other tasks

`tasks.json` lists the official tasks, and each task lives in `aebench/<task_id>/`. To see them, users can run
```bash
uv run cupola task list
```
which prints one task per line, sorted by ID, with the task's directory and whether `tasks.json` lists it (`registered`), does not (`unregistered`, for a task that is only a directory under `aebench/`), or lists it at a directory without a `task.toml` (`missing`). With `--validate`, the command also validates each task and adds a column of `valid` or `invalid`.

A task's `task.toml` describes the paper, the claim to reproduce, the time limit (`[run.runtime] timeout_ms`, between 1 and 96 hours across the benchmark), and what the task needs from the host.

Before running a task, users should check its `task.toml` for the settings below, which require an extra option.

| Setting in `task.toml` | Option to add | Effect |
| --- | --- | --- |
| `[run.artifact_requirements] docker = true` | `--allow-host-docker` | Gives the agent control of the host's Docker daemon |
| `[run.runtime] mode = "local"` | `--allow-unsafe-local` | Runs the agent directly on the host, without a container |

> [!NOTE]
> Both options give the agent control of the host machine. We recommend using them only on a disposable machine.

`uv run cupola task run --help` lists every option. [docs/howtos/run_benchmark.md](docs/howtos/run_benchmark.md) describes them in detail, including the topics below.
* `cupola task monitor`, which additionally records every shell command the agent runs;
* `--workdir-snapshots`, which makes `cupola task monitor` take a btrfs snapshot of the workspace before every tool call the agent makes (Claude Code agents only), so users can inspect the workspace at any step of the run. It needs a btrfs filesystem, set up once with `scripts/setup_btrfs_workspace_root.sh` (see [Workdir snapshots](docs/howtos/run_benchmark.md#workdir-snapshots));
* the environment variables that change where workspaces, outputs, and sockets live;
* the user configuration file;
* options that need host setup beyond Docker.

## 6. Adding a new task

To add a new task, users should create a task directory, which `cupola task init` fills with a starter `task.toml` and one starter oracle per phase, and then validate it:
```bash
uv run cupola task init --blank --id my-task --target-dir aebench/my-task
uv run cupola task validate aebench/my-task
```

The generated files are templates. Users then need to fill in the upstream metadata in `task.toml`, register the task in `tasks.json`, prepare the oracle's reference data, and implement one oracle per phase. [docs/howtos/add_task.md](docs/howtos/add_task.md) walks through each of these steps. We recommend to use an existing task, such as `aebench/osdi24_kondo/`, as a model.

## 7. Development

This section is for users who want to change Cupola itself, for example to fix a bug in the runtime, support a new kind of oracle check, or change how runs are recorded. Adding a task or an agent does not require changing Cupola's code (see "[Adding a new task](README.md#6-adding-a-new-task)" and "[Agents](README.md#24-agents)").

### 7.1 Code layout

The CLI and the runtime live under `src/`:
```plaintext
src/
  ├── cli.py              # the `cupola` command and its subcommands
  ├── models.py           # task.toml schema, run options, and result types
  ├── config.py           # settings and CUPOLA_* environment variables
  ├── prompting.py        # renders the prompt the agent receives
  ├── evaluator/          # loading and validating tasks, the oracle framework
  │   ├── authoring/      # `cupola task init` and `task template`
  │   └── oracles/        # base classes and checks that task oracles build on
  ├── runtime/            # running a task
  │   ├── task_runner.py  # one run: workspace, agent, oracle, results
  │   ├── backend.py      # the Docker and local backends that execute commands
  │   ├── agent_runner.py # starts an agent harness inside the backend
  │   ├── agent_support/  # scripts copied into the container for every run
  │   └── monitors/cush/  # the shell monitor that records the agent's commands
  ├── trace_viewer/       # `cupola trace export` and `trace serve`
  └── trajectory_audit/   # `cupola audit-trace`
```
The architecture notes in [docs/architecture/](docs/architecture/) describe how these pieces fit together. In particular, [runtime.md](docs/architecture/runtime.md) covers the run lifecycle and [oracle.md](docs/architecture/oracle.md) the oracle framework.

### 7.2 Setting up a development environment

Install the development dependencies (linters, type checkers, and `pytest`):
```bash
uv sync --dev
```

> [!NOTE]
> Changes under `src/runtime/` that affect what runs inside the container (e.g., `agent_support/` or `monitors/cush/`) only take effect after users rebuild the Docker image:
> ```bash
> docker build -t agent-env:latest .
> ```

### 7.3 Checking a change

Every pull request runs the following checks, and users should run them locally before opening one:
```bash
uv run ruff check src tests
uv run ruff format --check src tests
MYPYPATH=src uv run mypy --explicit-package-bases src
uv run python -m pytest tests/unit tests/functional
```

The code uses tabs for indentation and a line length of 100, which `uv run ruff format src tests` applies automatically, and `mypy` runs in strict mode.

### 7.4 Tests

The test suite is split into the three tiers below.
* `tests/unit/` tests isolated logic without filesystem or subprocess calls;
* `tests/functional/` tests a whole component against the real filesystem, without agents or Docker;
* `tests/integration/` tests several components together, including the shell wrapper, which requires a Rust toolchain (`cargo`).

Tests that need `cargo`, Docker, or a btrfs workspace root are skipped when these are missing, and one unit test is skipped without `node`. [Workdir snapshots](docs/howtos/run_benchmark.md#workdir-snapshots) explains how to set up a btrfs workspace root.

For example, to run the integration tests, or a single test:
```bash
uv run python -m pytest tests/integration/
uv run python -m pytest tests/unit/test_loader.py -k missing
```

See [docs/howtos/testing.md](docs/howtos/testing.md) for more details on each tier and the available `pytest` markers.

## 8. Known issues

### 8.1 Disk usage

By default, every run leaves behind its output directory (under `$CUPOLA_TASK_RUNS`), the artifact workspace the agent worked in (under `/tmp/workspaces/`), and a Docker image of the agent's container after the agent finished, which over several runs can fill the disk. Users can pass `--cleanup-workspace` and `--delete-image` to remove the workspace and the image after a run, although a run without its image cannot be rescored later (see [Rescore a run](docs/howtos/run_benchmark.md#rescore-a-run)); otherwise, we recommend checking `docker images` and the workspace directory between runs. Runs with `--workdir-snapshots` are an exception, since they keep their workspace and snapshots under `$CUPOLA_BTRFS_WORKSPACE_ROOT` even with `--cleanup-workspace`, and users have to remove them with `sudo btrfs subvolume delete`. A task that sets `docker = true` can also leave the containers and images its agent created on the host Docker daemon, which the run names in a warning and which users can remove with `--cleanup-host-docker` when no other run uses the same daemon at the same time (see [Run an agent](docs/howtos/run_benchmark.md#5-run-an-agent)).

### 8.2 Unregistered tasks

A few directories under `aebench/` (`atc25_sieve`, `eurosys25_visualinux`, and `osdi25_verified_storage`) are not listed in `tasks.json` yet, so `uv run cupola task list` marks them `unregistered`. Users can still validate or run them by path, for example with `uv run cupola task validate aebench/eurosys25_visualinux`.

### 8.3 Tasks that do not validate

One task does not load yet, and `uv run cupola task validate` reports it as invalid, since `atc25_sieve` has no reference data yet. The branch `dev/invalid_artifacts` keeps `osdi24_anvil` and `sosp23_acto`, whose oracles do not load, and `osdi25_bpftime`, which cannot run in Cupola's container yet, with what each one needs in `aebench/INVALID.md`. `uv run cupola task list --validate` checks every task at once.
