"""`toadshade-to-default-content`: bundles out, Drupal Default Content in.

Drupal has one portable content format that both the contrib `default_content`
module and core's recipe system (`core/lib/Drupal/Core/DefaultContent`) read:
a folder of YAML files, one per entity, grouped by entity type, with the file
an entity refers to copied next to it:

    content/
    ├── node/<uuid>.yml
    ├── taxonomy_term/<uuid>.yml
    ├── file/<uuid>.yml
    └── file/1986-12-19-omni-flyer.jpg

Each YAML file has two sections. `_meta` says what the entity is (type,
bundle, uuid, language) and which other entities it depends on, so the
importer can order them. `default` holds the field values, one list of items
per field, each item a map of the field's properties. A reference to another
entity in the set is written as `entity: <uuid>`; a reference to something the
destination is assumed to have already (user 1) stays `target_id: 1`.

This tool reads a Toadshade tree and writes that folder, with a deliberately
generic mapping aimed at a plain Drupal site (the standard profile's `article`
and `page` types and `tags` vocabulary) rather than at a destination that has
been configured to match the source:

    bundle kind                  Drupal entity
    ----------------------------------------------------------------------
    taxonomy_term-*              taxonomy_term in one vocabulary (--vocabulary)
    user-*                       skipped, or a user without credentials (--users)
    anything else                node of one type (--node-type)

    the component tree          one HTML body (`body` on a node, `description`
                                 on a term): body_html where present, the
                                 Markdown `body` rendered where not, props as a
                                 <dl>, embeds as their original markup
    the first image             the node type's image field (--image-field)
    every other image or file   a file entity, linked or inlined in the body
    references to term bundles  the node type's term field (--tags-field)
    references to other bundles links in the body
    the alias                   a path alias

Everything that mapping flattens is counted in the report, because for a
migration the list of what did not fit is the result. Run it:

    toadshade-to-default-content content/ out/ --report out/MAPPING-REPORT.md

With `--mapping FILE` (see `mapping.py`) the destination is assumed to have
been modelled on the source: bundles keep their types, props become typed
field items, hidden terms are unpublished, the front page gets an alias and
`page.front`, and `_site/menus.json` (via `--site-dir`) becomes menu links.
Anything the mapping does not name still takes the generic path above.

When the mapping has a `paragraphs` section, a page's components are written
as Paragraphs: each component becomes a paragraph record nested inline in
its host's `entity_reference_revisions` field item (`{entity: {_meta, default}}`,
the shape `drush dcer` exports and core's importer reads), recursing through
slots, in document order. Component types the mapping does not name are
flattened into a `text` paragraph when one is mapped, else into the body, and
counted as `paragraph-unmapped`. With `--generate-config` the tree's
`_site/schema.json` (SPEC 7a) is turned into the Drupal config the recipe
needs (`config/`: content types, paragraph types, fields, displays) and a
mapping, so a fielded source lands on an empty site in one `recipe:apply`.

The output folder gets a `recipe.yml` too, so it is a Drupal recipe as it
stands: `drush recipe:apply /path/to/out` imports it with no contrib module.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import html
import json
import mimetypes
import re
import shutil
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .. import __version__
from ..bundle import Bundle
from ..importers.base import slugify
from ..render import format_date, format_range, is_asset, is_url, looks_like_image, pretty
from .base import Destination, entity_kind, source_bundle
from .drupal_config import find_schema, generate, load_schema
from .mapping import SLOT_TYPES, BundleSpec, FieldSpec, Mapping, ParagraphSpec

GENERATOR = f"toadshade-to-default-content {__version__}"

#: Fixed namespace so a bundle always gets the same UUID: re-running the tool
#: over a changed tree updates entities instead of duplicating them, and two
#: bundles that reference the same alias agree on what they point at.
NAMESPACE = uuid.UUID("8d4a0b1e-5e5a-4e2d-9f0b-7c3e1a6b2d41")

#: Props that are shown as a component's heading or prose, not as details.
HEADING_PROPS = ("heading", "title")
BODY_PROPS = ("body", "text", "description")
#: Props the mapping consumes on its own and never lists as details.
SILENT_PROPS = {"body_html", "format", "image", "file", "media", "see"}

#: Component types that stand for something only the destination can build.
PLACEHOLDER_TYPES = {"menu", "view"}
#: Component types whose `images` slot holds the inline images of their prose.
PROSE_TYPES = {"text", "block", "hero"}

_IMG_SRC = re.compile(r"""(<img\b[^>]*?\bsrc=)(["'])([^"']*)\2""", re.I)
_HREF = re.compile(r"""href=(["'])(/[^"'#?]*)""", re.I)
_LINK_TEXT = re.compile(r"^(?P<label>[^\n]+?)\s+→\s+(?P<url>\S+)$")
_BULLET = re.compile(r"^\s*[-*+]\s+")
_NUMBERED = re.compile(r"^\s*\d+[.)]\s+")


# --------------------------------------------------------------------------
# 1. Files
# --------------------------------------------------------------------------


@dataclass
class FileRecord:
    """One file entity: the bytes, where they go, and the entity's identity."""

    sha256: str
    name: str
    data: bytes
    uri: str
    url: str
    uuid: str
    mime: str
    first_seen: str  # the alias of the bundle that introduced it

    @property
    def size(self) -> int:
        return len(self.data)


class FileStore:
    """Files deduplicated by content hash, as SPEC section 7 asks.

    The same flyer sits in `gig/1986-omni/assets/` and `gig/1986-omni-1/assets/`
    in the dreamspeak export; here it becomes one file entity. The on-disk
    name must equal `basename(uri)` because both Drupal importers look for the
    file next to its YAML under exactly that name, so a second, different file
    with the same name gets a hash prefix instead of a collision.
    """

    def __init__(self, files_dir: str, files_url: str):
        self.files_dir = files_dir.strip("/")
        self.files_url = files_url.rstrip("/")
        self.by_hash: dict = {}
        self.names_taken: dict = {}

    def add(self, path: Path, alias: str) -> FileRecord:
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest in self.by_hash:
            return self.by_hash[digest]
        name = path.name
        if self.names_taken.get(name, digest) != digest:
            name = f"{digest[:8]}-{name}"
        self.names_taken[name] = digest
        folder = f"{self.files_dir}/" if self.files_dir else ""
        record = FileRecord(
            sha256=digest,
            name=name,
            data=data,
            uri=f"public://{folder}{name}",
            url=f"{self.files_url}/{folder}{name}",
            uuid=str(uuid.uuid5(NAMESPACE, f"file:{digest}")),
            mime=mimetypes.guess_type(name)[0] or "application/octet-stream",
            first_seen=alias,
        )
        self.by_hash[digest] = record
        return record

    def records(self) -> list:
        return sorted(self.by_hash.values(), key=lambda r: (r.first_seen, r.name))


# --------------------------------------------------------------------------
# 2. Markdown, minimally
# --------------------------------------------------------------------------


def inline_markdown(text: str) -> str:
    """Bold, italics, code, links and images. Nothing else."""
    text = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)\)", r'<img src="\2" alt="\1">', text)
    text = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", r'<a href="\2">\1</a>', text)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<![*\w])\*([^*\n]+)\*(?!\w)", r"<em>\1</em>", text)
    return text


