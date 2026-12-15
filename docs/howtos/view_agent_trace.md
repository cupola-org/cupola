# Agent Trace Viewer

Cupola can export a completed Codex or Claude Code run as a static website.
The viewer shows the prompt, agent events, tool calls, command output, run
details, and oracle results.

![Cupola agent trace viewer](https://github.com/user-attachments/assets/35b2583d-3df7-4c36-876f-0fe81918009b)

## Export a Run

When `cupola task run` starts, it prints the directory where it will save the
run data. `cupola task monitor` prints the same directory:

```text
Output: /home/cc/.cache/cupola/task-runs/osdi24_kondo/2026-08-06_04-41-59_094599
```

After the task finishes, pass this directory to `cupola trace export`:

```bash
uv run cupola trace export \
  /home/cc/.cache/cupola/task-runs/osdi24_kondo/2026-08-06_04-41-59_094599 \
  --output-dir /tmp/cupola-traces

uv run cupola trace serve /tmp/cupola-traces --port 8766
```

Open `http://127.0.0.1:8766`. Export more run directories to
`/tmp/cupola-traces` to add them to the same site.

## Watch a Run Live

`cupola trace follow` prints a short line per agent event of the newest run
under the task-runs directory as it happens, and moves on to each run started
after it. Pass a run directory to follow that run instead.

`cupola console` shows the same events full screen, in the current terminal:

```text
╭──────────────────────────────────────────────────────────────╮
│ cupola> task monitor osdi24_kondo --agent claude_non_api    │
│          --model claude-opus-5-5                             │
╰──────────────────────────────────────────────────────────────╯
 osdi24_kondo · claude_non_api · running 06:12 · 41 commands · 7 snapshots
 03:24:54 cupola  Output: ~/.cache/cupola/task-runs/osdi24_kondo/...
 03:25:14 shell    cat README.md
 03:31:40 error    exit 1: make verify-all
```

Type any `cupola` command at the prompt and press Enter. The command runs in
the background, so the prompt is free at once, and its output appears in the
timeline as `cupola` lines, between the agent's events. The status line shows
the followed run's task, agent, elapsed time, and, for `task monitor`, the
commands and snapshots recorded so far.

The console also has commands of its own:

| Command | What it does |
|---|---|
| `clear` | scrolls the timeline up out of view, as `clear` does in a terminal, and keeps the old lines to scroll back to |
| `runs` | lists the 20 newest runs of every task, numbered from the newest, with their agent and state |
| `runs <task>` | lists the newest runs of one task |
| `use <n>` | shows run `n` of the last `runs` list in the timeline and the status line |
| `use <run directory>` | shows that run |
| `stop` | interrupts the run the status line shows |
| `exit`, `quit` | quit, as Ctrl-Q does |

After `use`, the timeline shows the chosen run from its start, and the status
line marks it `(chosen)`. `log` with a file name alone looks the file up in the
chosen run, and `log` alone lists the chosen run's files. The choice holds until
you choose another run or a new run starts. Then the console follows the newest
run again.

Keys:

* Enter runs the command; Up and Down walk through earlier commands, which are
  kept in `~/.cache/cupola/console/history`.
* Tab completes a command, an option, a task id, an agent name after
  `--agent`, an option's values, or a path. After `log`, a file name alone is
  also completed from the run in view. When several names fit, Tab lists them.
* Ctrl-C interrupts the newest command still running. With none running, a
  second Ctrl-C quits.
* Ctrl-Q quits. While commands other than runs go on, it asks for a second
  Ctrl-Q, which also interrupts them.

### Runs Keep Going After You Quit

A `task run` or `task monitor` typed in the console keeps going when you quit
the console, and the terminal prints which runs are still going. The run's
output goes on into its run directory, as `console_output.log`. When you open
the console again, it follows the run while it goes on, and shows that output
again.

To stop a run on purpose, do one of these:

* press Ctrl-C while the run is the newest command you started in this console
* type `stop` while the status line shows the run, also in a console opened
  after the run started

Both send the run one interrupt, as Ctrl-C does in a terminal. The run then
stops its agent, removes its container, and ends without a result.
The status line shows `stopping` until it is done. A second Ctrl-C or `stop`
sends nothing more, so the cleanup can finish.

Each run records its process in `run_metadata.json`. A run that has no
`task_result.json` and whose process is gone shows as `ended without a result`,
and neither the console nor `cupola trace follow` waits for it.

## View Traces From a Chameleon Instance

Run the export command above on the Chameleon instance. Then start the viewer
there:

```bash
uv run cupola trace serve /tmp/cupola-traces --port 8766
```

On your local computer, open an SSH tunnel to the Chameleon instance:

```bash
ssh -N -L 8766:127.0.0.1:8766 cc@<floating-ip>
```

Keep this command running. Open `http://127.0.0.1:8766` on your local computer.

## Input Files

If the run contains oracle re-evaluations, the viewer uses the latest
`oracle-evaluations/*/evaluation.json` result as the current score.

The exporter reads these files from the run output directory:

- `runner_output.log`
- `result.jsonl`
- `task_result.json`
- `run_prompt_<task-id>.md`, when present

The runner adds a UTC timestamp to each line in `runner_output.log`. The
exporter uses this timestamp when an agent event has no timestamp.

The exporter removes values from environment variables whose names contain
`KEY`, `TOKEN`, or `SECRET`. Review the exported files before publishing them.

This only removes secret values present in the environment on the computer
running the export. It does not guarantee that credentials from another
computer or an earlier run are removed.

## View Shared Trajectories

The [shared trajectory repository](https://github.com/AEBench/aebench_eval_traj)
stores each run under `<task>/<run-number>/run`. Export that `run` directory:

```bash
git clone https://github.com/AEBench/aebench_eval_traj.git

uv run cupola trace export aebench_eval_traj/asplos24_gaia/3/run \
  --output-dir /tmp/cupola-traces

uv run cupola trace serve /tmp/cupola-traces --port 8766
```

The viewer shows the agent transcript saved by `task monitor`, including its
tool calls and results. The separate `monitor/commands.jsonl` and captured
streams remain in the shared repository; the viewer does not display them.
