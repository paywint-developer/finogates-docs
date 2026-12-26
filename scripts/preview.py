"""Preview the docs locally, offline, exactly as they will publish.

    python scripts/preview.py            # http://localhost:3000 (next free port if busy)
    python scripts/preview.py --no-open  # don't open a browser

The published site reads the API reference from the sandbox server (``api.openapi``
in docs.json). This preview reads the committed copies instead
(``open-api-collection-test.json`` and ``open-api-v2-collection-test.json``), so the
API pages need no server.

How: it copies the docs into ``.preview/`` (git-ignored) and runs ``mint dev``
there. docs.json is copied with ``api.openapi`` pointed at the local copies. Every
second it copies again whatever you saved, added or deleted, so edits show at once.
The repo's own docs.json is never changed. (Copies, not links: Mintlify mirrors a
linked folder as a symlink, which Windows refuses without admin rights.)

Pages change at once because ``preview_cache.py`` sits in front of ``mint dev`` and
keeps each page's data. For the first two minutes or so it's still loading them.

Refresh the spec copies when the backend changes:

    python scripts/api_docs_audit.py snapshot --source app@production

Needs the Mintlify CLI: ``npm i -g mint``.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

from preview_cache import Cache, free_port

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / ".preview"
SPECS = ["open-api-collection-test.json", "open-api-v2-collection-test.json"]
# .mintignore keeps the spec copies off the published site; the preview needs them.
SKIP = {".git", ".preview", ".claude", ".mintlify", ".mintignore", "node_modules", "scripts", "docs.json"}


def sources() -> dict[str, float]:
    """Every file the preview copies (path relative to the repo) → its last change."""
    found: dict[str, float] = {}
    for item in ROOT.iterdir():
        if item.name in SKIP or item.name in SPECS:
            continue
        files = [item] if item.is_file() else [f for f in item.rglob("*") if f.is_file()]
        for f in files:
            found[f.relative_to(ROOT).as_posix()] = f.stat().st_mtime
    return found


def copy(rel: str) -> None:
    target = OUT / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / rel, target)


def write_config() -> None:
    cfg = json.loads((ROOT / "docs.json").read_text(encoding="utf-8"))
    cfg.setdefault("api", {})["openapi"] = [f"/{name}" for name in SPECS]
    (OUT / "docs.json").write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    for name in SPECS:
        shutil.copy2(ROOT / name, OUT / name)


def clear_out() -> None:
    if not OUT.exists():
        return
    for child in OUT.iterdir():
        # A link left by an older version of this script: remove the link only.
        if child.is_symlink() or getattr(child, "is_junction", lambda: False)():
            os.rmdir(child) if child.is_dir() else child.unlink()
        elif child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()


def build() -> dict[str, float]:
    clear_out()
    OUT.mkdir(exist_ok=True)
    seen = sources()
    for rel in seen:
        copy(rel)
    write_config()
    return seen


def pages() -> list[str]:
    """Every page in the sidebar, in order."""
    found: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, list):
            for item in node:
                found.append(item) if isinstance(item, str) else walk(item)
        elif isinstance(node, dict):
            if isinstance(node.get("root"), str):
                found.append(node["root"])
            for name in ("tabs", "groups", "pages"):
                walk(node.get(name))

    walk(json.loads((ROOT / "docs.json").read_text(encoding="utf-8"))["navigation"])
    return found


def watch(seen: dict[str, float], stop: threading.Event, cache: Cache) -> None:
    config = [ROOT / "docs.json", *(ROOT / n for n in SPECS)]
    config_seen = {f: f.stat().st_mtime for f in config}
    while not stop.wait(1):
        try:
            now = sources()
            changed = [rel for rel, mtime in now.items() if seen.get(rel) != mtime]
            for rel in changed:
                copy(rel)
                # A page: forget that one. Anything else (CSS, a picture): forget all.
                cache.forget(rel.removesuffix(".mdx") if rel.endswith(".mdx") else None)
            for rel in seen.keys() - now.keys():
                (OUT / rel).unlink(missing_ok=True)
            seen = now
            if any(f.stat().st_mtime != config_seen[f] for f in config):
                config_seen = {f: f.stat().st_mtime for f in config}
                write_config()
                cache.pages = pages()
                cache.forget()
                print("preview: docs.json reloaded", flush=True)
        except (OSError, json.JSONDecodeError) as exc:  # a file mid-save; try next second
            print(f"preview: skipped a sync ({exc})", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="Preview the docs locally, offline.")
    ap.add_argument("--no-open", action="store_true", help="do not open a browser")
    args = ap.parse_args()

    mint = shutil.which("mint") or shutil.which("mintlify")
    if not mint:
        sys.exit("Mintlify CLI not found. Install it with: npm i -g mint")

    seen = build()
    port = free_port(3000)
    upstream = free_port(3400)
    cache = Cache(port, upstream, pages())
    cache.start()
    cmd = [mint, "dev", "--no-open", "--port", str(upstream)]
    stop = threading.Event()
    threading.Thread(target=watch, args=(seen, stop, cache), daemon=True).start()
    print(f"preview: open http://localhost:{port} (ready in about a minute)", flush=True)
    if not args.no_open:
        threading.Timer(60, webbrowser.open, [f"http://localhost:{port}"]).start()
    try:
        return subprocess.call(cmd, cwd=OUT)
    except KeyboardInterrupt:
        return 0
    finally:
        stop.set()


if __name__ == "__main__":
    sys.exit(main())
