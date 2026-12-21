.PHONY: dev-api dev-web test build-web docker-build docker-run-512m smoke eval

dev-api:
	uvicorn twoface.api:app --reload --port 8000

dev-web:
	cd web && npm install && npm run dev

test:
	pytest -q

build-web:
	cd web && npm ci && npm run build

docker-build:
	docker build -t twoface .

docker-run-512m:
	docker run --memory=512m -p 8000:8000 twoface

smoke:  # the deploy checks against a running server: make smoke URL=https://...
	python scripts/smoke.py $(or $(URL),http://localhost:8000) --burst

eval:  # the numbers in the README; plain run_eval would score only the test split
	python -m eval.run_eval --split all --ablation
