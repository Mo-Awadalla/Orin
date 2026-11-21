.PHONY: test-backend lint-backend lint-frontend build-frontend docker-check docker-build verify

PYTHON ?= python3

test-backend:
	python -m pytest tests

lint-backend:
	$(PYTHON) scripts/lint_lifecycle.py

lint-frontend:
	npm --prefix frontend run lint

build-frontend:
	npm --prefix frontend run build

docker-check:
	docker compose config

docker-build:
	docker build .

verify: lint-backend test-backend lint-frontend build-frontend docker-check
