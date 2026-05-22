"""
Feedback producer for impression and click logging.

Primary sink  : Kafka topic 'recommendation_events'
Fallback sink : JSONL file (artifacts/feedback_events.jsonl)

Downstream consumers join click events against impressions to create
(user, item, label) training records for the next model refresh.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import List

logger = logging.getLogger(__name__)

KAFKA_BOOTSTRAP = os.environ.get("KAFKA_BOOTSTRAP", "localhost:9092")
KAFKA_TOPIC     = os.environ.get("KAFKA_TOPIC", "recommendation_events")
FALLBACK_LOG    = Path(os.environ.get("FEEDBACK_LOG", "artifacts/feedback_events.jsonl"))


class FeedbackProducer:
    def __init__(self):
        self._producer = None
        FALLBACK_LOG.parent.mkdir(parents=True, exist_ok=True)
        self._init_kafka()

    def _init_kafka(self) -> None:
        try:
            from kafka import KafkaProducer  # kafka-python
            self._producer = KafkaProducer(
                bootstrap_servers=KAFKA_BOOTSTRAP,
                value_serializer=lambda v: json.dumps(v).encode(),
                acks=1,
                retries=2,
                request_timeout_ms=2000,
            )
            logger.info("Kafka producer connected to %s", KAFKA_BOOTSTRAP)
        except Exception as exc:
            logger.warning("Kafka unavailable (%s); falling back to file log", exc)

    def log_impression(
        self,
        request_id: str,
        user_id: int,
        item_ids: List[int],
        scores: List[float],
        model: str = "two_tower",
        latency_ms: float = 0.0,
    ) -> None:
        self._send({
            "event_type": "impression",
            "request_id": request_id,
            "user_id":    user_id,
            "item_ids":   item_ids,
            "scores":     scores,
            "model":      model,
            "latency_ms": latency_ms,
            "ts":         int(time.time()),
        })

    def log_click(self, request_id: str, user_id: int, item_id: int) -> None:
        self._send({
            "event_type": "click",
            "request_id": request_id,
            "user_id":    user_id,
            "item_id":    item_id,
            "ts":         int(time.time()),
        })

    def _send(self, event: dict) -> None:
        if self._producer is not None:
            try:
                self._producer.send(KAFKA_TOPIC, value=event)
                return
            except Exception as exc:
                logger.warning("Kafka send failed (%s); writing to file", exc)
        with open(FALLBACK_LOG, "a") as fh:
            fh.write(json.dumps(event) + "\n")
