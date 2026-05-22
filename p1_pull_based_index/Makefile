SHELL := /bin/bash
.DEFAULT_GOAL := help

SERVICE ?= p1-pull-based-index
IMAGE   ?= p1-pull-based-index:local
HOST    ?= http://localhost:8000

.PHONY: help install dev test bench bench-kafka kafka-up kafka-down up down logs build smoke load sim k8s-up k8s-down dash clean

help:
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

install: ## install runtime deps + dev/test tooling
	python3 -m venv .venv || true
	./.venv/bin/pip install --upgrade pip
	./.venv/bin/pip install -r requirements.txt
	./.venv/bin/pip install fastapi==0.115.0 'uvicorn[standard]==0.30.6' pydantic==2.9.2 \
	    prometheus-client==0.20.0 opentelemetry-api==1.27.0 opentelemetry-sdk==1.27.0 \
	    locust==2.31.5 httpx==0.27.2 pytest==8.3.3

dev: install ## run the FastAPI shim with hot reload (requires Kafka at $$KAFKA_BOOTSTRAP_SERVERS or localhost:9092)
	./.venv/bin/uvicorn kafka_pull_ingestion_demo:app --reload --host 0.0.0.0 --port 8000

test: ## pytest (engine + version-check invariants)
	./.venv/bin/pytest -q

bench: ## in-process push-vs-pull benchmark (no Kafka required)
	./.venv/bin/python pull_vs_push_ingestion_demo.py

kafka-up: ## start local Kafka (KRaft single broker) — uses ./scripts/kafka_start.sh
	./scripts/kafka_start.sh

kafka-down: ## stop local Kafka
	./scripts/kafka_stop.sh

bench-kafka: kafka-up ## real-Kafka benchmark
	./.venv/bin/python kafka_pull_ingestion_demo.py

build: ## docker build the service image
	docker build -t $(IMAGE) .

up: ## docker compose up (service + kafka + prometheus + grafana)
	docker compose up -d --build

down: ## docker compose down
	docker compose down -v

logs: ## tail service logs
	docker compose logs -f service

smoke: ## hit /health to confirm the stack is alive
	@curl -fsS $(HOST)/health && echo " — healthy"

load: ## quick stress test (200 users, 5 minutes)
	cd loadtest && ../.venv/bin/locust -f locustfile.py --headless -u 200 -r 4 -t 5m \
	  --host $(HOST) --html ../stress_report.html --csv ../stress

sim: ## realistic traffic simulator (10 min, diurnal + 5× spikes every 2 min)
	./.venv/bin/python loadtest/traffic_simulator.py --host $(HOST) \
	  --base-qps 100 --peak-qps 500 --cycle 300 --duration 600 \
	  --spike-period 120 --spike-dur 10 \
	  > traffic.jsonl

k8s-up: ## apply to current kubectl context
	kubectl apply -f deploy/k8s/deployment.yaml
	kubectl -n $(SERVICE) rollout status deployment/$(SERVICE)

k8s-down: ## delete from current kubectl context
	kubectl delete -f deploy/k8s/deployment.yaml --ignore-not-found

dash: ## open Grafana and Prometheus
	open http://localhost:3000 http://localhost:9090

clean: ## kill local artifacts
	rm -f stress_report.html stress_stats.csv stress_failures.csv stress_exceptions.csv traffic.jsonl
	docker compose down -v
