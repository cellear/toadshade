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
# 3. One bundle → one body, one list of files, one list of references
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


class _Composer:
    """Walks one bundle's components in document order and writes HTML.

    Every prop and child ends up either somewhere structured (the image field,
    the term field, a file entity) or in the body, so the page loses layout and
    typing but not words. The owner `writer` supplies the file store, the
    alias index and the report.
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
        self._wants_cover = kind == "node" and bool(writer.image_field)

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
        if target_kind == "taxonomy_term" and self.kind == "node" and self.w.tags_field and in_set:
            target_uuid = self.w.uuid_for(target)
            if target_uuid not in self.out.term_refs:
                self.out.term_refs.append(target_uuid)
                self.out.depends[target_uuid] = "taxonomy_term"
        elif target_kind == "taxonomy_term" and not in_set:
            self.w.report.lost(self.bundle, "reference-link-only", f"term `{target.data.get('alias')}` is not in this conversion; kept as a link")
        else:
            why = "a term cannot hold entity references in the generic mapping" if self.kind == "taxonomy_term" else f"the generic node type has no field for a {target_kind} reference"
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

    # -- components -------------------------------------------------------

    def run(self) -> Composed:
        components = self.bundle.data.get("components") or []
        for component in components:
            self.component(component, depth=0, top=True)
        self.out.html = "\n".join(part for part in self.parts if part).strip()
        return self.out

    def component(self, component: dict, depth: int, top: bool = False) -> None:
        if component.get("id") in self.consumed_ids:
            return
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
        if own_image is not None and record is not None and not (markup and record.url in markup):
            self.image(own_image, props)  # a hero's image is the page's lead image

    def image(self, ref: dict, props: dict) -> None:
        record = self.file_for(ref)
        if record is None:
            return
        if self._wants_cover and self.out.cover is None and looks_like_image(record.name):
            self.out.cover = {
                "entity": record.uuid,
                "alt": str(ref.get("alt", "")),
                "title": str(ref.get("title", "") or ""),
                "width": props.pop("width", None),
                "height": props.pop("height", None),
            }
            if self.out.cover["width"] is None:
                del self.out.cover["width"]
            if self.out.cover["height"] is None:
                del self.out.cover["height"]
            return
        props.pop("width", None)
        props.pop("height", None)
        self.parts.append(self.figure(record, ref))
        if self.kind == "node" and self.w.image_field:
            self.w.report.lost(self.bundle, "image-inlined", f"`{ref['$asset']}`: the image field holds one image; this one is an `<img>` in the body")
        elif self.kind == "taxonomy_term":
            self.w.report.lost(self.bundle, "image-inlined", f"`{ref['$asset']}`: a term in the generic mapping has no image field; `<img>` in the description")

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
# 4. The destination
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
        self.entities: dict = {}   # uuid → (entity_type, data)
        self.selected: list = []
        self.user_uuids: dict = {}  # alias → uuid, for `uid` references

    # -- identity ---------------------------------------------------------

    def uuid_for(self, bundle: Bundle) -> str:
        kind = entity_kind(bundle)
        alias = bundle.data.get("alias") or f"/{bundle.slug}"
        return str(uuid.uuid5(NAMESPACE, f"{kind}:{alias}"))

    # -- the pipeline -----------------------------------------------------

    def run(self):
        report = super().run()
        return report

    def convert(self, bundle: Bundle) -> None:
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
        for record in self.files.records():
            self.entities[record.uuid] = ("file", self.file_entity(record))
        for entity_uuid, (entity_type, data) in self.entities.items():
            folder = content / entity_type
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{entity_uuid}.yml").write_text(dump_yaml(data), encoding="utf-8")
        for record in self.files.records():
            (content / "file" / record.name).write_bytes(record.data)
        if self.recipe:
            (self.out_dir / "recipe.yml").write_text(dump_yaml({
                "name": self.recipe,
                "description": f"Content converted from a Toadshade tree by {GENERATOR}.",
                "type": "Content",
            }), encoding="utf-8")
        counts = {}
        for entity_type, _data in self.entities.values():
            counts[entity_type] = counts.get(entity_type, 0) + 1
        self.report.notes.append(
            "Written by " + GENERATOR + ": " + ", ".join(f"{n} {t}" for t, n in sorted(counts.items()))
            + f". Mapping: nodes → `{self.node_type}`, terms → `{self.vocabulary}`, "
            + f"text format `{self.text_format}`, image field `{self.image_field or 'none'}`, "
            + f"term field `{self.tags_field or 'none'}`, users `{self.users}`."
        )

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
                self.report.lost(bundle, "alias-dropped", "alias `/` is the front page, which is site configuration (`system.site: page.front`), not a path alias")
            return None
        return [item(alias=alias, langcode=self.langcode)]

    def owner(self, bundle: Bundle, depends: dict) -> dict:
        meta = bundle.data.get("meta") or {}
        owner_alias = meta.get("uid")
        if isinstance(owner_alias, str) and owner_alias in self.user_uuids:
            depends[self.user_uuids[owner_alias]] = "user"
            return item(entity=self.user_uuids[owner_alias])
        if owner_alias not in (None, "", 1, "1"):
            self.report.lost(bundle, "author-dropped", f"author `{owner_alias}` is not a converted user; owned by user 1 instead")
        return item(target_id=1)

    def node(self, bundle: Bundle, composed: Composed) -> None:
        meta = bundle.data.get("meta") or {}
        depends = dict(composed.depends)
        default = {
            "revision_uid": [item(target_id=1)],
            "status": [item(value=bool(int(meta.get("status", 1) or 0)))],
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
        default["body"] = [item(value=composed.html, format=self.text_format, summary="")]
        if composed.cover and self.image_field:
            default[self.image_field] = [composed.cover]
        if composed.term_refs and self.tags_field:
            default[self.tags_field] = [item(entity=u) for u in composed.term_refs]
        source = source_bundle(bundle)
        if source and source != self.node_type:
            self.report.lost(bundle, "bundle-collapsed", f"`{entity_kind(bundle)}-{source}` becomes a node of type `{self.node_type}`")
        entity_uuid = self.uuid_for(bundle)
        self.entities[entity_uuid] = ("node", {"_meta": self.meta(bundle, "node", self.node_type, depends), "default": default})
        self.report.record(bundle, f"node `{self.node_type}` `{entity_uuid}`" + (f", {len(composed.files)} file(s)" if composed.files else ""))

    def term(self, bundle: Bundle, composed: Composed) -> None:
        meta = bundle.data.get("meta") or {}
        depends = dict(composed.depends)
        default = {
            "status": [item(value=bool(int(meta.get("status", 1) or 0)))],
            "name": [item(value=str(bundle.data.get("title", bundle.slug)))],
        }
        if composed.html:
            default["description"] = [item(value=composed.html, format=self.text_format)]
        default["weight"] = [item(value=int(meta.get("weight", 0) or 0))]
        default["parent"] = [item(target_id=0)]
        path = self.path_item(bundle)
        if path:
            default["path"] = path
        source = source_bundle(bundle)
        if source and source != self.vocabulary:
            self.report.lost(bundle, "bundle-collapsed", f"`taxonomy_term-{source}` becomes a term in `{self.vocabulary}`")
        if composed.term_refs:
            # A term cannot carry references in the generic mapping; they
            # were rendered as links and reported by the composer already.
            pass
        entity_uuid = self.uuid_for(bundle)
        self.entities[entity_uuid] = ("taxonomy_term", {"_meta": self.meta(bundle, "taxonomy_term", self.vocabulary, depends), "default": default})
        self.report.record(bundle, f"taxonomy_term `{self.vocabulary}` `{entity_uuid}`" + (f", {len(composed.files)} file(s)" if composed.files else ""))

    def user(self, bundle: Bundle) -> None:
        meta = bundle.data.get("meta") or {}
        props = (bundle.data.get("components") or [{}])[0].get("props") or {}
        name = str(props.get("name") or props.get("title") or bundle.data.get("title") or bundle.slug)
        default = {
            "name": [item(value=name)],
            "status": [item(value=bool(int(meta.get("status", 1) or 0)))],
        }
        created = epoch(meta.get("created"))
        if created is not None:
            default["created"] = [item(value=created)]
        if meta.get("timezone"):
            default["timezone"] = [item(value=str(meta["timezone"]))]
        if props.get("roles"):
            self.report.lost(bundle, "roles-dropped", f"roles {props['roles']} are not written; the destination's role ids are unknown")
        self.report.lost(bundle, "credentials-absent", "no password or email is written; the account cannot log in until an administrator sets one")
        entity_uuid = self.uuid_for(bundle)
        self.user_uuids[str(bundle.data.get("alias"))] = entity_uuid
        self.entities[entity_uuid] = ("user", {"_meta": self.meta(bundle, "user", None, {}), "default": default})
        self.report.record(bundle, f"user `{entity_uuid}` (name only)")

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
# 5. YAML out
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
# 6. Command line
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
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.content_root)
    recipe = None if args.no_recipe else (args.recipe or f"{slugify(root.resolve().parent.name or root.name, 'toadshade')}-content")
    tool = ToadshadeToDefaultContent(
        root, args.out_dir, only=args.only,
        node_type=args.node_type, vocabulary=args.vocabulary,
        image_field=None if args.no_image_field else args.image_field,
        tags_field=None if args.no_tags_field else args.tags_field,
        text_format=args.text_format, langcode=args.langcode, users=args.users,
        files_dir=args.files_dir, files_url=args.files_url, recipe=recipe, clean=args.clean,
    )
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
