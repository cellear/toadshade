"""The `X-to-toadshade` exporter contract.

Borrowed, deliberately, from Dogsheep's `X-to-sqlite` family. The valuable,
hard-won part of any such tool is the code that knows how to talk to a
particular API or read a particular archive format — pagination, auth, the
undocumented field that is sometimes null. That code should not be welded to
one output shape.

So an exporter is split in two:

    fetch_*()   talk to the source; yield plain dicts. No Toadshade types,
                no filesystem, no knowledge of bundles at all.
    to_bundle() turn one of those dicts into a BundleDraft.

`Exporter.export()` glues them together and writes the tree. Somebody who
wants the same data in a different shape imports your `fetch_*` functions and
ignores everything else — which is exactly what makes the Dogsheep importers
reusable, and the only design decision here worth copying.

    class TwitterToToadshade(Exporter):
        name = "twitter-to-toadshade"

        def fetch(self):
            for tweet in read_archive(self.source):
                yield tweet

        def to_bundle(self, tweet):
            return BundleDraft(
                slug=slugify(tweet["id_str"]),
                title=tweet["full_text"][:60],
                alias=f"/tweets/{tweet['id_str']}",
                components=[{
                    "id": "s1",
                    "type": "rich-text",
                    "props": {"body": tweet["full_text"]},
                }],
                assets={"assets/media.jpg": media_bytes},
                meta={"source": f"twitter:{tweet['id_str']}"},
            )
"""

from __future__ import annotations

import datetime as _dt
import html
import json
import re
import shlex
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator
from urllib.parse import urlsplit, urlunsplit

from .. import __version__
from ..render import render_bundle
from ..tree import write_index
from ..validate import IMAGE_SUFFIXES

FORMAT_VERSION = "0.2"

#: Where bundles sit under `content/` (SPEC §2): by content type, or
#: mirroring the URL tree as 0.1 did.
LAYOUTS = ("type", "url")


@dataclass
class BundleDraft:
    """What an exporter produces for one page, before it touches the disk."""

    slug: str
    title: str
    alias: str
    #: The page's content type: a stable machine name (SPEC §3, "Vocabulary").
    #: Hand-written bundles and sources with one kind of page use ``page``.
    #: In the type-first layout this is also the folder under ``content/``.
    type: str = "page"
    components: list = field(default_factory=list)
    #: ``{"assets/cover.jpg": b"...binary..."}`` — written verbatim.
    assets: dict = field(default_factory=dict)
    meta: dict = field(default_factory=dict)
    #: Optional Markdown human layer. Generated from the components if omitted.
    markdown: str | None = None
    #: Sub-path under the content root, mirroring the URL tree. Defaults to the
    #: alias with its leading slash and final segment removed.
    directory: str | None = None
    #: Entities that belong to this page but are not part of its component
    #: tree, keyed by entity type: ``{"comment": [ {...}, ... ]}``. Each record
    #: has an ``id``; a threaded one names its ``parent`` and ``order``.
    attached: dict = field(default_factory=dict)
    #: The alias of the page this one sits under, when the source has a
    #: hierarchy (a WordPress ``post_parent``, a Wagtail tree parent, a term's
    #: parent term). None when the page has no parent.
    parent: str | None = None
    #: Position among the pages that share ``parent``, lowest first. None
    #: when the source has no notion of sibling order.
    order: int | None = None

    def to_json(self) -> dict:
        data = {
            "toadshade": FORMAT_VERSION,
            "slug": self.slug,
            "type": self.type or "page",
            "title": self.title,
            "alias": self.alias,
        }
        if self.parent is not None:
            data["parent"] = self.parent
        if self.order is not None:
            data["order"] = self.order
        if self.meta:
            data["meta"] = self.meta
        data["components"] = self.components
        if self.attached:
            data["attached"] = self.attached
        return data


