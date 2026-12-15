# Task Runs and Scoring

This checkout supports agent runs for one task and standalone oracle execution. Commands that run multiple tasks remain unavailable.

## 1. Prerequisites

- Python 3.11+
- [uv](https://docs.astral.sh/uv/) for dependencies
- Docker for isolated agent runs

Install dependencies from the repo root:

```bash
uv sync --dev
```

Run CLI commands with `src` on `PYTHONPATH`:

```bash
PYTHONPATH=src uv run cupola --help
PYTHONPATH=src uv run cupola task --help
```

## 2. Workspace Setup

Cupola discovers its workspace by walking up from the current directory until it finds `cupola.toml` or `tasks.json`. Run commands from the repo root unless you intentionally want another workspace root.

Initialize a fresh workspace:

```bash
PYTHONPATH=src uv run cupola init
```

This creates the workspace structure and initializes user config at `~/.config/cupola/config.toml`.

## 3. Validate a Task

Validate the task bundle before running or debugging any oracle logic:

```bash
PYTHONPATH=src uv run cupola task validate osdi24_anvil
PYTHONPATH=src uv run cupola task validate aebench/osdi24_anvil
```

Expected successful output:

```text
Task is valid: /path/to/cupola/aebench/osdi24_anvil
```

## 4. Run Just the Oracle

### Rescore a run

To score a finished run again, for example after changing an oracle, pass its run directory to `--run`:

```bash
RUN=$(ls -d "$HOME"/.cache/cupola/task-runs/asplos25_einsum_ir/2*/ | tail -1)
PYTHONPATH=src uv run cupola task oracle --run "$RUN"
```

The first line keeps the newest `asplos25_einsum_ir` run directory in `$RUN`.

The task, the workspace and the image all come from the run directory, so the task argument is optional. If you give it, it must be the run's task. The checks run in the image Cupola saved when the agent stopped, `run-snapshots:<id>`, the same environment as the run's own oracle. If the run's workspace still exists on the host, Cupola mounts it at the same place as during the run. Otherwise the checks use the copy of the workspace in the image.

The result goes into the run directory as a new file, `oracle_rescore_<UTC time>.json`, such as `oracle_rescore_20261215T000047Z.json`. The run's own `oracle_result.json` and `task_result.json` stay as they are, and a second rescore never overwrites the first. [records.md](../architecture/records.md#24-oracle_rescore_timejson) describes the file's fields. The output ends with the file and the score:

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

`--run` cannot be combined with `--workspace-dir` or `--output-dir`.

### Score a workspace prepared by hand

To score an artifact workspace that you prepared by hand, without running an agent:

```bash
PYTHONPATH=src uv run cupola task oracle osdi24_anvil \
  --workspace-dir /path/to/artifact/workspace \
  --output-dir /tmp/cupola-osdi24-anvil-oracle
```

`--workspace-dir` should point at the directory containing the files produced by the artifact setup, build, preparation, and experiments. If omitted, the oracle uses the task directory as the workspace, which is useful only for simple smoke checks. The checks run on this machine, so use `--run` to rescore a run.

Expected output shape:

```text
Oracle status: success
Score: 4/4
```

If a phase fails, the remaining phases still run and the score counts every phase that passed. With `--oracle-fail-fast`, later phases remain pending after the first failed phase.

## 5. Run an Agent

On a Chameleon instance, install the project dependencies and build the agent
runtime image:

```bash
uv sync --dev
docker build -t agent-env:latest .
```

The image includes the Codex and Claude Code CLIs. No agent CLI installation is
required on the Chameleon instance.

For a ChatGPT subscription, run `codex login` on your local computer. Copy the
generated auth file to the Chameleon instance:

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

For a Claude subscription, run `claude setup-token` on your local computer. Copy
the printed token into `~/.config/cupola/claude_oauth_token`; the file must
contain only the token. Restrict access to the file and copy it to the Chameleon
instance:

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
  --model claude-opus-4-8
```

See [Adding an Agent Harness](add_agent.md) for alternate auth file locations
and credential handling.

To use API keys instead of subscriptions, select `codex` or `claude`:

```bash
export OPENAI_API_KEY=...
uv run cupola task run asplos24_gaia \
  --agent codex \
  --model gpt-5.5

export ANTHROPIC_API_KEY=...
uv run cupola task run osdi24_kondo \
  --agent claude \
  --model claude-opus-4-8
```

The four built-in harnesses are:

| `--agent` | Credential |
| --- | --- |
| `codex` | `OPENAI_API_KEY` or `CODEX_API_KEY` |
| `claude` | `ANTHROPIC_API_KEY` |
| `codex_non_api` | ChatGPT subscription auth file |
| `claude_non_api` | Claude subscription OAuth token |

Cupola passes `--model` to the selected CLI. The examples above use the models
tested with this implementation. Use a task ID from `tasks.json` and a model
available to the selected account.

The command prints the run output directory before it starts the agent. It
prints the task status and oracle score after the run finishes.

If a task manifest sets `[run.artifact_requirements] host_docker = true`, add
`--allow-host-docker` to its `cupola task run` command. This mounts the host
Docker socket and gives the agent control of the Chameleon instance's Docker
daemon. Tasks with only `docker = true` need no option: they get a Docker daemon
of their own.

If a task sets `[run.runtime] mode = "local"`, add `--allow-unsafe-local`.
This runs agent commands directly on the Chameleon instance. Use either option
only on a disposable instance.

## 6. Record the Agent's Commands

`cupola task monitor` takes the same options as `task run` and additionally
records every shell the agent starts:

```bash
uv run cupola task monitor osdi24_kondo \
  --agent codex_non_api \
  --model gpt-5.5
```

It prints where the trace landed and how many commands reached the broker:

```text
Command trace: $HOME/.cache/cupola/task-runs/osdi24_kondo/monitor/9f2c1ab4/commands.jsonl
Commands recorded: 148
```

Requirements and caveats:

- Rebuild the agent image first (`docker build -t agent-env:latest .`).
  The image carries the shell monitor; an older image fails the run with a message
  saying so rather than running unmonitored.
- The task must use `runtime.mode = "docker"`.
- A low command count is meaningful: the trace holds one record per shell
  invocation, so an agent CLI that reuses a single shell produces few records.
  See `docs/architecture/runtime.md` for the full coverage limits.
- Pass `--socket-dir` if the default socket location is unusable. The path must
  be short, since a unix socket path cannot exceed 107 bytes.

### Workdir snapshots

`--workdir-snapshots` additionally takes a btrfs snapshot of the whole
workspace before every tool call the agent makes (Claude Code agents only:
`claude`, `claude_non_api`). Set up a btrfs filesystem once, as root:

```bash
sudo apt install btrfs-progs
sudo scripts/setup_btrfs_workspace_root.sh /data/btrfs-workspaces.img 100G /mnt/btrfs "$USER"
export CUPOLA_BTRFS_WORKSPACE_ROOT=/mnt/btrfs/workspaces
```

A task that uses Docker sees the workspace at its host path, so pick a root
whose name does not give the benchmark away.

Then:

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
- A snapshot that cannot be taken stops the agent: no tool runs unsnapshotted,
  and the run ends in an error.
- The workspace and its snapshots are kept after the run, even with
  `--cleanup-workspace`. Plain `rm -r` cannot remove read-only snapshots; use
  `sudo btrfs subvolume delete <snapshots>/* <workspace>`.


### File events

`cupola task monitor` also records the container's file opens, program runs
and process forks with eBPF, from a recorder container next to the agent's
(never inside it). The events land in `file_events.raw.tsv` in the monitor
directory, and the run prints how many were recorded and lost.

- `--file-events filtered` (default) drops pseudo-files, system-library reads and
  a process's repeated opens for reading in the kernel; `all` keeps every event;
  `off` records none.
- The recorder needs privileged containers and builds its own image on first use.
  If it cannot start, the run continues without file events.
- The record's format and what each mode drops: `docs/architecture/records.md`.

## 7. Unavailable Runner Commands

These commands do not appear in `--help`. The CLI still accepts them, with any arguments, and reports that they are unavailable:

```bash
PYTHONPATH=src uv run cupola run
PYTHONPATH=src uv run cupola task export osdi24_anvil --output /tmp/tasks.jsonl
PYTHONPATH=src uv run cupola task summarize /tmp/task-output --output-dir /tmp/summary
PYTHONPATH=src uv run cupola runtime run --input-file /tmp/tasks.jsonl
```

They exit with status 1 and these messages:

```text
benchmark runner is unavailable in this checkout
task export is unavailable in this checkout
task summarize is unavailable in this checkout
runtime run is unavailable in this checkout
```

## 8. How Scoring Works

Each task declares an `expected_score` in `task.toml`, usually `4`, one point per phase:

- **4/4**: full reproduction
- **3/4**: partial; usually means experiment runs failed
- **2/4**: build succeeded but benchmark prep failed
- **1/4**: only environment setup passed
- **0/4**: no phase passed

The four standard phases are:

- `env_setup`
- `artifact_build`
- `benchmark_prep`
- `experiment_runs`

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

`CUPOLA_COMMAND_SOCKET_ROOT` is where `cupola task monitor` allocates its
per-run command socket. Keep it short: a unix socket path cannot exceed 107
bytes, and the run fails with that message rather than binding a truncated
path.

Select the harness and model explicitly with `--agent` and `--model` for every run.

### User config

Create `~/.config/cupola/config.toml`:

```toml
[logging]
level = "info"
```

### Workspace config

`cupola.toml` in the project root:

```toml
[cache.git]
root = "~/.cache/cupola/git"
max_size_bytes = 10_737_418_240  # 10 GB
```

## 10. Debugging

**Validate the task bundle first:**

```bash
PYTHONPATH=src uv run cupola task validate osdi24_anvil
```

**Run the oracle with an explicit artifact workspace:**

```bash
PYTHONPATH=src uv run cupola task oracle osdi24_anvil \
  --workspace-dir /path/to/artifact/workspace \
  --output-dir /tmp/cupola-oracle-check
```

**Inspect the oracle output directory:**

```bash
find /tmp/cupola-oracle-check -maxdepth 2 -type f -print
```
