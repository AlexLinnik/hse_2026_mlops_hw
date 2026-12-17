SHELL := /bin/bash
CONFIG ?= baseline
CONCURRENCY ?= 4

.PHONY: up health seed test eval load down clean reindex-memory install

up:
	CONFIG=$(CONFIG) docker compose up -d --build

health:
	@echo "== app =="; curl -sf http://localhost:8000/health | jq . || echo "app DOWN"
	@echo "== domain-api =="; curl -sf http://localhost:8001/health | jq . || echo "domain-api DOWN"
	@echo "== qdrant =="; curl -sf http://localhost:6333/healthz || echo "qdrant DOWN"; echo
	@echo "== LLM =="; docker compose exec -T app python -m app.health_llm || echo "LLM DOWN"

seed:
	docker compose exec -T app python -m app.seed

test:
	docker compose exec -T app pytest -q tests/

eval:
	docker compose exec -T app python -m eval.run --config $(CONFIG)

load:
	docker compose exec -T app python -m eval.load --config $(CONFIG) --concurrency $(CONCURRENCY)

down:
	docker compose down

clean:
	docker compose down -v
	rm -rf reports/traces/* reports/eval/* reports/load/*

reindex-memory:
	docker compose exec -T app python -m app.memory reindex

install:
	pip install -r app/requirements.txt