def markdown_to_html(text: str) -> str:
    """Enough Markdown for prose an exporter wrote: paragraphs, headings,
    flat bullet and numbered lists, block quotes, raw HTML blocks.

    Not a Markdown implementation. Nested lists, tables and code fences come
    out as paragraphs; the report counts every body that went through here so
    nobody mistakes this for fidelity. Bundles whose `body_html` survived the
    export never reach it.
    """
    blocks = re.split(r"\n\s*\n", (text or "").replace("\r\n", "\n").strip())
    out = []
    for block in blocks:
        lines = [line.rstrip() for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        if all(_BULLET.match(line) for line in lines):
            items = "".join(f"<li>{inline_markdown(_BULLET.sub('', line))}</li>" for line in lines)
            out.append(f"<ul>{items}</ul>")
        elif all(_NUMBERED.match(line) for line in lines):
            items = "".join(f"<li>{inline_markdown(_NUMBERED.sub('', line))}</li>" for line in lines)
            out.append(f"<ol>{items}</ol>")
        elif re.match(r"^#{1,6}\s", lines[0]) and len(lines) == 1:
            level = len(lines[0]) - len(lines[0].lstrip("#"))
            out.append(f"<h{level}>{inline_markdown(lines[0][level:].strip())}</h{level}>")
        elif all(line.startswith(">") for line in lines):
            quoted = " ".join(line.lstrip("> ").strip() for line in lines)
            out.append(f"<blockquote><p>{inline_markdown(quoted)}</p></blockquote>")
        elif lines[0].startswith("<") and lines[-1].rstrip().endswith(">"):
            out.append("\n".join(lines))
        else:
            out.append(f"<p>{inline_markdown(' '.join(line.strip() for line in lines))}</p>")
    return "\n".join(out)


# --------------------------------------------------------------------------
# 3. Typed values (the mapped path)
# --------------------------------------------------------------------------


def shift_date(value, timezone: Optional[str]) -> Optional[str]:
    """An ISO date or date-time as `YYYY-MM-DD`.

    Backdrop and Drupal 7 store a date-only field as a UTC wall-clock time
    (`1986-12-19T08:00:00` for a show in California), so a naive time is
    read as UTC and, when the mapping names a zone, shifted into it before
    the day is taken. A plain date is returned as it is.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if "T" not in text:
        return text[:10] if re.match(r"^\d{4}-\d{2}-\d{2}$", text[:10]) else None
    try:
        moment = _dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_dt.timezone.utc)
    if timezone:
        try:
            from zoneinfo import ZoneInfo

            moment = moment.astimezone(ZoneInfo(timezone))
        except Exception:  # unknown zone: keep UTC rather than fail the run
            pass
    return moment.date().isoformat()


def link_item(value) -> Optional[dict]:
    """A link field item from a URL, a `Label → URL` string, or an exporter's
    `{input|url|uri, title}` dict (Backdrop's youtube field writes `input`)."""
    title = ""
    url = None
    if isinstance(value, dict):
        url = value.get("url") or value.get("uri") or value.get("input")
        title = str(value.get("title") or "")
    elif isinstance(value, str):
        match = _LINK_TEXT.match(value.strip())
        if match:
            url, title = match["url"], match["label"]
        else:
            url = value.strip()
    if not url or not isinstance(url, str):
        return None
    if not is_url(url):
        if url.startswith("/"):
            url = "internal:" + url
        else:
            return None
    return {"uri": url, "title": title, "options": {}}


def as_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def is_raw(value) -> bool:
    """A SPEC 3 `$raw` passthrough value."""
    return isinstance(value, dict) and isinstance(value.get("$raw"), dict)


def looks_like_html(value) -> bool:
    return isinstance(value, str) and bool(re.search(r"<[a-zA-Z][^>]*>", value))


def infer_field_type(name: str, value) -> str:
    """A field spec type for a paragraph prop the mapping did not type."""
    if isinstance(value, list) and value:
        return infer_field_type(name, value[0])
    if is_asset(value):
        return "image" if looks_like_image(str(value["$asset"])) else "file"
    if is_raw(value):
        return "text"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "decimal"
    if name in BODY_PROPS or name.endswith("_html") or looks_like_html(value):
        return "text"
    return "string"


# --------------------------------------------------------------------------
# 4. One bundle → one body, one list of files, one list of references
# --------------------------------------------------------------------------


@dataclass
class Composed:
    """What one bundle's component tree boiled down to."""

    html: str = ""
    cover: Optional[dict] = None       # the item for the image field, if any
    term_refs: list = field(default_factory=list)   # uuids of referenced terms
    depends: dict = field(default_factory=dict)     # uuid → entity type
    files: list = field(default_factory=list)       # FileRecords used
    linked: set = field(default_factory=set)        # aliases already reported as references
    fields: dict = field(default_factory=dict)      # mapped path: field name → list of items
    unpublish: bool = False                         # mapped path: a hide flag was set
    body_format: Optional[str] = None               # mapped path: format of the body's text
    spec: Optional[BundleSpec] = None
    mapped: bool = False                            # typed fields were written; the generic fields are not used
    paragraphs: int = 0                             # paragraph records written, nested ones included


class _Composer:
    """Walks one bundle's components in document order and writes HTML.

    Every prop and child ends up either somewhere structured (the image field,
    the term field, a file entity) or in the body, so the page loses layout and
    typing but not words. The owner `writer` supplies the file store, the
    alias index and the report.

    With a mapping, `mapped_top()` first moves the props and slots the mapping
    names into typed field items; whatever it leaves behind takes this path.
    """

    def __init__(self, writer: "ToadshadeToDefaultContent", bundle: Bundle, kind: str):
        self.w = writer
        self.bundle = bundle
        self.kind = kind
        self.alias = str(bundle.data.get("alias", f"/{bundle.slug}"))
        self.title = str(bundle.data.get("title", bundle.slug))
        self.out = Composed()
        self.parts: list = []
        self.consumed_ids: set = set()
        self.by_name: dict = {}
        self.spec = writer.bundle_spec_for(bundle)
        self.out.spec = self.spec
        self.mapped = self.spec is not None and not self.spec.collapse
        # Paragraphs: the node field top-level components land in, when the
        # mapping writes this tree's components as paragraphs at all.
        self.components_field = writer.mapping.components_field_for(self.spec) if kind == "node" else None
        if self.components_field is not None:
            self.mapped = True
        self.out.mapped = self.mapped
        self._wants_cover = kind == "node" and bool(writer.image_field) and not self.mapped

    # -- assets -----------------------------------------------------------

    def file_for(self, ref: dict) -> Optional[FileRecord]:
        path = self.bundle.path / ref["$asset"]
        if not path.is_file():
            self.w.report.lost(self.bundle, "asset-missing", f"`{ref['$asset']}` is referenced but not in the bundle")
            return None
        record = self.w.files.add(path, self.alias)
        if record not in self.out.files:
            self.out.files.append(record)
        self.out.depends[record.uuid] = "file"
        self.by_name[path.name.lower()] = record
        self.by_name[slugify(path.stem) + path.suffix.lower()] = record
        return record

    def rewrite_sources(self, markup: str) -> str:
        """Point `<img src>` at the file entity when the image is in `assets/`."""

        def swap(match):
            src = match.group(3)
            name = Path(src.split("?")[0]).name
            record = self.by_name.get(name.lower()) or self.by_name.get(
                slugify(Path(name).stem) + Path(name).suffix.lower()
            )
            if record is None:
                if src.startswith("assets/"):
                    record = self.file_for({"$asset": src})
                if record is None:
                    self.w.report.lost(self.bundle, "inline-image-unresolved", f"`<img src=\"{src}\">` points outside the bundle")
                    return match.group(0)
            return f"{match.group(1)}{match.group(2)}{record.url}{match.group(2)}"

        return _IMG_SRC.sub(swap, markup)

    # -- values -----------------------------------------------------------

    def value_html(self, value, name: str = "") -> str:
        if is_asset(value):
            record = self.file_for(value)
            if record is None:
                return f"<em>missing file {html.escape(value['$asset'])}</em>"
            return self.figure(record, value)
        if isinstance(value, bool):
            return "Yes" if value else "No"
        if isinstance(value, (int, float)):
            return str(value)
        if isinstance(value, str):
            link = _LINK_TEXT.match(value)
            if link:
                return self.link_html(link["url"], link["label"])
            when = format_date(value)
            if when:
                return f'<time datetime="{html.escape(value)}">{html.escape(when)}</time>'
            target = self.w.index.resolve(value)
            if target is not None:
                self.reference(target)
                self.out.linked.add(value.rstrip("/") or "/")
                return f'<a href="{html.escape(value)}">{html.escape(str(target.data.get("title", value)))}</a>'
            if value.startswith("/"):
                self.w.report.lost(self.bundle, "reference-unresolved", f"`{name}` points at `{value}`, which is not a bundle in this tree")
                self.out.linked.add(value.rstrip("/") or "/")
                return f'<a href="{html.escape(value)}">{html.escape(value)}</a>'
            if is_url(value):
                return f'<a href="{html.escape(value)}">{html.escape(value)}</a>'
            return html.escape(value)
        if isinstance(value, dict):
            when = format_range(value)
            if when:
                return html.escape(when)
            return f"<code>{html.escape(json.dumps(value, ensure_ascii=False))}</code>"
        if isinstance(value, list):
            if not value:
                return ""
            return "<ul>" + "".join(f"<li>{self.value_html(v, name)}</li>" for v in value) + "</ul>"
        return html.escape(str(value))

    def link_html(self, url: str, label: str) -> str:
        target = self.w.index.resolve(url)
        if target is not None:
            self.reference(target)
        return f'<a href="{html.escape(url)}">{html.escape(label)}</a>'

    def reference(self, target: Bundle) -> None:
        """A prop pointed at another bundle. Terms can become a field value;
        everything else is a link only, and the report says so."""
        target_kind = entity_kind(target)
        in_set = target in self.w.selected
        if target_kind == "taxonomy_term" and self.kind == "node" and self.w.tags_field and in_set and not self.mapped:
            target_uuid = self.w.uuid_for(target)
            if target_uuid not in self.out.term_refs:
                self.out.term_refs.append(target_uuid)
                self.out.depends[target_uuid] = "taxonomy_term"
        elif target_kind == "taxonomy_term" and not in_set:
            self.w.report.lost(self.bundle, "reference-link-only", f"term `{target.data.get('alias')}` is not in this conversion; kept as a link")
        else:
            if self.mapped:
                why = "no mapped field accepts this reference"
            elif self.kind == "taxonomy_term":
                why = "a term cannot hold entity references in the generic mapping"
            else:
                why = f"the generic node type has no field for a {target_kind} reference"
            self.w.report.lost(self.bundle, "reference-link-only", f"`{target.data.get('alias')}`: {why}; kept as a link")

    def figure(self, record: FileRecord, ref: dict) -> str:
        if looks_like_image(record.name):
            alt = html.escape(str(ref.get("alt", "")))
            caption = ref.get("title")
            img = f'<img src="{record.url}" alt="{alt}">'
            if caption:
                img += f"<figcaption>{html.escape(str(caption))}</figcaption>"
            return f"<figure>{img}</figure>"
        label = html.escape(str(ref.get("title") or ref.get("alt") or record.name))
        return f'<p><a href="{record.url}">{label}</a></p>'

    # -- the mapped path --------------------------------------------------

    def mapped_top(self, component: dict) -> dict:
        """Move the props and slot children the mapping names into typed field
        items, and drop what the destination places by configuration. Returns
        a copy of the component holding only what the generic path should
        still see."""
        spec = self.spec if self.spec is not None else BundleSpec(key="")
        props = dict(component.get("props") or {})
        slots = {name: list(children) for name, children in (component.get("slots") or {}).items()}

        for name in list(props):
            if name in HEADING_PROPS:
                continue
            if name in spec.ignore:
                props.pop(name)
                self.w.report.lost(self.bundle, "prop-ignored", f"`{name}` is left out by the mapping")
                continue
            target = spec.props.get(name, name)
            fspec = self.w.mapping.field_spec(target, spec)
            if fspec is None or fspec.type in SLOT_TYPES or fspec.type == "paragraphs":
                continue  # unmapped, or a kind that lives in slots: generic path
            items = self.prop_items(name, props[name], fspec)
            if items is None:
                continue  # could not be typed; reported, generic path
            props.pop(name)
            if items:
                self.out.fields.setdefault(target, []).extend(items)

        for slot_name in list(slots):
            kept = []
            for child in slots[slot_name]:
                if child.get("type") in spec.drop:
                    cprops = child.get("props") or {}
                    what = ", ".join(f"{k}={v}" for k, v in cprops.items() if k not in SILENT_PROPS and not isinstance(v, (dict, list)))
                    self.w.report.lost(self.bundle, "placed-by-config", f"`{child.get('type')}` in slot `{slot_name}` ({what}) is placed by the destination's configuration, not imported as content")
                    continue
                kept.append(child)
            target = spec.slots.get(slot_name, slot_name)
            fspec = None if target == "body" else self.w.mapping.field_spec(target, spec)
            if fspec is None and target != "body" and self.components_field and (
                slot_name in spec.slots or target == self.components_field or target not in self.w.mapping.fields
            ):
                # A slot the spec routes to a paragraphs field, or one it does
                # not name at all: it holds this page's components.
                target = target if slot_name in spec.slots else self.components_field
                fspec = FieldSpec(target, "paragraphs")
            if fspec is not None and fspec.type == "paragraphs":
                if kept:
                    items_ = self.paragraph_items(kept, depth=0)
                    if items_:
                        self.out.fields.setdefault(target, []).extend(items_)
                kept = []
            elif fspec is not None and fspec.type in SLOT_TYPES:
                remaining = []
                for child in kept:
                    if child.get("type") in SLOT_TYPES[fspec.type]:
                        item_ = self.slot_item(child, fspec)
                        if item_ is not None:
                            self.out.fields.setdefault(target, []).append(item_)
                        continue  # consumed (or reported as missing) either way
                    remaining.append(child)
                kept = remaining
            if kept:
                slots[slot_name] = kept
            else:
                slots.pop(slot_name)

        return {**component, "props": props, "slots": slots}

    def prop_items(self, name: str, value, fspec: FieldSpec) -> Optional[list]:
        """Field items for one prop, or None when the value does not fit the type."""
        values = value if isinstance(value, list) else [value]
        items = []
        for one in values:
            if one in ("", None):
                continue
            if fspec.type == "string":
                items.append(item(value=str(one)))
            elif fspec.type in ("decimal", "integer"):
                if isinstance(one, bool) or not isinstance(one, (int, float, str)):
                    self.w.report.lost(self.bundle, "value-unparsed", f"`{name}`: {one!r} is not a number")
                    return None
                items.append(item(value=one if isinstance(one, (int, float)) else str(one).strip()))
            elif fspec.type == "boolean":
                flag = as_bool(one)
                items.append(item(value=flag))
                if flag and fspec.unpublish:
                    self.out.unpublish = True
                    self.w.report.lost(self.bundle, "hidden-unpublished", f"`{name}` is set; the entity is written unpublished as well")
            elif fspec.type == "date":
                day = shift_date(one, fspec.timezone)
                if day is None:
                    self.w.report.lost(self.bundle, "value-unparsed", f"`{name}`: {one!r} is not an ISO date")
                    return None
                items.append(item(value=day))
            elif fspec.type == "link":
                link = link_item(one)
                if link is None:
                    self.w.report.lost(self.bundle, "value-unparsed", f"`{name}`: {one!r} is not a URL")
                    return None
                items.append(link)
            elif fspec.type == "entity_reference":
                ref = self.reference_item(name, one, fspec)
                if ref is not None:
                    items.append(ref)
            else:  # pragma: no cover - SLOT_TYPES are filtered out by the caller
                return None
        return items

    def reference_item(self, name: str, value, fspec: FieldSpec) -> Optional[dict]:
        if not isinstance(value, str):
            self.w.report.lost(self.bundle, "reference-unresolved", f"`{name}` holds {value!r}, not an alias; dropped")
            return None
        target = self.w.index.resolve(value) or self.w.resolve_path(value)
        key = value.rstrip("/") or "/"
        self.out.linked.add(key)
        if target is None:
            self.w.report.lost(self.bundle, "reference-unresolved", f"`{name}` points at `{value}`, which is not a bundle in this tree; dropped")
            return None
        kind = entity_kind(target)
        if kind != fspec.target:
            self.w.report.lost(self.bundle, "reference-wrong-kind", f"`{name}` points at `{value}`, a {kind}; the field takes a {fspec.target}; dropped")
            return None
        if target not in self.w.selected:
            self.w.report.lost(self.bundle, "reference-not-converted", f"`{name}` points at `{value}`, a bundle outside this conversion; dropped")
            return None
        target_uuid = self.w.uuid_for(target)
        self.out.depends[target_uuid] = kind
        return item(entity=target_uuid)

    def slot_item(self, child: dict, fspec: FieldSpec) -> Optional[dict]:
        """A field item for one slot child of a matching kind; None if its
        file is missing (already reported)."""
        props = dict(child.get("props") or {})
        self.consumed_ids.add(child.get("id"))
        if fspec.type == "image":
            ref = props.get("image")
            if not is_asset(ref):
                return None
            return self.image_item(ref, props)
        if fspec.type == "file":
            ref = props.get("file")
            if not is_asset(ref):
                return None
            record = self.file_for(ref)
            if record is None:
                return None
            return item(entity=record.uuid, display=True, description=str(props.get("description") or props.get("title") or ""))
        # text: a text or embed child becomes one formatted value
        source_format = props.get("format")
        if child.get("type") == "embed":
            media = props.get("media")
            body_html = props.get("body_html")
            if is_asset(media):
                record = self.file_for(media)
                if record is None:
                    return None
                tag = "video" if record.mime.startswith("video/") else "audio"
                value = f'<{tag} controls src="{record.url}"></{tag}>'
            elif isinstance(body_html, str) and body_html.strip():
                value = body_html.replace("\r\n", "\n").strip()
            elif props.get("url"):
                urls = props["url"] if isinstance(props["url"], list) else [props["url"]]
                value = "\n".join(f'<p><a href="{html.escape(str(u))}">{html.escape(str(props.get("provider") or u))}</a></p>' for u in urls)
                self.w.report.lost(self.bundle, "embed-link-only", f"`{props.get('provider') or props['url']}` had no markup; written as a link")
            else:
                return None
            if props.get("caption"):
                value += f"\n<p>{inline_markdown(html.escape(str(props['caption'])))}</p>"
        else:
            value = self.text_markup(props, child.get("slots") or {})
            if not value:
                return None
        fmt = fspec.format or self.w.mapping.format_for(source_format, self.w.text_format)
        return item(value=value, format=fmt)

    def image_item(self, ref: dict, props: dict) -> Optional[dict]:
        record = self.file_for(ref)
        if record is None or not looks_like_image(record.name):
            return None
        image = {
            "entity": record.uuid,
            "alt": str(ref.get("alt", "")),
            "title": str(ref.get("title", "") or ""),
        }
        if props.get("width") is not None:
            image["width"] = props["width"]
        if props.get("height") is not None:
            image["height"] = props["height"]
        return image

    def text_markup(self, props: dict, slots: dict) -> str:
        """`body_html`, else the Markdown body rendered; inline images in an
        `images` slot registered and repointed."""
        body_html = props.get("body_html")
        body = None
        for key in BODY_PROPS:
            if key in props:
                body = props[key]
                break
        if isinstance(body_html, str) and body_html.strip():
            markup = body_html.replace("\r\n", "\n")
        elif isinstance(body, str) and body.strip():
            markup = markdown_to_html(body)
            self.w.report.lost(self.bundle, "markdown-rendered", "no `body_html`; the Markdown `body` was rendered by the built-in minimal converter")
        else:
            return ""
        for child in (slots.get("images") or []):
            if is_asset((child.get("props") or {}).get("image")):
                self.file_for(child["props"]["image"])
                self.consumed_ids.add(child.get("id"))
        return self.rewrite_sources(markup).strip()

    # -- paragraphs -------------------------------------------------------

    def paragraph_items(self, children: list, depth: int) -> list:
        """`{entity: record}` items for a list of sibling components, in
        document order. Components with no paragraph spec are flattened (see
        `unmapped_paragraph`); a paragraph's unmapped slots are hoisted into
        this list after it, so nothing is lost by nesting."""
        items = []
        for child in children:
            if child.get("id") in self.consumed_ids:
                continue
            pspec = self.w.mapping.paragraph_spec(str(child.get("type", "")))
            if pspec is None:
                items.extend(self.unmapped_paragraph(child, depth))
                continue
            record, hoisted = self.paragraph(child, pspec, depth)
            items.append({"entity": record})
            items.extend(hoisted)
        return items

    def paragraph_uuid(self, component: dict, depth: int) -> str:
        self.out.paragraphs += 1
        key = component.get("id") or f"n{self.out.paragraphs}"
        return str(uuid.uuid5(NAMESPACE, f"paragraph:{self.alias}#{key}"))

    def paragraph(self, component: dict, pspec: ParagraphSpec, depth: int) -> tuple:
        """One component as a paragraph record (`_meta` + `default`), plus
        any items hoisted out of slots the spec does not name."""
        ctype = str(component.get("type", ""))
        props = dict(component.get("props") or {})
        slots = component.get("slots") or {}
        self.consumed_ids.add(component.get("id"))
        fields: dict = {}
        consumed: set = set()
        hoisted: list = []

        for name, target in pspec.props.items():
            companion = "body_html" if name == "body" else f"{name}_html"
            if name not in props and companion not in props:
                continue
            value = props[name] if name in props else props[companion]
            fspec = self.w.mapping.field_spec(target, pspec) or FieldSpec(target, infer_field_type(name, value))
            items_ = self.paragraph_field_items(ctype, name, value, fspec, props, slots, consumed)
            consumed.add(name)
            if companion in props:
                consumed.add(companion)
            if items_:
                fields.setdefault(target, []).extend(items_)
                if fspec.type == "image":
                    consumed.update(("width", "height"))

        for name, value in props.items():
            if name in consumed or name in ("format",) or value in ("", None, [], {}):
                continue
            if name.endswith("_html") and name[:-5] in consumed:
                continue  # the HTML companion of a prop that was written
            if name.endswith("_format") and name[:-7] in consumed:
                continue
            shown = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
            self.w.report.lost(self.bundle, "paragraph-prop-dropped", f"`{ctype}.{name}` has no field on paragraph type `{pspec.bundle}`; dropped ({shown[:80]})")

        for slot_name, children in slots.items():
            if slot_name in pspec.slots:
                nested = self.paragraph_items(children, depth + 1)
                if nested:
                    fields.setdefault(pspec.slots[slot_name], []).extend(nested)
            elif slot_name == "images" and ctype in PROSE_TYPES:
                for child in children:  # inline images of the prose, already registered
                    if is_asset((child.get("props") or {}).get("image")):
                        self.file_for(child["props"]["image"])
                        self.consumed_ids.add(child.get("id"))
            else:
                extra = self.paragraph_items(children, depth)
                if extra:
                    hoisted.extend(extra)
                    self.w.report.lost(self.bundle, "paragraph-slot-hoisted", f"`{ctype}.{slot_name}` has no paragraphs field on `{pspec.bundle}`; its {len(extra)} component(s) follow the paragraph as siblings")

        record = {
            "_meta": {
                "version": "1.0",
                "entity_type": "paragraph",
                "uuid": self.paragraph_uuid(component, depth),
                "bundle": pspec.bundle,
                "default_langcode": self.w.langcode,
            },
            "default": {"status": [item(value=True)], **fields},
        }
        return record, hoisted

    def paragraph_field_items(self, ctype: str, name: str, value, fspec: FieldSpec, props: dict, slots: dict, consumed: set) -> list:
        """Field items for one paragraph prop. Reports and returns [] when
        the value does not fit."""
        if fspec.type == "paragraphs":
            self.w.report.lost(self.bundle, "paragraph-prop-dropped", f"`{ctype}.{name}` is a prop but `{fspec.name}` is a paragraphs field; put the children in a slot")
            return []
        if is_raw(value):
            raw = value["$raw"]
            text = json.dumps(raw, indent=2, ensure_ascii=False)
            self.w.report.lost(self.bundle, "raw-as-json", f"`{ctype}.{name}` is a `$raw` {raw.get('type')} value; written to `{fspec.name}` as JSON")
            if fspec.type == "text":
                return [item(value=f"<pre>{html.escape(text)}</pre>", format=self.w.mapping.format_for(None, self.w.text_format))]
            if fspec.type == "string":
                return [item(value=json.dumps(raw, ensure_ascii=False))]
            self.w.report.lost(self.bundle, "paragraph-prop-dropped", f"`{ctype}.{name}`: a `$raw` value cannot be typed as {fspec.type}; dropped")
            return []
        if fspec.type == "text":
            companion = "body_html" if name == "body" else f"{name}_html"
            fmt_key = "format" if name in BODY_PROPS or name == "body_html" else f"{name}_format"
            markup = None
            if isinstance(props.get(companion), str) and props[companion].strip():
                markup = props[companion]
                consumed.add(companion)
            elif isinstance(value, str) and value.strip():
                if name.endswith("_html") or looks_like_html(value):
                    markup = value
                else:
                    markup = markdown_to_html(value)
                    self.w.report.lost(self.bundle, "markdown-rendered", f"`{ctype}.{name}`: no HTML companion; the Markdown was rendered by the built-in minimal converter")
            if markup is None:
                return []
            for child in (slots.get("images") or []) if ctype in PROSE_TYPES else []:
                if is_asset((child.get("props") or {}).get("image")):
                    self.file_for(child["props"]["image"])
                    self.consumed_ids.add(child.get("id"))
            markup = self.rewrite_sources(markup.replace("\r\n", "\n")).strip()
            fmt = fspec.format or self.w.mapping.format_for(props.get(fmt_key) or props.get("format"), self.w.text_format)
            return [item(value=markup, format=fmt)]
        if fspec.type == "image":
            items_ = []
            for one in (value if isinstance(value, list) else [value]):
                if not is_asset(one):
                    self.w.report.lost(self.bundle, "value-unparsed", f"`{ctype}.{name}`: {one!r} is not an asset reference")
                    continue
                image = self.image_item(one, props)
                if image is not None:
                    items_.append(image)
            return items_
        if fspec.type == "file":
            items_ = []
            for one in (value if isinstance(value, list) else [value]):
                if not is_asset(one):
                    self.w.report.lost(self.bundle, "value-unparsed", f"`{ctype}.{name}`: {one!r} is not an asset reference")
                    continue
                record = self.file_for(one)
                if record is not None:
                    items_.append(item(entity=record.uuid, display=True, description=str(one.get("title") or one.get("alt") or "")))
            return items_
        return self.prop_items(f"{ctype}.{name}", value, fspec) or []

    def unmapped_paragraph(self, component: dict, depth: int) -> list:
        """A component type with no paragraph spec: flattened by the generic
        path into one `text` paragraph when the mapping has one, else into
        the body. Either way the report says so."""
        ctype = str(component.get("type", ""))
        saved, self.parts = self.parts, []
        self.component(component, depth=depth + 1)
        markup = "\n".join(part for part in self.parts if part).strip()
        self.parts = saved
        text_spec = self.w.mapping.paragraph_spec("text")
        text_field = text_spec.text_field(self.w.mapping) if text_spec is not None else None
        if not markup:
            self.w.report.lost(self.bundle, "paragraph-unmapped", f"`{ctype}` has no paragraph mapping and nothing to carry; dropped")
            return []
        if text_field:
            self.w.report.lost(self.bundle, "paragraph-unmapped", f"`{ctype}` has no paragraph mapping; flattened into a `{text_spec.bundle}` paragraph (`{text_field}`)")
            record = {
                "_meta": {
                    "version": "1.0",
                    "entity_type": "paragraph",
                    "uuid": self.paragraph_uuid(component, depth),
                    "bundle": text_spec.bundle,
                    "default_langcode": self.w.langcode,
                },
                "default": {"status": [item(value=True)], text_field: [item(value=markup, format=self.w.mapping.format_for(None, self.w.text_format))]},
            }
            return [{"entity": record}]
        self.parts.append(markup)
        self.w.report.lost(self.bundle, "paragraph-unmapped", f"`{ctype}` has no paragraph mapping and no `text` paragraph is mapped; flattened into the body")
        return []

    # -- components -------------------------------------------------------

    def run(self) -> Composed:
        components = self.bundle.data.get("components") or []
        if self.components_field and components and self.w.mapping.paragraph_spec(str(components[0].get("type", ""))) is not None:
            # No page wrapper: the bundle's component list is the page's content.
            items_ = self.paragraph_items(components, depth=0)
            if items_:
                self.out.fields[self.components_field] = items_
        else:
            for component in components:
                self.component(component, depth=0, top=True)
        self.out.html = "\n".join(part for part in self.parts if part).strip()
        return self.out

    def component(self, component: dict, depth: int, top: bool = False) -> None:
        if component.get("id") in self.consumed_ids:
            return
        if top and self.mapped:
            component = self.mapped_top(component)
        ctype = str(component.get("type", ""))
        props = dict(component.get("props") or {})
        slots = component.get("slots") or {}
        level = min(2 + depth, 6)

        heading = None
        for key in HEADING_PROPS:
            if key in props:
                heading = props.pop(key)
                break
        if heading and str(heading).strip() != self.title.strip():
            self.parts.append(f"<h{level}>{html.escape(str(heading))}</h{level}>")

        if ctype in PLACEHOLDER_TYPES:
            what = ", ".join(f"{k}={v}" for k, v in props.items() if k != "see")
            see = props.get("see")
            note = f" (see {see})" if see else ""
            self.parts.append(f"<p><em>[{ctype}: {html.escape(what)}{html.escape(note)}]</em></p>")
            self.w.report.lost(self.bundle, "placeholder", f"`{ctype}` component ({what}) has no content to import; left as a bracketed note")
            return

        if ctype == "image" and is_asset(props.get("image")):
            self.image(props.pop("image"), props)
        elif ctype == "file" and is_asset(props.get("file")):
            record = self.file_for(props.pop("file"))
            if record is not None:
                self.parts.append(self.figure(record, {"title": props.pop("title", None) or props.pop("caption", None)}))
        elif ctype == "embed":
            self.embed(props)
        else:
            self.prose(props, slots)

        details = {k: v for k, v in props.items() if k not in SILENT_PROPS and v not in ("", None, [])}
        if details:
            rows = "".join(
                f"<dt>{html.escape(pretty(k))}</dt><dd>{self.value_html(v, k)}</dd>" for k, v in details.items()
            )
            self.parts.append(f'<dl class="toadshade-fields">{rows}</dl>')
            if top:
                self.w.report.lost(
                    self.bundle, "fields-flattened",
                    f"{len(details)} field(s) of `{ctype}` have no destination field; listed in the body as details: {', '.join(details)}",
                )

        for slot_name, children in slots.items():
            if ctype in ("text", "block", "hero") and slot_name == "images":
                continue  # inline images, handled with the prose
            for child in children:
                self.component(child, depth + 1)

    def prose(self, props: dict, slots: dict) -> None:
        body_html = props.get("body_html")
        body = None
        for key in BODY_PROPS:
            if key in props:
                body = props.pop(key)
                break
        if isinstance(body_html, str) and body_html.strip():
            markup = body_html.replace("\r\n", "\n")
        elif isinstance(body, str) and body.strip():
            markup = markdown_to_html(body)
            self.w.report.lost(self.bundle, "markdown-rendered", "no `body_html`; the Markdown `body` was rendered by the built-in minimal converter")
        else:
            markup = ""
        # Inline images: the exporter copied them into assets/ and listed them
        # in an `images` slot. Register those so the <img src> rewrite can
        # find them, and do not emit them a second time as figures.
        inline = [c for c in (slots.get("images") or []) if is_asset((c.get("props") or {}).get("image"))]
        for child in inline:
            self.file_for(child["props"]["image"])
            self.consumed_ids.add(child.get("id"))
        own_image = props.pop("image", None) if is_asset(props.get("image")) else None
        record = self.file_for(own_image) if own_image else None  # before the rewrite, so it can be matched
        if markup:
            markup = self.rewrite_sources(markup)
            self.parts.append(markup)
            if self.mapped and self.out.body_format is None:
                self.out.body_format = self.w.mapping.format_for(props.get("format"), self.w.text_format)
        if own_image is not None and record is not None and not (markup and record.url in markup):
            self.image(own_image, props)  # a hero's image is the page's lead image

    def image(self, ref: dict, props: dict) -> None:
        if self._wants_cover and self.out.cover is None:
            cover = self.image_item(ref, props)
            if cover is not None:
                props.pop("width", None)
                props.pop("height", None)
                self.out.cover = cover
                return
        record = self.file_for(ref)
        if record is None:
            return
        props.pop("width", None)
        props.pop("height", None)
        self.parts.append(self.figure(record, ref))
        if self.kind == "node" and self.w.image_field and not self.mapped:
            self.w.report.lost(self.bundle, "image-inlined", f"`{ref['$asset']}`: the image field holds one image; this one is an `<img>` in the body")
        elif self.kind == "taxonomy_term" and not self.mapped:
            self.w.report.lost(self.bundle, "image-inlined", f"`{ref['$asset']}`: a term in the generic mapping has no image field; `<img>` in the description")
        elif self.mapped:
            self.w.report.lost(self.bundle, "image-inlined", f"`{ref['$asset']}`: no mapped image field for its slot; `<img>` in the body")

    def embed(self, props: dict) -> None:
        media = props.pop("media", None)
        body_html = props.pop("body_html", None)
        url = props.pop("url", None)
        provider = props.pop("provider", None)
        caption = props.pop("caption", None)
        if is_asset(media):
            record = self.file_for(media)
            if record is not None:
                tag = "video" if record.mime.startswith("video/") else "audio"
                self.parts.append(f'<{tag} controls src="{record.url}"></{tag}>')
                self.w.report.lost(self.bundle, "embed-raw", f"local `{media['$asset']}` written as a bare `<{tag}>` tag; renders only if the text format allows it")
        elif isinstance(body_html, str) and body_html.strip():
            self.parts.append(body_html.replace("\r\n", "\n").strip())
            self.w.report.lost(self.bundle, "embed-raw", f"`{provider or url or 'embed'}` kept as its original markup; renders only if the text format allows `<iframe>`")
        elif url:
            urls = url if isinstance(url, list) else [url]
            for one in urls:
                self.parts.append(f'<p><a href="{html.escape(str(one))}">{html.escape(str(provider or one))}</a></p>')
            self.w.report.lost(self.bundle, "embed-link-only", f"`{provider or url}` had no markup; written as a link")
        if caption:
            self.parts.append(f"<p>{inline_markdown(html.escape(str(caption)))}</p>")
        props.pop("format", None)


# --------------------------------------------------------------------------
# 5. The destination
# --------------------------------------------------------------------------


def epoch(value) -> Optional[int]:
    """An ISO 8601 string from a bundle's `meta` as a Unix timestamp."""
    if isinstance(value, (int, float)):
        return int(value)
    if not isinstance(value, str):
        return None
    try:
        moment = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_dt.timezone.utc)
    return int(moment.timestamp())


def item(**properties) -> dict:
    return {k: v for k, v in properties.items() if v is not None}


class ToadshadeToDefaultContent(Destination):
    """Read a content tree, write a Default Content folder."""

    name = "toadshade-to-default-content"

    def __init__(
        self,
        content_root,
        out_dir,
        only=(),
        node_type: str = "article",
        vocabulary: str = "tags",
        image_field: Optional[str] = "field_image",
        tags_field: Optional[str] = "field_tags",
        text_format: str = "full_html",
        langcode: str = "en",
        users: str = "skip",
        files_dir: str = "toadshade",
        files_url: str = "/sites/default/files",
        recipe: Optional[str] = None,
        clean: bool = False,
        mapping: Optional[Mapping] = None,
        site_dir=None,
        front_alias: Optional[str] = None,
        recipe_requires=(),
        config: Optional[dict] = None,
        install=(),
    ):
        super().__init__(content_root, out_dir, only)
        self.node_type = node_type
        self.vocabulary = vocabulary
        self.image_field = image_field or None
        self.tags_field = tags_field or None
        self.text_format = text_format
        self.langcode = langcode
        if users not in ("skip", "entities"):
            raise ValueError("users must be 'skip' or 'entities'")
        self.users = users
        self.files = FileStore(files_dir, files_url)
        self.recipe = recipe
        self.clean = clean
        self.mapping = mapping if mapping is not None else Mapping()
        self.site_dir = Path(site_dir) if site_dir else None
        self.front_alias = front_alias
        self.recipe_requires = list(recipe_requires or ())
        self.config = dict(config or {})        # config name → data, written to config/ in the recipe
        self.install = list(install or ())      # modules recipe.yml installs first
        self.front_page: Optional[str] = None   # the alias page.front should point at
        self.entities: dict = {}   # uuid → (entity_type, data)
        self.selected: list = []
        self.user_uuids: dict = {}  # alias → uuid, for `uid` references
        self.by_path: dict = {}     # meta.path → bundle, a second way to resolve references

    # -- identity ---------------------------------------------------------

    def uuid_for(self, bundle: Bundle) -> str:
        kind = entity_kind(bundle)
        alias = bundle.data.get("alias") or f"/{bundle.slug}"
        return str(uuid.uuid5(NAMESPACE, f"{kind}:{alias}"))

    def bundle_spec_for(self, bundle: Bundle) -> Optional[BundleSpec]:
        components = bundle.data.get("components") or []
        ctype = str(components[0].get("type", "")) if components else ""
        bundle_type = bundle.data.get("type")
        return self.mapping.bundle_spec(ctype, source_bundle(bundle), str(bundle_type) if bundle_type else None)

    def resolve_path(self, value) -> Optional[Bundle]:
        """A bundle by its source path (`/taxonomy/term/22`), for references an
        exporter could not turn into an alias."""
        if isinstance(value, str):
            return self.by_path.get(value.rstrip("/"))
        return None

    # -- the pipeline -----------------------------------------------------

    def run(self):
        report = super().run()
        return report

    def convert(self, bundle: Bundle) -> None:
        if not self.by_path and self.index is not None:
            for other in self.index.bundles:
                path = (other.data.get("meta") or {}).get("path")
                if isinstance(path, str) and path:
                    self.by_path.setdefault(path.rstrip("/"), other)
        kind = entity_kind(bundle)
        if kind == "user":
            if self.users == "skip":
                self.report.lost(bundle, "user-skipped", "user bundles are not converted unless --users entities")
                return
            self.user(bundle)
            return
        composed = _Composer(self, bundle, kind).run()
        if kind == "taxonomy_term":
            self.term(bundle, composed)
        else:
            self.node(bundle, composed)
        self.dead_links(bundle, composed)
        self.unused_assets(bundle, composed)
        self.dropped_meta(bundle)

    def finish(self) -> None:
        if self.clean and self.out_dir.exists():
            shutil.rmtree(self.out_dir)
        content = self.out_dir / "content"
        content.mkdir(parents=True, exist_ok=True)
        if self.mapping.menus:
            self.menu_links()
        for record in self.files.records():
            self.entities[record.uuid] = ("file", self.file_entity(record))
        for entity_uuid, (entity_type, data) in self.entities.items():
            folder = content / entity_type
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{entity_uuid}.yml").write_text(dump_yaml(data), encoding="utf-8")
        for record in self.files.records():
            (content / "file" / record.name).write_bytes(record.data)
        if self.config:
            config_dir = self.out_dir / "config"
            config_dir.mkdir(parents=True, exist_ok=True)
            for name, data in sorted(self.config.items()):
                (config_dir / f"{name}.yml").write_text(dump_yaml(data), encoding="utf-8")
        if self.recipe:
            recipe = {
                "name": self.recipe,
                "description": f"Content converted from a Toadshade tree by {GENERATOR}.",
                "type": "Content",
            }
            if self.recipe_requires:
                recipe["recipes"] = list(self.recipe_requires)
            if self.install:
                recipe["install"] = list(self.install)
            config_section: dict = {}
            if self.config:
                # Config that already exists on the destination is left alone
                # instead of failing the apply when it differs.
                config_section["strict"] = False
            if self.front_page:
                config_section["actions"] = {"system.site": {"simpleConfigUpdate": {"page.front": self.front_page}}}
            if config_section:
                recipe["config"] = config_section
            (self.out_dir / "recipe.yml").write_text(dump_yaml(recipe), encoding="utf-8")
        counts = {}
        for entity_type, _data in self.entities.values():
            counts[entity_type] = counts.get(entity_type, 0) + 1
        note = (
            "Written by " + GENERATOR + ": " + ", ".join(f"{n} {t}" for t, n in sorted(counts.items()))
            + f". Mapping: nodes → `{self.node_type}`, terms → `{self.vocabulary}`, "
            + f"text format `{self.text_format}`, image field `{self.image_field or 'none'}`, "
            + f"term field `{self.tags_field or 'none'}`, users `{self.users}`."
        )
        if not self.mapping.is_empty():
            where = f"file from `{self.mapping.source}`" if self.mapping.source else "generated from the schema"
            note += (
                f" Mapping {where}: {len(self.mapping.bundles)} bundle spec(s), "
                f"{len(self.mapping.fields)} field spec(s)"
            )
            if self.mapping.paragraphs:
                note += f", {len(self.mapping.paragraphs)} paragraph spec(s)"
            note += "; unmapped bundles and props take the generic path above."
        if self.config:
            note += f" Config: {len(self.config)} file(s) in `config/`; recipe installs {', '.join(self.install)}."
        self.report.notes.append(note)

    # -- entities ---------------------------------------------------------

    def meta(self, bundle: Bundle, entity_type: str, drupal_bundle: Optional[str], depends: dict) -> dict:
        meta = {
            "version": "1.0",
            "entity_type": entity_type,
            "uuid": self.uuid_for(bundle),
        }
        if drupal_bundle:
            meta["bundle"] = drupal_bundle
        meta["default_langcode"] = self.langcode
        if depends:
            meta["depends"] = dict(sorted(depends.items()))
        return meta

    def path_item(self, bundle: Bundle) -> Optional[list]:
        alias = bundle.data.get("alias")
        if not alias or alias == "/":
            if alias == "/":
                if self.front_alias:
                    self.front_page = self.front_alias
                    self.report.lost(bundle, "alias-front", f"alias `/` is written as `{self.front_alias}`; the recipe sets `system.site: page.front` to it")
                    return [item(alias=self.front_alias, langcode=self.langcode)]
                self.report.lost(bundle, "alias-dropped", "alias `/` is the front page, which is site configuration (`system.site: page.front`), not a path alias")
            return None
        return [item(alias=alias, langcode=self.langcode)]

    def owner(self, bundle: Bundle, depends: dict) -> dict:
        meta = bundle.data.get("meta") or {}
        owner_alias = meta.get("uid")
        if isinstance(owner_alias, str) and owner_alias in self.user_uuids:
            depends[self.user_uuids[owner_alias]] = "user"
            return item(entity=self.user_uuids[owner_alias])
        if isinstance(owner_alias, str) and owner_alias in self.mapping.users:
            return item(target_id=int(self.mapping.users[owner_alias]))
        if owner_alias not in (None, "", 1, "1"):
            self.report.lost(bundle, "author-dropped", f"author `{owner_alias}` is not a converted user; owned by user 1 instead")
        return item(target_id=1)

    def node(self, bundle: Bundle, composed: Composed) -> None:
        meta = bundle.data.get("meta") or {}
        depends = dict(composed.depends)
        spec = composed.spec
        node_type = spec.type if spec is not None and spec.type else self.node_type
        default = {
            "revision_uid": [item(target_id=1)],
            "status": [item(value=bool(int(meta.get("status", 1) or 0)) and not composed.unpublish)],
            "uid": [self.owner(bundle, depends)],
            "title": [item(value=str(bundle.data.get("title", bundle.slug)))],
        }
        created = epoch(meta.get("created"))
        if created is not None:
            default["created"] = [item(value=created)]
        default["promote"] = [item(value=bool(int(meta.get("promote", 0) or 0)))]
        default["sticky"] = [item(value=bool(int(meta.get("sticky", 0) or 0)))]
        path = self.path_item(bundle)
        if path:
            default["path"] = path
        mapped = composed.mapped
        if composed.html or not mapped:
            default["body"] = [item(value=composed.html, format=composed.body_format or self.text_format, summary="")]
        if composed.cover and self.image_field and not mapped:
            default[self.image_field] = [composed.cover]
        if composed.term_refs and self.tags_field and not mapped:
            default[self.tags_field] = [item(entity=u) for u in composed.term_refs]
        default.update(composed.fields)
        source = source_bundle(bundle)
        if spec is not None and spec.collapse:
            self.report.lost(bundle, "bundle-collapsed", f"`{entity_kind(bundle)}-{source}` becomes a node of type `{node_type}` by the mapping, fields in the body")
        elif source and source != node_type:
            self.report.lost(bundle, "bundle-collapsed", f"`{entity_kind(bundle)}-{source}` becomes a node of type `{node_type}`")
        entity_uuid = self.uuid_for(bundle)
        self.entities[entity_uuid] = ("node", {"_meta": self.meta(bundle, "node", node_type, depends), "default": default})
        what = f"node `{node_type}` `{entity_uuid}`"
        if mapped and composed.fields:
            what += f", {len(composed.fields)} typed field(s)"
        if composed.paragraphs:
            what += f", {composed.paragraphs} paragraph(s)"
        if composed.files:
            what += f", {len(composed.files)} file(s)"
        self.report.record(bundle, what)

    def term(self, bundle: Bundle, composed: Composed) -> None:
        meta = bundle.data.get("meta") or {}
        depends = dict(composed.depends)
        spec = composed.spec
        vocabulary = spec.vocabulary if spec is not None and spec.vocabulary else self.vocabulary
        default = {
            "status": [item(value=bool(int(meta.get("status", 1) or 0)) and not composed.unpublish)],
            "name": [item(value=str(bundle.data.get("title", bundle.slug)))],
        }
        if composed.html:
            default["description"] = [item(value=composed.html, format=composed.body_format or self.text_format)]
        default["weight"] = [item(value=int(meta.get("weight", 0) or 0))]
        default["parent"] = [item(target_id=0)]
        path = self.path_item(bundle)
        if path:
            default["path"] = path
        default.update(composed.fields)
        source = source_bundle(bundle)
        if source and source != vocabulary:
            self.report.lost(bundle, "bundle-collapsed", f"`taxonomy_term-{source}` becomes a term in `{vocabulary}`")
        if composed.term_refs:
            # A term cannot carry references in the generic mapping; they
            # were rendered as links and reported by the composer already.
            pass
        entity_uuid = self.uuid_for(bundle)
        self.entities[entity_uuid] = ("taxonomy_term", {"_meta": self.meta(bundle, "taxonomy_term", vocabulary, depends), "default": default})
        what = f"taxonomy_term `{vocabulary}` `{entity_uuid}`"
        if spec is not None and composed.fields:
            what += f", {len(composed.fields)} typed field(s)"
        if composed.files:
            what += f", {len(composed.files)} file(s)"
        self.report.record(bundle, what)

    def user(self, bundle: Bundle) -> None:
        meta = bundle.data.get("meta") or {}
        props = (bundle.data.get("components") or [{}])[0].get("props") or {}
        alias = str(bundle.data.get("alias"))
        name = str(props.get("name") or props.get("title") or bundle.data.get("title") or bundle.slug)
        if alias in self.mapping.users:
            self.report.lost(bundle, "user-existing", f"`{alias}` is user {self.mapping.users[alias]} on the destination already; not written, content stays owned by that account")
            return
        default = {
            "name": [item(value=name)],
            "status": [item(value=bool(int(meta.get("status", 1) or 0)))],
        }
        created = epoch(meta.get("created"))
        if created is not None:
            default["created"] = [item(value=created)]
        if meta.get("timezone"):
            default["timezone"] = [item(value=str(meta["timezone"]))]
        roles = props.get("roles") or []
        if roles:
            mapped = [self.mapping.roles[r] for r in roles if r in self.mapping.roles]
            unmapped = [r for r in roles if r not in self.mapping.roles]
            if mapped:
                default["roles"] = [item(target_id=r) for r in mapped]
            if unmapped:
                self.report.lost(bundle, "roles-dropped", f"roles {unmapped} are not written; the destination's role ids are unknown")
        self.report.lost(bundle, "credentials-absent", "no password or email is written; the account cannot log in until an administrator sets one")
        entity_uuid = self.uuid_for(bundle)
        self.user_uuids[alias] = entity_uuid
        self.entities[entity_uuid] = ("user", {"_meta": self.meta(bundle, "user", None, {}), "default": default})
        self.report.record(bundle, f"user `{entity_uuid}` (name only)" + (f", roles {default['roles']}" if "roles" in default else ""))

    def file_entity(self, record: FileRecord) -> dict:
        return {
            "_meta": {
                "version": "1.0",
                "entity_type": "file",
                "uuid": record.uuid,
                "default_langcode": self.langcode,
            },
            "default": {
                "uid": [item(target_id=1)],
                "filename": [item(value=record.name)],
                "uri": [item(value=record.uri)],
                "filemime": [item(value=record.mime)],
                "filesize": [item(value=record.size)],
                "status": [item(value=True)],
            },
        }

    # -- menus ------------------------------------------------------------

    def menu_links(self) -> None:
        """`_site/menus.json` → one `menu_link_content` entity per link in the
        menus the mapping names. Identity is `uuid5(menu_link_content:<menu>:<path>)`."""
        if self.site_dir is None:
            self.report.lost(None, "menus-skipped", "the mapping names menus but no --site-dir was given; no menu links written")
            return
        menus_file = self.site_dir / "menus.json"
        if not menus_file.is_file():
            self.report.lost(None, "menus-skipped", f"`{menus_file}` not found; no menu links written")
            return
        data = json.loads(menus_file.read_text(encoding="utf-8"))
        written = 0
        for menu in data.get("menus") or []:
            source_name = str(menu.get("name", ""))
            if source_name not in self.mapping.menus:
                continue
            menu_name = str(self.mapping.menus[source_name])
            for link in menu.get("links") or []:
                written += self.menu_link(link, source_name, menu_name, parent_uuid=None)
        self.report.notes.append(f"Menu links: {written} written from `{menus_file.name}` into {sorted(set(self.mapping.menus.values()))}.")

    def menu_link(self, link: dict, source_name: str, menu_name: str, parent_uuid: Optional[str]) -> int:
        path = str(link.get("path", ""))
        target = link.get("target") or {}
        depends: dict = {}
        if path == "<front>":
            uri = "internal:/"
        elif target.get("external") or is_url(path):
            uri = path
        else:
            alias = target.get("alias")
            uri = "internal:" + (alias if isinstance(alias, str) and alias.startswith("/") else "/" + path.lstrip("/"))
            bundle = self.index.by_alias.get(alias) if isinstance(alias, str) else None
            if bundle is not None and bundle in self.selected and entity_kind(bundle) != "user":
                depends[self.uuid_for(bundle)] = entity_kind(bundle)
        link_uuid = str(uuid.uuid5(NAMESPACE, f"menu_link_content:{source_name}:{path}"))
        if link_uuid in self.entities:
            link_uuid = str(uuid.uuid5(NAMESPACE, f"menu_link_content:{source_name}:{path}:{link.get('mlid')}"))
        default = {
            "enabled": [item(value=not bool(link.get("hidden", False)))],
            "title": [item(value=str(link.get("title", path)))],
            "menu_name": [item(value=menu_name)],
            "link": [item(uri=uri, title="", options={})],
            "external": [item(value=bool(target.get("external") or is_url(path)))],
            "rediscover": [item(value=False)],
            "weight": [item(value=int(link.get("weight", 0) or 0))],
            "expanded": [item(value=bool(link.get("expanded", False)))],
        }
        if parent_uuid:
            default["parent"] = [item(value=f"menu_link_content:{parent_uuid}")]
            depends[parent_uuid] = "menu_link_content"
        meta = {"version": "1.0", "entity_type": "menu_link_content", "uuid": link_uuid, "bundle": "menu_link_content", "default_langcode": self.langcode}
        if depends:
            meta["depends"] = dict(sorted(depends.items()))
        self.entities[link_uuid] = ("menu_link_content", {"_meta": meta, "default": default})
        self.report.written[f"(menu {source_name})"].append(f"menu_link_content `{link_uuid}` `{default['title'][0]['value']}` → `{uri}`" + (" (disabled)" if link.get("hidden") else ""))
        count = 1
        for child in link.get("children") or []:
            count += self.menu_link(child, source_name, menu_name, parent_uuid=link_uuid)
        return count

    # -- bookkeeping for the report ----------------------------------------

    def dead_links(self, bundle: Bundle, composed: Composed) -> None:
        """Links in the prose that lead nowhere in the destination. Aliases
        the composer already reported as references are not repeated."""
        seen = set(composed.linked)
        for match in _HREF.finditer(composed.html):
            href = match.group(2).rstrip("/") or "/"
            if href in seen:
                continue
            seen.add(href)
            if href.startswith(self.files.files_url + "/"):
                continue
            target = self.index.by_alias.get(href)
            if target is None:
                self.report.lost(bundle, "link-no-page", f"body links to `{href}`, which is not a bundle in this tree (a listing page, a menu path, or a file)")
            elif target not in self.selected:
                self.report.lost(bundle, "link-not-converted", f"body links to `{href}`, a bundle outside this conversion")

    def unused_assets(self, bundle: Bundle, composed: Composed) -> None:
        if not bundle.assets_dir.is_dir():
            return
        used = {record.sha256 for record in composed.files}
        for path in sorted(bundle.assets_dir.rglob("*")):
            if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() not in used:
                self.report.lost(bundle, "asset-unreferenced", f"`{path.relative_to(bundle.path)}` is in assets/ but no component refers to it; not imported")

    def dropped_meta(self, bundle: Bundle) -> None:
        meta = bundle.data.get("meta") or {}
        carried = {"source", "generator", "entity_type", "bundle", "id", "path", "langcode", "status", "created", "uid", "promote", "sticky", "weight", "timezone"}
        dropped = sorted(k for k in meta if k not in carried)
        if dropped:
            self.report.lost(bundle, "meta-dropped", f"meta keys with no place in Default Content: {', '.join(dropped)}")


# --------------------------------------------------------------------------
# 6. YAML out
# --------------------------------------------------------------------------


def dump_yaml(data: dict) -> str:
    """Drupal's Symfony YAML parser reads PyYAML's block style without fuss.

    `sort_keys=False` keeps `_meta` first and fields in the order written;
    `width` is huge so a long body stays one scalar instead of a folded one;
    `allow_unicode` keeps names like Jürgen readable in the file.
    """
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise SystemExit(
            "toadshade-to-default-content needs PyYAML: pip install 'toadshade[default-content]'"
        ) from exc
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=1_000_000, default_flow_style=False)


