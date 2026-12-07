#!/bin/sh
# End-to-end test suite for mdopen (POSIX sh + pandoc only).
set -eu

REPO=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
MDOPEN="$REPO/bin/mdopen"
FIXTURES="$REPO/test/fixtures"
VERSION=$(cat "$REPO/VERSION")

TMP=$(mktemp -d "${TMPDIR:-/tmp}/mdopen-test.XXXXXX")
TMP=$(CDPATH='' cd -- "$TMP" && pwd)
trap 'rm -rf "$TMP"' EXIT INT TERM

# Stub browser opener so tests verify open behavior without launching a browser
FAKE_BIN="$TMP/fake-bin"
OPEN_LOG="$TMP/opened.log"
OPEN_TMP="$TMP/open-tmp"
mkdir -p "$FAKE_BIN" "$OPEN_TMP"
cat > "$FAKE_BIN/open" <<EOF
#!/bin/sh
printf '%s\n' "\$1" >> "$OPEN_LOG"
EOF
chmod +x "$FAKE_BIN/open"
export PATH="$FAKE_BIN:$PATH"
export TMPDIR="$OPEN_TMP"

pass=0
fail=0

ok() {
  pass=$((pass + 1))
  printf '  PASS  %s\n' "$1"
}

bad() {
  fail=$((fail + 1))
  printf '  FAIL  %s\n' "$1" >&2
}

assert_contains() {
  file=$1; needle=$2; label=$3
  if grep -Fq -- "$needle" "$file"; then
    ok "$label"
  else
    bad "$label (missing: $needle)"
  fi
}

assert_not_contains() {
  file=$1; needle=$2; label=$3
  if grep -Fq -- "$needle" "$file"; then
    bad "$label (unexpected: $needle)"
  else
    ok "$label"
  fi
}

# 1. Version and help
ver_out=$("$MDOPEN" --version)
if [ "$ver_out" = "mdopen $VERSION" ]; then
  ok "--version matches VERSION ($VERSION)"
else
  bad "--version output: got '$ver_out', expected 'mdopen $VERSION'"
fi

if "$MDOPEN" --help >/dev/null 2>&1; then
  ok "--help exits 0"
else
  bad "--help did not exit 0"
fi

# 2. Full render from a different cwd (/tmp) to verify ${.} & --resource-path
out1="$TMP/sample.html"
(cd /tmp && "$MDOPEN" "$FIXTURES/sample.md" "$out1")
assert_contains "$out1" '<html lang="en">' "default lang is en"
assert_contains "$out1" '<title>Sample Technical Report</title>' "first H1 mirrored into <title>"
assert_contains "$out1" '<nav id="TOC"' "TOC sidebar rendered"
assert_contains "$out1" '<div class="table-wrap" tabindex="0">' "tables wrapped in .table-wrap"
assert_contains "$out1" 'class="sourceCode"' "syntax highlighting markup present"
assert_contains "$out1" 'code span.kw' "highlighting CSS embedded"
assert_contains "$out1" 'data:image/png;base64,' "relative image embedded from source dir"
assert_not_contains "$out1" '<link rel="stylesheet"' "CSS is embedded (no external stylesheet link)"
assert_not_contains "$out1" '<header id="title-block-header">' "no duplicate pandoc title block"

# 3. Language and toc-title metadata overrides
out_zh="$TMP/sample-zh.html"
"$MDOPEN" "$FIXTURES/sample.md" -o "$out_zh" -M lang=zh-CN -M toc-title="章节目录"
assert_contains "$out_zh" '<html lang="zh-CN">' "-M lang=zh-CN overrides html lang"
assert_contains "$out_zh" 'data-title="章节目录"' "-M toc-title sets data-title on #TOC"

# 4. --no-toc flag suppresses TOC
out_notoc="$TMP/sample-notoc.html"
"$MDOPEN" --no-toc "$FIXTURES/sample.md" -o "$out_notoc"
assert_not_contains "$out_notoc" '<nav id="TOC"' "--no-toc omits #TOC"

