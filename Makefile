# Common tasks. `make check` is what CI runs.
PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)

.PHONY: help test lint gate check demo seed record

help:
	@echo "make test    unit tests with the mock driver"
	@echo "make lint    ruff"
	@echo "make gate    privacy gate + English-only scan"
	@echo "make check   test + lint + gate (what CI runs)"
	@echo "make demo    play the demo story in a fresh office"
	@echo "make seed    open the finished demo office"
	@echo "make record  re-record every video and screenshot in assets/"

test:
	YMIR_DRIVER=mock $(PYTHON) -m unittest discover -s ymir/tests -t .

lint:
	$(PYTHON) -m ruff check .

gate:
	$(PYTHON) scripts/privacy_gate.py
	$(PYTHON) scripts/danish_scan.py

check: test lint gate

demo:
	$(PYTHON) -m ymir demo

seed:
	$(PYTHON) -m ymir demo --seed

record:
	$(PYTHON) scripts/record_demo.py
