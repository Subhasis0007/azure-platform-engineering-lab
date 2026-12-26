PYTHON ?= python3
.PHONY: test demo all
test:
	$(PYTHON) -m unittest discover -s tests -v
demo:
	$(PYTHON) -m titan.demo
all: test demo
