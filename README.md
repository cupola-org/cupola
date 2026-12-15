# Cupola

<p align="center">
<a href="#1-overview">Overview</a> | <a href="#2-requirements">Requirements</a> | <a href="#3-getting-started">Getting started</a> | <a href="#4-running-example-reproducing-gaia">Running example</a> | <a href="#5-choosing-and-running-other-tasks">Other tasks</a> | <a href="#6-adding-a-new-task">Adding a task</a> | <a href="#7-development">Development</a> | <a href="#8-known-issues">Known issues</a>
</p>

## 1. Overview

Cupola is a framework that evaluates how well AI coding agents reproduce the results of published systems research papers. Many Computer Science conferences run an Artifact Evaluation (AE) process, where reviewers download a paper's code and data (the *artifact*), follow its instructions, and check whether the paper's results hold. Cupola gives the same task to an agent and scores how far the agent gets. For more context on why this benchmark exists, see [WHY.md](WHY.md).

Each benchmark task is a *task*. A task represents a paper's artifact at a particular upstream commit and includes an *oracle* that checks the agent's work. When users run a task, Cupola:

1. clones the artifact and starts a Docker container with the agent's command-line tool (e.g., Claude Code or Codex) installed;
2. prompts the agent to set up, build, and run the artifact's experiments by following the artifact's instructions, without human help;
3. runs the oracle on the workspace the agent leaves behind and awards one point for each phase that passes:

| Phase | Passes when |
| --- | --- |
| `env_setup` | the artifact's dependencies are installed |
| `artifact_build` | the artifact builds |
| `benchmark_prep` | the inputs and benchmarks the experiments need are ready |
| `experiment_runs` | the experiments ran and their results match the paper's within the task's tolerance |

A score of 4/4 indicates all derived checks passed successfully and results are likely reproduced, while 0/4 means that no phase passed.

Users who want to run a task should start with "[Requirements](README.md#2-requirements)" and "[Getting Started](README.md#3-getting-started)", then follow the "[Running example](README.md#4-running-example-reproducing-gaia)". Users who want to add a task or an agent should see "[Adding a new task](README.md#6-adding-a-new-task)" and "[Agents](README.md#24-agents)". Users who want to change Cupola itself should see "[Development](README.md#7-development)". Users setting up a new machine can also follow [docs/howtos/step_by_step.md](docs/howtos/step_by_step.md), which goes from installing the dependencies to reading the results of a run.

## 2. Requirements

Cupola was developed and tested with the requirements below. Older versions and smaller machines might work as well, but we have not tested them.

### 2.1 Platform

* x86_64 bare-metal machine running Ubuntu 24.04.4 LTS (Linux 6.8)

The Docker image also builds for arm64, but we have not tested Cupola on arm64 machines, nor on macOS or Windows.

### 2.2 Software

