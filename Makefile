.PHONY: test test-gateway test-ourcents test-thread test-brain

test: test-gateway test-ourcents test-thread test-brain
	@echo "All tests passed"

test-gateway:
	cd services/gateway && .venv/bin/python -m pytest tests/ -q

test-ourcents:
	cd services/ourcents && .venv/bin/python -m pytest tests/ -q --asyncio-mode=auto

test-thread:
	cd services/thread && .venv/bin/python -m pytest tests/ -q

test-brain:
	cd services/brain && [ ! -d tests ] || .venv/bin/python -m pytest tests/ -q
