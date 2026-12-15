# Runtime

`cupola task run` performs these steps:

```text
clone or copy source
  -> build prompt
  -> create a temporary support directory and copy the agent credential
  -> start local/Docker runtime
  -> run CLI harness under GNU timeout
  -> stop and commit the agent container
  -> run the four-phase oracle
  -> clean runtime credentials and temporary resources
```

## Workspace

Each run gets its own directory, `<root>/<8 hex digits>`, where `<root>` is
`$CUPOLA_EPHEMERAL_WORKSPACE_ROOT` (default `/tmp/workspaces`), or
`$CUPOLA_BTRFS_WORKSPACE_ROOT` with `--workdir-snapshots`. The artifact is
prepared in the workspace inside it, named as `git clone` would name the
task's upstream repository (`https://github.com/tsinghua-ideal/UniZK.git` ->
`/tmp/workspaces/3f9a2c1e/UniZK`), or `artifact` for a local or archive source.
The support directory (`agent-support`), tool hooks and snapshots sit beside
the workspace. A task that uses Docker sees the workspace at this host path, so
none of these names the task or the benchmark.

A git source is cloned from the host git cache. The clone would point at the
cache, whose path names the benchmark, so Cupola then sets `origin` to the
task's upstream URL (without any credentials in it), empties the reflogs (each
entry says `clone: from <cache>`), and copies in any objects the cache borrows
through an alternates file. Commits, branches and `origin/*` refs are kept.

## Agent runtime

`LocalRuntime` executes commands directly in the prepared workspace. The agent
CLIs disable interactive permission checks, so local mode requires
`--allow-unsafe-local`. Run it only on a disposable Chameleon instance. Local
mode provides no process isolation and uses the current user's home directory
and the CLI versions installed on the instance. Docker mode uses the versions
pinned in the Cupola image.

`DockerRuntime` mounts the artifact workspace and a temporary credential directory
in `agent-env:latest`. The agent uses `/home/agent` as its home directory so
dependencies installed during the run remain available to the task oracle. If the artifact uses Docker
(`docker = true`), Cupola starts a Docker daemon for the run in a `docker:dind`
sidecar and mounts its socket at `/var/run/docker.sock`; the agent cannot reach
the host's daemon or files through it. The workspace keeps its absolute host path
in both containers, so the artifact's own bind mounts (`-v $PWD:...`) resolve.
After the agent stops, the images that `docker_image` oracle targets name are
copied to the host's daemon for the oracle, and the sidecar is removed during
cleanup. Tasks that set `host_docker = true` (kind needs privileged containers,
and wali measures Docker itself) get the host Docker socket instead, which needs
`--allow-host-docker` and a disposable Chameleon instance.

Nothing the agent can see names the benchmark or the task: the mounts
(`/run/agent`, `/run/cmd`, `/run/agent-hooks`), the variables `agent.sh` reads
(`AGENT_*`, which the entry script un-exports before the CLI starts), and,
through the host Docker socket, the container (`run-<random>`), snapshot image
(`run-snapshots:<random>`) and oracle check container (`check-<time>`) names.

`run.runtime.timeout_ms` sets the agent time limit. GNU `timeout` sends `TERM`
when the limit expires and `KILL` 30 seconds later. Cupola combines stdout and
stderr, adds a UTC timestamp to each line, and writes the result to
`runner_output.log`.

## Monitors

A monitor records what the agent does during a run into the run's monitor
directory, and never reads another monitor's files. Each one subclasses
`Monitor` (`src/runtime/monitors/base.py`). The task runner chooses the active
monitors from the run's options (`_select_monitors`): command monitoring turns
on the shell monitor (`monitors/cush/monitor.py`, with workdir
snapshots if asked for), then the eBPF file-events monitor
(`monitors/ebpf/monitor.py`, its mode set by `--file-events`), then the
workspace monitor (`monitors/workspace/monitor.py`), which records what the run
left behind: the tracked files, the final workspace and the container's changed
system files. It drives them in that order, one step at a time:

