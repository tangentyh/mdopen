#!/usr/bin/env python3
"""Shared local HTTP + SSE hot-reload server for `mdopen --watch`.

Multiple `mdopen -w` invocations reuse a single lightweight background server
process per user. Only documents with active browser tabs (SSE connections)
are watched; once all tabs close and the idle timeout elapses, the server
exits cleanly on its own.

Requires Python 3.8+ (stdlib only) and pandoc >= 3.0.
"""

import argparse
import errno
import fcntl
import hashlib
import http.client
import json
import os
import secrets
import signal
import subprocess
import sys
import time

POLL_INTERVAL = 0.15            # seconds between stat() polls for active docs
DEBOUNCE_DELAY = 0.08           # seconds to coalesce rapid editor writes
KEEPALIVE_INTERVAL = 15.0       # seconds between SSE keepalive comments
INITIAL_WATCH_GRACE = 30.0      # seconds to watch a newly registered doc before tab connects
DEFAULT_IDLE_TIMEOUT = 300.0    # 5 minutes; set MDOPEN_WATCH_IDLE=0 to disable
SLEEP_JUMP_THRESHOLD = 30.0     # wall/monotonic jump indicating system sleep/wake
DEFAULT_PORT_BASE = 18400       # deterministic per-user preferred port base
DEFAULT_PORT_SPAN = 1000
MAX_REGISTRY_DOCS = 200
STARTUP_TIMEOUT = 10.0
PANDOC_TIMEOUT = 30.0

IMG_SRC_RE = None

