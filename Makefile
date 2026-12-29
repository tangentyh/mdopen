PREFIX ?= /usr/local
BINDIR ?= $(PREFIX)/bin
DATADIR ?= $(PREFIX)/share/mdopen

VERSION := $(shell cat VERSION)
DIST_NAME := mdopen-$(VERSION)
DIST_DIR := dist
TARBALL := $(DIST_DIR)/$(DIST_NAME).tar.gz

ASSETS := doc.yaml template.html5 doc.lua doc.css watch.py

.PHONY: install uninstall test lint dist clean

install:
	install -d "$(DESTDIR)$(BINDIR)" "$(DESTDIR)$(DATADIR)"
	install -m 755 bin/mdopen "$(DESTDIR)$(BINDIR)/mdopen"
	for f in $(ASSETS); do \
		install -m 644 "share/mdopen/$$f" "$(DESTDIR)$(DATADIR)/$$f"; \
	done
	install -m 644 VERSION "$(DESTDIR)$(DATADIR)/VERSION"

uninstall:
	rm -f "$(DESTDIR)$(BINDIR)/mdopen"
	rm -rf "$(DESTDIR)$(DATADIR)"

test:
	sh test/run.sh

lint:
	shellcheck bin/mdopen test/run.sh
	python3 -B -c "import ast; ast.parse(open('share/mdopen/watch.py', encoding='utf-8').read())"

dist:
	@mkdir -p "$(DIST_DIR)"
	@stage=$$(mktemp -d "$${TMPDIR:-/tmp}/mdopen-dist.XXXXXX"); \
	trap 'rm -rf "$$stage"' EXIT INT TERM; \
	mkdir -p "$$stage/$(DIST_NAME)/bin" "$$stage/$(DIST_NAME)/share/mdopen"; \
	install -m 755 bin/mdopen "$$stage/$(DIST_NAME)/bin/mdopen"; \
	for f in $(ASSETS); do \
		install -m 644 "share/mdopen/$$f" "$$stage/$(DIST_NAME)/share/mdopen/$$f"; \
	done; \
	for f in Makefile VERSION LICENSE README.md; do \
		install -m 644 "$$f" "$$stage/$(DIST_NAME)/$$f"; \
	done; \
	COPYFILE_DISABLE=1 tar czf "$(TARBALL)" -C "$$stage" "$(DIST_NAME)"
	@if command -v sha256sum >/dev/null 2>&1; then \
		(cd "$(DIST_DIR)" && sha256sum "$(DIST_NAME).tar.gz" > "$(DIST_NAME).tar.gz.sha256"); \
	else \
		(cd "$(DIST_DIR)" && shasum -a 256 "$(DIST_NAME).tar.gz" > "$(DIST_NAME).tar.gz.sha256"); \
	fi
	@echo "$(TARBALL)"
	@cat "$(TARBALL).sha256"

clean:
	rm -rf "$(DIST_DIR)"
