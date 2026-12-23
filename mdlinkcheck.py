#!/usr/bin/env python3
"""mdlinkcheck - scan a repository's Markdown files for dead links.

Checks:
  * relative / root-relative file links      ([x](docs/a.md), [x](/img/b.png))
  * heading anchors, in-page and cross-file  ([x](#setup), [x](a.md#install))
  * case mismatches that break on Linux/GitHub ([x](Docs/A.md) vs docs/a.md)
  * undefined reference links                ([x][missing-ref])
  * external http(s) URLs (concurrently; skip with --offline)

Pure standard library. Exit code: 0 = clean, 1 = broken links, 2 = usage error.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import fnmatch
import html
import http.client
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass

__version__ = "1.0.1"

MD_EXTS = {".md", ".markdown", ".mdown", ".mkd", ".mdx"}
DEFAULT_EXCLUDE_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", ".tox",
    ".mypy_cache", ".pytest_cache", "vendor", "target", "dist", "build",
}
SKIP_SCHEMES = {"mailto", "tel", "ftp", "ftps", "data", "javascript", "irc", "ircs",
                "file", "sms", "news", "ssh", "git", "slack", "vscode"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1", "[::1]"}
USER_AGENT = f"Mozilla/5.0 (compatible; mdlinkcheck/{__version__})"

FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})")
ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
CODE_SPAN = re.compile(r"(`+)(?!`)(.+?)(?<!`)\1(?!`)")
REF_DEF = re.compile(r"^ {0,3}\[((?:[^\]\\]|\\.)+)\]:[ \t]*(<[^>]*>|\S+)")
REF_USE = re.compile(r"(?<!\\)\[((?:[^\]\\]|\\.)*)\]\[((?:[^\]\\]|\\.)*)\]")
AUTOLINK = re.compile(r"<((?:https?:)?//[^>\s]+)>")
HTML_ATTR = re.compile(r"""\b(?:href|src)\s*=\s*(["'])(.*?)\1""", re.I)
HTML_ID = re.compile(r"""\b(?:id|name)\s*=\s*(["'])(.*?)\1""", re.I)
BARE_URL = re.compile(r"https?://[^\s<>\[\]\"'`]+")


@dataclass
class Link:
    file: str      # path relative to root, posix style
    line: int
    col: int
    target: str
    kind: str      # inline | image | ref-def | html | autolink | bare | ref-use


@dataclass
class Result:
    link: Link
    status: str    # ok | broken | warn | skipped
    message: str


# --------------------------------------------------------------------------- parsing

def iter_lines(text: str):
    """Yield (lineno, line, in_code) - in_code is True for front matter and fenced code."""
    lines = text.splitlines()
    fence = None
    start = 0
    if lines and lines[0].strip() == "---":           # YAML front matter
        for i in range(1, len(lines)):
            if lines[i].strip() in ("---", "..."):
                for j in range(i + 1):
                    yield j + 1, lines[j], True
                start = i + 1
                break
    for i in range(start, len(lines)):
        line = lines[i]
        if fence:
            yield i + 1, line, True
            stripped = line.strip()
            if stripped and set(stripped) == {fence[0]} and len(stripped) >= len(fence) \
                    and len(line) - len(line.lstrip(" ")) <= 3:
                fence = None
            continue
        m = FENCE_OPEN.match(line)
        if m and not (m.group(1)[0] == "`" and "`" in line[m.end():]):
            fence = m.group(1)
            yield i + 1, line, True
            continue
        yield i + 1, line, False


def blank(m: re.Match) -> str:
    return " " * len(m.group(0))


def mask_line(line: str, in_comment: bool) -> tuple[str, bool]:
    """Blank out HTML comments and inline code spans, preserving columns."""
    out, i = [], 0
    while i < len(line):
        if in_comment:
            j = line.find("-->", i)
            if j == -1:
                out.append(" " * (len(line) - i))
                i = len(line)
            else:
                out.append(" " * (j + 3 - i))
                i, in_comment = j + 3, False
        else:
            j = line.find("<!--", i)
            if j == -1:
                out.append(line[i:])
                i = len(line)
            else:
                out.append(line[i:j])
                i, in_comment = j, True
    return CODE_SPAN.sub(blank, "".join(out)), in_comment


def find_open_bracket(s: str, close: int) -> int:
    depth = 0
    for i in range(close, -1, -1):
        if i > 0 and s[i - 1] == "\\":
            continue
        if s[i] == "]":
            depth += 1
        elif s[i] == "[":
            depth -= 1
            if depth == 0:
                return i
    return -1


def parse_dest(s: str, i: int):
    """Parse a link destination starting at s[i]; return (dest, start_index) or None."""
    n = len(s)
    while i < n and s[i] in " \t":
        i += 1
    if i < n and s[i] == "<":
        j = s.find(">", i + 1)
        return (s[i + 1:j], i + 1) if j != -1 else None
    depth, j = 0, i
    while j < n:
        c = s[j]
        if c == "\\" and j + 1 < n:
            j += 2
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            if depth == 0:
                break
            depth -= 1
        elif c in " \t":
            break
        j += 1
    rest = s[j:].lstrip()
    if j < n and not rest.startswith((")", '"', "'", "(")):
        return None
    return s[i:j], i


def norm_label(label: str) -> str:
    return " ".join(label.lower().split())


def extract_links(rel: str, text: str) -> list[Link]:
    links: list[Link] = []
    defs: set[str] = set()
    uses: list[tuple[int, int, str]] = []
    in_comment = False
    for lineno, raw, in_code in iter_lines(text):
        if in_code:
            continue
        line, in_comment = mask_line(raw, in_comment)
        taken: list[tuple[int, int]] = []

        def add(col0: int, target: str, kind: str):
            links.append(Link(rel, lineno, col0 + 1, target, kind))
            taken.append((col0, col0 + len(target)))

        m = REF_DEF.match(line)
        if m:
            label, dest = m.group(1), m.group(2)
            defs.add(norm_label(label))
            if not label.startswith("^"):
                col = m.start(2) + (1 if dest.startswith("<") else 0)
                add(col, dest.strip("<>"), "ref-def")
        for m in re.finditer(r"\]\(", line):
            ob = find_open_bracket(line, m.start())
            if ob == -1:
                continue
            parsed = parse_dest(line, m.end())
            if parsed is None:
                continue
            dest, col = parsed
            add(col, dest, "image" if ob > 0 and line[ob - 1] == "!" else "inline")
        for m in AUTOLINK.finditer(line):
            add(m.start(1), m.group(1), "autolink")
        for m in HTML_ATTR.finditer(line):
            add(m.start(2), html.unescape(m.group(2)), "html")
        for m in REF_USE.finditer(line):
            if line[m.end():m.end() + 1] == "(":
                continue
            label = m.group(2) or m.group(1)
            if label and not label.startswith("^"):
                uses.append((lineno, m.start(2) + 1, label))
        for m in BARE_URL.finditer(line):
            s = m.start()
            if any(a <= s < b for a, b in taken):
                continue
            url = m.group(0).rstrip(".,;:!?*_~")
            while url.endswith(")") and url.count(")") > url.count("("):
                url = url[:-1]
            links.append(Link(rel, lineno, s + 1, url, "bare"))
    for lineno, col, label in uses:
        if norm_label(label) not in defs:
            links.append(Link(rel, lineno, col, label, "ref-use"))
    return links


def slugify(text: str) -> str:
    """GitHub-style heading slug."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]*)\]\[[^\]]*\]", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text).replace("`", "").strip().lower()
    keep = []
    for ch in text:
        cat = unicodedata.category(ch)
        if ch in " -" or cat[0] in "LMN" or cat == "Pc":
            keep.append(ch)
    return "".join(keep).replace(" ", "-")


def extract_anchors(text: str) -> set[str]:
    anchors: set[str] = set()
    counts: dict[str, int] = {}

    def add_heading(title: str):
        slug = slugify(title)
        n = counts.get(slug, 0)
        counts[slug] = n + 1
        anchors.add(slug if n == 0 else f"{slug}-{n}")

    prev, prev_code = "", True
    for _, line, in_code in iter_lines(text):
        if not in_code:
            m = ATX.match(line)
            if m:
                add_heading(m.group(2) or "")
            elif SETEXT.match(line) and prev.strip() and not prev_code \
                    and not ATX.match(prev) and not SETEXT.match(prev):
                add_heading(prev.strip())
            for m in HTML_ID.finditer(line):
                anchors.add(m.group(2))
        prev, prev_code = line, in_code
    return {a.lower() for a in anchors}


# --------------------------------------------------------------------------- checking

class LocalChecker:
    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        self._anchors: dict[str, set[str]] = {}
        self._listdir: dict[str, set[str]] = {}

    def anchors_for(self, path: str) -> set[str]:
        if path not in self._anchors:
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    self._anchors[path] = extract_anchors(f.read())
            except OSError:
                self._anchors[path] = set()
        return self._anchors[path]

    def rel(self, path: str) -> str:
        r = os.path.relpath(path, self.root)
        return r.replace(os.sep, "/")

    def case_mismatch(self, path: str):
        """Return the on-disk spelling if `path` only exists via case-insensitivity."""
        rel = os.path.relpath(path, self.root)
        if rel.startswith(".."):
            return None
        cur, fixed, bad = self.root, [], False
        for part in rel.split(os.sep):
            if part in ("", "."):
                continue
            if cur not in self._listdir:
                try:
                    self._listdir[cur] = set(os.listdir(cur))
                except OSError:
                    return None
            names = self._listdir[cur]
            if part not in names:
                match = next((n for n in names if n.lower() == part.lower()), None)
                if match is None:
                    return None
                part, bad = match, True
            fixed.append(part)
            cur = os.path.join(cur, part)
        return "/".join(fixed) if bad else None

    def check(self, link: Link, src_abs: str) -> Result:
        target = link.target.strip()
        path_part, _, frag = target.partition("#")
        path_part = path_part.split("?", 1)[0]
        frag = urllib.parse.unquote(frag)
        if not path_part:                                     # in-page anchor
            dest = src_abs
        else:
            p = urllib.parse.unquote(path_part)
            base = self.root if p.startswith("/") else os.path.dirname(src_abs)
            dest = os.path.normpath(os.path.join(base, p.lstrip("/")))
            if not os.path.exists(dest):
                return Result(link, "broken", f"file not found: {self.rel(dest)}")
            real = self.case_mismatch(dest)
            if real:
                return Result(link, "broken",
                              f"case mismatch: file is '{real}' (breaks on case-sensitive systems)")
        if frag and os.path.isfile(dest) and os.path.splitext(dest)[1].lower() in MD_EXTS:
            if frag.lower() not in self.anchors_for(dest):
                where = "this file" if dest == src_abs else self.rel(dest)
                return Result(link, "broken", f"anchor '#{frag}' not found in {where}")
        if os.path.relpath(dest, self.root).startswith(".."):
            return Result(link, "warn", "points outside the repository")
        return Result(link, "ok", "")


def check_url(url: str, timeout: float) -> tuple[str, str]:
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    ctx = ssl.create_default_context()
    last = ""
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(url, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
                return "ok", f"HTTP {r.status}"
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if method == "HEAD":          # many servers mishandle HEAD; confirm with GET
                continue
            if e.code in (401, 403, 429, 999):
                return "warn", f"{last} (needs auth, rate-limited, or blocks bots)"
            return "broken", last
        except (urllib.error.URLError, socket.timeout, TimeoutError, ssl.SSLError,
                http.client.HTTPException, ConnectionError, ValueError) as e:
            reason = getattr(e, "reason", e)
            last = f"{type(reason).__name__}: {reason}" if not isinstance(reason, str) else reason
            if method == "HEAD":
                continue
            return "broken", last
    return "broken", last


def classify(target: str) -> str:
    t = target.strip()
    if not t:
        return "empty"
    if t.startswith("//"):
        return "external"
    scheme = urllib.parse.urlsplit(t).scheme.lower()
    if scheme in ("http", "https"):
        return "external"
    if len(scheme) > 1:                          # len 1 = Windows drive letter
        return "skip"
    return "local"


# --------------------------------------------------------------------------- discovery

def git_root(start: str):
    d = os.path.abspath(start if os.path.isdir(start) else os.path.dirname(start))
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def git_ls_files(root: str):
    try:
        out = subprocess.run(["git", "-C", root, "ls-files", "-co", "--exclude-standard", "-z"],
                             capture_output=True, check=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return [os.path.join(root, *p.split("/")) for p in out.decode("utf-8", "replace").split("\0")
            if p and not DEFAULT_EXCLUDE_DIRS.intersection(p.split("/")[:-1])]


def find_markdown(paths: list[str], root: str, excludes: list[str], use_git: bool) -> list[str]:
    files: list[str] = []
    git_files = git_ls_files(root) if use_git and git_root(root) else None
    for p in paths:
        p = os.path.abspath(p)
        if os.path.isfile(p):
            files.append(p)
        elif git_files is not None:
            prefix = p.rstrip(os.sep) + os.sep
            files += [f for f in git_files if (f.startswith(prefix) or p == root)
                      and os.path.splitext(f)[1].lower() in MD_EXTS]
        else:
            for dirpath, dirnames, filenames in os.walk(p):
                dirnames[:] = sorted(d for d in dirnames if d not in DEFAULT_EXCLUDE_DIRS)
                files += [os.path.join(dirpath, f) for f in sorted(filenames)
                          if os.path.splitext(f)[1].lower() in MD_EXTS]
    seen, result = set(), []
    for f in files:
        rel = os.path.relpath(f, root).replace(os.sep, "/")
        if f in seen or any(fnmatch.fnmatch(rel, pat) for pat in excludes):
            continue
        if not os.path.isfile(f):
            continue
        seen.add(f)
        result.append(f)
    return sorted(result)


# --------------------------------------------------------------------------- main

def run(args) -> int:
    first = args.paths[0]
    if not os.path.exists(first):
        print(f"mdlinkcheck: path not found: {first}", file=sys.stderr)
        return 2
    root = os.path.abspath(args.root or git_root(first) or
                           (first if os.path.isdir(first) else os.path.dirname(first) or "."))
    files = find_markdown(args.paths, root, args.exclude, not args.no_git)
    ignore = [re.compile(p) for p in args.ignore]
    checker = LocalChecker(root)

    results: list[Result] = []
    external: dict[str, list[Link]] = {}
    for path in files:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
        rel = checker.rel(path)
        for link in extract_links(rel, text):
            if any(rx.search(link.target) for rx in ignore):
                results.append(Result(link, "skipped", "ignored by --ignore"))
                continue
            if link.kind == "ref-use":
                results.append(Result(link, "broken", f"undefined reference [{link.target}]"))
                continue
            kind = classify(link.target)
            if kind == "empty":
                results.append(Result(link, "broken", "empty link target"))
            elif kind == "skip":
                results.append(Result(link, "skipped", "non-http scheme"))
            elif kind == "local":
                results.append(checker.check(link, path))
            else:
                url = urllib.parse.urldefrag(
                    "https:" + link.target if link.target.startswith("//") else link.target)[0]
                host = (urllib.parse.urlsplit(url).hostname or "").lower()
                if args.offline:
                    results.append(Result(link, "skipped", "external (offline)"))
                elif host in LOCAL_HOSTS or host.endswith((".localhost", ".local", ".test")):
                    results.append(Result(link, "skipped", "local host"))
                else:
                    external.setdefault(url, []).append(link)

    if external:
        if args.format == "text" and sys.stderr.isatty():
            print(f"Checking {len(external)} external URLs...", file=sys.stderr)
        with cf.ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {pool.submit(check_url, u, args.timeout): u for u in external}
            for fut in cf.as_completed(futures):
                status, msg = fut.result()
                for link in external[futures[fut]]:
                    results.append(Result(link, status, msg if status != "ok" else ""))

    results.sort(key=lambda r: (r.link.file, r.link.line, r.link.col))
    broken = [r for r in results if r.status == "broken"]
    warns = [r for r in results if r.status == "warn"]
    report(results, args, len(files))
    return 1 if broken or (args.strict and warns) else 0


def report(results: list[Result], args, nfiles: int):
    counts = {s: sum(r.status == s for r in results) for s in ("ok", "broken", "warn", "skipped")}
    shown = [r for r in results if r.status in ("broken", "warn") or args.verbose]
    if args.format == "json":
        json.dump({"files": nfiles, "summary": counts,
                   "results": [dict(asdict(r.link), status=r.status, message=r.message)
                               for r in shown]}, sys.stdout, indent=2)
        print()
        return
    if args.format == "github":
        for r in shown:
            if r.status in ("broken", "warn"):
                level = "error" if r.status == "broken" else "warning"
                print(f"::{level} file={r.link.file},line={r.link.line},col={r.link.col}"
                      f"::{r.link.target} - {r.message}")
    else:
        color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
        if color and os.name == "nt":
            os.system("")                                    # enable ANSI on Windows
        paint = {"broken": "31", "warn": "33", "ok": "32", "skipped": "90"}

        def c(s, code):
            return f"\033[{code}m{s}\033[0m" if color else s

        current = None
        for r in shown:
            if r.link.file != current:
                current = r.link.file
                print(c(current, "1"))
            loc = f"{r.link.line}:{r.link.col}"
            msg = f" - {r.message}" if r.message else ""
            print(f"  {loc:<8} {c(f'{r.status:<7}', paint[r.status])} {r.link.target}{msg}")
        if shown:
            print()
    total = sum(counts.values())
    line = (f"{total} links in {nfiles} files: {counts['broken']} broken, "
            f"{counts['warn']} warnings, {counts['skipped']} skipped, {counts['ok']} ok")
    print(line, file=sys.stderr if args.format != "text" else sys.stdout)


def launched_in_own_window() -> bool:
    """True when started by double-clicking (or dropping a folder on) the exe in Explorer.

    Explorer gives the program a fresh console that closes as soon as it exits. The console
    is then shared only with our own process(es): one for a plain script, two for a
    PyInstaller one-file exe (bootloader + Python). Started from a terminal, the shell
    shares it too.
    """
    if os.name != "nt" or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return False
    try:
        import ctypes
        pids = (ctypes.c_uint32 * 16)()
        count = ctypes.windll.kernel32.GetConsoleProcessList(pids, 16)
    except (OSError, AttributeError):
        return False
    return 0 < count <= (2 if getattr(sys, "frozen", False) else 1)


def ask(prompt: str):
    try:
        return input(prompt)
    except EOFError:
        return None


def interactive(paths: list[str]) -> int:
    """Prompt for a folder, show results, and keep the window open."""
    print(f"mdlinkcheck {__version__} - find dead links in Markdown files\n")
    code = 0
    while True:
        if paths:                                # folder was dropped onto the exe
            argv, paths = list(paths), []
        else:
            path = ask("Drag a folder into this window (or type its path), then press Enter:\n> ")
            if path is None:
                return code
            path = path.strip().strip('"').strip("'").strip()
            if not path:
                continue
            if not os.path.exists(path):
                print(f"Not found: {path}\n")
                continue
            answer = ask("Also check web links? Needs internet, slower. [Y/n] ")
            if answer is None:
                return code
            argv = [path] + (["--offline"] if answer.strip().lower().startswith("n") else [])
        print()
        try:
            code = cli(argv)
        except SystemExit as e:                  # argparse errors
            code = e.code if isinstance(e.code, int) else 2
        print()
        if ask("Press Enter to check another folder, or close this window. ") is None:
            return code
        print()


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    if argv is None and launched_in_own_window():
        return interactive([a for a in sys.argv[1:] if not a.startswith("-")])
    return cli(argv)


def cli(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="mdlinkcheck",
                                 description="Scan a repository's Markdown files for dead links.")
    ap.add_argument("paths", nargs="*", default=["."], help="files or directories (default: .)")
    ap.add_argument("--root", help="repo root for /absolute links (default: git root of first path)")
    ap.add_argument("--offline", action="store_true", help="don't check external URLs")
    ap.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                    help="skip Markdown files matching GLOB (repo-relative, repeatable)")
    ap.add_argument("--ignore", action="append", default=[], metavar="REGEX",
                    help="skip link targets matching REGEX (repeatable)")
    ap.add_argument("--timeout", type=float, default=10.0, help="seconds per URL (default 10)")
    ap.add_argument("--workers", type=int, default=16, help="parallel URL checks (default 16)")
    ap.add_argument("--format", choices=("text", "json", "github"), default="text",
                    help="output format; 'github' emits Actions annotations")
    ap.add_argument("--strict", action="store_true", help="exit 1 on warnings too")
    ap.add_argument("--no-git", action="store_true",
                    help="walk the filesystem instead of using git ls-files")
    ap.add_argument("-v", "--verbose", action="store_true", help="also list ok/skipped links")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
