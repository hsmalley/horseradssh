# Development entry points for the RadSSH repository.
# Prerequisites: uv (https://docs.astral.sh/uv/) and git. Everything else
# is fetched by pre-commit into its own cache.

PRE_COMMIT ?= uvx pre-commit
PYTHON ?= .venv/bin/python
# diff-cover has no `python -m` entry point; console script only
DIFF_COVER ?= .venv/bin/diff-cover
# The branch diffcov measures against; CI passes the merge base instead
DIFF_BASE ?= origin/main

.PHONY: help python setup lint format fix update-hooks quick sweep coverage diffcov docs mutmut release-audit offline binary smoketest clean

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-14s\033[0m %s\n", $$1, $$2}'

python: ## Install the Python version pinned in .python-version
	uv python install

setup: python ## Install the git pre-commit hook (run once per clone)
	$(PRE_COMMIT) install

lint: ## Run every check against the whole tree
	$(PRE_COMMIT) run --all-files

quick: ## Fast inner loop: ruff plus pytest (TESTS=path scopes the run)
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .
	$(PYTHON) -m pytest $(TESTS)

coverage: ## Run the test suite with a branch-aware coverage report
	$(PYTHON) -m pytest --cov --cov-report=term-missing

diffcov: ## Fail if any line changed vs DIFF_BASE (default origin/main) is uncovered
	$(PYTHON) -m pytest --cov --cov-report=xml
	$(DIFF_COVER) coverage.xml --compare-branch=$(DIFF_BASE) --fail-under=100

mutmut: ## Mutation audit (slow); MODULE=<name> scopes the run and report to one module
	# ulimit -c 0: hung mutants die by SIGXCPU (mutmut's hang detection) and
	# would otherwise write a ~80MB core file each
	# MODULE is a radssh module name as the histogram prints it (authmgr,
	# plugins.banner, shell): mutmut filters mutant ids by wildcard. After
	# a test edit, mutmut re-runs every test-affected mutant regardless
	ulimit -c 0 && $(PYTHON) -m mutmut run $(if $(MODULE),'radssh.$(MODULE).*')
	$(PYTHON) -m mutmut results
	$(PYTHON) scripts/mutant_histogram.py $(if $(MODULE),--module $(MODULE))

release-audit: lint ## Pre-release gate on a Linux host with podman: coverage floor, mutation audit, real-SSH sweep, artifact smoke test
	$(PYTHON) -m pytest --cov --cov-report=term-missing --cov-fail-under=80
	$(MAKE) mutmut
	$(PYTHON) benchmarks/star_sweep.py
	$(MAKE) smoketest

docs: ## Serve the docs site locally at http://127.0.0.1:8000
	uv run --group docs mkdocs serve

binary: ## Build dist/horseradssh, a standalone binary that needs no Python at runtime
	uv sync --group release
	uv run --no-sync pyinstaller horseradssh.spec

offline: ## Build an air-gapped pip-install tarball (override with PLAT=, PYVER=)
	PLAT="$(PLAT)" PYVER="$(PYVER)" scripts/offline_bundle.sh

smoketest: ## Build the release artifacts and smoke-test each (wheel, binary, offline)
	uv build
	$(MAKE) binary
	$(MAKE) offline
	scripts/smoketest.sh

sweep: ## Run the *command suite against a live podman fleet (real-SSH evidence)
	$(PYTHON) benchmarks/star_sweep.py

format: ## Apply every formatter and auto-fix to the whole tree
	$(PRE_COMMIT) run trailing-whitespace --all-files
	$(PRE_COMMIT) run end-of-file-fixer --all-files
	$(PRE_COMMIT) run mixed-line-ending --all-files
	$(PRE_COMMIT) run prettier --all-files
	$(PRE_COMMIT) run ruff-check --all-files
	$(PRE_COMMIT) run ruff-format --all-files
	$(PRE_COMMIT) run editorconfig-checker --all-files

fix: format ## Alias for format

update-hooks: ## Bump hook revisions to the newest tags (usually done by Renovate)
	$(PRE_COMMIT) autoupdate

clean: ## Remove generated artifacts (build, coverage, caches, mutants, site)
	# RadSSH session logs (session_*/) are left alone: they are user data,
	# not build output
	rm -rf build dist site mutants horseradssh.egg-info htmlcov
	rm -f .coverage .coverage.* coverage.xml
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf .mypy_cache .pytest_cache .ruff_cache
