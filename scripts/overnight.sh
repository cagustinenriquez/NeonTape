#!/usr/bin/env bash
# Unattended NeonTape run: keeps the computer awake for the length of the run
# and saves the output (including the final report) to data/logs/.
# Usage: scripts/overnight.sh [duration] [extra neontape run options]
#   scripts/overnight.sh            # 8h
#   scripts/overnight.sh 6h --mock
set -euo pipefail

cd "$(dirname "$0")/.."
duration="${1:-8h}"
shift || true

if [[ -z "${OPENROUTER_API_KEY:-}" ]]; then
    echo "OPENROUTER_API_KEY is not set: export it first." >&2
    exit 1
fi

mkdir -p data/logs
log="data/logs/run-$(date +%Y%m%d-%H%M).log"
run=(.venv/bin/neontape run --duration "$duration" "$@")
cmd="set -o pipefail; systemd-inhibit --what=sleep:idle --who=NeonTape --why='paper-trading run' $(printf '%q ' "${run[@]}")2>&1 | tee $log"

if command -v tmux >/dev/null && [[ -z "${TMUX:-}" ]]; then
    # tmux keeps the run alive if the terminal window is closed; reattach with: tmux attach -t neontape
    tmux new-session -s neontape "$cmd; echo; echo 'Run finished. Press Enter to close.'; read"
else
    echo "Running for $duration; log: $log. Keep this terminal open."
    bash -c "$cmd"
fi
