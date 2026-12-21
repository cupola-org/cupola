# Agent entry point, the same for every agent; agent-specific setup belongs in
# agents/<name>/agent.sh. Runs as the agent user with stdin from /dev/null,
# inside the workspace.

# Credentials declared in agent.toml. They are kept off the `docker exec` command
# line, and the file is removed once loaded.
secrets_file="$AGENT_SUPPORT_DIR/support/secrets.sh"
if [ -f "$secrets_file" ]; then
	. "$secrets_file"
	rm -f "$secrets_file"
fi

PROMPT="$(cat "$AGENT_SUPPORT_DIR/support/prompt.txt")"
export PROMPT

# agent.sh still reads the runner's variables, but the agent CLI and every
# command it starts do not inherit them.
export -n AGENT_SUPPORT_DIR AGENT_DIR AGENT_STATE_DIR AGENT_MODEL AGENT_REASONING_EFFORT AGENT_TOOL_HOOK_SETTINGS

# Sourced, so agent.sh runs in this shell; under command monitoring that is the
# real bash, so the agent's own script is not recorded as one of its commands.
. "$AGENT_DIR/agent.sh"
