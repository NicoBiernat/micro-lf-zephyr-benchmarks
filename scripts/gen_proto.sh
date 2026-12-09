#!/bin/sh
# Regenerates the code of proto/benchmark.proto (the measurement upload) for both sides; the generated files are
# committed, so a build needs neither protoc nor the generators:
#   src/benchmark.pb.{c,h}                    firmware (nanopb of reactor-uc, options in proto/benchmark.options)
#   metrics-collector/internal/pb/benchmark.pb.go  metrics-collector (google.golang.org/protobuf)
# Needs protoc, python3 with the protobuf package (nanopb's generator) and protoc-gen-go in PATH:
#   go install google.golang.org/protobuf/cmd/protoc-gen-go@<version of google.golang.org/protobuf in go.mod>
set -e
cd "$(dirname "$0")/.."
: "${REACTOR_UC_PATH:?set REACTOR_UC_PATH to the reactor-uc checkout (its nanopb generates the C code)}"
python3 "$REACTOR_UC_PATH/external/nanopb/generator/nanopb_generator.py" -I proto -D src \
    -L '#include <nanopb/%s>' proto/benchmark.proto
PATH="$PATH:$(go env GOPATH)/bin" protoc -I proto --go_out=metrics-collector --go_opt=module=metrics-collector \
    proto/benchmark.proto
