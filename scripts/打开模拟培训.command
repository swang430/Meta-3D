#!/bin/bash
set -eu
cd "$(dirname "$0")/.."
exec api-service/.venv/bin/python scripts/start_training.py --open
