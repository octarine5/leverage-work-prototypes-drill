from locust import HttpUser, task, between
import random


class U(HttpUser):
    wait_time = between(0.05, 0.2)

    @task(20)
    def ingest(self):
        self.client.post(
            "/events",
            json={"key": f"k{random.randint(0,99)}", "value": {"v": random.randint(0, 1000)}},
        )

    @task(5)
    def freshness(self):
        self.client.get("/freshness")

    @task(1)
    def compact(self):
        self.client.post("/compact")
