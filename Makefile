.PHONY: dev-api dev-web test build-web docker-build docker-run-512m eval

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

eval:
	python -m eval.run_eval
