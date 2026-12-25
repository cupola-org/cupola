#!/bin/bash
set -euo pipefail

if [[ "$AGENT_MODEL" != glm-5.4 ]]; then
    printf 'Supported ZCode model: glm-5.4\n' >&2
    exit 2
fi
unset OPENAI_API_KEY CODEX_API_KEY ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN
unset DEEPSEEK_API_KEY ZAI_API_KEY ZHIPU_API_KEY
export ZCODE_DATA_BASE_DIR="$AGENT_STATE_DIR"
export ZCODE_STORAGE_DIR="$AGENT_STATE_DIR/storage"
export ZCODE_SESSION_DB_PATH="$AGENT_STATE_DIR/session.sqlite"
export ZCODE_LOG_DIR="$AGENT_STATE_DIR/logs"
export ZCODE_PERSONAL_PROVIDER_CONFIG_FILE="$AGENT_STATE_DIR/provider.json"
export ZCODE_MODEL_TELEMETRY_ENABLED=false
node "$AGENT_DIR/configure.cjs"
unset ZAI_CODING_PLAN_KEY
if [[ -n "${AGENT_TOOL_HOOK_SETTINGS:-}" ]]; then
    mkdir -p "$HOME/.zcode/cli"
    ln -s "$AGENT_TOOL_HOOK_SETTINGS" "$HOME/.zcode/cli/config.json"
fi

# sudo-created benchmark outputs must remain readable by the oracle.
umask 022
exec zcode --prompt "$PROMPT" --cwd "$PWD" --mode yolo \
    --output-format stream-json --no-color \
    --disallowed-tools 'AskUserQuestion EnterPlanMode ExitPlanMode'
