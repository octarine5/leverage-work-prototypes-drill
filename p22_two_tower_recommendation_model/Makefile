SHELL := /bin/bash
.DEFAULT_GOAL := help

SERVICE ?= p22-two-tower-recsys
IMAGE   ?= p22-two-tower-recsys:local
HOST    ?= http://localhost:8080

.PHONY: help install dev test up down logs build smoke load sim k8s-up k8s-down dash clean train

help:
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

install: ## install runtime + dev deps
	pip install -r requirements.txt
	pip install locust httpx pytest prometheus-client opentelemetry-api opentelemetry-sdk

dev: install ## run the gateway locally with hot reload
	uvicorn gateway.api:app --reload --host 0.0.0.0 --port 8080

test: ## unit tests
	pytest -q

build: ## docker build
	docker build -t $(IMAGE) .

up: ## docker compose up — full stack (redis, kafka, triton, two-tower, dlrm, gateway, nginx, prom)
	docker compose up -d --build

down: ## docker compose down (and remove volumes)
	docker compose down -v

logs: ## tail gateway logs
	docker compose logs -f gateway

smoke: ## hit gateway /health
	@curl -fsS $(HOST)/health && echo " — healthy"

load: ## quick stress test (200 users, 5 minutes) — pass/fail on SLOs
	cd loadtest && locust -f locustfile.py --headless -u 200 -r 4 -t 5m \
	  --host $(HOST) --html ../stress_report.html --csv ../stress

sim: ## realistic traffic simulator (10 min, diurnal, Zipf user mix)
	python loadtest/traffic_simulator.py --host $(HOST) \
	  --base-qps 200 --peak-qps 2000 --cycle 600 --duration 600 \
	  > traffic.jsonl

train: ## offline: generate data, train both towers, build Faiss index
	bash run_two_tower.sh
	bash run_dlrm.sh

k8s-up: ## apply Kubernetes manifests
	kubectl apply -f deploy/k8s/deployment.yaml
	kubectl -n $(SERVICE) rollout status deployment/gateway
	kubectl -n $(SERVICE) rollout status deployment/two-tower
	kubectl -n $(SERVICE) rollout status deployment/dlrm

k8s-down: ## delete Kubernetes manifests
	kubectl delete -f deploy/k8s/deployment.yaml --ignore-not-found

dash: ## open Grafana and Prometheus
	open http://localhost:3000 http://localhost:9090

clean: ## kill local artifacts and tear down stack
	rm -f stress_report.html stress_stats.csv stress_failures.csv stress_exceptions.csv traffic.jsonl
	docker compose down -v