| Step | When | On failure |
| --- | --- | --- |
| `prepare()` | before the container exists; returns an `AgentSetup` (mounts, the agent's shell, tool hook settings) | fails the run |
| `start(runtime)` | once the container exists, before any monitor verifies | fails the run |
| `verify(runtime)` | after every monitor started, before the agent runs | fails the run |
| `stop()` | after the agent exits | never raises; returns the errors that make the run incomplete |
| `capture(runtime)` | once the agent's container is stopped, before it is snapshotted or removed; also after a failed run, which stops the container first | never raises |
| `report(info)` | after `capture`; adds the monitor's summary to `CommandMonitorInfo` | |
| `abort()` | the run failed or was interrupted before `stop()` | recorded as the run's error |

The eBPF and workspace monitors never fail the run: the eBPF monitor records why
in its `FileEventsInfo` status, and a capture that fails leaves its record out.
To add a monitor, subclass `Monitor` and define every step (all are abstract,
so a monitor states what it does at each one, even when that is nothing), add
what it needs in the container to `AgentSetup` (two monitors may not set the
same field), select it in `_select_monitors`, document its record in
[records.md](records.md), and add its summary to `CommandMonitorInfo` in
`report()`.

## Command monitoring

`cupola task monitor` runs the same pipeline and additionally records every
shell the agent starts. It adds these steps:

```text
start the broker on a per-run unix socket   (before the container exists)
  -> mount the socket directory read-only at /run/cmd
  -> swap cush over /bin/bash, real bash kept at /usr/lib/shell-wrapper/bash.real
  -> probe the swapped shell as the agent user
  -> ... agent runs ...
  -> stop the broker   (before the container stops)
```

This is the shell monitor, in `src/runtime/monitors/cush/`: `recorder.py`
runs on the host and starts the broker (`broker.py`), and `shell monitor/` is the
`cush` crate that the agent image builds.

The shell monitor ships in the image but dormant, so `cupola task run` is unaffected
and both commands use the same image. The broker runs on the host: only the
socket directory is exposed to the container, and the trace is never mounted.

Ordering is deliberate. The broker binds before the container starts, so no
shell can reach a socket that is not yet listening. The probe runs as the
unprivileged `agent` user before the agent does, because the shell monitor fails open by
design: without it, a wrong socket mode or a missing mount produces a run that
looks completely normal with an empty trace. The broker is stopped before the
container is, so no command is left in flight against a socket that is going
away.

The shell monitor is not removed before the snapshot is committed. It does not need to
be: with no socket mounted -- which is the situation in the container the
oracle starts from that snapshot -- the shell monitor execs the preserved real shell
and passes output and exit status through untouched.

Monitoring requires `runtime.mode = "docker"`. If the shell monitor cannot be installed
or the probe fails, the run errors out rather than continuing unmonitored.

### What the trace contains

`<task-runs-dir>/<task>/monitor/<run-token>/`:

- `commands.jsonl`: one record per shell invocation, with argv, cwd, exit
  status, duration, and the names (never the values) of environment variables
- `stream/<command-id>/{stdout,stderr}.log`: what each command wrote
- `broker.log`: the broker's own output
- `trace_meta.json`, and `workdir_snapshots.jsonl` with workdir snapshots

[records.md](records.md) documents the fields of each record.

The trace sits beside the run output directories rather than inside one, so
`RunResult.command_monitor` carries the token that links a run to its trace.

### Workdir snapshots

`task monitor --workdir-snapshots` records the workspace itself, as it was
before each of the agent's tool calls:

```text
workspace = btrfs subvolume <btrfs root>/<rand>/<repository>
  -> broker started with --snapshot-subvolume / --snapshot-dir
  -> host asks for snapshot 0 (kind "initial") over the command socket
  -> agent runs; Claude Code's PreToolUse hook (matcher "*") runs
     agent_support/workdir_snapshot_hook.py before every tool call
       -> frame 6 WORKDIR_SNAPSHOT {kind: "tool", tool_use_id, tool_name, session_id,
                                    agent_id, agent_type}  (agent_* only in subagents)
       <- frame 7 WORKDIR_SNAPSHOT_DONE {ok, seq, snapshot, error}
  -> BrokerProcess.stop() sends SIGTERM; the broker takes the final snapshot
     (kind "final"), then exits (status 3 if it failed; SIGKILL after 330s)
```

Workdir snapshots are a feature of the shell monitor: Claude Code's
PreToolUse hook asks the command broker for each snapshot over the command
socket. Each snapshot is therefore tied to the tool call that follows it, and
comparing it with the next one shows that call's side effects, including those
of the commands it ran.

- The snapshot request shares the shell monitor's socket; the broker dispatches each
  connection on its first frame. The hook sends the tool call's metadata only,
  never its input; the broker records the request as it arrives.
- One worker thread takes the snapshots from a queue, so they are serialized
  and numbered in the order taken, while the event loop keeps serving shells.
  Each snapshot is written to `workdir_snapshots.jsonl` in the trace before
  its requester is answered.
- The hook script and its settings are written to `<tmp root>/tool-hooks` and
  mounted read-only at `/run/agent-hooks`, outside the writable support
  directory. The container has no `CAP_SYS_ADMIN`, so the agent cannot remount
  it to edit or remove the hook, even with sudo.
- The hook blocks the tool until its snapshot exists, and fails closed: when
  the broker is unreachable or the snapshot fails, it denies the call and
  returns `continue: false`, which ends the session. The task runner then
  records the failed snapshots as the run's error. If the hook itself cannot
  start, crashes or times out, `onFailure: "block"` in its settings blocks the
  tool call (Claude Code 2.1.295 or later; older versions ignore it and let
  the call run).
- Snapshots use the btrfs ioctls directly (`runtime/btrfs.py`), unprivileged.
- Only calls Claude makes are snapshotted: a `make -j` tool call gets one
  snapshot, not one per shell `make` starts. Processes the agent leaves running
  after it exits can still write after the final snapshot.

### Coverage limits

Read the trace as a record of shell invocations, not of every command:

- **One record per shell, not per command.** `bash -c 'a & b'` is parsed by
  bash itself and appears as a single record. An agent CLI that reuses one
  long-lived shell for a whole session produces correspondingly few records.
- **`/bin/sh` is dash and is not wrapped**, so `sh -c` and most `make` recipe
  lines are invisible.
- **Nested containers are invisible.** A task with
  `artifact_requirements.docker = true` can start its own containers, which
  have neither the shell monitor nor the socket.
- **The agent can defeat it.** It runs with passwordless sudo and could put
  the original bash back itself, or delete the preserved copy -- which would
  leave the snapshot without a working shell. Nothing currently checks for
  this.
- **The broker's file-snapshot probe walks the workspace** before and after
  every command. On a large artifact tree it reports `skipped` after spending
  its budget, so treat its absence as normal.

## Oracle scoring

For Docker runs, Cupola stops the agent container and commits its filesystem changes when `commit_before_oracle = true`. It then passes the committed image and host workspace to the oracle runtime registry. The `task` oracle target starts from the committed image. It does not share the agent process tree. Local targets and targets defined in `task.toml` use the evaluator target registry.

The workspace is a bind mount, so `docker commit` leaves it out of the image. By default (`include_workspace_in_snapshot = true` under `[run.runtime]`), Cupola also copies the host workspace into the committed image at the workspace mount path, before the oracle runs, so the image can be reopened later without the host directory: `docker run --rm -it --entrypoint bash <saved image>`. The oracle still mounts the host workspace over that copy, so what it sees is unchanged. The copy costs one full write of the workspace into Docker's storage. If it fails, or if the image declares a volume at, above or inside the workspace path (Docker would leave those files out), the run keeps the snapshot without the workspace and logs a warning.

If `docker commit` itself fails or times out, Cupola keeps the stopped agent container and prints its ID with the commands to retry the commit and to remove the container afterwards. It also keeps the host workspace, even with `--cleanup-workspace`, because the container does not hold the bind-mounted workspace.

The oracle still runs after the agent exits with a nonzero status or reaches its time limit. The agent result records that status. The oracle scores the evidence in the final workspace.

## Credentials

Cupola creates a temporary support directory for each run outside the artifact
workspace. It copies the selected subscription credential into this directory
with file mode `0600`. Docker runs mount the directory into the agent container
at `/run/agent`.
Cupola deletes the directory after the agent exits and before it saves the
container image. The original credential remains unchanged. The agent can read
the copied credential and can run commands without approval. Use a credential
that you can revoke and a disposable Chameleon instance.

## Outputs

The task output directory includes:

- `runner_output.log`: timestamped harness stdout and stderr
- `run_prompt_<task>.md`: exact prompt
- `result.jsonl`: runtime result
- `oracle_result.json`: four-phase score
- `task_result.json`: combined task result
- `<task>_report.md`: run report

[Log files generated by Cupola](records.md#log-files-generated-by-cupola) describes each of these files and their fields.

For `cupola task monitor`, the command trace is written to
`<task-runs-dir>/<task>/monitor/<run-token>/` instead, outside the run output
directory. `RunResult.command_monitor` records the token and the resolved
path.
