#!/bin/bash
set -euo pipefail

npm install -g @deepseek-ai/dsh@0.3.0-rc.4
npm install --prefix "$AGENT_PREFIX" --no-save @deepseek-ai/dsh-hooks-claude-code@0.3.0-rc.4
