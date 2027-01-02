# mdopen

Render GitHub-Flavored Markdown to a single self-contained HTML5 file built for
long, table-heavy documents: fixed TOC sidebar, readable prose measure (~800px),
full-width scrollable tables, syntax highlighting, dark mode, and print styles.

Zero JavaScript and zero network requests by default, with **pandoc ≥ 3.0** as
the only dependency. Optional `--watch` mode adds zero-flicker live reload via a
shared local Python 3 server.

## Quick start

```sh
mdopen notes.md                   # render to a temp dir and open in browser
mdopen -w notes.md                # open with live reload (reuses one local server)
cat notes.md | mdopen -           # preview Markdown from stdin
mdopen --no-open notes.md         # -> notes.html next to the source
mdopen notes.md out.html          # write to an explicit path (without opening)
mdopen notes.md -o out.html       # same, via -o/--output
mdopen --open notes.md out.html   # write to out.html and open in browser
mdopen notes.md -M lang=zh-CN     # pass any pandoc option through
```

## Installation

### Homebrew (macOS & Linux)

```sh
brew install tangentyh/tap/mdopen
```

Or tap once and install:

```sh
brew tap tangentyh/tap
brew install mdopen
```

### From a release tarball

Download `mdopen-<version>.tar.gz` from
[Releases](https://github.com/tangentyh/mdopen/releases), unpack, and install:

```sh
tar xzf mdopen-1.1.0.tar.gz
cd mdopen-1.1.0
make install                 # installs to /usr/local by default
# or: make install PREFIX="$HOME/.local"
```

### From a git checkout

```sh
make install PREFIX="$HOME/.local"
```

Or run directly without installing — symlinks are resolved automatically, so you
can also symlink `bin/mdopen` onto your `PATH`:

```sh
ln -s /path/to/mdopen/bin/mdopen "$HOME/.local/bin/mdopen"
```

Uninstall with `make uninstall` (passing the same `PREFIX` if customized).

## Requirements

- **pandoc ≥ 3.0** (uses `embed-resources: true` and `${.}` relative defaults paths).
- **POSIX `sh`** (tested on macOS and Linux; no Node or build step).
- **Python 3.8+** *(optional, stdlib only)* — only required for `-w`/`--watch`.

## Usage

```
usage: mdopen [options] SRC.md [OUT.html] [pandoc args...]

By default, renders to a temp directory and opens the result in the browser.
Passing OUT.html or -o/--output writes to that path without opening (add
--open to also open it).

  -o, --output FILE   write HTML to FILE (use '-' for stdout; implies --no-open)
  -w, --watch         live-reload on file changes via a shared local server
  -s, --start         start (or restore) the background watch server and exit
      --stop          stop the background watch server and exit
  --open              open the rendered HTML in the browser (default without -o)
  --no-open           write SRC.html next to source without opening (with -w: print URL only)
  --no-toc            disable the table of contents sidebar
  -V, --version       print version and exit
  -h, --help          print this help and exit
```

### Common options and patterns

- **Language & TOC label:** HTML `lang` defaults to `en` (TOC heading `"Contents"`).
  Pass `-M lang=zh-CN` (or set `lang: zh-CN` in YAML frontmatter) for Chinese
  documents — the TOC heading automatically switches to `"目录"`. Override the
  heading for any language with `-M toc-title="On this page"`.
- **Preview vs. keep:** By default, `mdopen notes.md` writes into a fresh temp
  directory per run (`$TMPDIR/mdopen-<name>.XXXXXX/`) and opens it in the
  browser so nothing is left next to your source and rebuilds never collide with
  an open tab. Pass `--no-open` to write `notes.html` next to the source instead,
  or pass an explicit output path (`notes.md out.html` / `-o out.html`) to save
  without opening. Combine `--open` with an explicit output path
  (`--open notes.md preview.html` or `--open -o preview.html notes.md`) to keep
  the file and open it.
- **Live reload (`-w` / `--watch`):** `mdopen -w notes.md` starts (or reuses) a
  single per-user localhost HTTP/SSE server on a stable preferred port
  (configurable via `MDOPEN_WATCH_PORT`, falling back to an ephemeral port if
  busy), opens `http://127.0.0.1:<port>/doc/<id>/`, and returns immediately.
  Multiple `mdopen -w` invocations share that one server; edits patch `<main>`
  and `#TOC` in place (preserving scroll and table scroll position), referenced
  local images refresh without re-running pandoc, and unchanged saves are
  skipped via content hashing. Document IDs and registrations are persisted
  (under `$XDG_STATE_HOME/mdopen` / `~/.local/state/mdopen`, or
  `MDOPEN_STATE_DIR`) and lazily restored on restart, so existing browser tabs
  keep the same URL across restarts, upgrades, and reboots once the server is
  started again (with `mdopen -s` / `mdopen --start` or any `mdopen -w`). Open
  tabs reconnect automatically on wake/visibility change
  and show a dismissible status pill if the server is stopped. Only documents
  with open browser tabs are watched, and the server exits automatically after
  all tabs close (default idle timeout: 5 minutes with sleep/wake grace,
  configurable via `MDOPEN_WATCH_IDLE`, set `MDOPEN_WATCH_IDLE=0` to disable,
  or stop immediately with `mdopen --stop`). Pass `--no-open` with `-w` to print
  the URL without launching a browser.
- **Standard input / output:** Use `-` as the input to read from stdin (opens in
  the browser by default), and `-o -` to write HTML to stdout:
  ```sh
  cat notes.md | mdopen -
  cat notes.md | mdopen - -o out.html
  cat notes.md | mdopen - -o - > out.html
  ```
- **Local images:** Relative image paths are automatically resolved against the
  source file's directory (and then the current working directory) and embedded
  as data URIs. Pass `--resource-path=...` to override.
- **Raw pandoc invocation:** Because `doc.yaml` uses `${.}` paths, you can invoke
  pandoc directly from any directory without `mdopen`:
  ```sh
  pandoc doc.md --defaults=/usr/local/share/mdopen/doc.yaml -o doc.html
  ```

## What you get

- **Single portable file:** `embed-resources: true` inlines CSS and local images,
  so the output `.html` works offline, in email, or in a gist with no sidecar files.
- **TOC sidebar (`--toc --toc-depth=3`):** Fixed on wide screens, collapsing to a
  scroll box above the content below 900px, and omitted automatically when a
  document has no headings or `--no-toc` is passed.
- **Prose at ~800px, tables at full column width:** All prose blocks, headings,
  code blocks, figures, and footnotes share one centered reading measure; tables
  expand across the full column.
- **Table readability:** `doc.lua` wraps every table in
  `<div class="table-wrap" tabindex="0">` with edge scroll shadows. Header cells
  and inline `code` inside tables wrap instead of inflating `min-width`, cells use
  `overflow-wrap: break-word` (not `anywhere`) to avoid single-character columns,
  and dense tables (10+ columns) step down one type size via `:has()`.
- **No duplicate title:** `template.html5` omits pandoc's title block; your
  document's `# H1` serves as the visible title and `doc.lua` mirrors it into
  `<title>` when no `title` metadata is set.
- **Syntax highlighting, dark mode, and print:** Fenced code blocks use pandoc's
  built-in highlighting with dark-mode-adjusted token colors via
  `prefers-color-scheme: dark`, while `@media print` forces light colors, hides
  the sidebar, and keeps tables intact where they fit.

## Layout

| Path | Role |
| --- | --- |
| `bin/mdopen` | CLI entry point: options, open-by-default preview, resource paths, pandoc invocation |
| `share/mdopen/doc.yaml` | Pandoc defaults (`gfm` → `html5`, standalone, embed-resources, toc) |
| `share/mdopen/template.html5` | Minimal HTML5 template (`<nav id="TOC">` + `<main>`) |
| `share/mdopen/doc.lua` | Wraps tables in `.table-wrap`; falls back to first `# H1` for `<title>` |
| `share/mdopen/doc.css` | Layout, typography, table wrapping, dark mode, and print styles |
| `share/mdopen/watch.py` | Optional shared localhost HTTP + SSE hot-reload server for `--watch` |
| `Makefile` | `install`, `uninstall`, `test`, `lint`, `dist`, `clean` |

## Development

```sh
make lint    # shellcheck on bin/mdopen and test/run.sh
make test    # end-to-end test suite (POSIX sh + pandoc)
make dist    # build dist/mdopen-<version>.tar.gz + .sha256
```

## License

[MIT](LICENSE)