# 5. Document with no headings omits empty TOC
out_noh="$TMP/no-headings.html"
"$MDOPEN" "$FIXTURES/no-headings.md" -o "$out_noh"
assert_not_contains "$out_noh" '<nav id="TOC"' "no-headings doc omits empty #TOC"
assert_contains "$out_noh" '<div class="table-wrap" tabindex="0">' "no-headings doc still wraps tables"

# 6. Default behavior: render to temp dir and open in browser
: > "$OPEN_LOG"
cp "$FIXTURES/no-headings.md" "$TMP/default-open.md"
printed_path=$("$MDOPEN" "$TMP/default-open.md")
opened_path=$(cat "$OPEN_LOG")
if [ -n "$printed_path" ] && [ "$printed_path" = "$opened_path" ] && [ -f "$printed_path" ]; then
  ok "default renders to temp dir, opens it, and prints path"
else
  bad "default open mismatch (printed='$printed_path', opened='$opened_path')"
fi
case "$printed_path" in
  "$OPEN_TMP"/mdopen-default-open.*/default-open.html)
    ok "default temp path uses TMPDIR and stem"
    ;;
  *)
    bad "unexpected default temp path: $printed_path"
    ;;
esac
if [ ! -e "$TMP/default-open.html" ]; then
  ok "default does not write next to source"
else
  bad "default unexpectedly wrote next to source"
fi
assert_contains "$printed_path" '<div class="table-wrap" tabindex="0">' "default temp output contains rendered HTML"

# 6b. Explicit output path does not open unless --open is also given
: > "$OPEN_LOG"
out_quiet="$TMP/quiet.html"
"$MDOPEN" "$FIXTURES/no-headings.md" "$out_quiet"
if [ ! -s "$OPEN_LOG" ] && [ -f "$out_quiet" ]; then
  ok "explicit OUT.html writes file without opening"
else
  bad "explicit OUT.html unexpectedly invoked opener"
fi

: > "$OPEN_LOG"
out_keep_open="$TMP/keep-open.html"
printed_keep=$("$MDOPEN" --open "$FIXTURES/no-headings.md" -o "$out_keep_open")
opened_keep=$(cat "$OPEN_LOG")
if [ "$printed_keep" = "$out_keep_open" ] && [ "$opened_keep" = "$out_keep_open" ] && [ -f "$out_keep_open" ]; then
  ok "--open with -o writes explicit file and opens it"
else
  bad "--open with -o mismatch (printed='$printed_keep', opened='$opened_keep')"
fi

# 6c. --no-open writes next to source without opening (and overrides earlier --open)
: > "$OPEN_LOG"
cp "$FIXTURES/no-headings.md" "$TMP/side-by-side.md"
"$MDOPEN" --open --no-open "$TMP/side-by-side.md"
if [ -f "$TMP/side-by-side.html" ] && [ ! -s "$OPEN_LOG" ]; then
  ok "--no-open writes next to source without opening"
else
  bad "--no-open failed or unexpectedly opened browser"
fi

# 7. Stdin (-): opens by default, or writes to -o file / -o - (stdout)
: > "$OPEN_LOG"
printed_stdin=$(printf '# Stdin Preview\n\nHello.\n' | "$MDOPEN" -)
opened_stdin=$(cat "$OPEN_LOG")
if [ -n "$printed_stdin" ] && [ "$printed_stdin" = "$opened_stdin" ] && [ -f "$printed_stdin" ]; then
  ok "stdin (-) renders to temp dir and opens by default"
else
  bad "stdin (-) default open failed (printed='$printed_stdin', opened='$opened_stdin')"
fi
assert_contains "$printed_stdin" '<title>Stdin Preview</title>' "stdin (-) default temp output rendered"

: > "$OPEN_LOG"
out_stdin="$TMP/stdin.html"
printf '# From Stdin\n\nHello.\n' | "$MDOPEN" - -o "$out_stdin"
assert_contains "$out_stdin" '<title>From Stdin</title>' "stdin (-) renders to -o file"
if [ ! -s "$OPEN_LOG" ]; then
  ok "stdin (-) with -o file does not open"
else
  bad "stdin (-) with -o file unexpectedly opened"
