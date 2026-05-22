"""Locust load profile for the RAMEN-style push platform shim.

Mirrors Wave-3 perf pass: 20 concurrent users, 15:10:2 push/ack/status
weighting against the FastAPI shim at /push, /ack/{mid}, /status.
"""
from locust import HttpUser, task, between
import random


class U(HttpUser):
    wait_time = between(0.05, 0.2)

    def on_start(self):
        self.last_mid = None

    @task(15)
    def push(self):
        r = self.client.post(
            "/push",
            json={"user_id": f"u{random.randint(0, 100)}",
                  "payload": {"type": "ride", "data": random.random()}},
        )
        if r.status_code == 200:
            self.last_mid = r.json()["msg_id"]

    @task(10)
    def ack(self):
        if self.last_mid:
            self.client.post(f"/ack/{self.last_mid}")

    @task(2)
    def status(self):
        self.client.get("/status")
