#!/usr/bin/env bash
# The tests. They use their own empty data folder and never touch data/.
set -e
cd "$(dirname "$0")"
python3 -m pytest tests -q -rf "$@"
