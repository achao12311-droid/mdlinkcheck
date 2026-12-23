# mdlinkcheck

Scans a repository's Markdown files for dead links. A single Python file (3.8+), standard library only.

## Download

**Windows:** grab `mdlinkcheck.exe` from the [latest release](https://github.com/achao12311-droid/mdlinkcheck/releases/latest) — no Python needed.

- **Double-click it:** a window asks for a folder. Drag your project folder into the window (or type its path), press Enter, and choose whether to check web links too. The window stays open with the results.
- **Drop a folder onto the exe:** checks that folder straight away.
- **From a terminal:** works like the Python version, with every option below:

```powershell
.\mdlinkcheck.exe C:\path\to\repo
```

The exe is unsigned, so SmartScreen may warn on first run ("More info" → "Run anyway"). A `.sha256` checksum is attached to each release.

**Anywhere else:** download [`mdlinkcheck.py`](mdlinkcheck.py) and run it with Python.

## Usage

```sh
python mdlinkcheck.py                  # scan the current repo
python mdlinkcheck.py path/to/repo     # scan another repo
python mdlinkcheck.py docs README.md   # specific dirs/files
python mdlinkcheck.py --offline        # skip external URLs (fast, no network)
```

Sample output:

```
README.md
  16:19    broken  docs/missing.md - file not found: docs/missing.md
  16:50    broken  docs/Guide.md#nope - anchor '#nope' not found in docs/Guide.md
  17:8     broken  docs/guide.md - case mismatch: file is 'docs/Guide.md' (breaks on case-sensitive systems)
  17:47    broken  no-such-ref - undefined reference [no-such-ref]

27 links in 3 files: 9 broken, 0 warnings, 2 skipped, 16 ok
```

Exit code: `0` clean, `1` broken links found, `2` bad arguments.

## What it checks

| Link | Check |
|---|---|
| `[x](docs/a.md)`, `![](img/b.png)`, `<a href>`, `<img src>` | target file/dir exists |
| `[x](/docs/a.md)` | resolved from the repo root |
| `[x](#setup)`, `[x](a.md#install)` | GitHub-style heading slug (incl. `-1` duplicates, setext headings, `id=`/`name=` anchors) |
| `[x](Docs/A.md)` when the file is `docs/a.md` | case mismatch (passes on Windows/macOS, 404s on GitHub/Linux) |
| `[x][ref]`, `[x][]` | reference is defined |
| `[x]()` | empty target |
| `https://…` (inline, `<autolink>`, bare, ref definitions) | HTTP status, checked in parallel; HEAD with GET fallback |

Ignored: fenced code, inline code, HTML comments, YAML front matter, `mailto:`/`tel:`/other schemes, `localhost`/`*.local`/`*.test` URLs.

HTTP 401/403/429 are reported as **warnings** (often bot-blocking, not dead), and don't fail the run unless `--strict`.

File discovery uses `git ls-files` (so `.gitignore` is respected) and falls back to walking the tree. Either way, `node_modules`, `.venv`, `vendor`, `dist`, `build` etc. are skipped.

## Options

| Flag | |
|---|---|
| `--offline` | don't check external URLs |
| `--exclude GLOB` | skip Markdown files, e.g. `--exclude "CHANGELOG.md" --exclude "docs/archive/*"` |
| `--ignore REGEX` | skip link targets, e.g. `--ignore "^https://twitter\.com"` |
| `--format text\|json\|github` | `github` prints Actions `::error` annotations |
| `--strict` | fail on warnings too |
| `--timeout N` / `--workers N` | per-URL timeout (10s) / parallel requests (16) |
| `--root DIR` | root for `/absolute` links (default: git root) |
| `--no-git` | walk the filesystem instead of `git ls-files` |
| `-v` | also list ok and skipped links |

## GitHub Actions

```yaml
- uses: actions/checkout@v4
- run: python mdlinkcheck.py --format github
```

## Tests

```sh
python -m unittest discover tests
```
