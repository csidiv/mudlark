CXX ?= g++
CPPFLAGS += $(shell pkg-config --cflags libarchive libcrypto)
CXXFLAGS ?= -O2
LDLIBS += $(shell pkg-config --libs libarchive libcrypto)

PREFIX ?= $(HOME)/.local

.PHONY: all probe install clean

all: probe

probe: build/mudlark-probe

build/mudlark-probe: native/Probe.cpp
	mkdir -p build
	$(CXX) $(CPPFLAGS) -std=c++20 -Wall -Wextra -Wpedantic -Wconversion $(CXXFLAGS) $< -o $@ $(LDFLAGS) $(LDLIBS)

install: probe
	mkdir -p "$(DESTDIR)$(PREFIX)/bin"
	install -Dm755 build/mudlark-probe "$(DESTDIR)$(PREFIX)/bin/mudlark-probe"

clean:
	rm -f build/mudlark-probe
