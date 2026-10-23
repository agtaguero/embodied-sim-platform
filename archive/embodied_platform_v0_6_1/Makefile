.PHONY: test generate mock proto-official
export PYTHONPATH := src
CONTRACTS_DIR := $(abspath ../../contracts)

generate:
	python tools/build_proto.py
	python tools/build_proto.py --name policy
	python tools/export_contracts.py
	python tools/export_portable_examples.py
	python tools/export_generator_examples.py

test:
	python -m pytest -q --junitxml=validation/junit.xml

mock:
	python -m embodied_mock.run

# Requires grpcio-tools installed in the contract-tooling venv (not all engine venvs).
proto-official:
	mkdir -p build/protoc
	python -m grpc_tools.protoc -I $(CONTRACTS_DIR) --python_out=build/protoc --grpc_python_out=build/protoc --descriptor_set_out=build/protoc/simulation.desc $(CONTRACTS_DIR)/simulation.proto $(CONTRACTS_DIR)/policy.proto

policy-demo:
	python tools/demo_remote_policy.py