CLIENT_SCRIPT = r"""<script id="mdopen-watch">
(() => {
  const docBase = __DOC_BASE__;
  let version = __VERSION__;
  let serverGen = __SERVER_GEN__;
  let inFlight = false;
  let pendingTarget = null;
  let es = null;
  let connected = false;
  let unloading = false;
  let statusDismissed = false;
  let retryTimer = null;
  let badgeTimer = null;
  let retryDelay = 2000;
  let hiddenAt = 0;

  function showError(msg) {
    let el = document.getElementById('mdopen-error');
    if (!el) {
      el = document.createElement('div');
      el.id = 'mdopen-error';
      el.setAttribute('role', 'alert');
      el.style.cssText = [
        'position:fixed', 'top:12px', 'right:12px', 'z-index:9999',
        'max-width:460px', 'padding:10px 14px', 'border-radius:8px',
        'background:#b3261e', 'color:#fff',
        'font:13px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace',
        'white-space:pre-wrap', 'box-shadow:0 4px 16px rgba(0,0,0,.28)'
      ].join(';');
      document.body.appendChild(el);
    }
    el.textContent = 'mdopen render error:\n' + msg;
  }

  function clearError() {
    const el = document.getElementById('mdopen-error');
    if (el) el.remove();
  }

  function showDisconnected() {
    if (statusDismissed || unloading) return;
    if (document.getElementById('mdopen-status')) return;
    const el = document.createElement('div');
    el.id = 'mdopen-status';
    el.setAttribute('role', 'status');
    el.setAttribute('aria-live', 'polite');
    el.style.cssText = [
      'position:fixed', 'bottom:14px', 'right:14px', 'z-index:9998',
      'display:flex', 'align-items:center', 'gap:8px',
      'padding:6px 10px 6px 12px', 'border-radius:999px',
      'background:rgba(28,28,30,.92)', 'color:#f2f2f7',
      'border:1px solid rgba(255,255,255,.14)',
      'font:12px/1.3 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif',
      'box-shadow:0 4px 14px rgba(0,0,0,.24)'
    ].join(';');

    const dot = document.createElement('span');
    dot.style.cssText = 'width:7px;height:7px;border-radius:50%;background:#f59e0b;flex:none';
    const label = document.createElement('span');
    label.textContent = 'Live reload paused';

    const retryBtn = document.createElement('button');
    retryBtn.type = 'button';
    retryBtn.textContent = 'Retry';
    retryBtn.style.cssText = [
      'background:rgba(255,255,255,.14)', 'color:#fff', 'border:0',
      'border-radius:999px', 'padding:2px 8px', 'font:inherit', 'cursor:pointer'
    ].join(';');
    retryBtn.addEventListener('click', () => {
      retryDelay = 2000;
      connect();
    });

    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.textContent = '\u00d7';
    closeBtn.setAttribute('aria-label', 'Dismiss');
    closeBtn.style.cssText = [
      'background:transparent', 'color:rgba(255,255,255,.7)', 'border:0',
      'padding:0 2px', 'font:14px/1 sans-serif', 'cursor:pointer'
    ].join(';');
    closeBtn.addEventListener('click', () => {
      statusDismissed = true;
      hideDisconnected();
    });

    el.appendChild(dot);
    el.appendChild(label);
    el.appendChild(retryBtn);
    el.appendChild(closeBtn);
    document.body.appendChild(el);
  }

  function hideDisconnected() {
    const el = document.getElementById('mdopen-status');
    if (el) el.remove();
  }

  function clearTimers() {
    if (retryTimer) {
      clearTimeout(retryTimer);
      retryTimer = null;
    }
    if (badgeTimer) {
      clearTimeout(badgeTimer);
      badgeTimer = null;
    }
  }

  function syncHeadStyles(newDoc) {
    const oldStyles = Array.from(document.head.querySelectorAll('style'));
    const newStyles = Array.from(newDoc.head.querySelectorAll('style'));
    const same = oldStyles.length === newStyles.length &&
      oldStyles.every((s, i) => s.textContent === newStyles[i].textContent);
    if (same) return;
    oldStyles.forEach((s) => s.remove());
    const anchor = document.head.querySelector('link[rel="stylesheet"]');
    newStyles.forEach((s) => {
      const clone = document.importNode(s, true);
      if (anchor) document.head.insertBefore(clone, anchor);
      else document.head.appendChild(clone);
    });
  }

  function syncToc(newDoc) {
    const oldToc = document.getElementById('TOC');
    const newToc = newDoc.getElementById('TOC');
    if (oldToc && newToc) {
      const scrollTop = oldToc.scrollTop;
      const newTitle = newToc.getAttribute('data-title');
      if (newTitle === null) oldToc.removeAttribute('data-title');
      else oldToc.setAttribute('data-title', newTitle);
      if (oldToc.innerHTML !== newToc.innerHTML) {
        oldToc.innerHTML = newToc.innerHTML;
      }
      oldToc.scrollTop = scrollTop;
    } else if (!oldToc && newToc) {
      const main = document.querySelector('main');
      document.body.insertBefore(document.importNode(newToc, true), main);
    } else if (oldToc && !newToc) {
      oldToc.remove();
    }
  }

  function patchMain(newDoc) {
    const oldMain = document.querySelector('main');
    const newMain = newDoc.querySelector('main');
    if (!oldMain || !newMain) return;

    const tableScrolls = Array.from(oldMain.querySelectorAll('.table-wrap'))
      .map((el) => el.scrollLeft);

    const oldNodes = Array.from(oldMain.childNodes);
    const newNodes = Array.from(newMain.childNodes);

    let prefix = 0;
    while (prefix < oldNodes.length && prefix < newNodes.length &&
           oldNodes[prefix].isEqualNode(newNodes[prefix])) {
      prefix++;
    }

    let oldEnd = oldNodes.length - 1;
    let newEnd = newNodes.length - 1;
    while (oldEnd >= prefix && newEnd >= prefix &&
           oldNodes[oldEnd].isEqualNode(newNodes[newEnd])) {
      oldEnd--;
      newEnd--;
    }

    if (prefix <= oldEnd || prefix <= newEnd) {
      const refNode = oldNodes[oldEnd + 1] || null;
      for (let i = prefix; i <= oldEnd; i++) {
        oldMain.removeChild(oldNodes[i]);
      }
      const frag = document.createDocumentFragment();
      for (let i = prefix; i <= newEnd; i++) {
        frag.appendChild(document.importNode(newNodes[i], true));
      }
      oldMain.insertBefore(frag, refNode);
    }

    const updatedTables = oldMain.querySelectorAll('.table-wrap');
    for (let i = 0; i < Math.min(tableScrolls.length, updatedTables.length); i++) {
      if (tableScrolls[i] > 0) updatedTables[i].scrollLeft = tableScrolls[i];
    }
  }

  async function applyUpdate(targetVersion, targetGen) {
    if (inFlight) {
      pendingTarget = { version: targetVersion, gen: targetGen || serverGen };
      return;
    }
    inFlight = true;
    const genChanged = Boolean(targetGen && targetGen !== serverGen);
    try {
      const res = await fetch(docBase + '?raw=1&v=' + targetVersion, { cache: 'no-store' });
      if (!res.ok) return;
      const htmlText = await res.text();
      const newDoc = new DOMParser().parseFromString(htmlText, 'text/html');
      const scrollX = window.scrollX;
      const scrollY = window.scrollY;

      document.title = newDoc.title;
      const newLang = newDoc.documentElement.getAttribute('lang');
      if (newLang) document.documentElement.setAttribute('lang', newLang);

      syncHeadStyles(newDoc);
      syncToc(newDoc);
      patchMain(newDoc);
      clearError();
      if (genChanged) refreshAssets(null);

      if (window.scrollX !== scrollX || window.scrollY !== scrollY) {
        window.scrollTo(scrollX, scrollY);
      }
      version = targetVersion;
      if (targetGen) serverGen = targetGen;
    } catch (_) {
      // Transient fetch error; next SSE event or reconnect will resync.
    } finally {
      inFlight = false;
      if (pendingTarget) {
        const next = pendingTarget;
        pendingTarget = null;
        if (next.gen !== serverGen || next.version > version) {
          applyUpdate(next.version, next.gen);
        }
      }
    }
  }

  function refreshAssets(assets) {
    const bust = Date.now();
    document.querySelectorAll('img[src]').forEach((img) => {
      const raw = img.getAttribute('src') || '';
      const clean = raw.split('?')[0];
      if (!assets || assets.includes(clean)) {
        img.setAttribute('src', clean + '?t=' + bust);
      }
    });
  }

  function scheduleReconnect() {
    if (unloading || document.hidden || retryTimer) return;
    const delay = retryDelay;
    retryDelay = Math.min(retryDelay * 2, 15000);
    retryTimer = setTimeout(() => {
      retryTimer = null;
      if (!unloading && !document.hidden) connect();
    }, delay);
  }

  function connect() {
    if (unloading) return;
    if (retryTimer) {
      clearTimeout(retryTimer);
      retryTimer = null;
    }
    if (es) {
      try { es.close(); } catch (_) {}
      es = null;
    }
    const next = new EventSource(docBase + '_events');
    es = next;

    next.onopen = () => {
      if (es !== next) return;
      connected = true;
      retryDelay = 2000;
      if (badgeTimer) {
        clearTimeout(badgeTimer);
        badgeTimer = null;
      }
      statusDismissed = false;
      hideDisconnected();
    };

    next.addEventListener('reload', (ev) => {
      const data = JSON.parse(ev.data);
      const gen = data.gen || serverGen;
      if (data.version > 0 && (gen !== serverGen || data.version > version)) {
        applyUpdate(data.version, gen);
      } else if (data.error) {
        showError(data.error);
      } else {
        clearError();
      }
    });

    next.addEventListener('asset', (ev) => {
      const data = JSON.parse(ev.data);
      refreshAssets(data.assets);
    });

    next.addEventListener('error_msg', (ev) => {
      const data = JSON.parse(ev.data);
      if (data.error) showError(data.error);
      else clearError();
    });

    next.onerror = () => {
      if (es !== next || unloading) return;
      connected = false;
      if (!badgeTimer && !statusDismissed) {
        badgeTimer = setTimeout(() => {
          badgeTimer = null;
          if (!connected && !unloading && !statusDismissed) showDisconnected();
        }, 2500);
      }
      if (next.readyState === EventSource.CLOSED) {
        es = null;
        scheduleReconnect();
      }
    };
  }

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      hiddenAt = Date.now();
    } else {
      const slept = hiddenAt > 0 && (Date.now() - hiddenAt) > 30000;
      hiddenAt = 0;
      if (!connected || !es || es.readyState !== EventSource.OPEN || slept) {
        retryDelay = 2000;
        connect();
      }
    }
  });

  window.addEventListener('pageshow', (ev) => {
    unloading = false;
    if (ev.persisted || !connected || !es || es.readyState !== EventSource.OPEN) {
      retryDelay = 2000;
      connect();
    }
  });

  window.addEventListener('online', () => {
    if (!connected) {
      retryDelay = 2000;
      connect();
    }
  });

  window.addEventListener('pagehide', () => {
    unloading = true;
    clearTimers();
    if (es) {
      try { es.close(); } catch (_) {}
      es = null;
    }
  });

  window.addEventListener('beforeunload', () => {
    unloading = true;
    clearTimers();
  });

  connect();
})();
</script>
<style id="mdopen-watch-print">@media print { #mdopen-error, #mdopen-status { display: none !important; } }</style>"""


