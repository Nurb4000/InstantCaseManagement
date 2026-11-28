PYTHON ?= .venv/bin/python
FLASK ?= $(PYTHON) -m flask

.PHONY: setup test cov migrate seed check

setup:
	python3 -m venv .venv
	$(PYTHON) -m pip install -r requirements-dev.txt

test:
	$(PYTHON) -m pytest -q

cov:
	$(PYTHON) -m pytest -q --cov=app --cov-report=term-missing

migrate:
	$(FLASK) --app run db upgrade

seed:
	$(FLASK) --app run seed

check: migrate seed test
