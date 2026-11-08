"""`toadshade-to-wxr`: bundles out, a WordPress eXtended RSS file in.

WordPress has one portable content format, the one its own Tools → Export
writes and its `wordpress-importer` plugin (and `wp import`) reads: WXR, an
RSS 2.0 file with `wp:`, `content:`, `excerpt:` and `dc:` namespaces. The
channel lists authors and terms; every post, page, attachment and menu item
is one `<item>`.

This tool reads a Toadshade tree and writes WXR 1.2 for a WordPress site whose
content model was built to match the source: custom post types with meta
fields, custom taxonomies, a static front page, menus. The mapping file says
how (see `WxrMapping`):

    bundle kind                  WordPress record
    ----------------------------------------------------------------------
    node-* / taxonomy_term-*     a post of the mapped post type
    taxonomy_term-*              or a term in the mapped taxonomy
    user-*                       a `wp:author`
    layout-*                     a page (the front page)

    props                        postmeta, dates, `<category>` terms, links
    image slots                  the featured image or an image/gallery block
    file slots                   an attachment and an audio block
    text / embed slots           Gutenberg blocks (`wp:paragraph`, `wp:heading`,
                                 `wp:list`, `wp:quote`, `wp:image`, `wp:html`)
    assets                       attachment items, the bytes copied beside
                                 the file for the site to serve

Every id is deterministic (posts from 1001, attachments from 5001, terms from
101, menu items from 9001) so that on a fresh database `import_id` keeps them
and the block markup's `"id":N` / `wp-image-N` stay true after import.

Backdrop's gig terms and their duplicate gig nodes are merged with the same
rule the Wagtail build used: a node `/gig/x-1` folds into the term `/gig/x`,
or into the term its de-suffixed alias redirects to in `_site/redirects.json`.

Beside OUT.xml the tool writes `redirects.json` (old alias → new WordPress
path, for a redirect plugin or a theme hook), `attachments.json` (for
registering files without an HTTP fetch) and `front-page.txt` (the post id of
the front page). Run it:

    toadshade-to-wxr content/ wxr/site.wxr --mapping mapping.json \\
        --site-dir _site --base-url https://example.ddev.site \\
        --uploads-dir wxr/uploads --report wxr/MAPPING-REPORT.md

Standard library only.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import html
import json
import re
import shutil
import sys
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Optional

from .. import __version__
from ..bundle import Bundle
from ..importers.base import slugify
from ..render import is_asset, is_url, looks_like_image
from .base import Destination, entity_kind, source_bundle
from .default_content import (
    _IMG_SRC,
    _LINK_TEXT,
    FileRecord,
    FileStore,
    inline_markdown,
    markdown_to_html,
    shift_date,
)

GENERATOR = f"toadshade-to-wxr {__version__}"

POST_IDS = 1001
ATTACHMENT_IDS = 5001
TERM_IDS = 101
MENU_ITEM_IDS = 9001

#: Props shown as the post title, never as fields.
HEADING_PROPS = ("heading", "title")
BODY_PROPS = ("body", "text", "description")
#: Props the mapping consumes on its own and never lists as details.
SILENT_PROPS = {"body_html", "format", "image", "file", "media", "see", "width", "height"}

FIELD_TYPES = {
    "meta", "date", "link", "taxonomy", "post_ref", "label", "drop",          # props
    "featured_image", "image_meta", "gallery", "audio", "html", "content",   # slots
}
SLOT_FIELD_TYPES = {"featured_image", "image_meta", "gallery", "audio", "html", "content"}

_NBSP_ONLY = re.compile(r"^(\s|&nbsp;|\xa0)*$")
_P_IMG_ONLY = re.compile(
    r"^<p\b[^>]*>\s*(?:<a\b[^>]*\bhref=(['\"])(?P<href>[^'\"]*)\1[^>]*>)?\s*(?P<img><img\b[^>]*>)\s*(?:</a>)?\s*</p>$",
    re.I | re.S,
)
_CLASS = re.compile(r"""\bclass=(["'])([^"']*)\1""", re.I)
_DATA_ALIGN = re.compile(r"""\bdata-align=(["'])(left|center|right)\1""", re.I)
_ALT = re.compile(r"""\balt=(["'])([^"']*)\1""", re.I)
_SRC_ANY = re.compile(r"""(\bsrc=)(["'])([^"']*)\2""", re.I)
_IFRAME_SRC = re.compile(r"""<iframe\b[^>]*\bsrc=(["'])([^"']*)\1""", re.I)
_YOUTUBE_ID = re.compile(r"(?:youtu\.be/|v=|/embed/|/shorts/)([A-Za-z0-9_-]{6,})")


# --------------------------------------------------------------------------
# 1. The mapping
# --------------------------------------------------------------------------


@dataclass
class WxrField:
    """How one prop or slot lands in WordPress.

    type         what to write (see FIELD_TYPES)
    key          postmeta key (meta, date, link, post_ref, label, image_meta, audio, html)
    taxonomy     the WordPress taxonomy a `taxonomy` field's terms go to
    label_key    link: a second meta key for the link's label, if it had one
    boolean      meta: write `1` / `0`
    post_date    date: the value is also the post's publication date
    embed        link: also write a `wp:embed` block for the URL
    thumbnail    gallery: the first image is the featured image when there is none
    """

    name: str
    type: str
    key: Optional[str] = None
    taxonomy: Optional[str] = None
    label_key: Optional[str] = None
    boolean: bool = False
    post_date: bool = False
    embed: bool = False
    thumbnail: bool = True

    @classmethod
    def from_dict(cls, name: str, data: dict) -> "WxrField":
        kind = str(data.get("type", "")).strip()
        if kind not in FIELD_TYPES:
            raise ValueError(f"mapping: field `{name}` has unknown type `{kind}`; one of {sorted(FIELD_TYPES)}")
        key = data.get("key")
        if kind in ("meta", "date", "link", "post_ref", "label", "image_meta") and not key:
            key = name[6:] if name.startswith("field_") else name
        return cls(
            name=name, type=kind, key=key, taxonomy=data.get("taxonomy"), label_key=data.get("label_key"),
            boolean=bool(data.get("boolean", False)), post_date=bool(data.get("post_date", False)),
            embed=bool(data.get("embed", False)), thumbnail=bool(data.get("thumbnail", True)),
        )


@dataclass
class WxrBundle:
    """What a kind of bundle becomes: a post of `post_type`, a term in
    `taxonomy`, a label (a term that only names things), or nothing (`skip`).
    `merge_into` names the bundle kind a duplicate folds into."""

    key: str
    post_type: Optional[str] = None
    taxonomy: Optional[str] = None
    merge_into: Optional[str] = None
    label: bool = False
    skip: bool = False
    slots: dict = field(default_factory=dict)      # slot name → field name
    drop: list = field(default_factory=list)       # child component types the theme places
    ignore: list = field(default_factory=list)     # props left out on purpose
    fields: dict = field(default_factory=dict)     # per-bundle WxrField overrides

    @classmethod
    def from_dict(cls, key: str, data: dict) -> "WxrBundle":
        return cls(
            key=key,
            post_type=data.get("post_type"),
            taxonomy=data.get("taxonomy"),
            merge_into=data.get("merge_into"),
            label=bool(data.get("label", False)),
            skip=bool(data.get("skip", False)),
            slots=dict(data.get("slots") or {}),
            drop=list(data.get("drop") or []),
            ignore=list(data.get("ignore") or []),
            fields={name: WxrField.from_dict(name, spec) for name, spec in (data.get("fields") or {}).items()},
        )


@dataclass
class WxrMapping:
    """The mapping file: the same outer shape as `mapping.py`'s, with
    WordPress field types. `permalinks` gives each post type's URL pattern
    (`%s` = post_name) so `<link>` and `redirects.json` can be written;
    `term_permalinks` does the same for taxonomies."""

    bundles: dict = field(default_factory=dict)
    fields: dict = field(default_factory=dict)
    users: dict = field(default_factory=dict)          # alias → login
    menus: dict = field(default_factory=dict)          # source menu → nav_menu slug
    permalinks: dict = field(default_factory=dict)     # post_type → "/gig/%s/"
    term_permalinks: dict = field(default_factory=dict)
    timezone: Optional[str] = None
    source: Optional[Path] = None

    @classmethod
    def load(cls, path) -> "WxrMapping":
        path = Path(path)
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")), source=path)

    @classmethod
    def from_dict(cls, data: dict, source: Optional[Path] = None) -> "WxrMapping":
        if not isinstance(data, dict):
            raise ValueError("mapping: the file must hold one JSON object")
        return cls(
            bundles={key: WxrBundle.from_dict(key, spec) for key, spec in (data.get("bundles") or {}).items()},
            fields={name: WxrField.from_dict(name, spec) for name, spec in (data.get("fields") or {}).items()},
            users={str(k): str(v) for k, v in (data.get("users") or {}).items()},
            menus=dict(data.get("menus") or {}),
            permalinks=dict(data.get("permalinks") or {}),
            term_permalinks=dict(data.get("term_permalinks") or {}),
            timezone=data.get("timezone"),
            source=source,
        )

    def bundle_spec(self, component_type: str, source_bundle_name: str = "") -> Optional[WxrBundle]:
        spec = self.bundles.get(component_type)
        if spec is None and source_bundle_name:
            spec = self.bundles.get(source_bundle_name)
        return spec

    def field_spec(self, name: str, bundle: Optional[WxrBundle] = None) -> Optional[WxrField]:
        if bundle is not None and name in bundle.fields:
            return bundle.fields[name]
        return self.fields.get(name)

    def permalink(self, post_type: str, name: str) -> str:
        pattern = self.permalinks.get(post_type)
        if pattern is None:
            pattern = "/%s/" if post_type in ("post", "page") else f"/{post_type}/%s/"
        return pattern.replace("%s", name)

    def term_permalink(self, taxonomy: str, slug: str) -> str:
        pattern = self.term_permalinks.get(taxonomy, f"/{taxonomy}/%s/")
        return pattern.replace("%s", slug)


# --------------------------------------------------------------------------
# 2. Dates
# --------------------------------------------------------------------------


NO_DATE = "0000-00-00 00:00:00"


def wp_dates(value, timezone: Optional[str]) -> Optional[tuple]:
    """An ISO date or date-time as (`post_date`, `post_date_gmt`) in
    WordPress's `YYYY-MM-DD HH:MM:SS` form. A naive time is read as UTC, as
    Backdrop stores it; the local time is that moment in `timezone`. A bare
    date is midnight local, and its GMT twin is the same wall-clock time."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if "T" not in text and " " not in text:
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", text[:10]):
            return None
        return f"{text[:10]} 00:00:00", f"{text[:10]} 00:00:00"
    try:
        moment = _dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_dt.timezone.utc)
    gmt = moment.astimezone(_dt.timezone.utc)
    local = gmt
    if timezone:
        try:
            from zoneinfo import ZoneInfo

            local = gmt.astimezone(ZoneInfo(timezone))
        except Exception:  # unknown zone: keep UTC rather than fail the run
            pass
    return local.strftime("%Y-%m-%d %H:%M:%S"), gmt.strftime("%Y-%m-%d %H:%M:%S")


def rfc2822(gmt: str) -> str:
    """`2021-06-01 06:53:25` (GMT) as `Tue, 01 Jun 2021 06:53:25 +0000`."""
    moment = _dt.datetime.strptime(gmt, "%Y-%m-%d %H:%M:%S")
    return moment.strftime("%a, %d %b %Y %H:%M:%S +0000")


# --------------------------------------------------------------------------
# 3. The records
# --------------------------------------------------------------------------


@dataclass
class WxrPost:
    """One `<item>`: a post of any type, an attachment, or a menu item."""

    id: int
    post_type: str
    title: str
    name: str                       # post_name (slug)
    link: str
    status: str = "publish"
    creator: str = ""
    date: str = NO_DATE
    date_gmt: str = NO_DATE
    blocks: list = field(default_factory=list)      # Gutenberg block strings, in order
    excerpt: str = ""
    terms: list = field(default_factory=list)       # (taxonomy, nicename, name)
    meta: list = field(default_factory=list)        # (key, value) in order; keys may repeat
    thumbnail: Optional[int] = None
    parent: int = 0
    menu_order: int = 0
    attachment_url: Optional[str] = None
    guid: str = ""
    alias: str = ""
    files: list = field(default_factory=list)       # FileRecords this post uses
    seen: set = field(default_factory=set)          # dedup keys for merged content

    @property
    def content(self) -> str:
        return "\n\n".join(b for b in self.blocks if b)

    def has_meta(self, key: str) -> bool:
        return any(k == key for k, _ in self.meta)

    def add_meta(self, key: str, value) -> None:
        self.meta.append((key, value))

    def add_term(self, taxonomy: str, nicename: str, label: str) -> None:
        if (taxonomy, nicename) not in {(t, n) for t, n, _ in self.terms}:
            self.terms.append((taxonomy, nicename, label))

    def add_block(self, key: Optional[str], block: str) -> bool:
        """Append a block unless an equal one (by `key`) is already here; the
        merged gig nodes repeat their term's flyer and player."""
        if key is not None:
            if key in self.seen:
                return False
            self.seen.add(key)
        self.blocks.append(block)
        return True


@dataclass
class WxrTerm:
    id: int
    taxonomy: str
    slug: str
    name: str
    description: str = ""
    alias: str = ""


# --------------------------------------------------------------------------
# 4. HTML into blocks
# --------------------------------------------------------------------------


VOID_TAGS = {"img", "br", "hr", "input", "source", "meta", "link", "area", "base", "col", "embed", "track", "wbr"}


class _TopLevelSplitter(HTMLParser):
    """Finds the top-level elements of an HTML fragment as (tag, start, end)
    spans, so each can become one block. Text between elements is a span
    with tag `#text`. `ok` is False when the tags do not balance."""

    def __init__(self, markup: str):
        super().__init__(convert_charrefs=False)
        self.markup = markup
        self.spans: list = []
        self.depth = 0
        self.start: Optional[int] = None
        self.tag: Optional[str] = None
        self.text_start: Optional[int] = None
        self.ok = True
        self._line_offsets = [0]
        for match in re.finditer("\n", markup):
            self._line_offsets.append(match.end())

    def _pos(self) -> int:
        line, offset = self.getpos()
        return self._line_offsets[line - 1] + offset

    def _flush_text(self, end: int) -> None:
        if self.text_start is not None:
            text = self.markup[self.text_start:end]
            if not _NBSP_ONLY.match(text):
                self.spans.append(("#text", self.text_start, end))
            self.text_start = None

    def handle_starttag(self, tag, attrs):
        pos = self._pos()
        if self.depth == 0:
            self._flush_text(pos)
            if tag in VOID_TAGS:
                self.spans.append((tag, pos, pos + len(self.get_starttag_text() or "")))
                return
            self.start, self.tag = pos, tag
        if tag not in VOID_TAGS:
            self.depth += 1

    def handle_startendtag(self, tag, attrs):
        pos = self._pos()
        if self.depth == 0:
            self._flush_text(pos)
            self.spans.append((tag, pos, pos + len(self.get_starttag_text() or "")))

    def handle_endtag(self, tag):
        if tag in VOID_TAGS:
            return
        self.depth -= 1
        if self.depth < 0:
            self.ok = False
            self.depth = 0
            return
        if self.depth == 0 and self.start is not None:
            pos = self._pos()
            close = self.markup.find(">", pos)
            end = close + 1 if close >= 0 else len(self.markup)
            self.spans.append((self.tag or tag, self.start, end))
            self.start = None

    def _text(self):
        if self.depth == 0 and self.text_start is None:
            self.text_start = self._pos()

    def handle_data(self, data):
        self._text()

    def handle_entityref(self, name):
        self._text()

    def handle_charref(self, name):
        self._text()

    def handle_comment(self, data):
        if self.depth == 0:
            self._flush_text(self._pos())

    def split(self) -> Optional[list]:
        try:
            self.feed(self.markup)
            self.close()
        except Exception:
            return None
        self._flush_text(len(self.markup))
        if not self.ok or self.depth != 0 or self.start is not None:
            return None
        return [(tag, self.markup[a:b]) for tag, a, b in self.spans]


def block(name: str, attrs: Optional[dict], inner: str) -> str:
    """One Gutenberg block as WordPress serialises it."""
    head = f"wp:{name}"
    if attrs:
        head += " " + json.dumps(attrs, ensure_ascii=False, separators=(",", ":"))
    if not inner:
        return f"<!-- {head} /-->"
    return f"<!-- {head} -->\n{inner}\n<!-- /wp:{name} -->"


class BlockWriter:
    """Turns markup and media into Gutenberg block strings for one post."""

    def __init__(self, builder: "_PostBuilder"):
        self.b = builder

    # -- media ------------------------------------------------------------

    def image(self, record: FileRecord, alt: str = "", href: Optional[str] = None, align: Optional[str] = None,
              caption: Optional[str] = None) -> str:
        attachment = self.b.w.attachment_for(record)
        attrs: dict = {"id": attachment.id, "sizeSlug": "large"}
        classes = "wp-block-image size-large"
        if align:
            attrs["align"] = align
            classes = f"wp-block-image align{align} size-large"
        if href:
            attrs["linkDestination"] = "custom"
        img = f'<img src="{html.escape(record.url)}" alt="{html.escape(alt)}" class="wp-image-{attachment.id}"/>'
        if href:
            img = f'<a href="{html.escape(href)}">{img}</a>'
        if caption:
            img += f"<figcaption class=\"wp-element-caption\">{html.escape(caption)}</figcaption>"
        return block("image", attrs, f'<figure class="{classes}">{img}</figure>')

    def gallery(self, items: list) -> str:
        """`items` is a list of (record, alt). WordPress 5.9+ galleries are
        inner image blocks inside `wp:gallery`."""
        ids = [self.b.w.attachment_for(record).id for record, _alt in items]
        inner = "\n\n".join(self.image(record, alt) for record, alt in items)
        return block("gallery", {"linkTo": "none"}, f'<figure class="wp-block-gallery has-nested-images columns-default is-cropped">{inner}</figure>')

    def audio(self, record: FileRecord) -> str:
        attachment = self.b.w.attachment_for(record)
        return block("audio", {"id": attachment.id}, f'<figure class="wp-block-audio"><audio controls src="{html.escape(record.url)}"></audio></figure>')

    def embed(self, url: str) -> str:
        provider = "youtube" if "youtu" in url else None
        attrs: dict = {"url": url, "type": "video" if provider else "rich"}
        classes = "wp-block-embed"
        if provider:
            attrs.update({"providerNameSlug": provider, "responsive": True, "className": "wp-embed-aspect-16-9 wp-has-aspect-ratio"})
            classes = f"wp-block-embed is-type-video is-provider-{provider} wp-block-embed-{provider} wp-embed-aspect-16-9 wp-has-aspect-ratio"
        return block("embed", attrs, f'<figure class="{classes}"><div class="wp-block-embed__wrapper">\n{html.escape(url)}\n</div></figure>')

    def raw(self, markup: str) -> str:
        return block("html", None, markup.strip())

    def heading(self, text: str, level: int = 2) -> str:
        attrs = {"level": level} if level != 2 else None
        return block("heading", attrs, f'<h{level} class="wp-block-heading">{html.escape(text)}</h{level}>')

    def paragraph(self, inner_html: str) -> str:
        return block("paragraph", None, f"<p>{inner_html}</p>")

    def links(self, items: list) -> str:
        """`items` is a list of (label, url): one paragraph of links."""
        parts = [f'<a href="{html.escape(url)}">{html.escape(label or url)}</a>' for label, url in items]
        return self.paragraph(" | ".join(parts))

    # -- prose ------------------------------------------------------------

    def from_html(self, markup: str) -> list:
        """Top-level elements → one block each; anything the parser cannot
        split is kept whole as one `wp:html` block (reported)."""
        markup = self.b.rewrite_sources(markup.replace("\r\n", "\n").strip())
        if not markup:
            return []
        spans = _TopLevelSplitter(markup).split()
        if spans is None:
            self.b.w.report.lost(self.b.bundle, "html-kept-raw", "the body's tags do not balance; kept whole as one `wp:html` block")
            return [self.raw(markup)]
        out = []
        for tag, chunk in spans:
            chunk = chunk.strip()
            if not chunk:
                continue
            made = self.chunk(tag, chunk)
            if made:
                out.append(made)
        return out

    def chunk(self, tag: str, chunk: str) -> Optional[str]:
        if tag == "#text":
            return self.paragraph(chunk.strip())
        if tag == "p":
            inner = re.sub(r"^<p\b[^>]*>|</p>$", "", chunk, flags=re.I | re.S)
            if _NBSP_ONLY.match(inner):
                return None
            picture = _P_IMG_ONLY.match(chunk)
            if picture:
                made = self.picture(picture.group("img"), picture.group("href"))
                if made:
                    return made
            attrs = None
            classes = _CLASS.search(chunk)
            if classes and "text-align-center" in classes.group(2):
                attrs = {"align": "center"}
                chunk = _CLASS.sub('class="has-text-align-center"', chunk, count=1)
            return block("paragraph", attrs, chunk)
        if re.fullmatch(r"h[1-6]", tag):
            level = int(tag[1])
            attrs: dict = {}
            if level != 2:
                attrs["level"] = level
            classes = _CLASS.search(chunk)
            if classes and "text-align-center" in classes.group(2):
                attrs["textAlign"] = "center"
                chunk = _CLASS.sub('class="has-text-align-center wp-block-heading"', chunk, count=1)
            else:
                chunk = re.sub(rf"^<{tag}\b", f'<{tag} class="wp-block-heading"', chunk, count=1, flags=re.I)
            return block("heading", attrs or None, chunk)
        if tag in ("ul", "ol"):
            return block("list", {"ordered": True} if tag == "ol" else None, chunk)
        if tag == "blockquote":
            return block("quote", None, re.sub(r"^<blockquote\b", '<blockquote class="wp-block-quote"', chunk, count=1, flags=re.I))
        if tag == "img":
            made = self.picture(chunk, None)
            if made:
                return made
        return self.raw(chunk)

    def picture(self, img_tag: str, href: Optional[str]) -> Optional[str]:
        src = _SRC_ANY.search(img_tag)
        record = self.b.record_for_src(src.group(3)) if src else None
        if record is None:
            return None
        alt = _ALT.search(img_tag)
        align = _DATA_ALIGN.search(img_tag)
        return self.image(record, alt.group(2) if alt else "", href=href, align=align.group(2).lower() if align else None)


# --------------------------------------------------------------------------
# 5. One bundle → one post
# --------------------------------------------------------------------------


class _PostBuilder:
    """Fills one `WxrPost` from a bundle's top component: props to meta,
    dates, terms and links; slots to the featured image, galleries, audio,
    players and prose blocks. With `merging` the same builder folds a
    duplicate bundle into a post that already exists."""

    def __init__(self, writer: "ToadshadeToWxr", bundle: Bundle, spec: Optional[WxrBundle], post: WxrPost, merging: bool = False):
        self.w = writer
        self.bundle = bundle
        self.spec = spec
        self.post = post
        self.merging = merging
        self.alias = str(bundle.data.get("alias", f"/{bundle.slug}"))
        self.title = str(bundle.data.get("title", bundle.slug))
        self.blocks = BlockWriter(self)
        self.by_name: dict = {}
        self.used: set = set()
        self.unmapped: dict = {}

    # -- files --------------------------------------------------------------

    def file_for(self, ref: dict) -> Optional[FileRecord]:
        path = self.bundle.path / ref["$asset"]
        if not path.is_file():
            self.w.report.lost(self.bundle, "asset-missing", f"`{ref['$asset']}` is referenced but not in the bundle")
            return None
        record = self.w.files.add(path, self.alias)
        self.used.add(record.sha256)
        if record not in self.post.files:
            self.post.files.append(record)
        self.w.attachment_for(record, self.post, alt=str(ref.get("alt") or ""))
        self.by_name[path.name.lower()] = record
        self.by_name[slugify(path.stem) + path.suffix.lower()] = record
        return record

    def record_for_src(self, src: str) -> Optional[FileRecord]:
        name = Path(src.split("?")[0]).name
        record = self.by_name.get(name.lower()) or self.by_name.get(slugify(Path(name).stem) + Path(name).suffix.lower())
        if record is None and src.startswith("assets/") and (self.bundle.path / src).is_file():
            record = self.file_for({"$asset": src})
        return record

    def rewrite_sources(self, markup: str) -> str:
        """Point `<img src>` (and `<source src>`) at the attachment URL when
        the file is in the bundle, and tag the image with its attachment id."""

        def swap(match):
            src = match.group(3)
            record = self.record_for_src(src)
            if record is None:
                if not is_url(src):
                    self.w.report.lost(self.bundle, "inline-image-unresolved", f"`src=\"{src}\"` points outside the bundle; left as it is")
                return match.group(0)
            return f"{match.group(1)}{match.group(2)}{record.url}{match.group(2)}"

        def tag_image(match):
            tag = match.group(0)
            src = _SRC_ANY.search(tag)
            record = self.record_for_src(src.group(3)) if src else None
            if record is None or "wp-image-" in tag:
                return tag
            attachment = self.w.attachment_for(record)
            if _CLASS.search(tag):
                return _CLASS.sub(lambda m: f'class="{m.group(2)} wp-image-{attachment.id}"', tag, count=1)
            return tag[:-1].rstrip("/").rstrip() + f' class="wp-image-{attachment.id}"' + ("/>" if tag.endswith("/>") else ">")

        markup = re.sub(r"<img\b[^>]*>", tag_image, markup, flags=re.I)
        markup = _IMG_SRC.sub(swap, markup)
        markup = re.sub(r"(<source\b[^>]*?\bsrc=)([\"'])([^\"']*)\2", swap, markup, flags=re.I)
        return markup

    # -- the walk -----------------------------------------------------------

    def run(self) -> None:
        components = self.bundle.data.get("components") or []
        if not components:
            return
        top = components[0]
        props = dict(top.get("props") or {})
        slots = top.get("slots") or {}
        spec = self.spec
        for name in HEADING_PROPS:
            props.pop(name, None)
        for name, value in props.items():
            if value in ("", None, []):
                continue
            if spec is not None and name in spec.ignore:
                self.w.report.lost(self.bundle, "prop-ignored", f"`{name}` is left out by the mapping")
                continue
            fspec = self.w.mapping.field_spec(name, spec)
            if fspec is None or fspec.type in SLOT_FIELD_TYPES:
                self.unmapped[name] = value
                continue
            self.prop(name, value, fspec)
        for slot_name, children in slots.items():
            self.slot(slot_name, list(children or []))
        if self.unmapped:
            self.details()

    def prop(self, name: str, value, fspec: WxrField) -> None:
        values = value if isinstance(value, list) else [value]
        kind = fspec.type
        if kind == "drop":
            self.w.report.lost(self.bundle, "prop-ignored", f"`{name}` is dropped by the mapping")
            return
        if kind == "meta":
            if self.merging and self.post.has_meta(fspec.key):
                return
            for one in values:
                if fspec.boolean:
                    one = "1" if (one is True or str(one).strip().lower() in ("1", "true", "yes", "on")) else "0"
                elif isinstance(one, (dict, list)):
                    one = json.dumps(one, ensure_ascii=False)
                self.post.add_meta(fspec.key, str(one))
            return
        if kind == "date":
            if self.merging and self.post.has_meta(fspec.key):
                return
            for one in values:
                day = shift_date(one, self.w.mapping.timezone)
                dates = wp_dates(one, self.w.mapping.timezone)
                if day is None or dates is None:
                    self.w.report.lost(self.bundle, "value-unparsed", f"`{name}`: {one!r} is not an ISO date")
                    continue
                self.post.add_meta(fspec.key, day)
                if fspec.post_date and self.post.date == NO_DATE:
                    self.post.date, self.post.date_gmt = dates
            return
        if kind == "link":
            if self.merging and self.post.has_meta(fspec.key):
                return
            for one in values:
                url, label = self.link_parts(one)
                if not url:
                    self.w.report.lost(self.bundle, "value-unparsed", f"`{name}`: {one!r} is not a URL")
                    continue
                if not is_url(url):
                    self.w.report.lost(self.bundle, "value-unparsed", f"`{name}`: `{url}` is not an absolute URL; stored as given")
                self.post.add_meta(fspec.key, url)
                if label and fspec.label_key:
                    self.post.add_meta(fspec.label_key, label)
                if fspec.embed and is_url(url):
                    self.post.add_block(f"embed:{url}", self.blocks.embed(url))
            return
        if kind == "taxonomy":
            for one in values:
                target = self.resolve(name, one)
                if target is None:
                    continue
                term = self.w.term_for(target)
                if term is None or term.taxonomy != fspec.taxonomy:
                    have = f"a `{term.taxonomy}` term" if term else f"a {entity_kind(target)} with no taxonomy in the mapping"
                    self.w.report.lost(self.bundle, "reference-unresolved", f"`{name}` points at `{one}`, {have}; the field takes `{fspec.taxonomy}` terms; dropped")
                    continue
                self.post.add_term(term.taxonomy, term.slug, term.name)
            return
        if kind == "post_ref":
            for one in values:
                target = self.resolve(name, one)
                if target is None:
                    continue
                post_id = self.w.post_id_for(target)
                if post_id is None:
                    self.w.report.lost(self.bundle, "reference-unresolved", f"`{name}` points at `{one}`, which is not a post in this conversion; dropped")
                    continue
                if not (self.merging and self.post.has_meta(fspec.key)):
                    self.post.add_meta(fspec.key, str(post_id))
            return
        if kind == "label":
            for one in values:
                target = self.resolve(name, one)
                if target is None:
                    continue
                self.post.add_meta(fspec.key, str(target.data.get("title", target.slug)))
            return

    def link_parts(self, value) -> tuple:
        if isinstance(value, dict):
            url = value.get("url") or value.get("uri") or value.get("input")
            return (str(url) if url else None), str(value.get("title") or "")
        if isinstance(value, str):
            match = _LINK_TEXT.match(value.strip())
            if match:
                return match["url"], match["label"]
            return value.strip() or None, ""
        return None, ""

    def resolve(self, name: str, value) -> Optional[Bundle]:
        if not isinstance(value, str):
            self.w.report.lost(self.bundle, "reference-unresolved", f"`{name}` holds {value!r}, not an alias; dropped")
            return None
        target = self.w.index.resolve(value) or self.w.resolve_path(value)
        if target is None:
            self.w.report.lost(self.bundle, "reference-unresolved", f"`{name}` points at `{value}`, which is not a bundle in this tree; dropped")
        return target

    # -- slots --------------------------------------------------------------

    def slot(self, slot_name: str, children: list) -> None:
        spec = self.spec
        kept = []
        for child in children:
            if spec is not None and child.get("type") in spec.drop:
                cprops = child.get("props") or {}
                what = ", ".join(f"{k}={v}" for k, v in cprops.items() if k not in SILENT_PROPS and not isinstance(v, (dict, list)))
                self.w.report.lost(self.bundle, "placed-by-theme", f"`{child.get('type')}` in slot `{slot_name}` ({what}) is placed by the theme, not imported as content")
                continue
            kept.append(child)
        if not kept:
            return
        target = spec.slots.get(slot_name, slot_name) if spec is not None else slot_name
        fspec = self.w.mapping.field_spec(target, spec)
        if fspec is None and target in BODY_PROPS:
            fspec = WxrField(target, "content")
        if fspec is None or fspec.type not in SLOT_FIELD_TYPES:
            self.w.report.lost(self.bundle, "slot-unmapped", f"slot `{slot_name}` has no mapped field; its {len(kept)} child(ren) go into the content as blocks")
            for child in kept:
                self.generic(child)
            return
        kind = fspec.type
        if kind == "featured_image":
            for child in kept:
                ref = self.image_ref(child)
                if ref is None:
                    self.generic(child)
                    continue
                record = self.file_for(ref)
                if record is None:
                    continue
                if self.post.thumbnail is None:
                    self.post.thumbnail = self.w.attachment_for(record).id
                elif self.w.attachment_for(record).id != self.post.thumbnail:
                    self.post.add_block(f"image:{record.sha256}", self.blocks.image(record, str(ref.get("alt") or "")))
                    if not self.merging:
                        self.w.report.lost(self.bundle, "image-inlined", f"`{ref['$asset']}`: the featured image holds one image; this one is an image block")
        elif kind == "image_meta":
            for child in kept:
                ref = self.image_ref(child)
                record = self.file_for(ref) if ref else None
                if record is None:
                    continue
                if not (self.merging and self.post.has_meta(fspec.key)):
                    self.post.add_meta(fspec.key, str(self.w.attachment_for(record).id))
        elif kind == "gallery":
            items = []
            for child in kept:
                ref = self.image_ref(child)
                record = self.file_for(ref) if ref else None
                if record is None:
                    continue
                if f"image:{record.sha256}" in self.post.seen:
                    continue
                items.append((record, str(ref.get("alt") or "")))
            if items:
                for record, _alt in items:
                    self.post.seen.add(f"image:{record.sha256}")
                if fspec.thumbnail and self.post.thumbnail is None:
                    self.post.thumbnail = self.w.attachment_for(items[0][0]).id
                if len(items) == 1:
                    self.post.add_block(None, self.blocks.image(items[0][0], items[0][1]))
                else:
                    self.post.add_block(None, self.blocks.gallery(items))
        elif kind == "audio":
            for child in kept:
                ref = (child.get("props") or {}).get("file")
                if not is_asset(ref):
                    ref = (child.get("props") or {}).get("media")
                record = self.file_for(ref) if is_asset(ref) else None
                if record is None:
                    self.generic(child)
                    continue
                if fspec.key and not (self.merging and self.post.has_meta(fspec.key)):
                    self.post.add_meta(fspec.key, str(self.w.attachment_for(record).id))
                if record.mime.startswith("audio/"):
                    self.post.add_block(f"audio:{record.sha256}", self.blocks.audio(record))
                else:
                    self.w.report.lost(self.bundle, "file-linked", f"`{ref['$asset']}` is not audio ({record.mime}); written as a link, not a player")
                    self.post.add_block(f"file:{record.sha256}", self.blocks.links([(str((child.get('props') or {}).get('title') or record.name), record.url)]))
        elif kind == "html":
            for child in kept:
                self.player(child, fspec)
        elif kind == "content":
            for child in kept:
                self.prose(child)

    def image_ref(self, child: dict) -> Optional[dict]:
        props = child.get("props") or {}
        ref = props.get("image")
        return ref if is_asset(ref) and looks_like_image(ref["$asset"]) else None

    def player(self, child: dict, fspec: WxrField) -> None:
        """An embed or text child holding a player: `wp:html` with the markup,
        and the markup in meta so a theme can place it in a sidebar. A local
        media file becomes an audio block instead of raw `<audio>` markup."""
        props = child.get("props") or {}
        media = props.get("media")
        if is_asset(media):
            record = self.file_for(media)
            if record is not None:
                self.post.add_block(f"audio:{record.sha256}", self.blocks.audio(record))
                return
        markup = (props.get("body_html") or "").replace("\r\n", "\n").strip()
        if not markup:
            url = props.get("url")
            urls = url if isinstance(url, list) else ([url] if url else [])
            if urls:
                self.post.add_block(f"links:{urls[0]}", self.blocks.links([(str(props.get("provider") or u), str(u)) for u in urls]))
                self.w.report.lost(self.bundle, "embed-link-only", f"`{props.get('provider') or urls[0]}` had no markup; written as a link")
            return
        markup = self.rewrite_sources(markup)
        src = _IFRAME_SRC.search(markup)
        squashed = re.sub(r"\s+", " ", markup)
        key = f"html:{src.group(2)}" if src else f"html:{hashlib.sha256(squashed.encode()).hexdigest()}"
        if self.post.add_block(key, self.blocks.raw(markup)) and fspec.key and not self.post.has_meta(fspec.key):
            self.post.add_meta(fspec.key, markup)
        if props.get("caption"):
            self.post.add_block(None, self.blocks.paragraph(inline_markdown(html.escape(str(props["caption"])))))

    def prose(self, child: dict) -> None:
        props = child.get("props") or {}
        slots = child.get("slots") or {}
        for image in slots.get("images") or []:
            ref = (image.get("props") or {}).get("image")
            if is_asset(ref):
                self.file_for(ref)
        heading = props.get("heading")
        if heading and str(heading).strip() != self.title.strip():
            self.post.add_block(f"heading:{heading}", self.blocks.heading(str(heading), 2))
        markup = self.markup(props)
        if not markup:
            return
        own = props.get("image")
        for made in self.blocks.from_html(markup):
            self.post.add_block(f"block:{hashlib.sha256(made.encode()).hexdigest()}", made)
        if is_asset(own):
            record = self.file_for(own)
            if record is not None and record.url not in self.post.content:
                self.post.add_block(f"image:{record.sha256}", self.blocks.image(record, str(own.get("alt") or "")))

    def markup(self, props: dict) -> str:
        body_html = props.get("body_html")
        body = None
        for key in BODY_PROPS:
            if key in props:
                body = props[key]
                break
        if isinstance(body_html, str) and body_html.strip():
            return body_html
        if isinstance(body, str) and body.strip():
            self.w.report.lost(self.bundle, "markdown-rendered", "no `body_html`; the Markdown `body` was rendered by the built-in minimal converter")
            return markdown_to_html(body)
        return ""

    def generic(self, child: dict) -> None:
        """A child in an unmapped slot: an image block, an audio block, a
        link, or prose. Nothing is lost, only its typing."""
        ctype = str(child.get("type", ""))
        props = child.get("props") or {}
        if ctype in ("image", "hero") and is_asset(props.get("image")):
            record = self.file_for(props["image"])
            if record is not None:
                self.post.add_block(f"image:{record.sha256}", self.blocks.image(record, str(props["image"].get("alt") or "")))
            return
        if ctype == "file" and is_asset(props.get("file")):
            record = self.file_for(props["file"])
            if record is None:
                return
            if record.mime.startswith("audio/"):
                self.post.add_block(f"audio:{record.sha256}", self.blocks.audio(record))
            else:
                self.post.add_block(f"file:{record.sha256}", self.blocks.links([(str(props.get("title") or record.name), record.url)]))
            return
        if ctype == "embed":
            self.player(child, WxrField("embed", "html"))
            return
        if ctype in ("menu", "view"):
            self.w.report.lost(self.bundle, "placeholder", f"`{ctype}` component has no content to import; dropped")
            return
        self.prose(child)
        details = {k: v for k, v in props.items() if k not in SILENT_PROPS and k not in HEADING_PROPS and k not in BODY_PROPS and v not in ("", None, [])}
        if details:
            self.unmapped.update({f"{ctype}.{k}": v for k, v in details.items()})

    def details(self) -> None:
        """Props with no mapped field: a definition list in a `wp:html` block,
        so the words survive even though the typing does not."""
        rows = []
        for name, value in self.unmapped.items():
            rows.append(f"<dt>{html.escape(pretty(name))}</dt><dd>{self.value_html(value)}</dd>")
        self.post.add_block(f"details:{','.join(self.unmapped)}", self.blocks.raw(f'<dl class="toadshade-fields">{"".join(rows)}</dl>'))
        self.w.report.lost(self.bundle, "fields-flattened", f"{len(self.unmapped)} prop(s) have no mapped field; listed in the content as details: {', '.join(self.unmapped)}")

    def value_html(self, value) -> str:
        if isinstance(value, list):
            return "<ul>" + "".join(f"<li>{self.value_html(v)}</li>" for v in value) + "</ul>"
        if isinstance(value, dict):
            url = value.get("url") or value.get("uri") or value.get("input")
            if url:
                return f'<a href="{html.escape(str(url))}">{html.escape(str(value.get("title") or url))}</a>'
            return f"<code>{html.escape(json.dumps(value, ensure_ascii=False))}</code>"
        if isinstance(value, bool):
            return "Yes" if value else "No"
        text = str(value)
        link = _LINK_TEXT.match(text)
        if link:
            return f'<a href="{html.escape(link["url"])}">{html.escape(link["label"])}</a>'
        if text.startswith("/"):
            target = self.w.index.resolve(text)
            label = str(target.data.get("title", text)) if target is not None else text
            href = self.w.url_for(target) if target is not None else text
            return f'<a href="{html.escape(href)}">{html.escape(label)}</a>'
        if is_url(text):
            return f'<a href="{html.escape(text)}">{html.escape(text)}</a>'
        return html.escape(text)


def pretty(name: str) -> str:
    words = name.split(".", 1)[-1].removeprefix("field_").replace("_", " ").strip()
    return words[:1].upper() + words[1:]


# --------------------------------------------------------------------------
# 6. The destination
# --------------------------------------------------------------------------


class ToadshadeToWxr(Destination):
    """Read a content tree, write one WXR file and the files beside it."""

    name = "toadshade-to-wxr"

    def __init__(
        self,
        content_root,
        out_file,
        only=(),
        mapping: Optional[WxrMapping] = None,
        site_dir=None,
        base_url: str = "https://example.test",
        uploads_dir=None,
        uploads_url: Optional[str] = None,
        files_dir: str = "toadshade",
        front_slug: str = "home",
        default_post_type: str = "page",
        author_email_domain: Optional[str] = None,
        site_title: Optional[str] = None,
        clean: bool = False,
    ):
        out_file = Path(out_file)
        super().__init__(content_root, out_file.parent, only)
        self.out_file = out_file
        self.mapping = mapping if mapping is not None else WxrMapping()
        self.site_dir = Path(site_dir) if site_dir else None
        self.base_url = base_url.rstrip("/")
        self.uploads_dir = Path(uploads_dir) if uploads_dir else out_file.parent / "uploads"
        self.files_dir = files_dir.strip("/")
        uploads_url = (uploads_url or f"{self.base_url}/wp-content/uploads/{self.files_dir}").rstrip("/")
        # FileStore appends `/{files_dir}/{name}` to files_url, so hand it the parent.
        parent_url = uploads_url[: -len(self.files_dir) - 1] if uploads_url.endswith("/" + self.files_dir) else uploads_url
        self.files = FileStore(self.files_dir, parent_url)
        self.front_slug = front_slug
        self.default_post_type = default_post_type
        self.author_email_domain = author_email_domain
        self.site_title = site_title
        self.clean = clean
        self.posts: dict = {}            # post id → WxrPost (not attachments)
        self.attachments: dict = {}      # sha256 → WxrPost
        self.terms: dict = {}            # alias → WxrTerm
        self.menu_terms: list = []       # WxrTerm for nav_menu
        self.menu_items: list = []       # WxrPost
        self.authors: list = []          # dicts
        self.post_ids: dict = {}         # alias → post id (merged nodes point at their target)
        self.merge_map: dict = {}        # node alias → target alias
        self.merged_into: dict = {}      # target alias → [node bundles]
        self.by_path: dict = {}
        self.redirects: list = []
        self.redirect_rows: list = []
        self.front_page_id: Optional[int] = None
        self._next_attachment = ATTACHMENT_IDS
        self._next_term = TERM_IDS
        self._next_menu_item = MENU_ITEM_IDS
        self.label_uses: dict = {}

    # -- identity -----------------------------------------------------------

    def bundle_spec_for(self, bundle: Bundle) -> Optional[WxrBundle]:
        components = bundle.data.get("components") or []
        ctype = str(components[0].get("type", "")) if components else ""
        return self.mapping.bundle_spec(ctype, source_bundle(bundle))

    def resolve_path(self, value) -> Optional[Bundle]:
        if isinstance(value, str):
            return self.by_path.get(value.rstrip("/"))
        return None

    def post_name(self, bundle: Bundle) -> str:
        alias = str(bundle.data.get("alias") or "")
        if alias in ("", "/"):
            return self.front_slug
        tail = alias.rstrip("/").rsplit("/", 1)[-1]
        return slugify(tail, fallback=slugify(bundle.slug, "post"))

    def post_id_for(self, bundle: Bundle) -> Optional[int]:
        alias = str(bundle.data.get("alias") or f"/{bundle.slug}")
        return self.post_ids.get(alias)

    def term_for(self, bundle: Bundle) -> Optional[WxrTerm]:
        alias = str(bundle.data.get("alias") or f"/{bundle.slug}")
        return self.terms.get(alias)

    def url_for(self, bundle: Bundle) -> str:
        """The WordPress path a bundle lands on, for links and redirects."""
        alias = str(bundle.data.get("alias") or f"/{bundle.slug}")
        if alias in self.merge_map:
            target = self.index.by_alias.get(self.merge_map[alias])
            if target is not None:
                return self.url_for(target)
        post_id = self.post_ids.get(alias)
        if post_id is not None and post_id in self.posts:
            post = self.posts[post_id]
            return "/" if post_id == self.front_page_id else self.mapping.permalink(post.post_type, post.name)
        term = self.terms.get(alias)
        if term is not None:
            return self.mapping.term_permalink(term.taxonomy, term.slug)
        return alias

    def attachment_for(self, record: FileRecord, owner: Optional[WxrPost] = None, alt: str = "") -> WxrPost:
        """The attachment item for a file, made on first sight. Its parent and
        date are the first post that used it."""
        attachment = self.attachments.get(record.sha256)
        if attachment is None:
            stem = Path(record.name).stem
            title = stem if stem not in {a.title for a in self.attachments.values()} else record.name
            attachment = WxrPost(
                id=self._next_attachment, post_type="attachment", title=title, name=slugify(stem, "file"),
                link=f"{self.base_url}/{slugify(stem, 'file')}/", status="inherit",
                attachment_url=record.url, guid=record.url,
            )
            self._next_attachment += 1
            attachment.add_meta("_wp_attached_file", f"{self.files_dir}/{record.name}")
            if looks_like_image(record.name):
                attachment.add_meta("_wp_attachment_image_alt", alt)
            attachment.files.append(record)
            self.attachments[record.sha256] = attachment
        if owner is not None and attachment.parent == 0:
            attachment.parent = owner.id
            attachment.creator = owner.creator
            attachment.date, attachment.date_gmt = owner.date, owner.date_gmt
        if alt and not any(v for k, v in attachment.meta if k == "_wp_attachment_image_alt"):
            attachment.meta = [(k, alt if k == "_wp_attachment_image_alt" else v) for k, v in attachment.meta]
        return attachment

    # -- the pipeline -------------------------------------------------------

    def run(self):
        from .base import ContentIndex

        self.index = ContentIndex.load(self.content_root)
        if not self.index.bundles:
            raise FileNotFoundError(f"no bundles found under {self.content_root}")
        self.selected = self.index.select(self.only)
        self.prepass()
        for bundle in self.selected:
            self.convert(bundle)
        self.finish()
        return self.report

    def prepass(self) -> None:
        """Deterministic ids, the gig merge map and the authors, before any
        bundle is converted, so references forward in the tree resolve."""
        for other in self.index.bundles:
            path = (other.data.get("meta") or {}).get("path")
            if isinstance(path, str) and path:
                self.by_path.setdefault(path.rstrip("/"), other)
        redirects = self.site_redirects()
        redirect_targets = {r["from"]: r["to"] for r in redirects}
        ordered = sorted(self.index.bundles, key=lambda b: str(b.data.get("alias") or f"/{b.slug}"))
        # 1. merges
        for bundle in ordered:
            spec = self.bundle_spec_for(bundle)
            if spec is None or not spec.merge_into:
                continue
            alias = str(bundle.data.get("alias") or f"/{bundle.slug}")
            base = alias[:-2] if alias.endswith("-1") else alias
            target = self.index.by_alias.get(base)
            how = "slug"
            if target is None or self.spec_key(target) != spec.merge_into:
                target, how = None, None
                to = redirect_targets.get(base)
                candidate = self.index.by_alias.get(to) if to else None
                if candidate is not None and self.spec_key(candidate) == spec.merge_into:
                    target, how = candidate, "redirect"
            if target is not None:
                target_alias = str(target.data.get("alias"))
                self.merge_map[alias] = target_alias
                self.merged_into.setdefault(target_alias, []).append((bundle, how))
        # 2. post ids, term ids
        next_post = POST_IDS
        for bundle in ordered:
            kind = entity_kind(bundle)
            alias = str(bundle.data.get("alias") or f"/{bundle.slug}")
            if kind == "user" or alias in self.merge_map:
                continue
            spec = self.bundle_spec_for(bundle)
            if spec is not None and (spec.skip or spec.label):
                continue
            if spec is not None and spec.taxonomy:
                slug = slugify(alias.rstrip("/").rsplit("/", 1)[-1], fallback=slugify(str(bundle.data.get("title", bundle.slug)), "term"))
                self.terms[alias] = WxrTerm(id=self._next_term, taxonomy=spec.taxonomy, slug=slug, name=str(bundle.data.get("title", bundle.slug)), alias=alias)
                self._next_term += 1
                continue
            if spec is None and kind == "taxonomy_term":
                continue  # reported at convert time
            self.post_ids[alias] = next_post
            if alias == "/":
                self.front_page_id = next_post
            next_post += 1
        for node_alias, target_alias in self.merge_map.items():
            if target_alias in self.post_ids:
                self.post_ids[node_alias] = self.post_ids[target_alias]
        # 3. authors
        for bundle in ordered:
            if entity_kind(bundle) == "user":
                self.author(bundle)

    def spec_key(self, bundle: Bundle) -> Optional[str]:
        spec = self.bundle_spec_for(bundle)
        return spec.key if spec is not None else None

    def site_redirects(self) -> list:
        if self.site_dir is None:
            return []
        path = self.site_dir / "redirects.json"
        if not path.is_file():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        return [r for r in (data.get("redirects") or []) if isinstance(r, dict) and r.get("from") and r.get("to")]

    def author(self, bundle: Bundle) -> None:
        meta = bundle.data.get("meta") or {}
        props = (bundle.data.get("components") or [{}])[0].get("props") or {}
        alias = str(bundle.data.get("alias") or f"/{bundle.slug}")
        login = self.mapping.users.get(alias) or str(props.get("name") or props.get("title") or bundle.data.get("title") or bundle.slug)
        entry = {
            "id": int(meta.get("id") or (len(self.authors) + 1)),
            "login": login,
            "email": f"{login}@{self.author_email_domain}" if self.author_email_domain else "",
            "display_name": str(bundle.data.get("title") or login),
            "alias": alias,
        }
        self.authors.append(entry)
        self.report.record(bundle, f"wp:author `{login}`" + (" (no email)" if not entry["email"] else ""))
        self.report.lost(bundle, "credentials-absent", "no password is written; `wp import --authors=create` makes the account with a random one")

    def creator_for(self, bundle: Bundle) -> str:
        meta = bundle.data.get("meta") or {}
        owner_alias = meta.get("uid")
        if isinstance(owner_alias, str):
            for entry in self.authors:
                if entry["alias"] == owner_alias:
                    return entry["login"]
            if owner_alias in self.mapping.users:
                return self.mapping.users[owner_alias]
        if owner_alias not in (None, "", 1, "1"):
            self.report.lost(bundle, "author-dropped", f"author `{owner_alias}` is not a converted user; the importing user owns the post instead")
        return self.authors[0]["login"] if self.authors else ""

    def convert(self, bundle: Bundle) -> None:
        kind = entity_kind(bundle)
        alias = str(bundle.data.get("alias") or f"/{bundle.slug}")
        if kind == "user":
            return  # authors were written in the pre-pass
        if alias in self.merge_map:
            return  # folded into its target when that converts
        spec = self.bundle_spec_for(bundle)
        source = f"{kind}-{source_bundle(bundle)}" if source_bundle(bundle) else kind
        if spec is not None and spec.skip:
            self.report.lost(bundle, "bundle-dropped", f"`{source}` is skipped by the mapping")
            return
        if spec is not None and spec.label:
            uses = self.label_uses.get(alias, 0)
            self.report.lost(bundle, "bundle-dropped", f"`{source}` is a label, not a term or post; its name is written where posts refer to it")
            return
        if spec is not None and spec.taxonomy:
            self.term(bundle, spec)
            return
        if spec is None and kind == "taxonomy_term":
            self.report.lost(bundle, "bundle-dropped", f"`{source}` has no taxonomy or post type in the mapping; not written")
            return
        self.post(bundle, spec)

    def term(self, bundle: Bundle, spec: WxrBundle) -> None:
        term = self.terms[str(bundle.data.get("alias"))]
        components = bundle.data.get("components") or []
        props = dict((components[0].get("props") or {}) if components else {})
        slots = (components[0].get("slots") or {}) if components else {}
        extra = {k: v for k, v in props.items() if k not in HEADING_PROPS and v not in ("", None, [])}
        parts = []
        for child in slots.get("description") or []:
            body_html = (child.get("props") or {}).get("body_html") or ""
            if body_html.strip():
                parts.append(re.sub(r"<[^>]+>", "", body_html).strip())
        term.description = "\n\n".join(parts)
        if extra or any(s != "description" for s in slots):
            self.report.lost(bundle, "fields-flattened", f"a WordPress term has only a name, slug and description; dropped: {', '.join(list(extra) + [s for s in slots if s != 'description'])}")
        self.report.record(bundle, f"wp:term `{term.taxonomy}` {term.id} `{term.slug}`")
        self.unused_assets(bundle, set())

    def post(self, bundle: Bundle, spec: Optional[WxrBundle]) -> None:
        alias = str(bundle.data.get("alias") or f"/{bundle.slug}")
        meta = bundle.data.get("meta") or {}
        post_type = spec.post_type if spec is not None and spec.post_type else self.default_post_type
        name = self.post_name(bundle)
        post = WxrPost(
            id=self.post_ids[alias], post_type=post_type, title=str(bundle.data.get("title", bundle.slug)), name=name,
            link=self.base_url + ("/" if alias == "/" else self.mapping.permalink(post_type, name)),
            status="draft" if str(meta.get("status", 1)) == "0" else "publish",
            creator=self.creator_for(bundle), alias=alias,
        )
        post.guid = f"{self.base_url}/?post_type={post_type}&p={post.id}"
        dates = wp_dates(meta.get("created"), self.mapping.timezone)
        if dates:
            post.date, post.date_gmt = dates
        post.menu_order = int(meta.get("weight", 0) or 0)
        builder = _PostBuilder(self, bundle, spec, post)
        builder.run()
        used = set(builder.used)
        merged = []
        for node, how in self.merged_into.get(alias, []):
            node_meta = node.data.get("meta") or {}
            node_spec = self.bundle_spec_for(node)
            folder = _PostBuilder(self, node, node_spec, post, merging=True)
            folder.run()
            self.unused_assets(node, folder.used)
            merged.append({"alias": str(node.data.get("alias")), "source": node_meta.get("source"), "status": node_meta.get("status", 1), "matched_by": how})
            self.report.lost(node, "gig-merged", f"duplicate of `{alias}` (matched by {how}); body, photos and players folded into post {post.id}" + (", the node was unpublished" if str(node_meta.get("status", 1)) == "0" else ""))
            self.report.record(node, f"merged into post {post.id} `{alias}`")
            self.redirect(str(node.data.get("alias")), self.mapping.permalink(post_type, name), "duplicate gig node merged")
        if post.date == NO_DATE:
            self.report.lost(bundle, "date-missing", "no `created` or mapped date; WordPress stamps the import time")
        if post.thumbnail is not None:
            post.add_meta("_thumbnail_id", str(post.thumbnail))
        post.add_meta("_toadshade_alias", alias)
        post.add_meta("_toadshade_meta", json.dumps(meta, ensure_ascii=False, sort_keys=True))
        if merged:
            post.add_meta("_toadshade_merged", json.dumps(merged, ensure_ascii=False))
        if source_bundle(bundle) and spec is None:
            self.report.lost(bundle, "bundle-collapsed", f"`{entity_kind(bundle)}-{source_bundle(bundle)}` has no mapping; written as a `{post_type}` with everything in the content")
        self.posts[post.id] = post
        wp_path = "/" if alias == "/" else self.mapping.permalink(post_type, name)
        if alias != "/" and alias.rstrip("/") != wp_path.rstrip("/"):
            self.redirect(alias, wp_path, "alias moved")
        what = f"`{post_type}` {post.id} `{name}`"
        if post.status != "publish":
            what += f" ({post.status})"
        what += f", {len(post.blocks)} block(s), {len(post.terms)} term(s), {len([k for k, _ in post.meta if not k.startswith('_')])} meta"
        if post.files:
            what += f", {len(post.files)} file(s)"
        self.report.record(bundle, what)
        self.unused_assets(bundle, used)
        self.dead_links(bundle, post)

    def redirect(self, old: str, new: str, why: str) -> None:
        old = "/" + old.strip("/")
        if old.rstrip("/") == new.rstrip("/") or old == "/":
            return
        if any(r["from"] == old for r in self.redirect_rows):
            return
        self.redirect_rows.append({"from": old, "to": new, "why": why})

    # -- bookkeeping ----------------------------------------------------------

    def unused_assets(self, bundle: Bundle, used: set) -> None:
        if not bundle.assets_dir.is_dir():
            return
        for path in sorted(bundle.assets_dir.rglob("*")):
            if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() not in used:
                self.report.lost(bundle, "asset-unreferenced", f"`{path.relative_to(bundle.path)}` is in assets/ but no component refers to it; not imported")

    def dead_links(self, bundle: Bundle, post: WxrPost) -> None:
        seen = set()
        for match in re.finditer(r"""href=(["'])(/[^"'#?]*)""", post.content):
            href = match.group(2).rstrip("/") or "/"
            if href in seen or href.startswith("/wp-content/"):
                continue
            seen.add(href)
            target = self.index.by_alias.get(href)
            if target is None:
                self.report.lost(bundle, "link-no-page", f"content links to `{href}`, which is not a bundle in this tree (a listing page, a menu path, or a file)")
            elif href in self.merge_map or (self.url_for(target).rstrip("/") != href):
                pass  # covered by redirects.json

    # -- menus ------------------------------------------------------------------

    def menus(self) -> None:
        if not self.mapping.menus:
            return
        if self.site_dir is None or not (self.site_dir / "menus.json").is_file():
            self.report.lost(None, "menus-skipped", "the mapping names menus but no --site-dir/menus.json; no menu written")
            return
        data = json.loads((self.site_dir / "menus.json").read_text(encoding="utf-8"))
        for menu in data.get("menus") or []:
            source_name = str(menu.get("name", ""))
            if source_name not in self.mapping.menus:
                continue
            slug = str(self.mapping.menus[source_name])
            term = WxrTerm(id=self._next_term, taxonomy="nav_menu", slug=slug, name=slug.replace("-", " ").title())
            self._next_term += 1
            self.menu_terms.append(term)
            position = 0
            for link in sorted(menu.get("links") or [], key=lambda l: (int(l.get("weight", 0) or 0), str(l.get("title", "")))):
                position += 1
                self.menu_item(link, source_name, term, position)
        self.report.notes.append(f"Menus: {len(self.menu_items)} nav_menu_item(s) in {[t.slug for t in self.menu_terms]} from `menus.json`.")

    def menu_item(self, link: dict, source_name: str, menu: WxrTerm, position: int) -> None:
        title = str(link.get("title", ""))
        if link.get("hidden"):
            self.report.lost(None, "menu-link-hidden", f"`{source_name}` link `{title}` is disabled in the source; WordPress menus have no disabled state, so it is left out")
            return
        if link.get("children"):
            self.report.lost(None, "menu-link-flattened", f"`{source_name}` link `{title}` has children; only top-level links are written")
        path = str(link.get("path", ""))
        target = link.get("target") or {}
        alias = target.get("alias")
        item = WxrPost(id=self._next_menu_item, post_type="nav_menu_item", title=title, name=str(self._next_menu_item),
                       link=f"{self.base_url}/{self._next_menu_item}/", creator=self.authors[0]["login"] if self.authors else "")
        self._next_menu_item += 1
        item.guid = f"{self.base_url}/?p={item.id}"
        item.menu_order = position
        item.add_term("nav_menu", menu.slug, menu.name)
        bundle = self.index.by_alias.get(alias) if isinstance(alias, str) else None
        post_id = self.post_ids.get(alias) if isinstance(alias, str) else None
        if path == "<front>" or alias == "/":
            kind, obj, obj_id, url = "custom", "custom", item.id, self.base_url + "/"
        elif target.get("external") or is_url(path):
            kind, obj, obj_id, url = "custom", "custom", item.id, path
        elif post_id is not None and post_id in self.posts and bundle is not None:
            kind, obj, obj_id, url = "post_type", self.posts[post_id].post_type, post_id, ""
        else:
            kind, obj, obj_id, url = "custom", "custom", item.id, self.base_url + "/" + (alias or path).strip("/") + "/"
        for key, value in (("_menu_item_type", kind), ("_menu_item_menu_item_parent", "0"), ("_menu_item_object_id", str(obj_id)),
                           ("_menu_item_object", obj), ("_menu_item_target", ""), ("_menu_item_classes", 'a:1:{i:0;s:0:"";}'),
                           ("_menu_item_xfn", ""), ("_menu_item_url", url)):
            item.add_meta(key, value)
        self.menu_items.append(item)
        self.report.written[f"(menu {source_name})"].append(f"nav_menu_item {item.id} `{title}` → " + (url or f"{obj} {obj_id}"))

    # -- finish: redirects, files, XML -------------------------------------------

    def finish(self) -> None:
        self.menus()
        for row in self.site_redirects():
            frm, to = str(row["from"]), str(row["to"])
            target = self.index.by_alias.get(to) or self.resolve_path(to)
            if target is None:
                self.report.lost(None, "redirect-skipped", f"`{frm}` → `{to}`: the target is not a bundle in this tree")
                continue
            new = self.url_for(target)
            if new == to and to not in self.post_ids and to not in self.terms and to not in self.merge_map:
                self.report.lost(None, "redirect-skipped", f"`{frm}` → `{to}`: the target was not converted")
                continue
            self.redirect(frm, new, "redirects.json")
        for term in self.terms.values():
            new = self.mapping.term_permalink(term.taxonomy, term.slug)
            if term.alias.rstrip("/") != new.rstrip("/"):
                self.redirect(term.alias, new, "term alias moved")
        out_dir = self.out_file.parent
        out_dir.mkdir(parents=True, exist_ok=True)
        files_dir = self.uploads_dir / self.files_dir
        if self.clean and files_dir.exists():
            shutil.rmtree(files_dir)
        files_dir.mkdir(parents=True, exist_ok=True)
        for record in self.files.records():
            (files_dir / record.name).write_bytes(record.data)
        self.out_file.write_text(self.xml(), encoding="utf-8")
        (out_dir / "redirects.json").write_text(json.dumps({
            "_generator": GENERATOR,
            "_note": "Old paths and the WordPress paths they should 301 to: bundles whose alias differs from their permalink, merged duplicate gig nodes, and the source site's own redirect table.",
            "redirects": self.redirect_rows,
        }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (out_dir / "attachments.json").write_text(json.dumps({
            "_generator": GENERATOR,
            "_note": "Every attachment item in the WXR, for registering the copied files without an HTTP fetch (wp_insert_attachment with import_id).",
            "files_dir": self.files_dir,
            "attachments": [
                {"id": a.id, "file": f"{self.files_dir}/{a.files[0].name}", "url": a.attachment_url, "mime": a.files[0].mime,
                 "title": a.title, "alt": next((v for k, v in a.meta if k == "_wp_attachment_image_alt"), ""),
                 "parent": a.parent, "date": a.date, "date_gmt": a.date_gmt, "sha256": a.files[0].sha256}
                for a in sorted(self.attachments.values(), key=lambda a: a.id)
            ],
        }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (out_dir / "front-page.txt").write_text(f"{self.front_page_id or ''}\n", encoding="utf-8")
        by_type: dict = {}
        for post in self.posts.values():
            by_type[post.post_type] = by_type.get(post.post_type, 0) + 1
        self.report.notes.append(
            f"Written by {GENERATOR}: " + ", ".join(f"{n} {t}" for t, n in sorted(by_type.items()))
            + f", {len(self.attachments)} attachment, {len(self.terms)} term in {sorted({t.taxonomy for t in self.terms.values()})}, "
            + f"{len(self.menu_items)} nav_menu_item, {len(self.authors)} author; {len(self.redirect_rows)} redirect(s); "
            + f"{sum(1 for p in self.posts.values() if p.status == 'draft')} draft(s). Base URL `{self.base_url}`."
        )
        if self.mapping.source:
            self.report.notes.append(f"Mapping file `{self.mapping.source}`: {len(self.mapping.bundles)} bundle spec(s), {len(self.mapping.fields)} field spec(s).")

    # -- XML -------------------------------------------------------------------

    def xml(self) -> str:
        now = _dt.datetime.now(_dt.timezone.utc)
        out = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            "<!-- This is a WordPress eXtended RSS file written by " + GENERATOR + " from a Toadshade content tree.",
            "     Import it with the wordpress-importer plugin active (wp import FILE, authors: create). -->",
            f'<!-- generator="{GENERATOR}" created="{now:%Y-%m-%d %H:%M}" -->',
            '<rss version="2.0" xmlns:excerpt="http://wordpress.org/export/1.2/excerpt/" xmlns:content="http://purl.org/rss/1.0/modules/content/" xmlns:wfw="http://wellformedweb.org/CommentAPI/" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:wp="http://wordpress.org/export/1.2/">',
            "  <channel>",
            f"<title>{esc(self.site_title or self.title_from_front())}</title>",
            f"<link>{esc(self.base_url)}</link>",
            "<description/>",
            f"<pubDate>{now:%a, %d %b %Y %H:%M:%S} +0000</pubDate>",
            "<language>en-US</language>",
            "<wp:wxr_version>1.2</wp:wxr_version>",
            f"<wp:base_site_url>{esc(self.base_url)}</wp:base_site_url>",
            f"<wp:base_blog_url>{esc(self.base_url)}</wp:base_blog_url>",
        ]
        for author in self.authors:
            out += [
                "<wp:author>",
                f"  <wp:author_id>{author['id']}</wp:author_id>",
                f"  <wp:author_login>{esc(author['login'])}</wp:author_login>",
                f"  <wp:author_email>{esc(author['email'])}</wp:author_email>",
                f"  <wp:author_display_name>{cdata(author['display_name'])}</wp:author_display_name>",
                "  <wp:author_first_name><![CDATA[]]></wp:author_first_name>",
                "  <wp:author_last_name><![CDATA[]]></wp:author_last_name>",
                "</wp:author>",
            ]
        for term in sorted(self.terms.values(), key=lambda t: t.id) + self.menu_terms:
            out += [
                "<wp:term>",
                f"  <wp:term_id>{term.id}</wp:term_id>",
                f"  <wp:term_taxonomy>{esc(term.taxonomy)}</wp:term_taxonomy>",
                f"  <wp:term_slug>{esc(term.slug)}</wp:term_slug>",
                "  <wp:term_parent/>",
                f"  <wp:term_name>{cdata(term.name)}</wp:term_name>",
            ]
            if term.description:
                out.append(f"  <wp:term_description>{cdata(term.description)}</wp:term_description>")
            out.append("</wp:term>")
        out.append(f"<generator>{esc(GENERATOR)}</generator>")
        items = sorted(self.posts.values(), key=lambda p: p.id) + sorted(self.attachments.values(), key=lambda p: p.id) + self.menu_items
        for post in items:
            out.append(self.item(post))
        out += ["  </channel>", "</rss>", ""]
        return "\n".join(out)

    def title_from_front(self) -> str:
        if self.front_page_id in self.posts:
            return self.posts[self.front_page_id].title
        return self.content_root.resolve().parent.name or "Toadshade"

    def item(self, post: WxrPost) -> str:
        lines = [
            "<item>",
            f"  <title>{cdata(post.title)}</title>",
            f"  <link>{esc(post.link)}</link>",
        ]
        if post.date_gmt != NO_DATE:
            lines.append(f"  <pubDate>{rfc2822(post.date_gmt)}</pubDate>")
        lines += [
            f"  <dc:creator>{cdata(post.creator)}</dc:creator>",
            f'  <guid isPermaLink="false">{esc(post.guid)}</guid>',
            "  <description/>",
            f"  <content:encoded>{cdata(post.content)}</content:encoded>",
            f"  <excerpt:encoded>{cdata(post.excerpt)}</excerpt:encoded>",
            f"  <wp:post_id>{post.id}</wp:post_id>",
            f"  <wp:post_date>{post.date}</wp:post_date>",
            f"  <wp:post_date_gmt>{post.date_gmt}</wp:post_date_gmt>",
            f"  <wp:post_modified>{post.date}</wp:post_modified>",
            f"  <wp:post_modified_gmt>{post.date_gmt}</wp:post_modified_gmt>",
            "  <wp:comment_status>closed</wp:comment_status>",
            "  <wp:ping_status>closed</wp:ping_status>",
            f"  <wp:post_name>{esc(post.name)}</wp:post_name>",
            f"  <wp:status>{post.status}</wp:status>",
            f"  <wp:post_parent>{post.parent}</wp:post_parent>",
            f"  <wp:menu_order>{post.menu_order}</wp:menu_order>",
            f"  <wp:post_type>{esc(post.post_type)}</wp:post_type>",
            "  <wp:post_password/>",
            "  <wp:is_sticky>0</wp:is_sticky>",
        ]
        if post.attachment_url:
            lines.append(f"  <wp:attachment_url>{esc(post.attachment_url)}</wp:attachment_url>")
        for taxonomy, nicename, label in post.terms:
            lines.append(f'  <category domain="{esc(taxonomy)}" nicename="{esc(nicename)}">{cdata(label)}</category>')
        for key, value in post.meta:
            lines += [
                "  <wp:postmeta>",
                f"    <wp:meta_key>{cdata(key)}</wp:meta_key>",
                f"    <wp:meta_value>{cdata(str(value))}</wp:meta_value>",
                "  </wp:postmeta>",
            ]
        lines.append("</item>")
        return "\n".join(lines)


def esc(text) -> str:
    return html.escape(str(text), quote=True)


def cdata(text) -> str:
    """A CDATA section; `]]>` inside the text is split so the XML stays well-formed."""
    text = str(text if text is not None else "")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    return "<![CDATA[" + text.replace("]]>", "]]]]><![CDATA[") + "]]>"


# --------------------------------------------------------------------------
# 7. Command line
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="toadshade-to-wxr",
        description="Write a Toadshade content tree as a WordPress eXtended RSS (WXR 1.2) file for `wp import`.",
    )
    parser.add_argument("content_root", help="the Toadshade content root")
    parser.add_argument("out_file", help="the WXR file to write; redirects.json, attachments.json and front-page.txt go beside it")
    parser.add_argument("--mapping", default=None, metavar="FILE", help="JSON mapping file: post types, taxonomies, field types, menus, permalinks (see WxrMapping)")
    parser.add_argument("--site-dir", default=None, metavar="DIR", help="the export's _site/ folder (menus.json → nav_menu items, redirects.json → redirects)")
    parser.add_argument("--base-url", default="https://example.test", metavar="URL", help="the WordPress site's URL, for <link>, <guid> and attachment URLs")
    parser.add_argument("--uploads-dir", default=None, metavar="DIR", help="where to copy the files, as the site's wp-content/uploads (default: uploads/ beside OUT_FILE)")
    parser.add_argument("--uploads-url", default=None, metavar="URL", help="URL of the folder the files are served from (default: BASE_URL/wp-content/uploads/FILES_DIR)")
    parser.add_argument("--files-dir", default="toadshade", help="folder name under uploads for the files (default: toadshade)")
    parser.add_argument("--front-slug", default="home", help="post_name for the bundle whose alias is `/` (default: home); its id goes to front-page.txt")
    parser.add_argument("--default-post-type", default="page", help="post type for bundles the mapping does not name (default: page)")
    parser.add_argument("--author-email-domain", default=None, metavar="DOMAIN", help="give each wp:author LOGIN@DOMAIN (default: no email)")
    parser.add_argument("--site-title", default=None, help="channel title (default: the front page's title)")
    parser.add_argument("--only", action="append", default=[], metavar="BUNDLE", help="convert only this bundle (alias or directory); repeatable")
    parser.add_argument("--report", default=None, metavar="FILE", help="write the mapping report as Markdown to FILE")
    parser.add_argument("--clean", action="store_true", help="delete UPLOADS_DIR/FILES_DIR first")
    parser.add_argument("-q", "--quiet", action="store_true", help="print only the one-line summary")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        mapping = WxrMapping.load(args.mapping) if args.mapping else None
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"--mapping: {exc}", file=sys.stderr)
        return 2
    tool = ToadshadeToWxr(
        args.content_root, args.out_file, only=args.only, mapping=mapping, site_dir=args.site_dir,
        base_url=args.base_url, uploads_dir=args.uploads_dir, uploads_url=args.uploads_url, files_dir=args.files_dir,
        front_slug=args.front_slug, default_post_type=args.default_post_type, author_email_domain=args.author_email_domain,
        site_title=args.site_title, clean=args.clean,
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
    print(f"\n{report.summary()}\n→ {tool.out_file}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