fi

: > "$OPEN_LOG"
out_stdout="$TMP/stdout.html"
printf '# To Stdout\n\nHi.\n' | "$MDOPEN" - -o - > "$out_stdout"
assert_contains "$out_stdout" '<title>To Stdout</title>' "stdin (-) renders to stdout (-o -)"
if [ ! -s "$OPEN_LOG" ]; then
  ok "stdin (-) with -o - does not open"
else
  bad "stdin (-) with -o - unexpectedly opened"
fi

# 8. Symlink invocation on PATH (with spaces in input filename)
mkdir -p "$TMP/bin"
ln -s "$MDOPEN" "$TMP/bin/mdopen"
cp "$FIXTURES/no-headings.md" "$TMP/my doc.md"
: > "$OPEN_LOG"
printed_sym=$(cd /tmp && PATH="$TMP/bin:$PATH" mdopen "$TMP/my doc.md")
opened_sym=$(cat "$OPEN_LOG")
if [ -n "$printed_sym" ] && [ "$printed_sym" = "$opened_sym" ] && [ -f "$printed_sym" ]; then
  ok "symlink on PATH handles spaces in filename (default open)"
else
  bad "symlink on PATH failed for filename with spaces (default open)"
fi
out_sym="$TMP/my doc.html"
(cd /tmp && PATH="$TMP/bin:$PATH" mdopen --no-open "$TMP/my doc.md")
if [ -f "$out_sym" ]; then
  ok "symlink on PATH handles spaces in filename (--no-open)"
else
  bad "symlink on PATH failed for filename with spaces (--no-open)"
fi

# 9. Raw pandoc --defaults invocation from /tmp (no cd into repo)
out_raw="$TMP/raw.html"
(cd /tmp && pandoc "$FIXTURES/sample.md" \
  --defaults="$REPO/share/mdopen/doc.yaml" \
  --resource-path="$FIXTURES" \
  -o "$out_raw")
assert_contains "$out_raw" '<div class="table-wrap" tabindex="0">' "raw pandoc --defaults works from any cwd"

# 10. Error handling
if "$MDOPEN" "$TMP/does-not-exist.md" >/dev/null 2>&1; then
  bad "missing input file should fail"
else
  ok "missing input file exits non-zero"
fi

if printf '# X\n' | "$MDOPEN" --no-open - >/dev/null 2>&1; then
  bad "stdin with --no-open and no -o should fail"
else
  ok "stdin with --no-open and no -o exits non-zero"
fi

if "$MDOPEN" --open "$FIXTURES/no-headings.md" -o - >/dev/null 2>&1; then
  bad "--open combined with -o - should fail"
else
  ok "--open combined with -o - exits non-zero"
fi

if "$MDOPEN" "$FIXTURES/no-headings.md" -o "$TMP/no-such-dir/out.html" >/dev/null 2>&1; then
  bad "non-existent output dir should fail"
else
  ok "non-existent output dir exits non-zero"
fi

# 11. make install + standalone installed invocation + make uninstall
STAGE="$TMP/stage"
make -C "$REPO" install DESTDIR="$STAGE" PREFIX=/usr/local >/dev/null
out_inst="$TMP/installed.html"
(cd /tmp && "$STAGE/usr/local/bin/mdopen" "$FIXTURES/sample.md" -o "$out_inst")
assert_contains "$out_inst" 'data:image/png;base64,' "make install produces working standalone CLI"
inst_ver=$("$STAGE/usr/local/bin/mdopen" --version)
if [ "$inst_ver" = "mdopen $VERSION" ]; then
  ok "installed mdopen reports VERSION ($VERSION)"
else
  bad "installed mdopen --version mismatch: $inst_ver"
fi
make -C "$REPO" uninstall DESTDIR="$STAGE" PREFIX=/usr/local >/dev/null
if [ ! -e "$STAGE/usr/local/bin/mdopen" ] && [ ! -e "$STAGE/usr/local/share/mdopen" ]; then
  ok "make uninstall cleans up bin and share"
else
  bad "make uninstall left files behind"
fi

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
