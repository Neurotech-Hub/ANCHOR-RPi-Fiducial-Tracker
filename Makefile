PY := .venv/bin/python
PIP := .venv/bin/pip

.PHONY: venv install test run run-synthetic benchmark clean

venv:
	python3 -m venv .venv
	$(PIP) install --upgrade pip

install:
	$(PIP) install -e ".[dev]"

test:
	$(PY) -m pytest

run:
	$(PY) -m headtrack.main --config config/default.yaml

run-synthetic:
	HEADTRACK_CAMERA_SOURCE=synthetic $(PY) -m headtrack.main --config config/default.yaml

benchmark:
	$(PY) scripts/benchmark_tracking.py

clean:
	rm -rf .pytest_cache build dist *.egg-info src/*.egg-info
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
