# Task runs and scoring

This guide shows how to validate a task, run an agent on it, record what the agent does and score the result. Each command works on one task, since the commands that ran several tasks at once are unavailable in this checkout ([section 7](#7-unavailable-runner-commands)).

## 1. Prerequisites

- Python 3.10 or newer (the [step-by-step guide](step_by_step.md) installs 3.12 with `uv sync --python 3.12`, and explains why)
- [uv](https://docs.astral.sh/uv/) for dependencies
- Docker for isolated agent runs

Install the dependencies from the repository root, which also installs the `cupola` command in the project's virtual environment, so that `uv run cupola` works without further setup:

```bash
uv sync --dev
uv run cupola --help
uv run cupola task --help
```

## 2. Workspace setup

Cupola discovers its workspace by walking up from the current directory until it finds `cupola.toml` or `tasks.json`, so run commands from the repository root unless you want another workspace.

To start a fresh workspace, `cupola init` creates `cupola.toml`, `tasks.json` and `aebench/` in the current directory (or the one `--workspace` names) when they are missing, and an empty user configuration file at `~/.config/cupola/config.toml`:

```bash
uv run cupola init
```

## 3. Validate a task

`cupola task validate` checks that a task has `task.toml`, `refs/` and `oracles/` and that they load, so run it before you run the task or debug its oracle. It takes a task id, as `cupola task list` prints it, or the path of a task directory:

```bash
uv run cupola task validate osdi24_eet
uv run cupola task validate aebench/osdi24_eet
```

A valid task prints its directory:

```text
Task is valid: /path/to/cupola/aebench/osdi24_eet
```

## 4. Run just the oracle

### Rescore a run

To score a finished run a posteriori, for example after changing an oracle, pass its run directory to `--run`:

```bash
RUN=$(ls -d "$HOME"/.cache/cupola/task-runs/asplos25_einsum_ir/2*/ | tail -1)
uv run cupola task oracle --run "$RUN"
```

The first line keeps the newest `asplos25_einsum_ir` run directory in `$RUN`.

The task, the workspace and the image all come from the run directory, so the task argument is optional, and if you give it, it must be the run's task. The checks run in the image Cupola saved when the agent stopped, `run-snapshots:<id>`, which is the environment the run's own oracle used. If the run's workspace still exists on the host, Cupola mounts it at the same place as during the run. Otherwise, the checks use the copy of the workspace in the image.

The result goes into the run directory as a new file, `oracle_rescore_<UTC time>.json` (e.g., `oracle_rescore_20261215T000047Z.json`, with the fields that [records.md](../architecture/records.md#24-oracle_rescore_timejson) describes), so the run's own `oracle_result.json` and `task_result.json` stay as they are and a second rescore never overwrites the first. The output ends with the file and the score:

```text
Run: $HOME/.cache/cupola/task-runs/asplos25_einsum_ir/2026-12-12_09-04-06_567275
Image: run-snapshots:59dc3219724e
Workspace: /mnt/ws/workspaces/c28e1ca3/einsum_ir, mounted from the host
Oracle status: success
Saved: $HOME/.cache/cupola/task-runs/asplos25_einsum_ir/2026-12-12_09-04-06_567275/oracle_rescore_20261215T000047Z.json
Score: 4/4
```

A run whose image is gone cannot be rescored, for example after `--delete-image`, `docker rmi` or `docker image prune`. Cupola then stops with an error that names the image and the run directory:

```text
error: the saved image run-snapshots:59dc3219724e of run $HOME/.cache/cupola/task-runs/asplos25_einsum_ir/2026-12-12_09-04-06_567275 no longer exists in Docker
```

After `--delete-image`, the error says instead that the image `was deleted after the run`.

`--run` cannot be combined with `--workspace-dir` or `--output-dir`.

### Score a workspace prepared by hand

To score an artifact workspace that you prepared by hand, without running an agent:

```bash
uv run cupola task oracle osdi24_eet \
  --workspace-dir /path/to/artifact/workspace \
  --output-dir /tmp/cupola-osdi24-eet-oracle
```

`--workspace-dir` points at the directory that holds what the artifact's setup, build, preparation and experiments produced. Without it, the oracle checks the task directory itself, which is useful only for simple smoke checks. Since these checks run on this machine, use `--run` to rescore a run in its saved image.

Expected output shape:

```text
Oracle status: success
Score: 4/4
```

If a phase fails, the remaining phases still run and the score counts every phase that passed. With `--oracle-fail-fast`, later phases remain pending after the first failed phase.

## 5. Run an agent

On a Chameleon instance, install the project dependencies and build the agent
image:

```bash
uv sync --dev
docker build -t agent-env:latest .
```

The image includes the CLI of every built-in harness (Claude Code, Codex, DSH and
ZCode), so you do not need to install any agent CLI on the instance itself.

For a ChatGPT subscription, run `codex login` on your local computer and copy the
auth file it writes to the Chameleon instance:

```bash
scp ~/.codex/auth.json cc@<floating-ip>:~/codex_auth.json
```

On the Chameleon instance:

```bash
mkdir -p ~/.config/cupola
chmod 700 ~/.config/cupola
install -m 600 ~/codex_auth.json ~/.config/cupola/codex_auth.json
rm ~/codex_auth.json
export CUPOLA_CODEX_AUTH_FILE=~/.config/cupola/codex_auth.json

uv run cupola task run asplos24_gaia \
  --agent codex_non_api \
  --model gpt-5.5
```

For a Claude subscription, run `claude setup-token` on your local computer and
save the token it prints, and nothing else, in `~/.config/cupola/claude_oauth_token`,
then restrict access to the file and copy it to the Chameleon instance:

```bash
chmod 600 ~/.config/cupola/claude_oauth_token
scp ~/.config/cupola/claude_oauth_token cc@<floating-ip>:~/claude_oauth_token
```

On the Chameleon instance:

```bash
mkdir -p ~/.config/cupola
chmod 700 ~/.config/cupola
install -m 600 ~/claude_oauth_token ~/.config/cupola/claude_oauth_token
rm ~/claude_oauth_token
export CUPOLA_CLAUDE_OAUTH_TOKEN_FILE=~/.config/cupola/claude_oauth_token

uv run cupola task run osdi24_kondo \
  --agent claude_non_api \
  --model claude-opus-5-5
```

[Agent harnesses](add_agent.md) describes the other places where Cupola looks
for these credentials and how it passes them to the agent.

To use API keys instead of subscriptions, select `codex` or `claude`:

```bash
export OPENAI_API_KEY=...
uv run cupola task run asplos24_gaia \
  --agent codex \
  --model gpt-5.5

export ANTHROPIC_API_KEY=...
uv run cupola task run osdi24_kondo \
  --agent claude \
  --model claude-opus-5-5
```

Cupola includes seven harnesses, which `uv run cupola agent list` prints with the
credentials each one reads.

| `--agent` | Credential |
| --- | --- |
| `codex` | `OPENAI_API_KEY` or `CODEX_API_KEY` |
| `claude` | `ANTHROPIC_API_KEY` |
| `codex_non_api` | a ChatGPT subscription auth file, `~/.codex/auth.json` or the file that `CUPOLA_CODEX_AUTH_FILE` names |
| `claude_non_api` | a Claude subscription OAuth token, `CLAUDE_CODE_OAUTH_TOKEN` or the file that `CUPOLA_CLAUDE_OAUTH_TOKEN_FILE` names |
| `deepseek` | `DEEPSEEK_API_KEY`, or the file that `CUPOLA_DEEPSEEK_API_KEY_FILE` names |
| `zcode` | `ZAI_CODING_PLAN_KEY`, or the file that `CUPOLA_ZAI_CODING_PLAN_KEY_FILE` names |
| `noop` | none, since it runs no agent (see [`cupola task noop`](../architecture/oracle.md#10-runs-where-the-agent-does-nothing)) |

Cupola passes `--model` to the selected CLI, so pick a model that the account
behind the credential can use (the examples above use the models that Cupola was
tested with). The task id must be one that `uv run cupola task list` prints.

The command prints the run's output directory before it starts the agent, and the
task status and oracle score after the run finishes.

If a task sets `[run.artifact_requirements] docker = true`, add
`--allow-host-docker` to its `cupola task run` command, which mounts the host's
Docker socket and so gives the agent control of the Chameleon instance's Docker
daemon. If a task sets `[run.runtime] mode = "local"`, add `--allow-unsafe-local`,
which runs the agent's commands directly on the Chameleon instance. Without the
option, such a run stops with an error before the agent starts. Use either
option only on an instance you can throw away.

The containers and images that the agent of a `docker = true` task leaves on
the host daemon stay there after the run. The run records them in
`host_docker_leftovers.json` and prints a warning with the command that removes
them, and `--cleanup-host-docker` removes them after the oracle. Pass it only
when no other run uses the same Docker daemon at the same time, since Cupola
cannot tell that run's new containers and images from this one's.

## 6. Record the agent's commands

`cupola task monitor` takes the same options as `task run`, and also records
every shell the agent starts and the file events that [File events](#file-events)
describes:

```bash
uv run cupola task monitor osdi24_kondo \
  --agent codex_non_api \
  --model gpt-5.5
```

Among the lines it prints at the end are where the trace is and how many
commands reached the broker:

```text
Command trace: $HOME/.cache/cupola/task-runs/osdi24_kondo/monitor/9f2c1ab4/commands.jsonl
Commands recorded: 148
```

The command comes with the following requirements and caveats.

- Rebuild the agent image first (`docker build -t agent-env:latest .`), since the
  image carries the shell monitor (cush) and a run in an older image stops with
  an error that says so.
- The task must use `runtime.mode = "docker"`.
- A low command count does not by itself point to a problem, since the trace holds
  one record per shell invocation and an agent CLI that reuses a single shell
  produces few records. [Coverage limits](../architecture/runtime.md#coverage-limits)
  lists what else the trace misses.
- If the default socket directory (`/tmp/run-sockets`, or
  `CUPOLA_COMMAND_SOCKET_ROOT`) is unusable, pass `--socket-dir` with a short
  path, since a unix socket path cannot exceed 107 bytes.

### Workdir snapshots

`--workdir-snapshots` also takes a btrfs snapshot of the whole
workspace before every tool call the agent makes (only for the Claude Code
agents, i.e., `claude` and `claude_non_api`). Set up a btrfs filesystem once, as root:

```bash
sudo apt install btrfs-progs
sudo scripts/setup_btrfs_workspace_root.sh /data/btrfs-workspaces.img 100G /mnt/btrfs "$USER"
export CUPOLA_BTRFS_WORKSPACE_ROOT=/mnt/btrfs/workspaces
```

A task that uses Docker sees the workspace at its host path, so pick a root
whose name does not give the benchmark away.

Then pass `--workdir-snapshots` to `task monitor`, which prints a line about the
snapshots at the end:

```bash
uv run cupola task monitor osdi24_kondo --agent claude --model claude-opus-5-5 \
  --workdir-snapshots
```

```text
Workdir snapshots: 214 taken (212 before tool calls, 0 failed, final ok) in /mnt/btrfs/workspaces/osdi24_kondo-3f9a1c2e/snapshots (.../monitor/9f2c1ab4/workdir_snapshots.jsonl)
```

- Snapshot `000000` is the workspace before the agent starts, each tool call
  gets one before it runs, and the last is taken after the agent exits. Each
  line of `workdir_snapshots.jsonl` maps a snapshot number to the
  `tool_use_id` and tool name it preceded, matching the Claude transcript.
- A snapshot that cannot be taken stops the agent, so no tool runs without a
  snapshot, and the run ends in an error.
- The workspace and its snapshots are kept after the run, even with
  `--cleanup-workspace`, and since `rm -r` cannot remove read-only snapshots,
  remove them with `sudo btrfs subvolume delete <snapshots>/* <workspace>`.

### File events

`cupola task monitor` also records the container's file opens, program runs
and process forks with eBPF, from a recorder container next to the agent's
(never inside it). The events land in `file_events.raw.tsv` in the monitor
directory, and the run prints how many were recorded and lost.

- `--file-events filtered` (the default) drops pseudo-files, reads of
  system libraries and a process's repeated opens for reading in the kernel, `all` keeps every
  event, and `off` records none.
- The recorder needs privileged containers and builds its own image at first use.
  It mounts tracefs inside its container if the supplied directory has no readable
  tracepoints. If it cannot start, the run continues without file events.
- [records.md](../architecture/records.md#file_eventsrawtsv) describes the
  record's format and what each mode drops.

### Verify a saved MorphQPV Figure 12 execution

The execution check connects a completed script command to saved stdout and compares it with the
128 summary rows and 25,600 detail observations. Use the trace and files from the same run.

```bash
uv run cupola task verify-execution asplos24_morphqpv \
  --workspace-dir /path/to/artifact-workspace \
  --trace /path/to/agent-events.jsonl \
  --stdout /path/to/artifact-workspace/figure12.log
```

The trace can be saved Codex JSONL or the Cupola command monitor's `commands.jsonl`. The check
recognizes direct Python invocations of `examples/fig12-confidence.py`, including invocations
with Python warning filters such as `-W ignore`. It accepts broker-captured stdout or a shell
wrapper that redirects the script's stdout to the supplied log. For a shell wrapper, the recorded
exit code applies to the wrapper. Relative redirects are resolved under the supplied workspace.
For an absolute redirect, make the saved log available at the path recorded in the trace.

The JSON verdict is separate from the numeric oracle score. Exit status 0 means the evidence
agrees, 1 means the check could not establish execution, and 2 means the inputs could not be read.

### Verify saved Unison accuracy execution evidence

For the four-configuration Unison accuracy workflow that writes `results/accuracy_aggregate.json`,
pass the file-event recording from `cupola task monitor`.

```bash
uv run cupola task verify-execution eurosys24_unison \
  --file-events /path/to/monitor/file_events.raw.tsv
```

The check looks for four optimized fat-tree executions under `/repo`, each reading the web-search
CDF. It ties MTP-library reads to the simulator processes, expects two of the four to load MTP,
and requires a recorded write to the aggregate. Kernel events identify processes and file access.
Use the command trace to review the exact simulator arguments and the numeric oracle to check the
measurements. The execution check returns 2 when the trace is missing, incomplete, or reports loss.

## 7. Unavailable runner commands

These commands do not appear in `--help`, but the CLI still accepts them, with any arguments, and reports that they are unavailable:

```bash
uv run cupola run
uv run cupola task export osdi24_eet --output /tmp/tasks.jsonl
uv run cupola task summarize /tmp/task-output --output-dir /tmp/summary
uv run cupola runtime run --input-file /tmp/tasks.jsonl
```

They exit with status 1 and these messages:

```text
benchmark runner is unavailable in this checkout
task export is unavailable in this checkout
task summarize is unavailable in this checkout
runtime run is unavailable in this checkout
```

## 8. How scoring works

Each task declares an `expected_score` in the `[oracle]` table of its `task.toml`, usually 4, one point for each of the four phases. The phases run in the order `env_setup`, `artifact_build`, `benchmark_prep` and `experiment_runs`, and [the overview](../architecture/overview.md#2-the-four-evaluation-phases) describes what each one checks. Since a later phase rarely passes after an earlier one failed, the score usually tells how far the agent got.

| Score | Usual meaning |
| --- | --- |
| 4/4 | full reproduction |
| 3/4 | partial, usually the experiment runs failed |
| 2/4 | the build passed but the benchmark preparation failed |
| 1/4 | only the environment setup passed |
| 0/4 | no phase passed |

## 9. Configuration

### Environment variables

```bash
export CUPOLA_DEFAULT_DOCKER_IMAGE=my-registry/my-image:latest
export CUPOLA_PRESERVE_FAILED_WORKSPACE=true
export CUPOLA_EPHEMERAL_WORKSPACE_ROOT=/fast-ssd/workspaces
export CUPOLA_COMMAND_SOCKET_ROOT=/tmp/run-sockets
```

`CUPOLA_EPHEMERAL_WORKSPACE_ROOT` is where each run's workspace is created
(default `/tmp/workspaces`, as `<root>/<random>/<upstream repository name>`). A
task that uses Docker sees this path, so keep its name neutral.

`CUPOLA_COMMAND_SOCKET_ROOT` is where `cupola task monitor` allocates the
command socket of each run (default `/tmp/run-sockets`). Keep it short, since a unix
socket path cannot exceed 107 bytes and a longer one makes the run fail with an
error that says so.

No variable selects the harness or the model, so every run needs `--agent` and
`--model`.

### User config

Settings for your own machine, such as the log level, go in
`~/.config/cupola/config.toml`, which `cupola init` creates empty:

```toml
[logging]
level = "info"
```

### Workspace config

Settings shared by everyone who uses the workspace, such as the git cache, go in
`cupola.toml` in the repository root:

```toml
[cache.git]
root = "~/.cache/cupola/git"
max_size_bytes = 10_737_418_240  # 10 GB
```

## 10. Debugging

When a task fails in a way you do not understand, validate it first, then run its oracle on a workspace you choose and list the files the oracle wrote:

```bash
uv run cupola task validate osdi24_eet
uv run cupola task oracle osdi24_eet \
  --workspace-dir /path/to/artifact/workspace \
  --output-dir /tmp/cupola-oracle-check
find /tmp/cupola-oracle-check -maxdepth 2 -type f -print
```
