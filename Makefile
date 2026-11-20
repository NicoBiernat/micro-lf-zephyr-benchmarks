SRCS = $(wildcard src/*.ulf)
ELFS = $(patsubst src/%.ulf, build/%.elf, $(SRCS))

build/%.elf: src/%.ulf
	./run/build.sh -m $^ -b adafruit_feather

.PHONY: test
test: ${ELFS}

.PHONY: clean
clean:
	rm -rf src-gen/
	rm -rf bin/
	rm -rf include/
	rm -rf build/
	rm -rf target/