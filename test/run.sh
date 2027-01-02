#!/bin/sh
# End-to-end test suite for mdopen (POSIX sh + pandoc only).
set -eu

REPO=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
MDOPEN="$REPO/bin/mdopen"
FIXTURES="$REPO/test/fixtures"
VERSION=$(cat "$REPO/VERSION")

TMP=$(mktemp -d "${TMPDIR:-/tmp}/mdopen-test.XXXXXX")
TMP=$(CDPATH='' cd -- "$TMP" && pwd)
export MDOPEN_RUNTIME_DIR="$TMP/runtime"
cleanup() {
  "$MDOPEN" --stop >/dev/null 2>&1 || true
  rm -rf "$TMP"
}
trap cleanup EXIT INT TERM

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

if printf '# X\n' | "$MDOPEN" -w - >/dev/null 2>&1; then
  bad "--watch with stdin (-) should fail"
else
  ok "--watch with stdin (-) exits non-zero"
fi

if "$MDOPEN" -w "$FIXTURES/no-headings.md" -o "$TMP/watch-out.html" >/dev/null 2>&1; then
  bad "--watch with -o should fail"
else
  ok "--watch with -o exits non-zero"
fi

if "$MDOPEN" -w "$FIXTURES/no-headings.md" "$TMP/watch-out.html" >/dev/null 2>&1; then
  bad "--watch with positional OUT.html should fail"
else
  ok "--watch with positional OUT.html exits non-zero"
fi

if "$MDOPEN" --stop "$FIXTURES/no-headings.md" >/dev/null 2>&1; then
  bad "--stop with input file should fail"
else
  ok "--stop with input file exits non-zero"
fi

if "$MDOPEN" --start "$FIXTURES/no-headings.md" >/dev/null 2>&1; then
  bad "--start with input file should fail"
else
  ok "--start with input file exits non-zero"
fi

if "$MDOPEN" -s --stop >/dev/null 2>&1; then
  bad "-s combined with --stop should fail"
else
  ok "-s combined with --stop exits non-zero"
fi

