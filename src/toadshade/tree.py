"""The tree above the bundles (SPEC §7a): where the root is, the manifest,
and the derived index.

A **tree** is a directory with `toadshade.json` at its top, `content/` for
the bundles and `_site/` for everything else. The tools also accept a bare
directory of bundles with no manifest, as 0.1 did, and a single bundle
directory. `locate()` tells the three apart.

The index (`index.json`) is a listing of every bundle, derived from the
bundles and never hand-edited; `toadshade status` checks it against them,
which is the rule that nothing may live only in the index (SPEC §1).
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from .bundle import Bundle, find_bundles, is_bundle

FORMAT_VERSION = "0.2"
MANIFEST = "toadshade.json"
INDEX = "index.json"


@dataclass
class Tree:
    """What `locate()` found.

    `root` is the tree root when there is one (a `toadshade.json`, or a
    `content/` directory, sits there), else None. `content` is the directory
    the bundles are under: `root/content`, or the directory that was given.
    `bundle` is set when the path is itself a single bundle.
    """

    given: Path
    root: Path | None
    content: Path
    bundle: Path | None = None

    @property
    def base(self) -> Path:
        """What index paths are relative to: the tree root, else `content`."""
        return self.root if self.root is not None else self.content

    @property
    def manifest_path(self) -> Path:
        return self.base / MANIFEST

    @property
    def index_path(self) -> Path:
        return self.base / INDEX

    def manifest(self) -> dict | None:
        return read_manifest(self.base)

    def bundles(self) -> list:
        return list(find_bundles(self.content))


def locate(path) -> Tree:
    path = Path(path)
    if read_manifest(path) is not None or (path / "content").is_dir():
        return Tree(given=path, root=path, content=path / "content")
    if is_bundle(path):
        return Tree(given=path, root=None, content=path, bundle=path)
    return Tree(given=path, root=None, content=path)


def read_manifest(base) -> dict | None:
    path = Path(base) / MANIFEST
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    # A bundle named `toadshade` has a `toadshade.json` too; a manifest has
    # no `slug` and does say what layout it was written in.
    if not isinstance(data, dict) or "slug" in data:
        return None
    return data


# -- the content hash ---------------------------------------------------------


def content_hash(bundle_path) -> str:
    """SHA-256 over the authored files of a bundle: `{slug}.json`, `{slug}.md`
    and every file under `assets/`, in sorted path order, each preceded by
    its relative path. The generated `{slug}.html` is excluded. A replaced
    image changes the hash as surely as an edited sentence does."""
    bundle_path = Path(bundle_path)
    slug = bundle_path.name
    files = [bundle_path / f"{slug}.json", bundle_path / f"{slug}.md"]
    assets = bundle_path / "assets"
    if assets.is_dir():
        files.extend(sorted(p for p in assets.rglob("*") if p.is_file()))
    digest = hashlib.sha256()
    for file in files:
        if not file.is_file():
            continue
        digest.update(file.relative_to(bundle_path).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(file.read_bytes())
        digest.update(b"\0")
    return "sha256:" + digest.hexdigest()


# -- the index -----------------------------------------------------------------


def index_entry(bundle: Bundle, base: Path) -> dict:
    data = bundle.data
    try:
        path = bundle.path.resolve().relative_to(Path(base).resolve()).as_posix()
    except ValueError:
        path = bundle.path.as_posix()
    entry = {
        "path": path,
        "slug": bundle.slug,
        "alias": data.get("alias"),
        "title": data.get("title"),
        "type": data.get("type"),
    }
    if data.get("parent") is not None:
        entry["parent"] = data["parent"]
    if data.get("order") is not None:
        entry["order"] = data["order"]
    entry["hash"] = content_hash(bundle.path)
    return entry


def build_index(root) -> dict:
    """The listing `index.json` should contain for the tree at `root`
    (a tree root or a bare content directory), sorted by alias so an
    unchanged tree gives an unchanged list."""
    tree = locate(root)
    entries = [index_entry(bundle, tree.base) for bundle in tree.bundles()]
    entries.sort(key=lambda e: (e.get("alias") or "", e["path"]))
    return {
        "toadshade": FORMAT_VERSION,
        "generated": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "bundles": entries,
    }


def write_index(root) -> Path:
    tree = locate(root)
    index = build_index(root)
    tree.base.mkdir(parents=True, exist_ok=True)
    tree.index_path.write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return tree.index_path


def read_index(root) -> dict | None:
    tree = locate(root)
    if not tree.index_path.exists():
        return None
    try:
        data = json.loads(tree.index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


#: What `diff_index` reports, in the order SPEC §6 lists them.
DRIFT_KINDS = ("added", "removed", "moved", "retitled", "re-parented", "re-ordered", "changed")


def diff_index(stored: dict, fresh: dict) -> list:
    """Compare a stored index with a freshly built one. Returns
    ``[(kind, alias, detail), ...]``; empty when they agree. The `generated`
    timestamp is not compared: it says when the listing was made, not what
    is in it."""
    old = {e.get("alias"): e for e in (stored.get("bundles") or []) if isinstance(e, dict)}
    new = {e.get("alias"): e for e in (fresh.get("bundles") or []) if isinstance(e, dict)}
    drift = []
    for alias in sorted(set(new) - set(old), key=str):
        drift.append(("added", alias, new[alias].get("path")))
    for alias in sorted(set(old) - set(new), key=str):
        drift.append(("removed", alias, old[alias].get("path")))
    for alias in sorted(set(old) & set(new), key=str):
        before, after = old[alias], new[alias]
        if before.get("path") != after.get("path"):
            drift.append(("moved", alias, f"{before.get('path')} -> {after.get('path')}"))
        if before.get("title") != after.get("title"):
            drift.append(("retitled", alias, f"{before.get('title')!r} -> {after.get('title')!r}"))
        if before.get("parent") != after.get("parent"):
            drift.append(("re-parented", alias, f"{before.get('parent')!r} -> {after.get('parent')!r}"))
        if before.get("order") != after.get("order"):
            drift.append(("re-ordered", alias, f"{before.get('order')!r} -> {after.get('order')!r}"))
        if before.get("hash") != after.get("hash"):
            drift.append(("changed", alias, after.get("path")))
    order = {kind: i for i, kind in enumerate(DRIFT_KINDS)}
    drift.sort(key=lambda d: (order.get(d[0], len(order)), str(d[1])))
    return drift
