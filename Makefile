.PHONY: install check test lint eval-rules eval-agent serve worker
install:
	pip install -e ".[dev]"
lint:
	ruff check src tests && ruff format --check src tests && mypy
test:
	pytest -q
check: lint test eval-rules
eval-rules:
	prt eval rules
eval-agent:
	prt eval agent --out agent-eval.md
serve:
	prt serve
worker:
	prt worker
