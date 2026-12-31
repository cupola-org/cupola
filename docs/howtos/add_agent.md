# Agent harnesses

An agent harness is a directory under `agents/`. Cupola runs the one you select
with `--agent <name>`, and none of its code is specific to one agent.
`cupola agent list` shows the harnesses that Cupola finds and any problem with
their files.

Cupola starts the agent with no way to prompt for user input, writes its output
with timestamps to `runner_output.log`, and stops it with GNU `timeout` when the
task's `run.runtime.timeout_ms` limit expires. The agent CLIs come with Cupola's
runtime image, so the Chameleon instance needs Docker but no agent CLI.

## Available harnesses

| `--agent` | Authentication |
| --- | --- |
| `codex` | `OPENAI_API_KEY` or `CODEX_API_KEY` |
| `claude` | `ANTHROPIC_API_KEY` |
| `codex_non_api` | ChatGPT subscription, from `~/.codex/auth.json` or the file named by `CUPOLA_CODEX_AUTH_FILE` |
| `claude_non_api` | Claude subscription OAuth token, from `CLAUDE_CODE_OAUTH_TOKEN` or the file named by `CUPOLA_CLAUDE_OAUTH_TOKEN_FILE` |
| `deepseek` | `DEEPSEEK_API_KEY`, or the file named by `CUPOLA_DEEPSEEK_API_KEY_FILE` |
| `zcode` | `ZAI_CODING_PLAN_KEY`, or the file named by `CUPOLA_ZAI_CODING_PLAN_KEY_FILE` |
| `noop` | none, since it runs no agent (see [`cupola task noop`](../architecture/oracle.md#10-runs-where-the-agent-does-nothing)) |

API keys and
subscriptions use separate harnesses, so `codex` and `claude` need an API key
while `codex_non_api` and `claude_non_api` need a subscription credential.
Cupola passes the `--model` value on to the agent CLI, so it must name a model
that the account behind the credential can use, e.g., `gpt-5.5` or
`claude-opus-5-5`, the models that Cupola was tested with.

## DeepSeek and GLM

`--agent deepseek --model deepseek-flash` runs DeepSeek through its DSH CLI with
a key for the official DeepSeek API, and `--agent zcode --model glm-5.4`
runs GLM through ZCode with a Z.AI Personal Coding Plan key. Both run with high
reasoning effort and a fresh CLI state for every run, without changing the
artifact's `HOME`. Both also keep their CLI's native JSON log, which the trace
viewer reads like the logs of the other agents. The runtime image installs DSH
0.3.0-rc.4 from npm. It builds ZCode CLI 0.18.4 from a fixed commit of its source on
GitHub. Both use the image's Node.js 24.22.3. Building the image requires
access to GitHub and the npm registry.

## Codex subscription

On your local computer, authenticate with Codex:

```bash
codex login
codex login status
```

Copy the generated auth file to the Chameleon instance:

```bash
scp ~/.codex/auth.json cc@<floating-ip>:~/codex_auth.json
```

On the Chameleon instance, restrict access to the file and select it for the
run:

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

If Codex is installed on the Chameleon instance, you can also run `codex login`
there, since without `CUPOLA_CODEX_AUTH_FILE` Cupola reads
`$CODEX_HOME/auth.json`, or `~/.codex/auth.json` when `CODEX_HOME` is not set.

For each run, Cupola copies the selected auth file into a temporary support
directory outside the artifact workspace, where Codex may update the copy when
it refreshes a token. Cupola deletes the directory after the agent exits, so the
original auth file stays unchanged.

## Claude subscription

On your local computer, generate a long-lived token:

```bash
claude setup-token
```

Save the token that this command prints, and nothing else, in
`~/.config/cupola/claude_oauth_token`, then restrict access to the file and
copy it to the Chameleon instance:

```bash
chmod 600 ~/.config/cupola/claude_oauth_token
scp ~/.config/cupola/claude_oauth_token cc@<floating-ip>:~/claude_oauth_token
```

On the Chameleon instance, restrict access to the token and select it for the
run:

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

Instead of the file, you can also export the token as `CLAUDE_CODE_OAUTH_TOKEN`
on the Chameleon instance, which takes precedence over
`CUPOLA_CLAUDE_OAUTH_TOKEN_FILE`. For each run, Cupola writes the token to a
private file in a temporary support directory outside the artifact workspace,
which the agent's entry script deletes once it has read the token. The original
token file stays unchanged.

## API authentication

Set the provider key on the Chameleon instance and select the matching API
harness:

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

Replace the task IDs with those of the tasks you want to run, as
`cupola task list` prints them. Since the agent CLI can read its credential and
runs commands without approval, use a credential that you can revoke and a
Chameleon instance that you can throw away.

Some `task.toml` files set `[run.artifact_requirements] docker = true` because
the artifact must build or run its own Docker image, and those runs get a
Docker daemon of their own. A task that also sets `host_docker = true` needs
the host's daemon, and only runs of such tasks need `--allow-host-docker`:

```bash
uv run cupola task run eurosys25_wali \
  --agent codex_non_api \
  --model gpt-5.5 \
  --allow-host-docker
```

This option mounts the host Docker socket and gives the agent control of the
Chameleon instance's Docker daemon.

## Adding an agent

Adding an agent needs no change to Cupola, since you only create a directory,
rebuild the runtime image, and run it.

```
agents/<name>/
  agent.sh      required: starts the agent CLI
  agent.toml    what Cupola must provide: credentials, required binaries, ...
  install.sh    installs the CLI into the runtime image
  ...           any other files agent.sh needs (config templates, helpers)
```

The directory name is the `--agent` value, made of lowercase letters, digits,
`_` and `-` (starting with a letter or digit), and `agents/claude/` is the
smallest working example.

### agent.sh

Cupola copies the agent directory into the run, without `agent.toml`,
`install.sh` and Markdown files. It then sources `agent.sh` from a bash entry
script, as the unprivileged `agent` user inside the workspace, with stdin from
`/dev/null`. Whatever it prints becomes `runner_output.log`, and its exit code
is the agent's exit code (0 means success).

| Variable | Value |
| --- | --- |
| `PROMPT` | the complete Cupola prompt |
| `AGENT_MODEL` | the `--model` value |
| `AGENT_REASONING_EFFORT` | `reasoning_effort` from `agent.toml`, if set |
| `AGENT_DIR` | the run's copy of the agent directory, for templates and helpers |
| `AGENT_STATE_DIR` | where the CLI keeps its config, sessions and caches, deleted after the run |
| `AGENT_TOOL_HOOK_SETTINGS` | the tool hook settings file, when `tool_hooks` hooks are installed |
| `HOME` | `/home/agent` in Docker, your own home directory for `mode = "local"` tasks |
| `PATH` | the image's `PATH` in Docker, with `/home/agent/.local/bin` first, your own `PATH` for `mode = "local"` tasks |
| declared secrets | each `[[secrets]]` entry, as an ordinary environment variable |

The `AGENT_*` variables are shell variables, not exported ones: `agent.sh` can
read them, but the CLI and the commands it runs do not inherit them. Pass a
value on explicitly (for example `--model "$AGENT_MODEL"`, or
`export MYCLI_HOME="$AGENT_STATE_DIR/.mycli"`). Secret names may not start with
`AGENT_`, `CUPOLA_` or `AEBENCH_`, nor be `HOME`, `PATH` or `PROMPT`. Agents can
read everything in the run, so nothing copied into it (`agent.sh`, data files)
should name the benchmark.

The script should follow these rules.

- Start the CLI in its non-interactive mode with every permission prompt
  disabled, since the container is the sandbox, and turn off the CLI's own
  sandbox if it has one.
- Turn off the CLI's tools that only work in a session that outlives the
  turn, since the CLI exits when the agent ends its turn and nothing wakes it
  later (`agents/claude/agent.sh` passes `--disallowedTools` for Claude Code's
  `ScheduleWakeup` and `CronCreate`, among others).
- Point the CLI's config directory at `$AGENT_STATE_DIR` (for example
  `CLAUDE_CONFIG_DIR`, `CODEX_HOME`). For `mode = "local"` tasks, `HOME` is your
  real home directory, so this prevents the run reading or changing your own
  CLI configuration.
- Print the CLI's machine-readable output (JSON lines) on stdout, since that
  output is the only record Cupola keeps of what the agent did.
- Turn off telemetry and uploads the CLI does by default.
- Raise the CLI's timeout for each command so that long commands can finish,
  since the prompt tells agents not to set their own timeouts.
- Command monitoring (`cupola task monitor`, `--trajectory-audit`) puts the
  cush shell monitor in place of `/bin/bash` and records each shell that the CLI
  starts, so a CLI that runs one long-lived shell and writes commands to it
  shows up as a single command.

### agent.toml

Every field is optional, and an agent without `agent.toml` gets no credentials.

```toml
description = "My CLI with an API key"   # shown by `cupola agent list`
requires = ["mycli"]                     # checked before the agent starts
version_command = "mycli --version"      # its first line goes into run_metadata.json
reasoning_effort = "high"                # $AGENT_REASONING_EFFORT, recorded with the result
prompt_append = "Extra instructions for this agent only."
trace_format = "claude_code"             # claude_code, codex, ..., raw (default)
tool_hooks = "claude_code"               # agent.sh hands $AGENT_TOOL_HOOK_SETTINGS to the CLI

# A credential read from the host and exported to agent.sh.
[[secrets]]
name = "MYCLI_API_KEY"                   # the variable agent.sh sees
from_env = ["MYCLI_API_KEY", "OTHER_NAME"]  # host variables, first non-empty wins (default: [name])
from_file_env = "MYCLI_KEY_FILE"         # or a host variable naming a file holding it
hint = "set MYCLI_API_KEY"               # shown when it is missing

# A host file copied into $AGENT_STATE_DIR before the run (mode 600).
[[files]]
target = ".mycli/auth.json"
sources = ["${MYCLI_AUTH_FILE}", "~/.mycli/auth.json"]  # first one whose variables are set
hint = "run `mycli login`"
```

A missing secret or file stops the run before anything starts. Secrets reach the
agent through a private file in the support directory, which keeps them off the
`docker exec` command line.

`agent.toml` cannot change the container: privileges, mounts, network access
and the shell are the same for every agent, and the task decides whether the
host Docker socket or GPUs are available. Copy files with `[[files]]` instead of
mounting them.

### install.sh

The `Dockerfile` runs every `agents/*/install.sh` as root while it builds the
runtime image, with `AGENT_PREFIX=/opt/agents/<name>`, and the script should
install an exact version of the CLI. When the CLI brings its own runtime,
install it into the prefix and link the binary into `/usr/local/bin`, so the
tools that artifacts see (Node.js, Python) stay unchanged. Several agents can
share one CLI, in which case only one of them needs the install script
(`claude_non_api` uses the CLI that `claude`'s script installs).

Rebuild the image after adding or changing an `install.sh`, while changes to
`agent.sh` or `agent.toml` need no rebuild:

```bash
docker build -t agent-env:latest .
```

### Trace viewer

`cupola trace export` reads `runner_output.log` according to `trace_format`,
which is `claude_code` or `codex` when the CLI prints the same JSON events as
Claude Code (`--output-format stream-json`) or Codex (`exec --json`), while for
`raw` (the default) the viewer shows the plain log. `TraceFormat` in
`src/runtime/agents.py` lists the other formats that the viewer reads.

### Checking an agent

```bash
uv run cupola agent list                 # finds the agent and validates agent.toml
uv run pytest tests/unit/test_agents.py   # runs the checks every agent gets
```

Then run a short task with `--agent <name>` and look at `runner_output.log`
and `cupola trace export`.

### Agents outside this repository

Your project's own agents go in an `agents/` directory next to its
`cupola.toml`, and each agent name may appear only once across that directory
and this repository's `agents/`. This repository's `Dockerfile` does not run
their `install.sh`, so build an image on top of `agent-env:latest` that runs it,
and tag that image `agent-env:latest`.
