.PHONY: install lint format check test serve hook docker

install:          ## install package + dev tools (ruff, pytest)
	pip install -e ".[dev]"

lint:             ## run the linter
	ruff check .

format:           ## auto-format the code
	ruff format .

check: lint test  ## lint + tests

test:             ## run the test suite
	pytest -q

serve:            ## run the HTTP server
	python -m context_flow.entrypoints.http_api

hook:             ## install the Stop hook on this host
	python scripts/install_hook.py

docker:           ## build + start the server in Docker
	docker compose up --build
