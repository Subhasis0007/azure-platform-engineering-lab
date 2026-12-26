PYTHON ?= python3
.PHONY: test demo all
test:
	$(PYTHON) -m unittest discover -s tests -v
demo:
	$(PYTHON) -m titan.demo
all: test demo

.PHONY: kind-up kind-demo kind-monitoring kind-status
kind-up:
	bash scripts/kind-up.sh
kind-demo:
	$(PYTHON) scripts/kind-demo.py
kind-monitoring:
	kubectl --context kind-titan-release apply -f deploy/monitoring/prometheus.yaml
kind-status:
	kubectl --context kind-titan-release -n titan-release get pods,services

.PHONY: alert-up alert-demo
alert-up: kind-up
	bash scripts/alert-up.sh
alert-demo:
	$(PYTHON) scripts/alert-drill.py