# --------------------------------------------------------------------------
# 7. Command line
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="toadshade-to-default-content",
        description="Write a Toadshade content tree as Drupal Default Content (a recipe's content/ folder).",
    )
    parser.add_argument("content_root", help="the Toadshade content root")
    parser.add_argument("out_dir", help="where to write recipe.yml and content/<entity_type>/<uuid>.yml")
    parser.add_argument("--only", action="append", default=[], metavar="BUNDLE",
                        help="convert only this bundle (alias or directory); repeatable. Other bundles are still read so links resolve")
    parser.add_argument("--node-type", default="article", help="Drupal node type for every page bundle (default: article)")
    parser.add_argument("--vocabulary", default="tags", help="vocabulary for every term bundle (default: tags)")
    parser.add_argument("--image-field", default="field_image", help="image field on the node type for the first image (default: field_image)")
    parser.add_argument("--no-image-field", action="store_true", help="the node type has no image field; inline every image")
    parser.add_argument("--tags-field", default="field_tags", help="term reference field on the node type (default: field_tags)")
    parser.add_argument("--no-tags-field", action="store_true", help="the node type has no term field; keep term references as links")
    parser.add_argument("--text-format", default="full_html", help="text format for bodies and descriptions (default: full_html, so embeds survive)")
    parser.add_argument("--langcode", default="en", help="language code written on every entity (default: en)")
    parser.add_argument("--users", choices=["skip", "entities"], default="skip", help="skip user bundles (default) or write them as users without credentials")
    parser.add_argument("--files-dir", default="toadshade", help="folder under public:// for the files (default: toadshade)")
    parser.add_argument("--files-url", default="/sites/default/files", help="URL path of the public files directory, for <img src> (default: /sites/default/files)")
    parser.add_argument("--recipe", default=None, metavar="NAME", help="name for recipe.yml (default: derived from the content root)")
    parser.add_argument("--no-recipe", action="store_true", help="do not write recipe.yml")
    parser.add_argument("--report", default=None, metavar="FILE", help="write the mapping report as Markdown to FILE")
    parser.add_argument("--clean", action="store_true", help="delete OUT_DIR first")
    parser.add_argument("-q", "--quiet", action="store_true", help="print only the one-line summary")
    mapped = parser.add_argument_group("mapped destination", "for a Drupal site whose content model was built to match the source")
    mapped.add_argument("--mapping", default=None, metavar="FILE", help="JSON mapping file: bundle types, field types, formats, users, roles, menus (see destinations/mapping.py)")
    mapped.add_argument("--site-dir", default=None, metavar="DIR", help="the export's _site/ folder; menus.json there becomes menu_link_content entities for the menus the mapping names")
    mapped.add_argument("--front-alias", default=None, metavar="ALIAS", help="path alias for the bundle whose alias is `/`; recipe.yml then sets system.site page.front to it")
    mapped.add_argument("--recipe-requires", action="append", default=[], metavar="NAME", help="a recipe this one depends on (repeatable); written to recipe.yml")
    generated = parser.add_argument_group("generated destination", "for an empty Drupal site: build the content model from the tree's _site/schema.json (SPEC 7a)")
    generated.add_argument("--generate-config", action="store_true", help="read _site/schema.json and write the content types, paragraph types, fields and displays into the recipe's config/, with a mapping to match; --mapping, if given, still wins")
    generated.add_argument("--schema", default=None, metavar="FILE", help="the schema file (default: _site/schema.json beside or inside the content root, or in --site-dir)")
    generated.add_argument("--write-mapping", default=None, metavar="FILE", help="write the generated mapping as JSON to FILE, to hand-edit and pass back with --mapping")
    generated.add_argument("--components-field", default="field_components", metavar="NAME", help="paragraphs field added to a page type whose schema has none (default: field_components)")
    generated.add_argument("--no-displays", action="store_true", help="do not generate form and view displays")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.content_root)
    recipe = None if args.no_recipe else (args.recipe or f"{slugify(root.resolve().parent.name or root.name, 'toadshade')}-content")
    try:
        mapping = Mapping.load(args.mapping) if args.mapping else None
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"--mapping: {exc}", file=sys.stderr)
        return 2
    generated = None
    if args.generate_config or args.write_mapping:
        schema_path = Path(args.schema) if args.schema else find_schema(root, args.site_dir)
        if schema_path is None or not schema_path.is_file():
            print("--generate-config: no _site/schema.json found beside or inside the content root; pass --schema FILE", file=sys.stderr)
            return 2
        try:
            generated = generate(load_schema(schema_path), components_field=args.components_field, files_dir=args.files_dir,
                                 langcode=args.langcode, displays=not args.no_displays, text_format=args.text_format)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"--generate-config: {exc}", file=sys.stderr)
            return 2
        if args.write_mapping:
            Path(args.write_mapping).parent.mkdir(parents=True, exist_ok=True)
            Path(args.write_mapping).write_text(json.dumps(generated.mapping, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if mapping is None:
            mapping = Mapping.from_dict(generated.mapping)
    tool = ToadshadeToDefaultContent(
        root, args.out_dir, only=args.only,
        node_type=args.node_type, vocabulary=args.vocabulary,
        image_field=None if args.no_image_field else args.image_field,
        tags_field=None if args.no_tags_field else args.tags_field,
        text_format=args.text_format, langcode=args.langcode, users=args.users,
        files_dir=args.files_dir, files_url=args.files_url, recipe=recipe, clean=args.clean,
        mapping=mapping, site_dir=args.site_dir, front_alias=args.front_alias, recipe_requires=args.recipe_requires,
        config=generated.config if (generated is not None and args.generate_config) else None,
        install=generated.install if (generated is not None and args.generate_config) else (),
    )
    if generated is not None:
        for kind, detail in generated.losses:
            tool.report.lost(None, kind, detail)
        tool.report.notes.extend(generated.notes)
    try:
        report = tool.run()
    except FileNotFoundError as exc:
        print(exc, file=sys.stderr)
        return 1
    if not args.quiet:
        for alias in sorted(report.written):
            for what in report.written[alias]:
                print(f"{alias:<44} {what}")
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(report.markdown(), encoding="utf-8")
    print(f"\n{report.summary()}\n→ {tool.out_dir}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
