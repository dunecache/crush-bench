PYTHON ?= python3
UPSTREAM_DIR ?= .src/upstream
FORK_DIR ?= .src/fork
UPSTREAM_BIN ?= build/crush-upstream
FORK_BIN ?= build/crush-fork

.PHONY: test fixtures equivalence components-light components-full \
        app-light app-full report build-apps clone

test:
	$(PYTHON) scripts/test_benchlib.py
	$(PYTHON) -m py_compile scripts/*.py

fixtures:
	$(PYTHON) scripts/gen_fixtures.py

equivalence:
	$(PYTHON) scripts/equivalence.py --out results/history/local-equivalence.json

components-light: equivalence
	$(PYTHON) scripts/run_components.py --profile light --equivalence-result results/history/local-equivalence.json --out results/history/local-components-light.json

components-full: equivalence
	$(PYTHON) scripts/run_components.py --profile full --equivalence-result results/history/local-equivalence.json --out results/history/local-components-full.json

clone:
	$(PYTHON) scripts/update_src.py all

build-apps:
	bash scripts/build_app.sh $(UPSTREAM_DIR) $(UPSTREAM_BIN)
	bash scripts/build_app.sh $(FORK_DIR) $(FORK_BIN)

app-light: build-apps
	$(PYTHON) scripts/run_app_bench.py --upstream-dir $(UPSTREAM_DIR) --fork-dir $(FORK_DIR) \
		--upstream-bin $(UPSTREAM_BIN) --fork-bin $(FORK_BIN) \
		--profile light --out results/history/local-app-light.json

app-full: build-apps
	$(PYTHON) scripts/run_app_bench.py --upstream-dir $(UPSTREAM_DIR) --fork-dir $(FORK_DIR) \
		--upstream-bin $(UPSTREAM_BIN) --fork-bin $(FORK_BIN) \
		--profile full --out results/history/local-app-full.json

report:
	$(PYTHON) scripts/report.py
