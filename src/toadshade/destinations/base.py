"""The `toadshade-to-X` destination contract.

An exporter (`src/toadshade/importers/`) reads some system and writes bundles.
A destination does the reverse: it reads a content tree and writes whatever a
particular receiving system wants to import. SPEC section 7 calls these
"destination-side importers"; the package is called `destinations` because
"importer" and "exporter" already mean opposite things in the SPEC and in the
package layout, and a third word is cheaper than a footnote.

The split mirrors the exporter contract. The shared half, here, is reading:
walk the tree, load every bundle, index them by alias so references between
pages (`"/bandmember/willie"`) can be resolved, and keep a report of what the
mapping could not carry. The destination-specific half, in a subclass, is
writing:

    class ToadshadeToSomething(Destination):
        name = "toadshade-to-something"

        def convert(self, bundle):
            ...turn one bundle into the destination's records...

        def finish(self):
            ...write everything to self.out_dir...

`Destination.run()` loads the tree, calls `convert()` once per selected
bundle, then `finish()`, and returns the report. The report is not a log: for
a migration it is the deliverable, because it says what the receiving system's
content model made the tool throw away.
"""

from __future__ import annotations

import collections
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from ..bundle import Bundle, find_bundles

#: Component-type prefixes that say what kind of entity a bundle came from,
#: when `meta.entity_type` is absent. Anything else is treated as a page.
KIND_PREFIXES = {"taxonomy_term": "taxonomy_term", "user": "user"}


def entity_kind(bundle: Bundle) -> str:
    """'taxonomy_term', 'user' or 'node' for a bundle.

    `meta.entity_type` wins when an exporter wrote it. Otherwise the first
    component's type prefix decides (`taxonomy_term-gig`, `user-user`), and a
    bundle that says nothing is a page.
    """
    meta = bundle.data.get("meta") or {}
    kind = meta.get("entity_type")
    if kind in ("taxonomy_term", "user", "node"):
        return kind
    components = bundle.data.get("components") or []
    if components:
        prefix = str(components[0].get("type", "")).split("-", 1)[0]
        if prefix in KIND_PREFIXES:
            return KIND_PREFIXES[prefix]
    return "node"


def source_bundle(bundle: Bundle) -> str:
    """The source system's bundle name: `meta.bundle`, else the bundle's
    top-level `type` (SPEC 0.2), else `gig` for a `taxonomy_term-gig` top
    component."""
    meta = bundle.data.get("meta") or {}
    if meta.get("bundle"):
        return str(meta["bundle"])
    if bundle.data.get("type"):
        return str(bundle.data["type"])
    components = bundle.data.get("components") or []
    if components:
        type_name = str(components[0].get("type", ""))
        return type_name.split("-", 1)[1] if "-" in type_name else type_name
    return ""


@dataclass
class ContentIndex:
    """Every bundle under a content root, and a way to find one by alias."""

    root: Path
    bundles: list = field(default_factory=list)
    by_alias: dict = field(default_factory=dict)

    @classmethod
    def load(cls, root) -> "ContentIndex":
        root = Path(root)
        index = cls(root=root)
        for bundle in find_bundles(root):
            index.bundles.append(bundle)
            alias = bundle.data.get("alias")
            if alias:
                index.by_alias.setdefault(alias, bundle)
        return index

    def resolve(self, value) -> Optional[Bundle]:
        """The bundle a prop value points at, if it is an alias in this tree."""
        if isinstance(value, str) and value.startswith("/"):
            return self.by_alias.get(value.rstrip("/") or "/")
        return None

    def select(self, only: Iterable[str] = ()) -> list:
        """The bundles to convert: all of them, or those named in `only`.

        Each entry in `only` may be an alias (`/gig/1986-omni`), a directory
        relative to the root (`gig/1986-omni`), or an absolute bundle path.
        Unknown entries raise, because silently converting nothing is worse.
        """
        wanted = list(only or ())
        if not wanted:
            return list(self.bundles)
        chosen, missing = [], []
        for entry in wanted:
            found = self.by_alias.get(entry)
            if found is None:
                candidate = Path(entry)
                if not candidate.is_absolute():
                    candidate = self.root / candidate
                found = next((b for b in self.bundles if b.path.resolve() == candidate.resolve()), None)
            if found is None:
                missing.append(entry)
            elif found not in chosen:
                chosen.append(found)
        if missing:
            raise FileNotFoundError(f"not a bundle under {self.root}: {', '.join(missing)}")
        return chosen


