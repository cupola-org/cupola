#!/bin/bash
# Claude Code, authenticated with a Claude subscription OAuth token (see agent.toml).

unset GEMINI_API_KEY
unset CODEX_API_KEY
unset ANTHROPIC_AUTH_TOKEN
unset CLAUDE_CODE_USE_BEDROCK
unset CLAUDE_CODE_USE_VERTEX
unset CLAUDE_CODE_USE_FOUNDRY
export CLAUDE_CONFIG_DIR="$AGENT_STATE_DIR/.claude"

# Clear the API key so the CLI uses the subscription OAuth token
# (CLAUDE_CODE_OAUTH_TOKEN, delivered by the runner from agent.toml [[secrets]]).
export ANTHROPIC_API_KEY=""

# Disable Claude Code background-task functionality
export CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1

# Allow long-running foreground commands
export BASH_DEFAULT_TIMEOUT_MS=3600000
export BASH_MAX_TIMEOUT_MS=36000000

# Limit Bash output returned to Claude (characters)
export BASH_MAX_OUTPUT_LENGTH=16000

# Tools that need a session which outlives the turn or a person watching, which --print mode does
# not have. ScheduleWakeup asks to be woken later, but the CLI exits when the turn ends, so nothing
# wakes the agent and its commands are killed. CronCreate schedules prompts for later in the same
# session, which ends with the turn, and CronDelete and CronList only manage those prompts.
# RemoteTrigger starts scheduled agents in Anthropic's cloud, outside the container and its records.
# PushNotification notifies a user, and no one watches a run.
disallowed_tools="ScheduleWakeup,CronCreate,CronDelete,CronList,RemoteTrigger,PushNotification"

# Hooks the runner installs (workdir snapshots before every tool call), if any.
hook_settings=()
if [ -n "${AGENT_TOOL_HOOK_SETTINGS:-}" ]; then
    hook_settings=(--settings "$AGENT_TOOL_HOOK_SETTINGS")
fi

# Use the effort level selected by the runner
printf '%s' "$PROMPT" | claude --print --verbose --model "$AGENT_MODEL" \
    --output-format stream-json --effort "$AGENT_REASONING_EFFORT" --thinking-display summarized \
    "${hook_settings[@]}" --disallowedTools "$disallowed_tools" --dangerously-skip-permissions
