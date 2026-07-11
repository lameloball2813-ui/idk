#!/usr/bin/env bash
# Start the EthStream client on macOS.
#
# Usage: ./start_client.sh <PC_IP> [port]
set -euo pipefail

HOST="${1:-}"
PORT="${2:-9000}"

if [[ -z "$HOST" ]]; then
  echo "Usage: $0 <PC_IP> [port]"
  echo "  Find the PC's IP by running scripts/pc_ip.bat on Windows."
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "$SCRIPT_DIR/../mac_client/client.py" --host "$HOST" --port "$PORT"
