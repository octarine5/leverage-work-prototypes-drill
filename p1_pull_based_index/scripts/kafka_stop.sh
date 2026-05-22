#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KAFKA_HOME="$ROOT/kafka_2.13-3.7.0"

if [[ ! -d "$KAFKA_HOME" ]]; then
  echo "Kafka binaries not found at $KAFKA_HOME." >&2
  exit 1
fi

exec "$KAFKA_HOME/bin/kafka-server-stop.sh"
