#!/usr/bin/env bash
# 三层共振日报入口：实际逻辑在 resonance_digest.py（只读生产库 -> 飞书）。
set -uo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "${DIR}/resonance_digest.py" "$@"
