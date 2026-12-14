PYTHON_SYSTEM ?= /usr/bin/python3
PYTHON ?= python3
TESTS = PYTHONPATH=src:tests

.PHONY: help test test-system test-all build install uninstall clean check

help:
	@echo "make test        run the suite on $(PYTHON)"
	@echo "make test-system run the suite on $(PYTHON_SYSTEM) (the 3.9 floor)"
	@echo "make test-all    run it on both -- do this before committing"
	@echo "make build       build dist/purgeable.pyz"
	@echo "make install     build and install to ~/.local/bin"
	@echo "make check       test-all, then smoke-test the built artifact"

test:
	$(TESTS) $(PYTHON) -m unittest discover -s tests -t tests

# The real compatibility floor. A 3.10+ syntax slip must fail here, not in a
# user's first run on a stock Mac.
test-system:
	$(TESTS) $(PYTHON_SYSTEM) -m unittest discover -s tests -t tests

test-all: test-system test

build:
	@mkdir -p dist build
	@rm -rf build/app
	@mkdir -p build/app
	@cp -R src/purgeable build/app/purgeable
	@find build/app -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true
	@printf 'import sys\nfrom purgeable.cli import main\nsys.exit(main())\n' > build/app/__main__.py
	$(PYTHON_SYSTEM) -m zipapp build/app -o dist/purgeable.pyz -p "/usr/bin/env python3"
	@chmod +x dist/purgeable.pyz
	@echo "built dist/purgeable.pyz"

# A built artifact that was never executed is not a verified artifact.
check: test-all build
	@./dist/purgeable.pyz --version
	@./dist/purgeable.pyz doctor >/dev/null && echo "doctor ok"
	@./dist/purgeable.pyz --help >/dev/null && echo "help ok"
	@echo "all checks passed"

install:
	bash install.sh

uninstall:
	bash uninstall.sh

clean:
	rm -rf build dist
	find . -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true