* Docker Engine 29.8.2, with the current user in the `docker` group (`sudo usermod -aG docker "$USER"`, then log out and back in), since Cupola calls `docker` without `sudo`
* `git` 2.43.0
* [`uv`](https://docs.astral.sh/uv/) 0.12.23, which also installs Python if needed
* Python 3.12, which `uv` installs in step 2 of "[Getting Started](README.md#3-getting-started)"
* Rust 1.83 (`cargo`), only for running the shell-wrapper tests (see "[Tests](README.md#74-tests)")

On a new Ubuntu 24.04 machine, users can install Docker Engine by following [Docker's guide for Ubuntu](https://docs.docker.com/engine/install/ubuntu/), and `git`, `curl`, and `uv` with these commands:
```bash
sudo apt-get update
sudo apt-get install -y git curl ca-certificates
curl -LsSf https://astral.sh/uv/install.sh | sh
source "$HOME/.local/bin/env"
```
The last line adds `uv` to the current shell. New shells find it on their own.

Only building the Docker image and running a task need Docker. Installing Cupola, validating tasks, and running the checks in "[Development](README.md#7-development)" work without it. [docs/howtos/step_by_step.md](docs/howtos/step_by_step.md) walks through every step, with a check after each one.

### 2.3 Hardware

* 64 CPU cores, 187 GB of RAM, and 210 GB of disk space ([Chameleon Cloud](https://www.chameleoncloud.org/) bare-metal instances, which is why some guides use `cc@<floating-ip>` addresses)

Cupola itself is lightweight, but many artifacts need hours of CPU time, a lot of memory, and tens of GB of disk space. The Docker image that agents run in is about 9 GB on its own, and every run leaves files behind (see "[Disk usage](README.md#81-disk-usage)"). Individual tasks may need more; users should check the artifact's own instructions before running a task.

> [!NOTE]
> Agents run with broad permissions inside their container, and some tasks give them control of the host (see "[Choosing and running other tasks](README.md#5-choosing-and-running-other-tasks)"). We recommend running Cupola on a disposable machine, such as a cloud instance, rather than on a personal workstation.

### 2.4 Agents

Users need credentials for at least one supported agent. Each agent harness is a directory under [`agents/`](agents/). Cupola currently includes the following harnesses:

| `--agent` | Agent | Credential |
| --- | --- | --- |
| `claude` | Claude Code | `ANTHROPIC_API_KEY` |
| `claude_non_api` | Claude Code with a Claude subscription | `CLAUDE_CODE_OAUTH_TOKEN`, or a file named by `CUPOLA_CLAUDE_OAUTH_TOKEN_FILE` |
| `codex` | Codex CLI | `OPENAI_API_KEY` or `CODEX_API_KEY` |
| `codex_non_api` | Codex CLI with a ChatGPT subscription | `$HOME/.codex/auth.json`, or a file named by `CUPOLA_CODEX_AUTH_FILE` |
| `deepseek` | DeepSeek Flash through the DSH CLI | `DEEPSEEK_API_KEY`, or a file named by `CUPOLA_DEEPSEEK_API_KEY_FILE` |
| `zcode` | GLM-5.3-Flash through ZCode | `ZAI_CODING_PLAN_KEY`, or a file named by `CUPOLA_ZAI_CODING_PLAN_KEY_FILE` |

Users can list the harnesses that Cupola finds and the credential each one needs:
```bash
uv run cupola agent list
```
The command reads each harness's `agent.toml` and checks that it is well formed. It does not check that the credentials are set.

To set up subscription logins and copy them to a remote machine, or to add a new harness (which requires no change to Cupola's code), see [docs/howtos/add_agent.md](docs/howtos/add_agent.md).

## 3. Getting Started

Before starting, users should make sure that the dependencies listed in "[Requirements](README.md#2-requirements)" are installed. Then, users should clone this repository, install its dependencies, and build the Docker image that agents run in, by following these steps:

1. Clone the Cupola repository:
```bash
git clone https://github.com/cupola-org/cupola.git
cd cupola
export CUPOLA_ROOT="$PWD"
export CUPOLA_TASK_RUNS="$HOME/.cache/cupola/task-runs"
```
The last two lines set variables that the rest of this README uses. `$CUPOLA_ROOT` is the repository root, and `$CUPOLA_TASK_RUNS` is the directory where Cupola saves runs. It is the `task_runs_dir` setting, `$HOME/.cache/cupola/task-runs` by default. Cupola does not read these variables, so users should set them again in each new shell.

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
  ├── src/              # the Cupola command-line tool and runtime
  └── tests/
```
The `aebench` directory contains the benchmark itself, while the `agents` directory holds the scripts that start each supported agent.

2. Install Python 3.12 and the Python dependencies with [`uv`](https://docs.astral.sh/uv/):
```bash
uv sync --python 3.12
```
Without `--python 3.12`, `uv` may install a newer Python. Some dependencies, such as `pydantic-core`, have no prebuilt packages for it yet. `uv` then tries to compile them, and the installation fails with `linker 'cc' not found`. Later `uv` commands keep using Python 3.12.

3. Build the Docker image that agents run in:
```bash
docker build -t agent-env:latest .
```

4. Check that the `cupola` command-line tool works:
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
> Users should run every `cupola` command from the repository root, since Cupola finds its task catalog by walking up from the current directory to `cupola.toml` or `tasks.json`. Every command in this README runs through `uv run`. To type `cupola` alone, users can activate the environment first with `source .venv/bin/activate`. Users should also rebuild the Docker image (step 3) after every `git pull`. A run uses the image as it was last built, and a pull changes only the checkout.

## 4. Running example: reproducing GAIA

To illustrate how Cupola works, we walk users through running a single task, `asplos24_gaia`. GAIA is a carbon-aware job scheduler from ASPLOS 2024. Its artifact is pure Python and its experiments are a deterministic simulation, so the task has the shortest time limit in the benchmark (1 hour) and needs nothing beyond the container. We use Claude Code with an Anthropic API key.

1. Ensure that the dependencies are installed and the Docker image is built (see "[Requirements](README.md#2-requirements)" and "[Getting Started](README.md#3-getting-started)" above).

2. Check that the task loads correctly:
```bash
uv run cupola task validate asplos24_gaia
```
which should yield
```text
Task is valid: $CUPOLA_ROOT/aebench/asplos24_gaia
```

3. Provide the agent's credentials:
```bash
export ANTHROPIC_API_KEY=...
```

4. Run the task:
```bash
uv run cupola task run asplos24_gaia \
  --agent claude \
  --model claude-opus-5-5
```
Note that `--agent` and `--model` are required for every run. Cupola passes `--model` to the agent unchanged, so users should choose a model that their account can access.

Before the agent starts, Cupola prints the directory where it saves the run's data:
```text
Output: $CUPOLA_TASK_RUNS/asplos24_gaia/<timestamp>
```

5. Wait for the run to finish. The agent installs GAIA's dependencies, runs its four figure scripts, and leaves the resulting CSV files under `results/simulation/pai_1k/`. The oracle then compares these files against the paper's reference values. At the end, Cupola prints the task status and the oracle score, similar to
```text
Task status: success
Oracle score: 4
```
To watch the agent while it works, run `uv run cupola trace follow` in a second terminal, which prints a line per agent event of the newest run. Alternatively, `uv run cupola console` opens a full-screen view with a command line on top (type `task run ...` there instead of in a terminal) and, below it, a status line and one timeline of the agent's events and Cupola's output. A run started in the console keeps going after users quit it, and the console follows the run again when it reopens. In the console, users can list earlier runs with `runs`, show one with `use <n>`, stop the run in view with `stop`, and clear the view with `clear`. Tab completes commands, task IDs and agent names. [Watch a run live](docs/howtos/view_agent_trace.md#watch-a-run-live) lists every console command.

6. Inspect what the agent did. The output directory contains the agent's log (`runner_output.log`), the prompt the agent received, and the result (`task_result.json`). For a more readable view, users can export the run as a website and open it in a browser:
```bash
RUN=$(ls -d "$CUPOLA_TASK_RUNS"/asplos24_gaia/2*/ | tail -1)
uv run cupola trace export "$RUN" \
  --output-dir /tmp/cupola-traces
uv run cupola trace serve /tmp/cupola-traces --port 8766
```
The first line stores the newest GAIA run's output directory, the one printed after `Output:`, in `$RUN`. Step 7 uses `$RUN` too. Users can then open `http://127.0.0.1:8766`. The website shows the prompt, every tool call the agent made along with its output, and the oracle's verdict for each phase. To view a run from a remote machine, see [docs/howtos/view_agent_trace.md](docs/howtos/view_agent_trace.md).

7. Optionally, score the run again, for example after changing the oracle:
```bash
uv run cupola task oracle --run "$RUN"
```
The checks run in the Docker image that Cupola saved when the agent stopped, the same environment as the run's own oracle. The result goes into the run directory as a new file, `oracle_rescore_<UTC time>.json`, and the run's own results stay as they are. A run whose saved image was removed, for example with `--delete-image`, cannot be rescored. [Rescore a run](docs/howtos/run_benchmark.md#rescore-a-run) in `run_benchmark.md` shows the error users then see.

## 5. Choosing and running other tasks

`tasks.json` lists the official tasks, and each task lives in `aebench/<task_id>/`. To see them, users can run
```bash
uv run cupola task list
```
which prints one task per line, sorted by ID. Each line holds the task's ID, `registered` if `tasks.json` lists the task or `unregistered` if it is only a directory under `aebench/`, and the task's directory. A task that `tasks.json` lists at a directory without a `task.toml` is marked `missing`. With `--validate`, the command also validates each task and adds a column of `valid` or `invalid`.

A task's `task.toml` describes the paper, the claim to reproduce, the time limit (`[run.runtime] timeout_ms`), and what the task needs from the host. Time limits range from 1 hour to 96 hours.

Before running a task, users should check its `task.toml` for the following settings, which require an extra option:

| Setting in `task.toml` | Option to add | Effect |
| --- | --- | --- |
| `[run.artifact_requirements] docker = true` | none | Gives the agent a Docker daemon of its own, in a sidecar container |
| `[run.artifact_requirements] host_docker = true` | `--allow-host-docker` | Gives the agent control of the host's Docker daemon |
| `[run.runtime] mode = "local"` | `--allow-unsafe-local` | Runs the agent directly on the host, without a container |

> [!NOTE]
> Both options give the agent control of the host machine. We recommend using them only on a disposable machine.

`uv run cupola task run --help` lists every option. [docs/howtos/run_benchmark.md](docs/howtos/run_benchmark.md) describes them in detail, including:
* `cupola task monitor`, which additionally records every shell command the agent runs;
* `--workdir-snapshots`, which makes `cupola task monitor` take a btrfs snapshot of the workspace before every tool call the agent makes (Claude Code agents only), so users can inspect the workspace at any step of the run. It needs a btrfs filesystem, set up once with `scripts/setup_btrfs_workspace_root.sh` (see [Workdir snapshots](docs/howtos/run_benchmark.md#workdir-snapshots));
* the environment variables that change where workspaces, outputs, and sockets live;
* the user configuration file;
* options that need host setup beyond Docker.

## 6. Adding a new task

To add a new task, users should create a task directory, generate starter oracle files, and validate the result:
```bash
uv run cupola task init --blank --id my-task --target-dir aebench/my-task
uv run cupola task template aebench/my-task
uv run cupola task validate aebench/my-task
```

The generated files are templates. Users then need to fill in the upstream metadata in `task.toml`, register the task in `tasks.json`, prepare the oracle's reference data, and implement one oracle per phase. [docs/howtos/add_task.md](docs/howtos/add_task.md) walks through each of these steps. We recommend using an existing task, such as `aebench/osdi24_kondo/`, as a model.

## 7. Development

This section is for users who want to change Cupola itself, for example to fix a bug in the runtime, support a new kind of oracle check, or change how runs are recorded. Adding a task or an agent does not require changing Cupola's code (see "[Adding a new task](README.md#6-adding-a-new-task)" and "[Agents](README.md#24-agents)").

### 7.1 Code layout

The command-line tool and the runtime live under `src/`:
```plaintext
src/
  ├── cli.py              # the `cupola` command and its subcommands
  ├── models.py           # task.toml schema, run options, and result types
  ├── config.py           # settings and CUPOLA_* environment variables
  ├── prompting.py        # renders the prompt the agent receives
  ├── evaluator/          # loading and validating tasks, the oracle framework
  │   ├── authoring/      # `cupola task init` and `task template`
  │   └── oracles/        # base classes and checks that task oracles build on
  ├── runtime/            # running a task end to end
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

The code uses tabs for indentation and a line length of 100, which `uv run ruff format src tests` applies automatically. `mypy` runs in strict mode.

### 7.4 Tests

The test suite is split into tiers:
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

By default, every run leaves behind its output directory (under `$CUPOLA_TASK_RUNS`), the artifact workspace the agent worked in (under `/tmp/workspaces/`), and a Docker image of the agent's container after the agent finished. Over several runs, these can fill the disk. To remove the workspace and the image after a run, users can pass `--cleanup-workspace` and `--delete-image`, respectively. A run without its image cannot be rescored later, as step 7 of the "[Running example](README.md#4-running-example-reproducing-gaia)" explains. Otherwise, we recommend checking `docker images` and the workspace directory between runs. Runs with `--workdir-snapshots` keep their workspace and snapshots under `$CUPOLA_BTRFS_WORKSPACE_ROOT` even with `--cleanup-workspace`. Users can remove them with `sudo btrfs subvolume delete`.

### 8.2 Unregistered tasks

A few directories under `aebench/` (`atc25_sieve`, `eurosys25_visualinux`, and `osdi25_verified_storage`) are not listed in `tasks.json` yet. `uv run cupola task list` marks them `unregistered`. Users can still validate or run them by path, for example with `uv run cupola task validate aebench/eurosys25_visualinux`.

### 8.3 Tasks that do not validate

A few tasks do not load yet, and `uv run cupola task validate` reports them as invalid. The oracles of `osdi24_anvil` and `sosp23_acto` import modules that no longer exist, `osdi25_bpftime` has no oracles yet, and `atc25_sieve` has no reference data yet. `uv run cupola task list --validate` checks every task at once.
