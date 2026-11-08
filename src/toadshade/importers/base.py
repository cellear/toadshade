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

import html
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator

from ..render import render_bundle
from ..validate import IMAGE_SUFFIXES

FORMAT_VERSION = "0.1"


@dataclass
class BundleDraft:
    """What an exporter produces for one page, before it touches the disk."""

    slug: str
    title: str
    alias: str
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

    def to_json(self) -> dict:
        data = {
            "toadshade": FORMAT_VERSION,
            "slug": self.slug,
            "title": self.title,
            "alias": self.alias,
            "components": self.components,
        }
        if self.meta:
            data["meta"] = self.meta
        if self.attached:
            data["attached"] = self.attached
        return data


class Exporter:
    """Subclass this, implement `fetch` and `to_bundle`, get an exporter."""

    #: Distribution name, by convention `{source}-to-toadshade`.
    name = "x-to-toadshade"

    def __init__(self, source, content_root):
        self.source = source
        self.content_root = Path(content_root)

    # -- implement these --------------------------------------------------

    def fetch(self) -> Iterable[dict]:
        """Yield raw records from the source. Keep this free of Toadshade."""
        raise NotImplementedError

    def to_bundle(self, record: dict) -> BundleDraft | None:
        """Turn one raw record into a draft. Return None to skip it."""
        raise NotImplementedError

    # -- provided ---------------------------------------------------------

    def export(self, render: bool = True) -> Iterator[Path]:
        """Run the whole pipeline, yielding each bundle directory written."""
        for record in self.fetch():
            draft = self.to_bundle(record)
            if draft is not None:
                yield self.write(draft, render=render)

    def write(self, draft: BundleDraft, render: bool = True) -> Path:
        directory = draft.directory
        if directory is None:
            directory = draft.alias.strip("/").rsplit("/", 1)[0] if "/" in draft.alias.strip("/") else ""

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
        return target


# --------------------------------------------------------------------------

SLUG_STRIP = re.compile(r"[^a-z0-9]+")


def slugify(text: str, fallback: str = "note") -> str:
    """Any text into a valid bundle slug (SPEC section 2), at most 60 chars."""
    normalized = unicodedata.normalize("NFKD", text or "")
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = SLUG_STRIP.sub("-", ascii_only).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return (slug or fallback)[:60].strip("-") or fallback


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

    def place(self, alias: str, entity_type: str = "", bundle: str = "") -> tuple:
        """Alias to (directory, slug)."""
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
