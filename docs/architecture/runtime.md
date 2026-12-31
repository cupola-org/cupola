# Runtime

`cupola task run` performs these steps:

```text
clone or copy source
  -> build prompt
  -> create a temporary support directory and copy the agent credential
  -> start local/Docker runtime
  -> run CLI harness under GNU timeout
  -> stop and commit the agent container
  -> run the oracle's four phases
  -> clean runtime credentials and temporary resources
  -> record what the run left on the host Docker daemon, if the task uses it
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
cache, whose path names the benchmark. Cupola therefore sets `origin` to the
task's upstream URL (without any credentials in it), empties the reflogs (each
entry says `clone: from <cache>`), and copies in any objects the cache borrows
through an alternates file. Commits, branches and `origin/*` refs are kept.

With `--cleanup-workspace`, Cupola deletes the run's directory after the run.
An artifact's own containers can leave files owned by root in it, which Cupola
then deletes as root, from a short-lived container of the run's image that
mounts only that directory, or else with `sudo -n`. If both fail, the directory
stays and a warning names it.

## Agent runtime

`LocalRuntime` runs commands directly in the prepared workspace, with no
process isolation, the current user's home directory and the CLI versions
installed on the machine (Docker mode uses the versions that the Cupola image
installs). Its commands, like the oracle's checks on the host, get your
environment without Cupola's own virtual environment (`VIRTUAL_ENV`, the
variables `uv run` sets and the environment's `bin` directory in `PATH`), so
`python3` resolves as it would in your shell. Since the agent CLIs run without
interactive permission checks, local mode requires `--allow-unsafe-local`, and
you should use it only on a disposable Chameleon instance.

`DockerRuntime` starts a container from `agent-env:latest` with the artifact
workspace mounted at `/repo` and the temporary support directory at
`/run/agent`. The agent's home directory is `/home/agent`, so the dependencies
it installs during the run are still there for the task's oracle. The commands
that `uv tool install`, `pip install --user` and `pipx` install go to
`/home/agent/.local/bin`, which the image puts first on `PATH`, so the agent
runs them by name in login and non-login shells. If the
artifact itself uses Docker (`artifact_requirements.docker = true`), Cupola
starts a Docker daemon for the run in a `docker:dind` helper container and
mounts its socket at `/var/run/docker.sock`, so the agent cannot reach the
host's daemon or files through it. The workspace keeps its absolute host path in both
containers, so Docker can resolve the bind mounts that the artifact creates.
The oracle's check container, which starts from the run's saved image, gets the
same socket, so the oracle can check what the agent did with the daemon. The
images that `docker_image` oracle targets name are copied to the host's daemon
for the oracle, and the helper container is removed during cleanup. Only
`eurosys25_wali`, which measures Docker itself, sets `host_docker = true`, and
its runs get the host Docker socket, which needs `--allow-host-docker` and,
again, a disposable Chameleon instance.

Nothing the agent can see names the benchmark or the task, including the mounts
(`/run/agent`, `/run/cmd`, `/run/agent-hooks`), the variables `agent.sh` reads
(`AGENT_*`, which the entry script removes from the environment before the CLI
starts), and, through the host Docker socket, the container (`run-<random>`),
snapshot image (`run-snapshots:<random>`) and oracle check container
(`check-<time>`) names.

The containers that the agent starts and the images that it builds through the
host Docker socket outlive its own container. Cupola therefore lists the host
daemon's containers and images right before the agent starts and again after
the oracle, which may still need them, and records the new ones in
`host_docker_leftovers.json` in the run directory, with their counts in
`result.jsonl` and the report. Cupola's own containers and images, those named
above and the eBPF recorder's container (`trace-<number>`) and image, are left
out, and at the end of the run Cupola prints a warning that names the rest with
the command that removes them. With `--cleanup-host-docker`, Cupola removes
them itself after the oracle, the containers with `docker rm -f` and then the
images with `docker rmi`, and records a removal that fails without failing the
run. It does not remove them by default, since another run on the same daemon
can create containers and images in the same time, and those would be removed
too.

`run.runtime.timeout_ms` sets the agent's time limit, after which GNU `timeout`
sends `TERM` and, 30 seconds later, `KILL`. Cupola writes the agent's stdout and
stderr, combined and with a UTC timestamp on each line, to `runner_output.log`.

## Monitors

A monitor records what the agent does during a run into the run's monitor
directory, and never reads another monitor's files. Each one subclasses
`Monitor` (`src/runtime/monitors/base.py`). The task runner chooses the active
monitors from the run's options (`_select_monitors`). Command monitoring turns
on the shell monitor (`monitors/cush/monitor.py`, with workdir snapshots if
asked for). Then, it turns on the eBPF file-events monitor
(`monitors/ebpf/monitor.py`, its mode set by `--file-events`). Next, it turns on
the workspace monitor (`monitors/workspace/monitor.py`), which records what the
run left behind (the tracked files, the final workspace and the container's
changed system files). The task runner drives them in that order, one step at a
time.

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

`cupola task monitor` (or `cupola task run --trajectory-audit`) runs the same
steps as `cupola task run` and also records every shell the agent starts, which
adds these steps:

```text
start the broker on a per-run unix socket   (before the container exists)
  -> mount the socket directory read-only at /run/cmd
  -> swap cush over /bin/bash, real bash kept at /usr/lib/shell-wrapper/bash.real
  -> probe the swapped shell as the agent user
  -> ... agent runs ...
  -> stop the broker   (before the container stops)
```

These steps belong to the shell monitor in `src/runtime/monitors/cush/`, where
`recorder.py` runs on the host and starts the broker (`broker.py`), and `bin/`
is the `cush` crate that the agent image builds. cush is in the image for every
run but replaces `/bin/bash` only when a run monitors commands, so monitored and
unmonitored runs use the same image. The broker runs on the host, and the container sees only
its socket directory, never the trace.

The order of these steps matters. The broker binds its socket before the
container starts, so no shell can reach a socket that is not yet listening. The
probe runs as the unprivileged `agent` user before the agent does, because cush
fails open: without the probe, a wrong socket mode or a missing mount would give
a run that looks normal but has an empty trace. The broker stops before the
container does, so no command is left in flight against a socket that is going
away.

cush stays in place when the snapshot is committed, which does no harm. With no
socket mounted (as in the container that the oracle starts from that snapshot),
it execs the preserved real shell and passes its output and exit status through
unchanged.

cush passes the command's output to the agent through pipes of its own, so it
can record that output, and it returns as soon as the real shell exits, as bash
would. A job that the command leaves running, as in `make && nohup ./run.sh &`,
inherits those pipes and can hold them open long after the shell has exited, so
cush reads them for only 200 ms more, records what it read and names the streams
still held in the record's `held_open`. A detached process then forwards what
the job writes later to the agent, so the job never writes into a closed pipe.

Command monitoring requires `runtime.mode = "docker"`, and if cush cannot be
installed or the probe fails, the run stops with an error.

### What the trace contains

The trace is in `<task-runs-dir>/<task>/monitor/<run-token>/`, beside the
run's output directory, which is why `RunResult.command_monitor` holds the
token that links a run to its trace. The shell monitor writes the following
files.

- `commands.jsonl`: one record per shell invocation, with argv, cwd, exit
  status, duration, and the names (never the values) of environment variables
- `stream/<command-id>/{stdout,stderr}.log`: what each command wrote
- `broker.log`: the broker's own output
- `trace_meta.json`, and `workdir_snapshots.jsonl` with workdir snapshots

The eBPF and workspace monitors write their records (e.g.,
`file_events.raw.tsv` and `final.diff`) to the same directory, and
[records.md](records.md) documents the fields of each record.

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
socket. Each snapshot therefore is tied to the tool call that follows it, and
comparing it with the next one shows that call's side effects, including those
of the commands it ran.

- The snapshot request shares the command socket with cush, and the broker
  tells the two kinds of connection apart by their first frame. The hook sends
  only the tool call's metadata, never its input, and the broker records each
  request as it arrives.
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
- Only tool calls get snapshots, so a `make -j` tool call gets one snapshot
  however many shells `make` starts, and processes that the agent leaves
  running after it exits can still write after the final snapshot.

### Coverage limits

The trace has one record per shell invocation, so it can miss commands. For
example, `bash -c 'a & b'` gets parsed by bash itself and appears as a single
record. Likewise, an agent CLI that reuses one long-lived shell for a whole
session produces correspondingly few records. `/bin/sh` is dash and is not
wrapped, so `sh -c` and most `make` recipe lines do not appear in
`commands.jsonl`. Neither do commands in nested containers, since a task with
`artifact_requirements.docker = true` can start its own containers, which have
neither cush nor the socket.

Output that a background job writes more than 200 ms after its shell exits
reaches the agent but not the trace, and `held_open` in the record says which
streams it could have arrived on. The process that forwards it is a second
`cush`, which an outer shell monitor that is a subreaper can list among its
orphans.

The agent can also defeat the monitor, as it runs with passwordless sudo and
could put the original bash back itself or delete the preserved copy (which
would leave the snapshot without a working shell). Nothing checks for this yet.
Finally, the broker's probe that snapshots files lists the workspace after
commands end, off the path of the shells, and credits each shell with the
changes whose ctime falls between its start and end (see
[commands.jsonl](records.md#commandsjsonl)). The time a listing may take grows
with the workspace, and when it runs out, or the workspace holds more than
300,000 untracked files, the tracked files are still compared and only the
untracked part is missing, which is normal on a large artifact tree.

## Oracle scoring

For Docker runs with `commit_before_oracle = true` (the default, under
`[run.runtime]`), Cupola stops the agent's container and commits its filesystem
changes to an image. The oracle's `task` target then starts its checks in a new
container from that image, with the host workspace mounted, so they do not share
the agent's process tree. Meanwhile, a `local` target runs its checks on the
host and a `docker_image` target defined in `task.toml` starts from the image it
names. Before its first check, Cupola inspects that image on the host daemon,
and every check of the target fails when the image does not exist, or when it
was on the daemon before the agent started (by `host_docker_before.json`) and
was last tagged before the run started, since an earlier run left it. A
`docker build -t` during the run tags the image even when every layer comes from
the cache, so it passes. A run recorded without `host_docker_before.json` is
judged by the tag time alone.

The workspace is a bind mount, so `docker commit` leaves it out of the image. By default (`include_workspace_in_snapshot = true` under `[run.runtime]`), Cupola also copies the host workspace into the committed image at the workspace mount path, before the oracle runs, so the image can be reopened later without the host directory: `docker run --rm -it --entrypoint bash <saved image>`. The oracle still mounts the host workspace over that copy, so what it sees is unchanged. The copy costs one full write of the workspace into Docker's storage. If it fails, or if the image declares a volume at, above or inside the workspace path (Docker would leave those files out), the run keeps the snapshot without the workspace and logs a warning.

If `docker commit` itself fails or times out, Cupola keeps the stopped agent container and prints its ID with the commands to retry the commit and to remove the container afterwards. It also keeps the host workspace, even with `--cleanup-workspace`, because the container does not hold the bind-mounted workspace.

The oracle runs even when the agent exits with a nonzero status or reaches its time limit, and scores the evidence in the final workspace. Meanwhile, the agent result records that status, so the task's status is `error`, whatever the score.

## Credentials

For each run, Cupola creates a temporary support directory outside the artifact
workspace and copies the selected subscription credential into it with file mode
`0600`. Docker runs mount the directory into the agent container at
`/run/agent`. Cupola deletes the directory after the agent exits and before it
saves the container image, and leaves the original credential unchanged. Since
the agent can read the copied credential and runs commands without approval, use
a credential that you can revoke, on a disposable Chameleon instance.

## Outputs

The task output directory includes the following files.

- `runner_output.log`: timestamped harness stdout and stderr
- `run_prompt_<task>.md`: exact prompt
- `result.jsonl`: runtime result
- `oracle_result.json`: the score of the four phases
- `task_result.json`: combined task result
- `<task>_report.md`: run report

[Log files generated by Cupola](records.md#log-files-generated-by-cupola) describes each of these files and their fields.

When a run monitors commands, its trace goes to
`<task-runs-dir>/<task>/monitor/<run-token>/` instead, outside the run's
output directory, and `RunResult.command_monitor` records the token
(`run_token`) and the resolved path (`trace_path`).
