PYTHON ?= .venv/bin/python
SYSTEM_PYTHON ?= python3
CONFIG ?= configs/pipeline.yaml
INPUTS ?=
SERVE_ARGS ?=
BASELINE ?=
CANDIDATE ?=
DIFF_ARGS ?=

.PHONY: setup test test-contract lint format serve diff discover analyze analyze-public-data force-analyze download-visual-slam download-nvblox clean-derived

setup:
	$(SYSTEM_PYTHON) -m venv .venv
	$(PYTHON) -m pip install --upgrade pip
	$(PYTHON) -m pip install -e ".[dev,demo]"

test:
	$(PYTHON) -m pytest --cov=ros_telemetry_analytics --cov-report=term-missing --cov-fail-under=80

test-contract:
	npm --prefix demo/web run test:contract

lint:
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .

format:
	$(PYTHON) -m ruff check --fix .
	$(PYTHON) -m ruff format .

serve:
	$(PYTHON) -m ros_telemetry_analytics serve $(INPUTS) $(SERVE_ARGS)

diff:
	$(PYTHON) -m ros_telemetry_analytics diff --baseline $(BASELINE) --candidate $(CANDIDATE) $(DIFF_ARGS)

discover:
	$(PYTHON) -m ros_telemetry_analytics discover --config $(CONFIG)

analyze:
	$(PYTHON) -m ros_telemetry_analytics analyze --config $(CONFIG)

analyze-public-data:
	$(PYTHON) -m ros_telemetry_analytics analyze --config configs/public_test_pipeline.yaml

force-analyze:
	$(PYTHON) -m ros_telemetry_analytics analyze --config $(CONFIG) --force

download-visual-slam:
	$(PYTHON) -m ros_telemetry_analytics download --asset visual_slam

download-nvblox:
	$(PYTHON) -m ros_telemetry_analytics download --asset nvblox

clean-derived:
	$(PYTHON) -c 'import shutil; from pathlib import Path; shutil.rmtree(Path("data/bronze/bags"), ignore_errors=True)'
