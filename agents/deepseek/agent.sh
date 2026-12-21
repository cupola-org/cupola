#!/bin/bash
set -euo pipefail

if [[ "$AGENT_MODEL" != deepseek-flash ]]; then
    printf 'Supported DeepSeek model: deepseek-flash\n' >&2
    exit 2
fi
unset OPENAI_API_KEY CODEX_API_KEY ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN
unset DEEPSEEK_BASE_URL DEEPSEEK_SEARCH_BASE_URL
export DSH_HOME="$AGENT_STATE_DIR/.dsh"
export DSH_TELEMETRY_MODE=DISABLED
export DSH_PERMISSION_MODE=danger-full-access

set -- --profile headless --patch "$AGENT_DIR/model.patch.yml"
if [[ -n "${AGENT_TOOL_HOOK_SETTINGS:-}" ]]; then
    plugin=/opt/agents/deepseek/node_modules/@deepseek-ai/dsh-hooks-claude-code/lib/index.js
    [[ -r "$plugin" ]] || { echo "Missing DSH hook plugin; rebuild the agent image" >&2; exit 1; }
    cat > "$AGENT_STATE_DIR/hooks.yml" <<EOF
- insert:
  - name: $plugin
    config:
      configPath: $AGENT_TOOL_HOOK_SETTINGS
EOF
    set -- "$@" --patch "$AGENT_STATE_DIR/hooks.yml"
fi
printf '%s' "$PROMPT" | dsh "$@" --json -