@dataclass
class Report:
    """What a destination wrote, and what the mapping could not carry.

    `lost()` records one loss with a `kind` (a short machine-ish label such as
    `fields-flattened`) and a human detail. `written()` records one output
    record. Both are kept per bundle so the report can be read page by page as
    well as summed.
    """

    name: str = ""
    written: dict = field(default_factory=lambda: collections.defaultdict(list))
    losses: dict = field(default_factory=lambda: collections.defaultdict(list))
    notes: list = field(default_factory=list)

    def record(self, bundle: Bundle, what: str) -> None:
        self.written[str(bundle.data.get("alias", bundle.slug))].append(what)

    def lost(self, bundle: Optional[Bundle], kind: str, detail: str) -> None:
        key = str(bundle.data.get("alias", bundle.slug)) if bundle is not None else "(tree)"
        self.losses[key].append((kind, detail))

    def counts(self) -> "collections.Counter":
        counter: collections.Counter = collections.Counter()
        for entries in self.losses.values():
            for kind, _detail in entries:
                counter[kind] += 1
        return counter

    def markdown(self) -> str:
        lines = [f"# {self.name}: mapping report", ""]
        if self.notes:
            lines += [*self.notes, ""]
        lines += ["## Written", ""]
        for alias in sorted(self.written):
            for what in self.written[alias]:
                lines.append(f"- `{alias}` → {what}")
        lines += ["", "## Lost or changed by the mapping, by kind", ""]
        lines += ["| Kind | Count |", "|---|---|"]
        for kind, count in sorted(self.counts().items()):
            lines.append(f"| `{kind}` | {count} |")
        lines += ["", "## Lost or changed, by page", ""]
        for alias in sorted(self.losses):
            lines.append(f"### `{alias}`")
            lines.append("")
            for kind, detail in self.losses[alias]:
                lines.append(f"- **{kind}**: {detail}")
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    def summary(self) -> str:
        total = sum(len(v) for v in self.written.values())
        parts = [f"{total} record(s) written"]
        for kind, count in sorted(self.counts().items()):
            parts.append(f"{kind}: {count}")
        return "; ".join(parts)


class Destination:
    """Subclass this, implement `convert` and `finish`, get a destination."""

    #: Distribution name, by convention `toadshade-to-{destination}`.
    name = "toadshade-to-x"

    def __init__(self, content_root, out_dir, only: Iterable[str] = ()):
        self.content_root = Path(content_root)
        self.out_dir = Path(out_dir)
        self.only = list(only or ())
        self.index: Optional[ContentIndex] = None
        self.report = Report(name=self.name)

    # -- implement these --------------------------------------------------

    def convert(self, bundle: Bundle) -> None:
        """Turn one bundle into destination records, kept in memory."""
        raise NotImplementedError

    def finish(self) -> None:
        """Write everything collected by `convert()` under `self.out_dir`."""
        raise NotImplementedError

    # -- provided ---------------------------------------------------------

    def run(self) -> Report:
        self.index = ContentIndex.load(self.content_root)
        if not self.index.bundles:
            raise FileNotFoundError(f"no bundles found under {self.content_root}")
        self.selected = self.index.select(self.only)
        for bundle in self.selected:
            self.convert(bundle)
        self.finish()
        return self.report
