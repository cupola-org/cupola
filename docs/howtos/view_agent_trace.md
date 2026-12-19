# Agent trace viewer

Cupola can export a finished run of any built-in harness (Claude Code, Codex,
DSH or ZCode) as a static website that shows the prompt, the agent's events and
tool calls, command output, run details and the oracle's results.

![Cupola agent trace viewer](https://github.com/user-attachments/assets/35b2583d-3df7-4c36-876f-0fe81918009b)

## Redact files before sharing

Create a separate copy of completed run and monitor files for sharing. Cupola
keeps these directories separately. To apply the same redactions to both,
assemble the files you intend to share under a common private directory with
`run/` and `monitor/` subdirectories. For monitor directories containing a
workspace archive or `final.diff`, select the UTF-8 trace files such as
`commands.jsonl`, `file_events.raw.tsv`, and any captured stream logs.

```bash
uv run cupola trace redact /path/to/private-trial --output-dir /path/to/shared-trial
uv run cupola trace export /path/to/shared-trial/run --output-dir /tmp/cupola-traces
```

You can also redact a run or monitor directory on its own. The command reads
the selected tree, leaves the original files intact, and requires a new
output directory outside the input tree. It accepts supported UTF-8 trace
files and rejects symlinks, special files, unreadable files, unsupported file
types, NUL bytes, and duplicate JSON keys before publishing the copy.

The command discovers credentials in saved environment output, JSON, common
provider token formats, authorization headers, and PEM private keys. It also
uses credential values from the current environment. A value discovered in
one file is redacted across the entire copy, including captured stdout and
stderr. For additional values, supply a private UTF-8 file with one value per
line.

```bash
uv run cupola trace redact /path/to/private-trial --output-dir /path/to/shared-trial \
  --secret-file /path/to/private-secret-values.txt
```

Review the copy before publication. Automatic detection covers supported
credential patterns. Check filenames and any other sensitive data separately.

## Export a run

When `cupola task run` or `cupola task monitor` starts, it prints the directory
where it saves the run:

```text
Output: /home/cc/.cache/cupola/task-runs/osdi24_kondo/2026-08-06_04-41-59_094599
```

After the task finishes, pass this directory to `cupola trace export`, and serve
the website it writes with `cupola trace serve`:

```bash
uv run cupola trace export \
  /home/cc/.cache/cupola/task-runs/osdi24_kondo/2026-08-06_04-41-59_094599 \
  --output-dir /tmp/cupola-traces

uv run cupola trace serve /tmp/cupola-traces --port 8766
```

Then open `http://127.0.0.1:8766` in a browser, and export more run directories
into `/tmp/cupola-traces` to add them to the same site.

## Watch a run live

`cupola trace follow` prints a short line for each agent event as it happens,
for the newest run that has not ended. Then, it follows each run started after
it. If you pass it a run directory, it follows only that run until it ends.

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

The console also has commands of its own.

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
you choose another run or a new run starts, and then the console follows the
newest run again.

The console responds to the following keys.

* Enter runs the command, and Up and Down walk through earlier commands, which
  are kept in `~/.cache/cupola/console/history`.
* Tab completes a command, an option, a task id, an agent name after
  `--agent`, an option's values, or a path (after `log`, also a file name alone,
  from the run in view), and lists the names when several fit.
* Ctrl-C interrupts the newest command still running, while with none running,
  a second Ctrl-C quits.
* Ctrl-Q quits, but while commands other than runs go on, it asks for a second
  Ctrl-Q, which also interrupts them.

### Runs keep going after you quit

A `task run` or `task monitor` typed in the console keeps going when you quit
the console, and the terminal prints which runs are still going. The run's
output goes on into its run directory, as `console_output.log`. When you open
the console again, it follows the run while it goes on, and shows that output
again.

You can stop a run on purpose in two ways.

* press Ctrl-C while the run is the newest command you started in this console
* type `stop` while the status line shows the run, also in a console opened
  after the run started

Both send the run one interrupt, as Ctrl-C does in a terminal. The run then
stops its agent, removes its container and ends without a result, while the
status line shows `stopping`. A second Ctrl-C or `stop` sends nothing more, so
the cleanup can finish.

Each run records its process in `run_metadata.json`, so a run that has no
`task_result.json` and whose process is gone shows as `ended without a result`.
Neither the console nor `cupola trace follow` waits for such a run.

## View traces from a Chameleon instance

To view the runs of a Chameleon instance, run the export command above on the
instance and start the viewer there:

```bash
uv run cupola trace serve /tmp/cupola-traces --port 8766
```

On your local computer, open an SSH tunnel to the instance and, while it runs,
open `http://127.0.0.1:8766` in your browser:

```bash
ssh -N -L 8766:127.0.0.1:8766 cc@<floating-ip>
```

## Input files

The exporter reads the following files from the run directory.

- `runner_output.log`
- `result.jsonl`
- `task_result.json`
- `run_prompt_<task-id>.md`, when present

The runner adds a UTC timestamp to each line of `runner_output.log`, which the
exporter uses for agent events that have no timestamp of their own.

The score the viewer shows is the run's own oracle result, or the newest
`oracle-evaluations/*/evaluation.json` if the run directory has any, so a
rescore with `cupola task oracle --run`, which writes
`oracle_rescore_<UTC time>.json`, does not change it.

The exporter replaces the value of every environment variable whose name
contains `KEY`, `TOKEN` or `SECRET` with `[REDACTED:<name>]`, but it only knows
the values in the environment of the computer that runs the export, so
credentials from another computer or an earlier run may remain in the website.
Review the exported files before you publish them.

## View shared trajectories

The [shared trajectory repository](https://github.com/AEBench/aebench_eval_traj)
stores each run under `<task>/<run-number>/run`. Export that `run` directory:

```bash
git clone https://github.com/AEBench/aebench_eval_traj.git

uv run cupola trace export aebench_eval_traj/asplos24_gaia/3/run \
  --output-dir /tmp/cupola-traces

uv run cupola trace serve /tmp/cupola-traces --port 8766
```

The viewer shows the agent transcript saved by `task monitor`, with its tool
calls and results, but not the shell monitor's `monitor/commands.jsonl` or the
captured output streams, which you can read in the shared repository itself.