class Gaps:
    """The manifest's machine-readable table of what did not travel cleanly
    (SPEC §7a). One row per (kind, what, where); `add()` counts occurrences.

    Kinds the SPEC names: ``field-type-passthrough`` (a field written as
    ``$raw``), ``entity-type-skipped``, ``not-exported``, ``unresolved-asset``,
    ``sanitized``, ``embed-raw``. A new kind is allowed; the ``note`` is what
    a reader who does not know the kind falls back on."""

    def __init__(self):
        self._rows: dict = {}

    def add(self, kind: str, what: str, where: str | None = None, note: str | None = None,
            count: int = 1) -> None:
        key = (kind, str(what), where)
        row = self._rows.setdefault(key, {"kind": kind, "what": str(what), "count": 0,
                                          "where": where, "note": note})
        row["count"] += count
        if note and not row["note"]:
            row["note"] = note

    def rows(self) -> list:
        return [dict(self._rows[key]) for key in sorted(self._rows, key=lambda k: (k[0], k[1], k[2] or ""))]

    def __len__(self) -> int:
        return len(self._rows)

    def __bool__(self) -> bool:
        return bool(self._rows)


class Exporter:
    """Subclass this, implement `fetch` and `to_bundle`, get an exporter.

    An exporter writes a **tree** (SPEC §7a): bundles under ``root/content/``,
    the manifest ``root/toadshade.json`` and the derived ``root/index.json``
    at the end of the run, and whatever belongs in ``root/_site/`` (the
    source's ``schema.json`` when the exporter can produce one).
    """

    #: Distribution name, by convention `{source}-to-toadshade`.
    name = "x-to-toadshade"
    #: The manifest's `source.system`: the short name of what was read
    #: (`drupal`, `wordpress`, `apple-notes`, `hand-written`).
    system = "x"

    def __init__(self, source, root=None, layout: str = "type", *, content_root=None):
        if root is None:
            root = content_root   # the 0.1 keyword; it now names the tree root
        if root is None:
            raise TypeError("Exporter needs a root directory to write the tree into")
        if layout not in LAYOUTS:
            raise ValueError(f"layout must be one of {', '.join(LAYOUTS)}, not {layout!r}")
        self.source = source
        #: The tree root: `toadshade.json`, `index.json`, `content/`, `_site/`.
        self.root = Path(root)
        self.layout = layout
        #: The command line that produced the tree, secrets removed, for the
        #: manifest. `main()` sets it; a Python caller may leave it None.
        self.command: str | None = None
        self.gaps = Gaps()
        #: Bundle directories written this run, in order.
        self.written: list = []
        #: Files under `_site/` other than `schema.json` and `entities/`, as
        #: paths relative to the tree root, for the manifest's `site.other`.
        self.site_other: list = []
        #: `_site/entities/<type>/<bundle>.json` record counts, when written.
        self.site_entities: dict = {}

    @property
    def content_root(self) -> Path:
        return self.root / "content"

    @property
    def site_dir(self) -> Path:
        return self.root / "_site"

    # -- implement these --------------------------------------------------

    def fetch(self) -> Iterable[dict]:
        """Yield raw records from the source. Keep this free of Toadshade."""
        raise NotImplementedError

    def to_bundle(self, record: dict) -> BundleDraft | None:
        """Turn one raw record into a draft. Return None to skip it."""
        raise NotImplementedError

    # -- override these when the source can say more ------------------------

    def source_info(self) -> dict:
        """`version`, `name`, `url` of the source site, as far as known."""
        return {}

    def snapshot_info(self) -> dict:
        """When the data was taken and from what: a dump's date, a file's
        mtime, a live database. Default: the source path's mtime, if it is
        a file."""
        info: dict = {"taken": None, "description": None}
        candidate = self.source if isinstance(self.source, (str, Path)) else None
        if candidate is not None:
            path = Path(str(candidate))
            if path.exists():
                taken = _dt.datetime.fromtimestamp(path.stat().st_mtime, _dt.timezone.utc)
                info["taken"] = taken.isoformat(timespec="seconds")
                info["description"] = f"{path.name} (file modification time)"
        return info

    def flags(self) -> dict:
        """The options that changed what was exported, as the exporter names
        them. Free-form; each exporter documents its own."""
        return {}

    def schema(self) -> dict | None:
        """The source's content model in the `_site/schema.json` shape (SPEC
        §7a), or None when the exporter cannot read one. `schema_document()`
        wraps the `types` list this returns with the format header."""
        return None

    # -- provided ---------------------------------------------------------

    def export(self, render: bool = True) -> Iterator[Path]:
        """Run the whole pipeline, yielding each bundle directory written,
        then write the tree-level files (manifest, index, `_site/`)."""
        for record in self.fetch():
            draft = self.to_bundle(record)
            if draft is not None:
                yield self.write(draft, render=render)
        self.finish()

    def place(self, alias: str, entity_type: str = "", bundle: str = "", type: str = "") -> tuple:
        """Alias to (directory, slug) under `content/`, by `self.layout`."""
        return self.placement.place(alias, entity_type, bundle, type=type)

    @property
    def placement(self):
        """The placement rule for this layout. Exporters whose pages have real
        URLs override `placement_paths()` (and `sections`) so the URL layout
        knows the parents before the first page is placed."""
        cached = getattr(self, "_placement", None)
        if cached is None:
            cached = self._placement = self.make_placement(self.placement_paths)
        return cached

    def placement_paths(self) -> list:
        """Every alias and system path that will hold a bundle (URL layout
        only). Default: none known in advance."""
        return []

    def make_placement(self, paths, sections=None):
        """`TypePlacement` for the type-first layout, `AliasPlacement` for the
        URL layout. `sections` is a URL-layout concern and is ignored by the
        type-first layout."""
        if self.layout == "url":
            return AliasPlacement(paths, sections if sections is not None else getattr(self, "sections", None))
        return TypePlacement()

    def write(self, draft: BundleDraft, render: bool = True) -> Path:
        directory = draft.directory
        if directory is None:
            if self.layout == "url":
                stripped = draft.alias.strip("/")
                directory = stripped.rsplit("/", 1)[0] if "/" in stripped else ""
            else:
                directory = type_slug(draft.type or "page", fallback="page")

        target = self.content_root / directory / draft.slug
        target.mkdir(parents=True, exist_ok=True)

        (target / f"{draft.slug}.json").write_text(
            json.dumps(draft.to_json(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (target / f"{draft.slug}.md").write_text(
            draft.markdown if draft.markdown is not None else markdown_for(draft),
            encoding="utf-8",
        )

        for rel_path, blob in draft.assets.items():
            if not rel_path.startswith("assets/"):
                raise ValueError(f"asset path {rel_path!r} must start with 'assets/'")
            asset_path = target / rel_path
            asset_path.parent.mkdir(parents=True, exist_ok=True)
            asset_path.write_bytes(blob)

        if render:
            render_bundle(target)
        self.written.append(target)
        return target

    def finish(self) -> dict:
        """Write the tree-level files once the bundles are on disk: the
        schema (if any) under `_site/`, the manifest, and the index. Returns
        the manifest. Called by `export()`; call it yourself if you drive
        `write()` directly."""
        self.root.mkdir(parents=True, exist_ok=True)
        self.content_root.mkdir(parents=True, exist_ok=True)
        schema = self.schema_document()
        if schema is not None:
            self.site_dir.mkdir(parents=True, exist_ok=True)
            _write_json(self.site_dir / "schema.json", schema)
        manifest = self.manifest(schema_written=schema is not None)
        _write_json(self.root / "toadshade.json", manifest)
        write_index(self.root)
        return manifest

    def schema_document(self) -> dict | None:
        types = self.schema()
        if types is None:
            return None
        source = self.source_info()
        described = " ".join(str(v) for v in (self.system, source.get("version"), source.get("name")) if v)
        return {
            "toadshade": FORMAT_VERSION,
            "generated": _now(),
            "source": described,
            "types": types,
        }

    def manifest(self, schema_written: bool = False) -> dict:
        """The `toadshade.json` document (SPEC §7a)."""
        return {
            "toadshade": FORMAT_VERSION,
            "exported": _now(),
            "source": {"system": self.system, **self.source_info()},
            "snapshot": self.snapshot_info(),
            "exporter": {"name": self.name, "version": __version__, "commit": git_commit()},
            "command": self.command,
            "layout": self.layout,
            "flags": self.flags(),
            "site": {
                "schema": "_site/schema.json" if schema_written else None,
                "entities": dict(self.site_entities),
                "other": list(self.site_other),
            },
            "gaps": self.gaps.rows(),
        }


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def git_commit():
    """The short commit of the exporter code, when it runs from a checkout;
    None from an installed wheel or without git."""
    here = Path(__file__).resolve().parent
    try:
        result = subprocess.run(
            ["git", "-C", str(here), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    commit = result.stdout.strip()
    return commit if result.returncode == 0 and commit else None


# --------------------------------------------------------------------------
# Command-line plumbing shared by the exporters' `main()` functions
# --------------------------------------------------------------------------


def add_layout_argument(parser) -> None:
    parser.add_argument(
        "--layout", choices=LAYOUTS, default="type",
        help="where bundles sit under content/: by content type (default) or mirroring the URL tree",
    )


def redact_url(text: str) -> str:
    """A URL with its password replaced by `***`; anything else unchanged."""
    try:
        parts = urlsplit(text)
    except ValueError:
        return text
    if not parts.scheme or "@" not in parts.netloc or ":" not in parts.netloc.split("@", 1)[0]:
        return text
    userinfo, host = parts.netloc.rsplit("@", 1)
    user = userinfo.split(":", 1)[0]
    return urlunsplit((parts.scheme, f"{user}:***@{host}", parts.path, parts.query, parts.fragment))


def command_line(prog: str, argv=None) -> str:
    """The command that is running, as one line, with URL passwords removed,
    for the manifest's `command`."""
    args = list(sys.argv[1:] if argv is None else argv)
    return " ".join([prog] + [shlex.quote(redact_url(str(a))) for a in args])


# --------------------------------------------------------------------------

SLUG_STRIP = re.compile(r"[^a-z0-9]+")


def slugify(text: str, fallback: str = "note") -> str:
    """Any text into a valid bundle slug (SPEC section 2), at most 60 chars."""
    normalized = unicodedata.normalize("NFKD", text or "")
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = SLUG_STRIP.sub("-", ascii_only).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return (slug or fallback)[:60].strip("-") or fallback


TYPE_STRIP = re.compile(r"[^a-z0-9_]+")


def type_slug(text: str, fallback: str = "page") -> str:
    """A content type's machine name as a folder name: lowercase ASCII,
    underscores kept (`taxonomy_term-tags`, `media-remote_video`), so the
    bundle's `type` matches the component type names the exporters already
    write and the folder under `content/` matches both."""
    normalized = unicodedata.normalize("NFKD", text or "")
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii").lower()
    name = TYPE_STRIP.sub("-", ascii_only).strip("-")
    name = re.sub(r"-{2,}", "-", name)
    return name or fallback


class AliasPlacement:
    """Where a page with a URL alias lands in the content tree.

    Shared by exporters whose pages have real URLs (Drupal, Backdrop,
    WordPress). The rules:

    - A bundle is filed by its alias: `/about/team` goes to `about/team/`.
    - Bundles never nest, so a page whose alias is also a parent of other
      pages moves one level down: `/about` goes to `about/about/`.
    - A one-level alias that is not a parent goes under its bundle's section
      folder, if one is configured: `sections={"person": "people"}` files
      `/matt-glaman` at `people/matt-glaman/`. Keys may be `bundle` or
      `entity_type.bundle`.
    - The front page, alias `/`, goes to `home/`.
    - Aliases that slugify to the same place get `-2`, `-3`.

    `paths` is every alias and system path that will hold a bundle, so that
    parents are known before the first page is placed. It may be a callable,
    evaluated on first use.
    """

    def __init__(self, paths, sections=None):
        self._paths = paths
        self.sections = dict(sections or {})
        self._parents = None
        self._placed: set = set()

    def place(self, alias: str, entity_type: str = "", bundle: str = "", type: str = "") -> tuple:
        """Alias to (directory, slug). `type` is accepted so both placements
        share one call shape; the URL layout does not use it."""
        segments = [slugify(s, fallback="page") for s in alias.strip("/").split("/") if s]
        is_parent = bool(segments) and tuple(segments) in self.parents()
        if not segments:
            segments = ["home"]
        directory = segments if is_parent else segments[:-1]
        if alias != "/" and len(segments) == 1 and not is_parent:
            directory = self.section_for(entity_type, bundle) + directory
        directory = "/".join(directory)

        slug, n = segments[-1], 2
        while (directory, slug) in self._placed:
            slug = f"{segments[-1]}-{n}"
            n += 1
        self._placed.add((directory, slug))
        return directory, slug

    def parents(self) -> set:
        """Every slugified path prefix that has pages beneath it."""
        if self._parents is None:
            paths = list(self._paths() if callable(self._paths) else self._paths)
            # A section folder holds bundles, so it counts as a parent too.
            paths += [f"/{folder}/0" for folder in self.sections.values()]
            self._parents = set()
            for path in paths:
                segments = [slugify(s, fallback="page") for s in path.strip("/").split("/") if s]
                for i in range(1, len(segments)):
                    self._parents.add(tuple(segments[:i]))
        return self._parents

    def section_for(self, entity_type: str, bundle: str) -> list:
        """The section folder for `node.session` or plain `session`, as parts."""
        folder = self.sections.get(f"{entity_type}.{bundle}") or self.sections.get(bundle) or ""
        return [slugify(part, fallback="section") for part in folder.split("/") if part]


class TypePlacement:
    """Where a page lands in the type-first layout (SPEC §2, the default):
    `content/<type>/<slug>/`.

    - The folder is the bundle's `type`, slugified.
    - The slug is the alias's last segment, slugified; the front page `/`
      becomes `home`.
    - Two pages of one type whose aliases end the same way get `-2`, `-3`.
    - Hierarchy and sibling order are facts about the page (`parent`,
      `order` in its JSON), so nothing about them is read off the folder.
    """

    def __init__(self):
        self._placed: set = set()

    def place(self, alias: str, entity_type: str = "", bundle: str = "", type: str = "") -> tuple:
        """Alias to (directory, slug)."""
        folder = type_slug(type or bundle or "page", fallback="page")
        segments = [s for s in alias.strip("/").split("/") if s]
        base = slugify(segments[-1], fallback="page") if segments else "home"
        slug, n = base, 2
        while (folder, slug) in self._placed:
            slug = f"{base}-{n}"
            n += 1
        self._placed.add((folder, slug))
        return folder, slug


def format_value(value) -> list:
    """Render one prop value as Markdown lines.

    Lists become real bullets and booleans become yes/no, because the human
    layer is read by people — a Python repr like ``['a', 'b']`` or ``False``
    in a reviewer-facing file is a bug, not a formatting preference.
    """
    if isinstance(value, bool):
        return [ "yes" if value else "no" ]
    if isinstance(value, list) and all(
        isinstance(v, (str, int, float, bool)) for v in value
    ):
        return [f"- {v}" for v in value]
    if isinstance(value, (list, dict)):
        return [f"`{json.dumps(value, ensure_ascii=False)}`"]
    return [str(value)]


def markdown_for(draft: BundleDraft) -> str:
    """A serviceable default human layer, generated from the components.

    Deliberately plain. An exporter that knows more about its source should
    write a better one and pass it as `markdown`.
    """
    lines = [f"# {draft.title}", "", f"*alias: `{draft.alias}`*", "", "---", ""]

    def emit(components, prefix="", depth=0):
        for i, component in enumerate(components, start=1):
            number = f"{prefix}.{i}" if prefix else str(i)
            props = dict(component.get("props") or {})
            heading = props.pop("heading", None) or props.pop("title", None) or component.get("type", "")
            body = props.pop("body", None) or props.pop("text", None)

            lines.append(f"{'#' * min(depth + 2, 6)} {number}. {heading}")
            lines.append("")
            lines.append(
                f"*id: `{component.get('id', '')}` · type: `{component.get('type', '')}`*"
            )
            lines.append("")
            if body:
                lines.extend([str(body), ""])
            for name, value in props.items():
                if isinstance(value, dict) and "$asset" in value:
                    path = value["$asset"]
                    if Path(path).suffix.lower() in IMAGE_SUFFIXES:
                        alt = html.escape(value.get("alt", ""), quote=True)
                        lines.append(f'<img src="{path}" alt="{alt}" width="180">')
                    else:
                        # A document, not a picture: a link a reviewer can open.
                        label = value.get("title") or value.get("alt") or Path(path).name
                        lines.append(f"**{name}:** [{label}]({path})")
                    lines.append("")
                else:
                    rendered = format_value(value)
                    if len(rendered) == 1 and not rendered[0].startswith("- "):
                        lines.extend([f"**{name}:** {rendered[0]}", ""])
                    else:
                        lines.extend([f"**{name}:**", ""] + rendered + [""])
            # Children are numbered straight through all slots, so "1.3" names
            # one component even when the parent has a body slot and an
            # images slot. Restarting per slot would give two "1.1"s. The
            # renderer numbers the same way.
            children = [c for slot in (component.get("slots") or {}).values() for c in slot]
            emit(children, number, depth + 1)
            # Only top-level components get a rule; nesting is shown by the
            # heading level, and a rule per child reads as a stutter.
            if depth == 0:
                lines.extend(["---", ""])

    emit(draft.components)
    lines.extend(markdown_for_comments((draft.attached or {}).get("comment") or []))
    return "\n".join(lines)


def comment_tree(comments: list) -> list:
    """Attached comments as ``(comment, number, depth)`` in thread order:
    children follow their parent, siblings by `order`, numbered "C1", "C1.1",
    "C2" — the C keeps a reviewer's "1.1" unambiguous between a component and
    a reply. A comment whose parent is not in the list is shown at the top
    level rather than dropped (the validator warns about it)."""
    ids = {c.get("id") for c in comments}
    children: dict = {}
    for comment in comments:
        parent = comment.get("parent")
        children.setdefault(parent if parent in ids else None, []).append(comment)
    for siblings in children.values():
        siblings.sort(key=lambda c: (c.get("order") is None, c.get("order") or 0))

    out = []

    def visit(parent, prefix, depth):
        for i, comment in enumerate(children.get(parent, []), start=1):
            number = f"{prefix}.{i}" if prefix else f"C{i}"
            out.append((comment, number, depth))
            visit(comment.get("id"), number, depth + 1)

    visit(None, "", 0)
    return out


def comment_body(comment: dict):
    """The field that holds a comment's prose: `comment_body`, else the first
    text-shaped field (a dict with `value` and `body_html`)."""
    fields = comment.get("fields") or {}
    if isinstance(fields.get("comment_body"), dict):
        return "comment_body", fields["comment_body"]
    for name, value in fields.items():
        if isinstance(value, dict) and "value" in value and "body_html" in value:
            return name, value
    return None, None


def markdown_for_comments(comments: list) -> list:
    """A "Comments" section: one heading per comment, numbered by thread
    position, with who wrote it and when, then the body as Markdown. The meta
    line deliberately does not use `id:`, which is the component join key."""
    if not comments:
        return []
    lines = ["## Comments", ""]
    for comment, number, depth in comment_tree(comments):
        subject = comment.get("subject") or f"Comment {comment.get('id')}"
        lines.append(f"{'#' * min(depth + 3, 6)} {number}. {subject}")
        lines.append("")
        author = comment.get("author") or {}
        parts = [f"comment: `{comment.get('id')}`"]
        if author.get("name"):
            parts.append(f"by {author['name']}")
        if comment.get("created"):
            parts.append(str(comment["created"]))
        if comment.get("status") in (0, False):
            parts.append("unpublished")
        lines.extend([f"*{' · '.join(parts)}*", ""])
        body_name, body = comment_body(comment)
        if body and (body.get("value") or "").strip():
            lines.extend([str(body["value"]), ""])
        for name, value in (comment.get("fields") or {}).items():
            if name == body_name or value in (None, "", []):
                continue
            rendered = format_value(value)
            if len(rendered) == 1 and not rendered[0].startswith("- "):
                lines.extend([f"**{name}:** {rendered[0]}", ""])
            else:
                lines.extend([f"**{name}:**", ""] + rendered + [""])
    lines.extend(["---", ""])
    return lines
