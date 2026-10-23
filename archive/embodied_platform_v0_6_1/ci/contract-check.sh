#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
export PYTHONPATH=src
make generate
if [ -d .git ]; then
  git diff --exit-code -- ../../contracts/ src/embodied_contracts/simulation_pb2.py src/embodied_contracts/policy_pb2.py fixtures/ examples/ docs/http_fields.md
fi
make test
# Production release pipeline MUST additionally run `make proto-official` in
# a pinned compiler environment and the real-system gates G01-G10.