def get_runtime_dir():
    override = os.environ.get("MDOPEN_RUNTIME_DIR")
    if override:
        path = override
    else:
        xdg = os.environ.get("XDG_RUNTIME_DIR")
        if xdg and os.path.isdir(xdg) and os.access(xdg, os.W_OK):
            path = os.path.join(xdg, "mdopen")
        else:
            tmp = os.environ.get("TMPDIR") or "/tmp"
            path = os.path.join(tmp.rstrip("/") or "/tmp", "mdopen-%d" % os.getuid())
    os.makedirs(path, mode=0o700, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def get_persist_dir():
    override = os.environ.get("MDOPEN_STATE_DIR")
    if override:
        candidates = [override]
    elif os.environ.get("MDOPEN_RUNTIME_DIR"):
        # Keep isolated runs/tests self-contained inside MDOPEN_RUNTIME_DIR
        candidates = [os.environ["MDOPEN_RUNTIME_DIR"]]
    else:
        candidates = []
        xdg_state = os.environ.get("XDG_STATE_HOME")
        if xdg_state:
            candidates.append(os.path.join(xdg_state, "mdopen"))
        else:
            home = os.path.expanduser("~")
            if home and home != "~":
                candidates.append(os.path.join(home, ".local", "state", "mdopen"))
        candidates.append(get_runtime_dir())

    for path in candidates:
        try:
            os.makedirs(path, mode=0o700, exist_ok=True)
            try:
                os.chmod(path, 0o700)
            except OSError:
                pass
            if os.access(path, os.W_OK):
                return path
        except OSError:
            continue
    return get_runtime_dir()


def parse_idle_timeout(raw):
    if raw is None:
        return DEFAULT_IDLE_TIMEOUT
    val = str(raw).strip().lower()
    if not val:
        return DEFAULT_IDLE_TIMEOUT
    if val in ("0", "off", "none", "never", "false", "inf", "infinity"):
        return 0.0
    num = float(val)
    if num <= 0:
        return 0.0
    return num


def get_preferred_port():
    raw = os.environ.get("MDOPEN_WATCH_PORT")
    if raw is not None and raw.strip() != "":
        port = int(raw.strip())
        if port < 0 or port > 65535:
            raise ValueError("MDOPEN_WATCH_PORT must be between 0 and 65535")
        return port
    return DEFAULT_PORT_BASE + (os.getuid() % DEFAULT_PORT_SPAN)


def load_or_create_doc_secret(persist_dir):
    secret_file = os.path.join(persist_dir, "secret")
    try:
        with open(secret_file, "r", encoding="utf-8") as f:
            existing = f.read().strip()
        if len(existing) >= 16:
            return existing
    except OSError:
        pass

    new_secret = secrets.token_hex(32)
    try:
        fd = os.open(secret_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(new_secret + "\n")
                f.flush()
                os.fsync(f.fileno())
        except Exception:
            try:
                os.unlink(secret_file)
            except OSError:
                pass
            raise
        return new_secret
    except FileExistsError:
        try:
            with open(secret_file, "r", encoding="utf-8") as f:
                existing = f.read().strip()
            if len(existing) >= 16:
                return existing
        except OSError:
            pass
        write_text_atomic(secret_file, new_secret + "\n")
        return new_secret


def script_fingerprint():
    try:
        with open(__file__, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:16]
    except OSError:
        return "unknown"


def stat_sig(path):
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        return None


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.digest()


def extract_local_images(html_text):
    global IMG_SRC_RE
    import html as html_mod
    import re as re_mod
    if IMG_SRC_RE is None:
        IMG_SRC_RE = re_mod.compile(r'<img\b[^>]*\bsrc="([^"]+)"', re_mod.IGNORECASE)
    imgs = set()
    for m in IMG_SRC_RE.finditer(html_text):
        src = html_mod.unescape(m.group(1)).strip()
        if not src or src.startswith(("http://", "https://", "data:", "//", "/", "#")):
            continue
        clean = src.split("?", 1)[0].split("#", 1)[0]
        if clean:
            imgs.add(clean)
    return imgs


def resolve_asset_path(roots, rel_url_path):
    import posixpath
    import urllib.parse
    decoded = urllib.parse.unquote(rel_url_path)
    norm = posixpath.normpath("/" + decoded).lstrip("/")
    if not norm or norm.startswith("..") or "/../" in ("/" + norm + "/"):
        return None
    parts = norm.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    for root in roots:
        root_real = os.path.realpath(root)
        candidate = os.path.realpath(os.path.join(root_real, *parts))
        try:
            if os.path.commonpath([root_real, candidate]) != root_real:
                continue
        except ValueError:
            continue
        if os.path.isfile(candidate):
            return candidate
    return None


class SSEClient:
    """One connected browser tab listening on /doc/<id>/_events."""

    def __init__(self):
        self.wake_r, self.wake_w = os.pipe()
        os.set_blocking(self.wake_r, False)
        os.set_blocking(self.wake_w, False)
        self._lock = threading.Lock()
        self._queue = []
        self._closed = False

    def push(self, event_name, payload):
        msg = "event: %s\ndata: %s\n\n" % (event_name, json.dumps(payload))
        data = msg.encode("utf-8")
        with self._lock:
            if self._closed:
                return
            self._queue.append(data)
            try:
                os.write(self.wake_w, b"x")
            except OSError:
                pass

    def drain(self):
        with self._lock:
            items = self._queue
            self._queue = []
        try:
            while os.read(self.wake_r, 1024):
                pass
        except OSError:
            pass
        return items

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._queue = []
        for fd in (self.wake_r, self.wake_w):
            try:
                os.close(fd)
            except OSError:
                pass


class WatchedDoc:
    """State and rendering cache for one watched Markdown document."""

    def __init__(self, doc_id, src, cwd, data_dir, no_toc, pandoc_args, had_client=False, last_seen=None):
        self.doc_id = doc_id
        self.src = src
        self.src_dir = os.path.dirname(src) or "/"
        self.cwd = cwd
        self.data_dir = data_dir
        self.no_toc = no_toc
        self.pandoc_args = list(pandoc_args)

        self.asset_roots = self._compute_asset_roots()

        self.lock = threading.Lock()
        self.render_lock = threading.Lock()
        self.version = 0
        self.raw_html = ""
        self.last_error = None
        self.last_stat = None
        self.last_hash = None
        self.asset_stats = {}  # rel_path -> stat_sig
        self.clients = set()
        self.had_client = bool(had_client)
        self.last_registered = time.monotonic()
        self.last_activity = self.last_registered
        self.last_seen = time.time() if last_seen is None else float(last_seen)
        self.render_count = 0

    def _compute_asset_roots(self):
        roots = []
        has_custom = False
        i = 0
        args = self.pandoc_args
        while i < len(args):
            a = args[i]
            val = None
            if a == "--resource-path" and i + 1 < len(args):
                val = args[i + 1]
                i += 2
            elif a.startswith("--resource-path="):
                val = a.split("=", 1)[1]
                i += 1
            else:
                i += 1
                continue
            has_custom = True
            for p in val.split(os.pathsep):
                if not p:
                    continue
                if not os.path.isabs(p):
                    p = os.path.join(self.cwd, p)
                if p not in roots:
                    roots.append(p)
        if not has_custom:
            roots.append(self.src_dir)
            if self.cwd and self.cwd not in roots:
                roots.append(self.cwd)
        return roots

    def is_actively_watched(self, now, initial_grace):
        with self.lock:
            if len(self.clients) > 0:
                return True
            if self.had_client:
                return False
            return (now - self.last_registered) < initial_grace

    def add_client(self, client):
        with self.lock:
            self.clients.add(client)
            self.had_client = True
            self.last_activity = time.monotonic()

    def remove_client(self, client):
        with self.lock:
            self.clients.discard(client)
            self.last_activity = time.monotonic()

    def broadcast(self, event_name, payload):
        with self.lock:
            targets = list(self.clients)
        for c in targets:
            c.push(event_name, payload)

    def _build_pandoc_cmd(self):
        cmd = [
            "pandoc",
            self.src,
            "--defaults=%s" % os.path.join(self.data_dir, "doc.yaml"),
            "--embed-resources=false",
        ]
        has_resource_path = any(
            a == "--resource-path" or a.startswith("--resource-path=")
            for a in self.pandoc_args
        )
        if not has_resource_path:
            cmd.append("--resource-path=%s%s%s" % (self.src_dir, os.pathsep, self.cwd))
        if self.no_toc:
            cmd.append("--toc=false")
        cmd.extend(self.pandoc_args)
        return cmd

    def _rewrite_css_link(self, html_text):
        css_abs = os.path.join(self.data_dir, "doc.css")
        css_real = os.path.realpath(css_abs)
        for candidate in {css_abs, css_real}:
            target = 'href="%s"' % candidate
            if target in html_text:
                html_text = html_text.replace(target, 'href="/_mdopen/doc.css"', 1)
                break
        return html_text

    def render(self, force=False):
        """Render the markdown file if changed (or forced). Returns (ok, changed, error)."""
        with self.render_lock:
            st = stat_sig(self.src)
            if st is None:
                err = "file not found: %s" % self.src
                with self.lock:
                    self.last_error = err
                return (False, False, err)
            with self.lock:
                if not force and self.version > 0 and st == self.last_stat:
                    return (True, False, None)
            try:
                digest = file_sha256(self.src)
            except OSError as e:
                return (False, False, str(e))
            with self.lock:
                if not force and self.version > 0 and digest == self.last_hash:
                    self.last_stat = st
                    return (True, False, None)

            cmd = self._build_pandoc_cmd()
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=self.cwd if os.path.isdir(self.cwd) else self.src_dir,
                    capture_output=True,
                    text=True,
                    timeout=PANDOC_TIMEOUT,
                )
            except subprocess.TimeoutExpired:
                err = "pandoc timed out after %ss" % int(PANDOC_TIMEOUT)
                with self.lock:
                    self.last_error = err
                return (False, False, err)
            except OSError as e:
                err = "failed to run pandoc: %s" % e
                with self.lock:
                    self.last_error = err
                return (False, False, err)

            if proc.returncode != 0:
                err = (proc.stderr or "pandoc exited with status %d" % proc.returncode).strip()
                with self.lock:
                    self.last_stat = st
                    self.last_hash = digest
                    self.last_error = err
                return (False, False, err)

            rendered = self._rewrite_css_link(proc.stdout)
            imgs = extract_local_images(rendered)
            new_asset_stats = {}
            for rel in imgs:
                resolved = resolve_asset_path(self.asset_roots, rel)
                new_asset_stats[rel] = stat_sig(resolved) if resolved else None

            with self.lock:
                self.raw_html = rendered
                self.version += 1
                self.render_count += 1
                self.last_stat = st
                self.last_hash = digest
                self.last_error = None
                self.asset_stats = new_asset_stats
                ver = self.version
            return (True, True, ver)

    def check_assets_changed(self):
        with self.lock:
            assets = dict(self.asset_stats)
        changed = []
        updates = {}
        for rel, old_sig in assets.items():
            resolved = resolve_asset_path(self.asset_roots, rel)
            new_sig = stat_sig(resolved) if resolved else None
            if new_sig != old_sig:
                changed.append(rel)
                updates[rel] = new_sig
        if updates:
            with self.lock:
                self.asset_stats.update(updates)
        return changed

    def rendered_page(self, raw=False, server_gen=""):
        with self.lock:
            body = self.raw_html
            ver = self.version
        if raw:
            return body, ver
        doc_base = json.dumps("/doc/%s/" % self.doc_id)
        script = (
            CLIENT_SCRIPT
            .replace("__DOC_BASE__", doc_base)
            .replace("__VERSION__", str(ver))
            .replace("__SERVER_GEN__", json.dumps(server_gen))
        )
        idx = body.rfind("</body>")
        if idx != -1:
            return body[:idx] + script + "\n" + body[idx:], ver
        return body + "\n" + script, ver


class ServerState:
    """Shared registry of watched documents, CSS cache, and file watcher."""

    def __init__(self, data_dir, state_dir, persist_dir, token, doc_secret, idle_timeout, version):
        self.data_dir = data_dir
        self.state_dir = state_dir
        self.persist_dir = persist_dir
        self.token = token
        self.doc_secret = doc_secret
        self.server_gen = secrets.token_hex(6)
        self.idle_timeout = idle_timeout
        self.version = version
        self.fingerprint = script_fingerprint()
        self.registry_file = os.path.join(self.persist_dir, "registry.json")

        self.lock = threading.Lock()
        self.docs = {}       # doc_id -> WatchedDoc
        self.spec_to_id = {} # spec_key -> doc_id
        self.last_active_time = time.monotonic()
        self.stop_event = threading.Event()
        self.watch_wake = threading.Condition(self.lock)

        # Cached doc.css with mtime check
        self._css_path = os.path.join(self.data_dir, "doc.css")
        self._css_stat = None
        self._css_bytes = b""
        self._css_etag = ""

        self.httpd = None
        self.port = 0

    def get_css(self):
        st = stat_sig(self._css_path)
        if st != self._css_stat or not self._css_bytes:
            with open(self._css_path, "rb") as f:
                data = f.read()
            etag = '"%s"' % hashlib.sha256(data).hexdigest()[:16]
            self._css_bytes = data
            self._css_etag = etag
            self._css_stat = st
        return self._css_bytes, self._css_etag

    @staticmethod
    def _spec_key(real_src, no_toc, pandoc_args):
        return (real_src, bool(no_toc), tuple(pandoc_args))

    def _compute_doc_id(self, spec_key):
        raw_key = json.dumps(list(spec_key), separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(self.doc_secret.encode("ascii") + b":" + raw_key).hexdigest()[:12]

    def load_registry(self):
        data = read_state(self.registry_file)
        if not isinstance(data, dict):
            return
        entries = data.get("docs")
        if not isinstance(entries, list):
            return
        pruned = False
        loaded = 0
        with self.lock:
            for entry in entries:
                if loaded >= MAX_REGISTRY_DOCS:
                    pruned = True
                    break
                if not isinstance(entry, dict):
                    pruned = True
                    continue
                doc_id = entry.get("id")
                src = entry.get("src")
                if not isinstance(doc_id, str) or not doc_id or not isinstance(src, str) or not os.path.isfile(src):
                    pruned = True
                    continue
                real_src = os.path.realpath(src)
                no_toc = bool(entry.get("no_toc", False))
                raw_args = entry.get("pandoc_args")
                pandoc_args = [str(a) for a in raw_args] if isinstance(raw_args, list) else []
                cwd = entry.get("cwd")
                if not isinstance(cwd, str) or not cwd:
                    cwd = os.path.dirname(real_src) or "/"
                data_dir = entry.get("data_dir")
                if not isinstance(data_dir, str) or not os.path.isfile(os.path.join(data_dir, "doc.yaml")):
                    data_dir = self.data_dir
                try:
                    last_seen = float(entry.get("last_seen", 0.0))
                except (TypeError, ValueError):
                    last_seen = 0.0

                spec_key = self._spec_key(real_src, no_toc, pandoc_args)
                if doc_id in self.docs or spec_key in self.spec_to_id:
                    pruned = True
                    continue
                doc = WatchedDoc(
                    doc_id,
                    real_src,
                    cwd,
                    data_dir,
                    no_toc,
                    pandoc_args,
                    had_client=True,
                    last_seen=last_seen,
                )
                self.docs[doc_id] = doc
                self.spec_to_id[spec_key] = doc_id
                loaded += 1
        if pruned:
            self.save_registry()

    def save_registry(self):
        with self.lock:
            docs_list = sorted(self.docs.values(), key=lambda d: d.last_seen, reverse=True)[:MAX_REGISTRY_DOCS]
            payload = {
                "version": 1,
                "docs": [
                    {
                        "id": d.doc_id,
                        "src": d.src,
                        "cwd": d.cwd,
                        "data_dir": d.data_dir,
                        "no_toc": d.no_toc,
                        "pandoc_args": d.pandoc_args,
                        "last_seen": d.last_seen,
                    }
                    for d in docs_list
                ],
            }
        try:
            write_state_atomic(self.registry_file, payload)
        except OSError:
            pass

    def register_doc(self, src, cwd, data_dir, no_toc, pandoc_args):
        real_src = os.path.realpath(src)
        spec_key = self._spec_key(real_src, no_toc, pandoc_args)
        now_mono = time.monotonic()
        now_wall = time.time()
        with self.lock:
            existing_id = self.spec_to_id.get(spec_key)
            if existing_id and existing_id in self.docs:
                doc = self.docs[existing_id]
                doc.data_dir = data_dir
                doc.cwd = cwd
                doc.asset_roots = doc._compute_asset_roots()
                doc.last_registered = now_mono
                doc.last_seen = now_wall
                if len(doc.clients) == 0:
                    doc.had_client = False
                self.last_active_time = now_mono
                self.watch_wake.notify_all()
            else:
                # Deterministic across restarts via persistent per-user secret
                doc_id = self._compute_doc_id(spec_key)
                doc = WatchedDoc(
                    doc_id,
                    real_src,
                    cwd,
                    data_dir,
                    bool(no_toc),
                    pandoc_args,
                    had_client=False,
                    last_seen=now_wall,
                )
                self.docs[doc_id] = doc
                self.spec_to_id[spec_key] = doc_id
                self.last_active_time = now_mono
                self.watch_wake.notify_all()

        ok, _changed, info = doc.render(force=False)
        if not ok:
            # Remove brand-new doc that never succeeded on initial render
            with self.lock:
                if doc.version == 0 and doc.doc_id in self.docs:
                    del self.docs[doc.doc_id]
                    self.spec_to_id.pop(spec_key, None)
            return None, info
        self.save_registry()
        return doc, None

    def get_doc(self, doc_id):
        with self.lock:
            return self.docs.get(doc_id)

    def notify_client_change(self):
        with self.lock:
            self.last_active_time = time.monotonic()
            self.watch_wake.notify_all()

    def total_clients(self):
        with self.lock:
            return sum(len(d.clients) for d in self.docs.values())

    def status_dict(self):
        with self.lock:
            docs_info = [
                {
                    "id": d.doc_id,
                    "src": d.src,
                    "clients": len(d.clients),
                    "version": d.version,
                    "renders": d.render_count,
                }
                for d in self.docs.values()
            ]
        return {
            "pid": os.getpid(),
            "port": self.port,
            "gen": self.server_gen,
            "version": self.version,
            "idle_timeout": self.idle_timeout,
            "data_dir": self.data_dir,
            "persist_dir": self.persist_dir,
            "docs": docs_info,
        }

    def request_shutdown(self):
        self.stop_event.set()
        with self.lock:
            clients = [c for d in self.docs.values() for c in d.clients]
            self.watch_wake.notify_all()
        for c in clients:
            c.close()
        if self.httpd is not None:
            threading.Thread(target=self.httpd.shutdown, daemon=True).start()

    def watcher_loop(self):
        pending_rebuild = {}  # doc_id -> earliest_trigger_time
        initial_grace = (
            INITIAL_WATCH_GRACE
            if self.idle_timeout <= 0
            else min(INITIAL_WATCH_GRACE, self.idle_timeout)
        )
        prev_mono = time.monotonic()
        prev_wall = time.time()
        while not self.stop_event.is_set():
            now = time.monotonic()
            wall = time.time()
            wall_delta = wall - prev_wall
            mono_delta = now - prev_mono
            prev_mono = now
            prev_wall = wall
            woke_from_sleep = (
                (wall_delta - mono_delta) > SLEEP_JUMP_THRESHOLD
                or mono_delta > SLEEP_JUMP_THRESHOLD
            )

            with self.lock:
                if self.stop_event.is_set():
                    break
                if woke_from_sleep:
                    self.last_active_time = now
                all_docs = list(self.docs.values())
                active_docs = [d for d in all_docs if d.is_actively_watched(now, initial_grace)]
                if active_docs:
                    self.last_active_time = now
                else:
                    if self.idle_timeout <= 0:
                        self.watch_wake.wait()
                        continue
                    idle_for = now - self.last_active_time
                    remaining = self.idle_timeout - idle_for
                    if remaining <= 0:
                        break
                    self.watch_wake.wait(timeout=min(remaining, 1.0))
                    continue

            # Poll active docs only (0 CPU when no tabs open)
            for doc in active_docs:
                st = stat_sig(doc.src)
                with doc.lock:
                    prev_st = doc.last_stat
                if st is not None and st != prev_st:
                    if doc.doc_id not in pending_rebuild:
                        pending_rebuild[doc.doc_id] = now + DEBOUNCE_DELAY
                elif doc.doc_id in pending_rebuild and st == prev_st:
                    pending_rebuild.pop(doc.doc_id, None)

                # Check referenced local images (no pandoc needed!)
                changed_assets = doc.check_assets_changed()
                if changed_assets:
                    doc.broadcast("asset", {"assets": changed_assets})

            # Execute debounced rebuilds
            now = time.monotonic()
            ready_ids = [did for did, t in pending_rebuild.items() if now >= t]
            for did in ready_ids:
                pending_rebuild.pop(did, None)
                doc = self.get_doc(did)
                if not doc:
                    continue
                ok, changed, info = doc.render(force=False)
                if ok and changed:
                    doc.broadcast("reload", {"gen": self.server_gen, "version": info})
                elif not ok:
                    doc.broadcast("error_msg", {"error": info})

            self.stop_event.wait(POLL_INTERVAL)

        if not self.stop_event.is_set():
            self.request_shutdown()


def _create_http_server(state, preferred_port=0):
    import http.server
    import mimetypes
    import select
    import socket
    import socketserver
    import urllib.parse

    class WatchHTTPServer(http.server.ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

        def __init__(self, server_address, handler_cls, srv_state):
            self.state = srv_state
            super().__init__(server_address, handler_cls)

        def server_bind(self):
            # Bypass http.server.HTTPServer.server_bind()'s socket.getfqdn()
            # reverse DNS lookup, which can block for 5+ seconds on macOS.
            socketserver.TCPServer.server_bind(self)
            host, port = self.server_address[:2]
            self.server_name = host
            self.server_port = port

    class WatchHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            # Quiet daemon logging
            pass

        def _valid_host(self):
            host = self.headers.get("Host", "")
            port = self.server.state.port
            return host in ("127.0.0.1:%d" % port, "localhost:%d" % port, "[::1]:%d" % port)

        def _authorized(self):
            auth = self.headers.get("Authorization", "")
            expected = "Bearer %s" % self.server.state.token
            return secrets.compare_digest(auth, expected)

        def _send_bytes(self, status, content_type, body, extra_headers=None):
            self.send_response(status)
            if content_type and status not in (204, 304):
                self.send_header("Content-Type", content_type)
            if status not in (204, 304):
                self.send_header("Content-Length", str(len(body)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            if body and status not in (204, 304):
                self.wfile.write(body)

        def _send_json(self, status, obj):
            body = json.dumps(obj).encode("utf-8")
            self._send_bytes(
                status,
                "application/json; charset=utf-8",
                body,
                {"Cache-Control": "no-store"},
            )

        def do_GET(self):
            if not self._valid_host():
                self._send_bytes(403, "text/plain; charset=utf-8", b"Forbidden\n")
                return

            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)

            if path == "/api/health":
                self._send_json(200, {
                    "ok": True,
                    "pid": os.getpid(),
                    "version": self.server.state.version,
                    "fingerprint": self.server.state.fingerprint,
                })
                return

            if path == "/api/status":
                if not self._authorized():
                    self._send_json(401, {"error": "unauthorized"})
                    return
                self._send_json(200, self.server.state.status_dict())
                return

            if path == "/_mdopen/doc.css":
                try:
                    css_bytes, etag = self.server.state.get_css()
                except OSError:
                    self._send_bytes(404, "text/plain; charset=utf-8", b"CSS not found\n")
                    return
                if self.headers.get("If-None-Match") == etag:
                    self._send_bytes(304, "text/css; charset=utf-8", b"", {"ETag": etag, "Cache-Control": "no-cache"})
                    return
                self._send_bytes(
                    200,
                    "text/css; charset=utf-8",
                    css_bytes,
                    {"ETag": etag, "Cache-Control": "no-cache"},
                )
                return

            if path.startswith("/doc/"):
                rest = path[len("/doc/"):]
                parts = rest.split("/", 1)
                doc_id = parts[0]
                sub = parts[1] if len(parts) > 1 else None
                doc = self.server.state.get_doc(doc_id)
                if doc is None:
                    self._send_bytes(404, "text/plain; charset=utf-8", b"Document not found\n")
                    return

                if sub is None:
                    self._send_bytes(
                        301,
                        "text/plain; charset=utf-8",
                        b"",
                        {"Location": "/doc/%s/" % doc_id},
                    )
                    return

                if sub == "":
                    # Refresh if file changed while no tabs were connected (or lazy-load)
                    ok, _changed, info = doc.render(force=False)
                    if not ok and doc.version == 0:
                        status = 404 if (isinstance(info, str) and info.startswith("file not found:")) else 500
                        self._send_bytes(
                            status,
                            "text/plain; charset=utf-8",
                            ("mdopen: %s\n" % info).encode("utf-8"),
                        )
                        return
                    doc.last_seen = time.time()
                    raw_mode = query.get("raw", ["0"])[0] == "1"
                    page_html, ver = doc.rendered_page(
                        raw=raw_mode,
                        server_gen=self.server.state.server_gen,
                    )
                    self._send_bytes(
                        200,
                        "text/html; charset=utf-8",
                        page_html.encode("utf-8"),
                        {"Cache-Control": "no-store", "X-Mdopen-Version": str(ver)},
                    )
                    return

                if sub == "_events":
                    self._handle_sse(doc)
                    return

                # Relative local asset under doc's resource roots
                asset = resolve_asset_path(doc.asset_roots, sub)
                if not asset:
                    self._send_bytes(404, "text/plain; charset=utf-8", b"Asset not found\n")
                    return
                st = stat_sig(asset)
                etag = '"%x-%x"' % (st[0], st[1]) if st else None
                if etag and self.headers.get("If-None-Match") == etag:
                    self._send_bytes(304, "application/octet-stream", b"", {"ETag": etag, "Cache-Control": "no-cache"})
                    return
                try:
                    with open(asset, "rb") as f:
                        data = f.read()
                except OSError:
                    self._send_bytes(404, "text/plain; charset=utf-8", b"Asset unreadable\n")
                    return
                ctype, _ = mimetypes.guess_type(asset)
                extra = {"Cache-Control": "no-cache"}
                if etag:
                    extra["ETag"] = etag
                self._send_bytes(200, ctype or "application/octet-stream", data, extra)
                return

            self._send_bytes(404, "text/plain; charset=utf-8", b"Not found\n")

        def do_POST(self):
            if not self._valid_host():
                self._send_bytes(403, "text/plain; charset=utf-8", b"Forbidden\n")
                return
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized"})
                return

            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path

            length = int(self.headers.get("Content-Length", "0") or "0")
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except ValueError:
                self._send_json(400, {"error": "invalid json"})
                return

            if path == "/api/register":
                src = payload.get("src")
                if not src or not os.path.isfile(src):
                    self._send_json(400, {"error": "cannot read file: %s" % src})
                    return
                doc, err = self.server.state.register_doc(
                    src=src,
                    cwd=payload.get("cwd") or os.path.dirname(src),
                    data_dir=payload.get("data_dir") or self.server.state.data_dir,
                    no_toc=bool(payload.get("no_toc", False)),
                    pandoc_args=payload.get("pandoc_args") or [],
                )
                if err is not None:
                    self._send_json(422, {"error": err})
                    return
                url = "http://127.0.0.1:%d/doc/%s/" % (self.server.state.port, doc.doc_id)
                self._send_json(200, {"ok": True, "id": doc.doc_id, "url": url, "version": doc.version})
                return

            if path == "/api/wake":
                self.server.state.notify_client_change()
                self._send_json(200, {"ok": True, "port": self.server.state.port})
                return

            if path == "/api/stop":
                self._send_json(200, {"ok": True})
                self.server.state.request_shutdown()
                return

            self._send_json(404, {"error": "not found"})

        def _handle_sse(self, doc):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            client = SSEClient()
            doc.add_client(client)
            doc.last_seen = time.time()
            self.server.state.notify_client_change()

            # Ensure lazy-loaded or externally modified docs are up to date on (re)connect
            doc.render(force=False)
            with doc.lock:
                init_ver = doc.version
                init_err = doc.last_error
            client.push("reload", {
                "gen": self.server.state.server_gen,
                "version": init_ver,
                "error": init_err,
            })

            sock = self.connection
            try:
                while not self.server.state.stop_event.is_set():
                    chunks = client.drain()
                    for chunk in chunks:
                        self.wfile.write(chunk)
                    if chunks:
                        self.wfile.flush()

                    rlist, _, _ = select.select([sock, client.wake_r], [], [], KEEPALIVE_INTERVAL)
                    if self.server.state.stop_event.is_set():
                        break
                    if sock in rlist:
                        try:
                            peek = sock.recv(1, socket.MSG_PEEK)
                        except OSError:
                            break
                        if not peek:
                            break
                        try:
                            sock.recv(1024)
                        except OSError:
                            break
                    if not rlist:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                doc.remove_client(client)
                client.close()
                self.server.state.notify_client_change()
                self.close_connection = True

    if preferred_port > 0:
        try:
            return WatchHTTPServer(("127.0.0.1", preferred_port), WatchHandler, state)
        except OSError:
            pass
    return WatchHTTPServer(("127.0.0.1", 0), WatchHandler, state)


def write_text_atomic(path, text):
    tmp = "%s.%d.tmp" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_state_atomic(state_file, info):
    write_text_atomic(state_file, json.dumps(info))


def read_state(state_file):
    try:
        with open(state_file, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def http_json(method, port, path, token=None, payload=None, timeout=2.0):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Host": "127.0.0.1:%d" % port}
    if token:
        headers["Authorization"] = "Bearer %s" % token
    if data is not None:
        headers["Content-Type"] = "application/json"
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            body = {"error": raw.decode("utf-8", errors="replace")}
        return resp.status, body
    finally:
        conn.close()


def daemon_alive(info):
    if not info or not isinstance(info, dict):
        return False
    port = info.get("port")
    if not port:
        return False
    try:
        status, body = http_json("GET", port, "/api/health", timeout=0.6)
        return (
            status == 200
            and body.get("ok") is True
            and body.get("pid") == info.get("pid")
            and body.get("fingerprint") == script_fingerprint()
        )
    except Exception:
        return False


def stop_existing_daemon(state_dir):
    state_file = os.path.join(state_dir, "server.json")
    info = read_state(state_file)
    if not info:
        return False
    port = info.get("port")
    token = info.get("token")
    pid = info.get("pid")
    stopped = False
    if port and token:
        try:
            status, _ = http_json("POST", port, "/api/stop", token=token, payload={}, timeout=1.0)
            if status == 200:
                stopped = True
        except Exception:
            pass
    if not stopped and pid:
        try:
            os.kill(pid, signal.SIGTERM)
            stopped = True
        except OSError:
            pass
    # Wait briefly for exit
    if pid:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except OSError as e:
                if e.errno == errno.ESRCH:
                    break
            time.sleep(0.05)
    try:
        cur = read_state(state_file)
        if cur and cur.get("pid") == pid:
            os.unlink(state_file)
    except OSError:
        pass
    return stopped


def ensure_daemon(state_dir, persist_dir, data_dir, version):
    state_file = os.path.join(state_dir, "server.json")
    # Fast path: reuse running server without acquiring lock
    info = read_state(state_file)
    if daemon_alive(info):
        return info

    lock_file = os.path.join(state_dir, "server.lock")
    with open(lock_file, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            info = read_state(state_file)
            if daemon_alive(info):
                return info

            # If a stale or outdated-fingerprint daemon exists, stop it cleanly first
            if info and info.get("pid"):
                stop_existing_daemon(state_dir)

            idle_timeout = parse_idle_timeout(os.environ.get("MDOPEN_WATCH_IDLE"))
            preferred_port = get_preferred_port()
            cmd = [
                sys.executable,
                "-B",
                os.path.abspath(__file__),
                "--daemon",
                "--state-dir", state_dir,
                "--persist-dir", persist_dir,
                "--data-dir", data_dir,
                "--version", version,
                "--idle-timeout", str(idle_timeout),
                "--port", str(preferred_port),
            ]
            log_file = os.path.join(state_dir, "server.log")
            log_fd = os.open(log_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with open(os.devnull, "rb") as devnull_r, open(os.devnull, "wb") as devnull_w:
                    proc = subprocess.Popen(
                        cmd,
                        stdin=devnull_r,
                        stdout=devnull_w,
                        stderr=log_fd,
                        start_new_session=True,
                        close_fds=True,
                    )
            finally:
                os.close(log_fd)

            def _read_startup_log():
                try:
                    with open(log_file, "r", encoding="utf-8", errors="replace") as f:
                        msg = f.read(1024).strip()
                    return (": " + msg) if msg else ""
                except OSError:
                    return ""

            deadline = time.monotonic() + STARTUP_TIMEOUT
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError(
                        "watch server exited prematurely (code %d)%s"
                        % (proc.returncode, _read_startup_log())
                    )
                info = read_state(state_file)
                if info and info.get("pid") == proc.pid and daemon_alive(info):
                    return info
                time.sleep(0.03)
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
            raise RuntimeError(
                "timed out waiting for watch server to start%s" % _read_startup_log()
            )
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def run_daemon(args):
    global threading
    import threading
    state_file = os.path.join(args.state_dir, "server.json")
    persist_dir = args.persist_dir or get_persist_dir()
    token = secrets.token_hex(32)
    doc_secret = load_or_create_doc_secret(persist_dir)
    state = ServerState(
        data_dir=args.data_dir,
        state_dir=args.state_dir,
        persist_dir=persist_dir,
        token=token,
        doc_secret=doc_secret,
        idle_timeout=args.idle_timeout,
        version=args.version,
    )
    state.load_registry()
    httpd = _create_http_server(state, preferred_port=args.port)
    state.httpd = httpd
    state.port = httpd.server_address[1]

    def _handle_sig(_signum, _frame):
        state.request_shutdown()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    write_state_atomic(state_file, {
        "pid": os.getpid(),
        "port": state.port,
        "token": token,
        "version": args.version,
        "fingerprint": state.fingerprint,
        "data_dir": args.data_dir,
    })

    state.last_active_time = time.monotonic()
    watcher = threading.Thread(target=state.watcher_loop, daemon=True)
    watcher.start()

    try:
        httpd.serve_forever(poll_interval=0.25)
    finally:
        state.stop_event.set()
        httpd.server_close()
        cur = read_state(state_file)
        if cur and cur.get("pid") == os.getpid():
            try:
                os.unlink(state_file)
            except OSError:
                pass


def main(argv=None):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--start", action="store_true")
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--state-dir", default=None)
    parser.add_argument("--persist-dir", default=None)
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--version", default="dev")
    parser.add_argument("--idle-timeout", type=float, default=DEFAULT_IDLE_TIMEOUT)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--src", default=None)
    parser.add_argument("--cwd", default=None)
    parser.add_argument("--no-toc", action="store_true")

    # Everything after '--' is passed straight through to pandoc
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if "--" in raw_argv:
        split_at = raw_argv.index("--")
        own_argv = raw_argv[:split_at]
        pandoc_args = raw_argv[split_at + 1:]
    else:
        own_argv = raw_argv
        pandoc_args = []

    args = parser.parse_args(own_argv)
    state_dir = args.state_dir or get_runtime_dir()
    persist_dir = args.persist_dir or get_persist_dir()

    if args.daemon:
        run_daemon(args)
        return 0

    if args.start:
        if not args.data_dir:
            sys.stderr.write("mdopen: internal error: --data-dir is required for --start\n")
            return 2
        try:
            info = ensure_daemon(state_dir, persist_dir, args.data_dir, args.version)
        except Exception as e:
            sys.stderr.write("mdopen: %s\n" % e)
            return 1
        try:
            http_json("POST", info["port"], "/api/wake", token=info["token"], payload={}, timeout=2.0)
        except Exception:
            pass
        print("http://127.0.0.1:%d/" % info["port"])
        return 0

    if args.stop:
        stop_existing_daemon(state_dir)
        return 0

    if args.status:
        info = read_state(os.path.join(state_dir, "server.json"))
        if not daemon_alive(info):
            print("not running")
            return 1
        status, body = http_json("GET", info["port"], "/api/status", token=info["token"], timeout=2.0)
        if status == 200:
            print(json.dumps(body, indent=2))
            return 0
        return 1

    if not args.src or not args.data_dir:
        sys.stderr.write("mdopen: internal error: --src and --data-dir are required\n")
        return 2

    payload = {
        "src": args.src,
        "cwd": args.cwd or os.getcwd(),
        "data_dir": args.data_dir,
        "no_toc": args.no_toc,
        "pandoc_args": pandoc_args,
    }

    # Single-request fast path when an up-to-date daemon is already running
    status = None
    body = None
    info = read_state(os.path.join(state_dir, "server.json"))
    if info and info.get("fingerprint") == script_fingerprint() and info.get("port") and info.get("token"):
        try:
            status, body = http_json(
                "POST",
                info["port"],
                "/api/register",
                token=info["token"],
                payload=payload,
                timeout=PANDOC_TIMEOUT + 5.0,
            )
            if status == 401:
                status = None
        except Exception:
            status = None

    if status is None:
        try:
            info = ensure_daemon(state_dir, persist_dir, args.data_dir, args.version)
        except Exception as e:
            sys.stderr.write("mdopen: %s\n" % e)
            return 1
        try:
            status, body = http_json(
                "POST",
                info["port"],
                "/api/register",
                token=info["token"],
                payload=payload,
                timeout=PANDOC_TIMEOUT + 5.0,
            )
        except Exception as e:
            sys.stderr.write("mdopen: failed to register with watch server: %s\n" % e)
            return 1

    if status != 200 or not body.get("ok"):
        sys.stderr.write("mdopen: %s\n" % body.get("error", "render failed"))
        return 1

    print(body["url"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
