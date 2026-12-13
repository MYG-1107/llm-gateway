.PHONY: install test lint run

install:
	python -m pip install -e ".[dev]"

test:
	python -m pytest

lint:
	python -m ruff check .

run:
	uvicorn app.main:app --reload
