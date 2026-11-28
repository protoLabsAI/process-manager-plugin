# Declared board gate (gate=auto discovers `make gate`). Runs exactly the check commands of
# .github/workflows/ci.yml, in the same order — keep the two in step
# (tests/test_project_config.py enforces it). Install tools with `make dev` first.
.PHONY: gate dev

dev:
	pip install -r requirements-dev.txt

gate:
	ruff check . && ruff format --check .
	pytest -q
	node --test tests/js/*.test.mjs
