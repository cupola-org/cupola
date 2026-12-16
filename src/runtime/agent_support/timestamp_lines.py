#!/usr/bin/env python3
# Adapted from PostTrainBench's timestamp_lines.py,
# https://github.com/aisa-group/PostTrainBench/blob/main/src/utils/timestamp_lines.py
"""Adds a UTC timestamp to each line from standard input.

Each output line looks like [2026-04-03T14:05:32Z] <original line>. It records when the agent
harness printed each line.
"""

import sys
from datetime import datetime, timezone

for line in sys.stdin:
	ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
	sys.stdout.write(f"[{ts}] {line}")
	sys.stdout.flush()