# 10b. Watch mode: shared server, hot reload, asset refresh, ETag, and --stop
if command -v python3 >/dev/null 2>&1; then
  WATCH_DIR="$TMP/watch-docs"
  mkdir -p "$WATCH_DIR"
  cp "$FIXTURES/sample.md" "$WATCH_DIR/doc1.md"
  cp "$FIXTURES/pixel.png" "$WATCH_DIR/pixel.png"
  cp "$FIXTURES/no-headings.md" "$WATCH_DIR/doc2.md"

  : > "$OPEN_LOG"
  url1=$("$MDOPEN" -w "$WATCH_DIR/doc1.md")
  opened1=$(cat "$OPEN_LOG")
  if [ -n "$url1" ] && [ "$url1" = "$opened1" ]; then
    ok "--watch opens URL and prints it"
  else
    bad "--watch open mismatch (printed='$url1', opened='$opened1')"
  fi

  : > "$OPEN_LOG"
  url2=$("$MDOPEN" -w --no-open "$WATCH_DIR/doc2.md")
  if [ -n "$url2" ] && [ ! -s "$OPEN_LOG" ]; then
    ok "--watch --no-open prints URL without opening browser"
  else
    bad "--watch --no-open failed (url='$url2', log='$(cat "$OPEN_LOG")')"
  fi

  origin1=${url1%%/doc/*}
  origin2=${url2%%/doc/*}
  if [ "$origin1" = "$origin2" ] && [ "$url1" != "$url2" ]; then
    ok "multiple mdopen -w invocations reuse one server with distinct doc URLs"
  else
    bad "server reuse check failed (url1='$url1', url2='$url2')"
  fi

  url1_again=$("$MDOPEN" -w --no-open "$WATCH_DIR/doc1.md")
  if [ "$url1_again" = "$url1" ]; then
    ok "re-watching same file with same options reuses doc URL"
  else
    bad "expected same URL on re-watch (got '$url1_again', expected '$url1')"
  fi

  url1_zh=$("$MDOPEN" -w --no-open "$WATCH_DIR/doc1.md" -M lang=zh-CN)
  if [ "$url1_zh" != "$url1" ]; then
    ok "different pandoc options get a distinct watched doc URL"
  else
    bad "different pandoc options unexpectedly reused same doc URL"
  fi

  # End-to-end HTTP, SSE hot reload, no-op save skipping, atomic save, asset reload
  if python3 - "$url1" "$url1_zh" "$WATCH_DIR/doc1.md" "$WATCH_DIR/pixel.png" "$MDOPEN_RUNTIME_DIR/server.json" <<'PY'
import json, os, sys, threading, time, urllib.error, urllib.request

url1, url1_zh, doc1_path, img_path, state_file = sys.argv[1:6]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def fetch(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with opener.open(req, timeout=5) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()

with open(state_file, "r", encoding="utf-8") as f:
    st = json.load(f)
auth = {"Authorization": "Bearer " + st["token"]}

# 1. Initial page HTML, CSS, ETag, local image, traversal block, lang override
code, hdrs, body = fetch(url1)
assert code == 200, f"page status {code}"
text = body.decode("utf-8")
assert 'id="mdopen-watch"' in text, "missing watch script"
assert 'visibilitychange' in text and 'mdopen-status' in text, "missing reconnect/status UI"
assert 'serverGen' in text, "missing serverGen in watch script"
assert 'href="/_mdopen/doc.css"' in text, "missing rewritten CSS link"
assert '<div class="table-wrap" tabindex="0">' in text, "missing table-wrap"

code_zh, _, body_zh = fetch(url1_zh)
assert code_zh == 200 and '<html lang="zh-CN">' in body_zh.decode("utf-8"), "lang override failed"

origin = url1.split("/doc/")[0]
code_css, hdrs_css, css_body = fetch(origin + "/_mdopen/doc.css")
assert code_css == 200 and b"#TOC" in css_body, "CSS serve failed"
etag_css = hdrs_css.get("ETag")
assert etag_css, "missing CSS ETag"
code_304, _, _ = fetch(origin + "/_mdopen/doc.css", {"If-None-Match": etag_css})
assert code_304 == 304, f"expected 304 for CSS, got {code_304}"

code_img, hdrs_img, img_body = fetch(url1 + "pixel.png")
assert code_img == 200 and img_body.startswith(b"\x89PNG"), "image serve failed"
code_img_304, _, _ = fetch(url1 + "pixel.png", {"If-None-Match": hdrs_img["ETag"]})
assert code_img_304 == 304, f"expected 304 for image, got {code_img_304}"

code_trav, _, _ = fetch(url1 + "../server.json")
assert code_trav == 404, f"path traversal should be 404, got {code_trav}"

# 2. Check render count is still 1 after re-registration (cache hit) and default idle timeout
_, _, st_body = fetch(origin + "/api/status", auth)
status_info = json.loads(st_body.decode("utf-8"))
assert status_info["idle_timeout"] == 300.0, f"unexpected default idle_timeout: {status_info['idle_timeout']}"
assert status_info.get("gen"), "missing server gen in status"
doc1_id = url1.rstrip("/").split("/")[-1]
doc_stat = [d for d in status_info["docs"] if d["id"] == doc1_id][0]
assert doc_stat["renders"] == 1, f"expected 1 render (cached), got {doc_stat['renders']}"

# 3. Connect SSE listener in background thread
events = []
ev_cond = threading.Condition()
stop_sse = threading.Event()

def listen_sse():
    req = urllib.request.Request(url1 + "_events")
    with opener.open(req, timeout=10) as resp:
        ev_name = None
        for raw_line in resp:
            if stop_sse.is_set():
                break
            line = raw_line.decode("utf-8").rstrip("\r\n")
            if line.startswith("event: "):
                ev_name = line[7:]
            elif line.startswith("data: "):
                payload = json.loads(line[6:])
                with ev_cond:
                    events.append((ev_name, payload))
                    ev_cond.notify_all()

def wait_for(pred, timeout=5.0):
    deadline = time.monotonic() + timeout
    with ev_cond:
        while time.monotonic() < deadline:
            for item in events:
                if pred(item):
                    return item
            ev_cond.wait(timeout=0.1)
    raise AssertionError(f"timed out waiting for SSE event; got {events}")

sse_thread = threading.Thread(target=listen_sse, daemon=True)
sse_thread.start()

wait_for(lambda e: e[0] == "reload" and e[1].get("version") == 1)

# 4. No-op touch (mtime changes, content identical) must NOT trigger pandoc re-render
os.utime(doc1_path, None)
time.sleep(0.45)
_, _, st_body2 = fetch(origin + "/api/status", auth)
doc_stat2 = [d for d in json.loads(st_body2)["docs"] if d["id"] == doc1_id][0]
assert doc_stat2["renders"] == 1, f"no-op touch caused unnecessary render: {doc_stat2['renders']}"

# 5. Atomic save (write tmp + replace, like vim) triggers SSE reload v2
with open(doc1_path, "r", encoding="utf-8") as f:
    orig = f.read()
tmp_doc = doc1_path + ".tmp"
with open(tmp_doc, "w", encoding="utf-8") as f:
    f.write(orig + "\n\n## Live Reloaded Section\n\nHot update works.\n")
os.replace(tmp_doc, doc1_path)

wait_for(lambda e: e[0] == "reload" and e[1].get("version") == 2)
code_raw, _, raw_body = fetch(url1 + "?raw=1&v=2")
assert code_raw == 200
raw_text = raw_body.decode("utf-8")
assert "Live Reloaded Section" in raw_text, "updated content missing in raw HTML"
assert 'id="mdopen-watch"' not in raw_text, "raw=1 should not include watch script"

# 6. Modifying referenced local image triggers asset event WITHOUT re-running pandoc
with open(img_path, "ab") as f:
    f.write(b"\x00")
wait_for(lambda e: e[0] == "asset" and "pixel.png" in e[1].get("assets", []))
_, _, st_body3 = fetch(origin + "/api/status", auth)
doc_stat3 = [d for d in json.loads(st_body3)["docs"] if d["id"] == doc1_id][0]
assert doc_stat3["renders"] == 2, f"asset change should not invoke pandoc: {doc_stat3['renders']}"

stop_sse.set()
PY
  then
    ok "watch server serves HTML/CSS/images, caches, hot-reloads via SSE, and skips no-op saves"
  else
    bad "watch server end-to-end HTTP/SSE verification failed"
  fi

  # --stop shuts down shared server cleanly
  "$MDOPEN" --stop
  if [ ! -e "$MDOPEN_RUNTIME_DIR/server.json" ]; then
    ok "--stop shuts down shared watch server and cleans state"
  else
    bad "--stop left server.json behind"
  fi

  # Concurrent cold-start race: 3 simultaneous invocations must share one server
  if python3 - "$MDOPEN" "$WATCH_DIR/doc1.md" "$WATCH_DIR/doc2.md" "$FIXTURES/sample.md" <<'PY'
import subprocess, sys
mdopen, f1, f2, f3 = sys.argv[1:5]
procs = [
    subprocess.Popen([mdopen, "-w", "--no-open", f], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for f in (f1, f2, f3)
]
urls = []
try:
    for p in procs:
        out, err = p.communicate(timeout=15)
        assert p.returncode == 0, f"failed: {err}"
        urls.append(out.strip())
finally:
    for p in procs:
        if p.poll() is None:
            p.kill()
            p.wait()
origins = {u.split("/doc/")[0] for u in urls}
assert len(origins) == 1, f"expected 1 shared server, got {origins}"
assert len(set(urls)) == 3, f"expected 3 distinct doc URLs, got {urls}"
PY
  then
    ok "concurrent cold-start invocations share a single watch server"
  else
    bad "concurrent cold-start invocations failed to share one server"
  fi
  "$MDOPEN" --stop

  # Auto-shutdown after MDOPEN_WATCH_IDLE elapses with no open tabs
  MDOPEN_WATCH_IDLE=1.0 "$MDOPEN" -w --no-open "$WATCH_DIR/doc2.md" >/dev/null
  if [ -f "$MDOPEN_RUNTIME_DIR/server.json" ]; then
    ok "watch server starts with custom MDOPEN_WATCH_IDLE"
  else
    bad "watch server did not create server.json"
  fi
  if python3 - "$MDOPEN_RUNTIME_DIR/server.json" <<'PY'
import os, sys, time
state = sys.argv[1]
deadline = time.monotonic() + 8.0
while time.monotonic() < deadline:
    if not os.path.exists(state):
        sys.exit(0)
    time.sleep(0.1)
sys.exit(1)
PY
  then
    ok "watch server auto-exits cleanly after idle timeout"
  else
    bad "watch server did not auto-exit after idle timeout"
  fi

  # Durable URLs across server restart, lazy restore, port collision fallback,
  # MDOPEN_WATCH_IDLE=0 (disabled), and sleep/wake jump reset
  if python3 -B - "$MDOPEN" "$REPO/share/mdopen/watch.py" "$WATCH_DIR/doc1.md" "$WATCH_DIR/doc2.md" "$MDOPEN_RUNTIME_DIR" <<'PY'
import importlib.util, json, os, socket, subprocess, sys, threading, time, urllib.request

mdopen, watch_py, doc1_path, doc2_path, runtime_dir = sys.argv[1:6]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def fetch(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    with opener.open(req, timeout=5) as r:
        return r.status, dict(r.headers), r.read()

def pick_free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p

# 1. Durable port + doc_id + lazy restore across --stop and restart
port = pick_free_port()
env = dict(os.environ, MDOPEN_WATCH_PORT=str(port), MDOPEN_WATCH_IDLE="0")
url1_before = subprocess.check_output([mdopen, "-w", "--no-open", doc1_path], env=env, text=True).strip()
assert url1_before.startswith(f"http://127.0.0.1:{port}/doc/"), f"expected preferred port {port}, got {url1_before}"

with open(os.path.join(runtime_dir, "server.json"), "r", encoding="utf-8") as f:
    st1 = json.load(f)
_, _, sb1 = fetch(f"http://127.0.0.1:{port}/api/status", {"Authorization": "Bearer " + st1["token"]})
status1 = json.loads(sb1.decode("utf-8"))
assert status1["idle_timeout"] == 0.0, f"MDOPEN_WATCH_IDLE=0 should disable idle exit, got {status1['idle_timeout']}"
gen1 = status1["gen"]

# Verify server stays alive with MDOPEN_WATCH_IDLE=0
time.sleep(0.4)
assert os.path.exists(os.path.join(runtime_dir, "server.json")), "MDOPEN_WATCH_IDLE=0 exited unexpectedly"

# Stop server and modify doc1 while server is down
subprocess.check_call([mdopen, "--stop"], env=env)
assert not os.path.exists(os.path.join(runtime_dir, "server.json"))
assert os.path.exists(os.path.join(runtime_dir, "secret")), "persistent doc secret missing"
assert os.path.exists(os.path.join(runtime_dir, "registry.json")), "persistent registry.json missing"

with open(doc1_path, "a", encoding="utf-8") as f:
    f.write("\n\n## Edited While Stopped\n\nRecovered lazily after restart.\n")

# Restart server without a file arg via -s / --start
origin_started = subprocess.check_output([mdopen, "-s"], env=env, text=True).strip()
assert origin_started == f"http://127.0.0.1:{port}/", f"-s did not reuse port {port}: {origin_started}"
origin_started2 = subprocess.check_output([mdopen, "--start"], env=env, text=True).strip()
assert origin_started2 == origin_started, f"--start did not reuse running server: {origin_started2}"

with open(os.path.join(runtime_dir, "server.json"), "r", encoding="utf-8") as f:
    st2 = json.load(f)
auth2 = {"Authorization": "Bearer " + st2["token"]}
_, _, sb2 = fetch(f"http://127.0.0.1:{port}/api/status", auth2)
status2 = json.loads(sb2.decode("utf-8"))
gen2 = status2["gen"]
assert gen2 != gen1, "restarted server should have a new generation id"

doc1_id = url1_before.rstrip("/").split("/")[-1]
restored = [d for d in status2["docs"] if d["id"] == doc1_id]
assert len(restored) == 1, f"doc1 not restored from registry: {status2['docs']}"
assert restored[0]["renders"] == 0, f"restored doc should be lazy (0 renders), got {restored[0]['renders']}"

# Old tab SSE reconnect directly triggers lazy render & pushes new gen
events = []
req = urllib.request.Request(url1_before + "_events")
with opener.open(req, timeout=5) as resp:
    ev_name = None
    for raw_line in resp:
        line = raw_line.decode("utf-8").rstrip("\r\n")
        if line.startswith("event: "):
            ev_name = line[7:]
        elif line.startswith("data: "):
            events.append((ev_name, json.loads(line[6:])))
            break
assert events and events[0][0] == "reload", f"expected reload event on restored SSE, got {events}"
assert events[0][1]["gen"] == gen2 and events[0][1]["version"] == 1, f"unexpected SSE payload: {events[0]}"

# Old tab URL serves the updated content edited while server was stopped
code, _, body = fetch(url1_before)
assert code == 200 and b"Edited While Stopped" in body, "restored doc missing edits made while stopped"

# Re-registering doc1 returns the exact same URL
url1_re = subprocess.check_output([mdopen, "-w", "--no-open", doc1_path], env=env, text=True).strip()
assert url1_re == url1_before, f"expected durable URL {url1_before}, got {url1_re}"

subprocess.check_call([mdopen, "--stop"], env=env)

# 2. Port collision falls back cleanly to an ephemeral port
blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
blocker.bind(("127.0.0.1", 0))
blocker.listen(1)
busy_port = blocker.getsockname()[1]
try:
    env_busy = dict(os.environ, MDOPEN_WATCH_PORT=str(busy_port))
    url_fb = subprocess.check_output([mdopen, "-w", "--no-open", doc2_path], env=env_busy, text=True).strip()
    fb_port = int(url_fb.split(":")[2].split("/")[0])
    assert fb_port != busy_port and fb_port > 0, f"expected ephemeral fallback, got {url_fb}"
finally:
    subprocess.check_call([mdopen, "--stop"], env=os.environ)
    blocker.close()

# 3. Sleep/wake wall-clock jump resets idle timer instead of expiring immediately
spec = importlib.util.spec_from_file_location("mdopen_watch", watch_py)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.threading = threading

assert mod.parse_idle_timeout(None) == mod.DEFAULT_IDLE_TIMEOUT == 300.0
assert mod.parse_idle_timeout("0") == 0.0
assert mod.parse_idle_timeout("never") == 0.0
assert mod.parse_idle_timeout("12.5") == 12.5

# Simulate a 3600s wall-clock sleep jump while idle_timeout=0.3s
fake_wall = [1000.0]
orig_time = mod.time.time
mod.time.time = lambda: fake_wall[0]
try:
    s = mod.ServerState(
        data_dir=os.path.dirname(watch_py),
        state_dir=runtime_dir,
        persist_dir=runtime_dir,
        token="t",
        doc_secret="s" * 32,
        idle_timeout=0.35,
        version="test",
    )
    t = threading.Thread(target=s.watcher_loop, daemon=True)
    t.start()
    time.sleep(0.2)
    # Simulate laptop waking after 1 hour: last_active_time should reset
    fake_wall[0] += 3600.0
    time.sleep(0.2)
    assert not s.stop_event.is_set(), "server should stay alive across sleep/wake jump"
    s.request_shutdown()
    t.join(timeout=2.0)
finally:
    mod.time.time = orig_time
PY
  then
    ok "durable URLs, lazy restore, port fallback, MDOPEN_WATCH_IDLE=0, and sleep/wake reset work"
  else
    bad "durable URL / sleep-wake verification failed"
  fi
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
if [ -f "$STAGE/usr/local/share/mdopen/watch.py" ]; then
  ok "make install installs watch.py"
else
  bad "make install did not install watch.py"
fi
make -C "$REPO" uninstall DESTDIR="$STAGE" PREFIX=/usr/local >/dev/null
if [ ! -e "$STAGE/usr/local/bin/mdopen" ] && [ ! -e "$STAGE/usr/local/share/mdopen" ]; then
  ok "make uninstall cleans up bin and share"
else
  bad "make uninstall left files behind"
fi

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
