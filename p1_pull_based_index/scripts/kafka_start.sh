#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KAFKA_HOME="$ROOT/kafka_2.13-3.7.0"
CONFIG="$KAFKA_HOME/config/kraft/server.properties"
LOG_DIR="/tmp/kraft-combined-logs"
export JMX_PORT=""
export KAFKA_JMX_OPTS=" "

if [[ ! -d "$KAFKA_HOME" ]]; then
  echo "Kafka binaries not found at $KAFKA_HOME. Download kafka_2.13-3.7.0.tgz to the repo root." >&2
  exit 1
fi

if [[ ! -f "$LOG_DIR/meta.properties" ]]; then
  CLUSTER_ID="$("$KAFKA_HOME/bin/kafka-storage.sh" random-uuid)"
  echo "Formatting storage at $LOG_DIR with cluster id $CLUSTER_ID"
  "$KAFKA_HOME/bin/kafka-storage.sh" format -t "$CLUSTER_ID" -c "$CONFIG"
fi

exec "$KAFKA_HOME/bin/kafka-server-start.sh" "$CONFIG"
