#!/bin/bash
# Installs the Codex CLI into the agent image (run by the Dockerfile).
# codex_non_api uses the same binary.
set -euo pipefail

CODEX_VERSION=0.180.0

npm install -g "@openai/codex@${CODEX_VERSION}"
