#!/bin/bash
# Codex CLI, authenticated with a ChatGPT subscription (see agent.toml).
unset ANTHROPIC_API_KEY
unset GEMINI_API_KEY

# Clear API keys so the CLI uses ChatGPT subscription authentication.
export CODEX_API_KEY=""
export OPENAI_API_KEY=""
# The runner copied the subscription auth.json here (agent.toml [[files]]).
export CODEX_HOME="$AGENT_STATE_DIR/.codex"

# Select ChatGPT authentication.
if ! grep -q "forced_login_method" "$CODEX_HOME/config.toml" 2>/dev/null; then
	printf '\nforced_login_method = "chatgpt"\n' >> "$CODEX_HOME/config.toml"
fi

printf '%s' "$PROMPT" | codex exec --json --web-search live \
    --effort "$AGENT_REASONING_EFFORT" --reasoning-summary detailed \
    --skip-git-repo-check --yolo --model "$AGENT_MODEL"
