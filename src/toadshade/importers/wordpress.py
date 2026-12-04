"""wordpress-to-toadshade — a WordPress export (WXR) into page bundles.

WordPress's own Tools → Export writes a WordPress eXtended RSS file: RSS 2.0
with `wp:`, `content:`, `excerpt:` and `dc:` namespaces, one `<item>` per
post, page, attachment, menu item and so on. This exporter reads that file
and writes one bundle per post, page, or custom post type item:

    wordpress-to-toadshade content/ export.xml \\
        --uploads-dir ~/Sites/mysite/wp-content/uploads --sections post=blog

The split follows `base.py`:

    WxrFile              streams the XML with iterparse, yields plain item
                         dicts, and has never heard of Toadshade.
    parse_blocks()       Gutenberg's block comment grammar, into plain dicts.
    parse_shortcodes()   WordPress's `[shortcode]` grammar, into plain dicts,
                         for classic content built with page builders.
    WordPressToToadshade turns an item into a BundleDraft: the post's own
                         fields first, then one component per block or
                         shortcode.

Standard library only. The database is not read (a later phase), and neither
are comments or menus.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import datetime as _dt
import html
import json
import re
import sys
from pathlib import Path
from typing import Iterator
from urllib.parse import unquote, urlparse
from xml.etree.ElementTree import iterparse

from .. import __version__
from .base import BundleDraft, Exporter, add_layout_argument, command_line, slugify, type_slug
from .drupal import _inside, drupal_markdown, html_to_markdown, php_unserialize

# --------------------------------------------------------------------------
# 1. Reading WXR — the fetch layer, free of Toadshade
# --------------------------------------------------------------------------

#: Bytes that are not allowed in XML 1.0 but turn up in real exports.
_INVALID_XML = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class _CleanStream:
    """A binary file whose read() drops XML-invalid control characters, so one
    stray \\x0b pasted into a post does not stop the whole export."""

    def __init__(self, handle):
        self.handle = handle

    def read(self, size=-1):
        return _INVALID_XML.sub(b"", self.handle.read(size))


def _prefix(namespace: str) -> str:
    """Namespace URI to the prefix WordPress uses. WXR 1.0–1.2, http or https."""
    if "/excerpt/" in namespace:
        return "excerpt"
    if re.match(r"^https?://wordpress\.org/export/", namespace):
        return "wp"
    if "purl.org/rss/1.0/modules/content" in namespace:
        return "content"
    if "purl.org/dc/elements" in namespace:
        return "dc"
    return ""


def _tag(tag: str) -> str:
    """`{http://wordpress.org/export/1.2/}post_id` as `wp:post_id`."""
    if tag.startswith("{"):
        namespace, local = tag[1:].split("}", 1)
        prefix = _prefix(namespace)
        return f"{prefix}:{local}" if prefix else local
    return tag


#: Item children renamed; every other `wp:x` becomes plain `x`.
ITEM_KEYS = {"dc:creator": "creator", "content:encoded": "content", "excerpt:encoded": "excerpt"}
INT_KEYS = ("post_id", "post_parent", "menu_order", "is_sticky")
SERIALIZED = re.compile(r'^(a:\d+:\{.*\}|O:\d+:".*\}|s:\d+:".*";|i:-?\d+;|d:[-0-9.eE]+;|b:[01];|N;)$', re.S)


def maybe_unserialize(value):
    """Postmeta values are PHP-serialized when they are arrays or objects."""
    if isinstance(value, str) and SERIALIZED.match(value.strip()):
        try:
            return php_unserialize(value.strip())
        except (ValueError, IndexError):
            pass
    return value


def _children(elem) -> dict:
    return {_tag(child.tag): (child.text or "") for child in elem}


def _item(elem) -> dict:
    record: dict = {"categories": [], "postmeta": {}, "comment_count": 0}
    for child in elem:
        tag = _tag(child.tag)
        text = child.text or ""
        if tag == "category":
            record["categories"].append({
                "domain": child.get("domain") or "category",
                "nicename": child.get("nicename") or "",
                "name": text,
            })
        elif tag == "wp:postmeta":
            pair = _children(child)
            key, value = pair.get("wp:meta_key", ""), maybe_unserialize(pair.get("wp:meta_value", ""))
            record["postmeta"].setdefault(key, []).append(value)
        elif tag == "wp:comment":
            record["comment_count"] += 1   # comments are out of scope; count only
        elif tag == "guid":
            record["guid"] = text
            record["guid_is_permalink"] = child.get("isPermaLink") != "false"
        else:
            key = ITEM_KEYS.get(tag) or (tag[3:] if tag.startswith("wp:") else tag)
            record[key] = text
    # A key WordPress stored once is a value; a repeated key keeps its list.
    record["postmeta"] = {k: v[0] if len(v) == 1 else v for k, v in record["postmeta"].items()}
    for key in INT_KEYS:
        try:
            record[key] = int(record.get(key) or 0)
        except ValueError:
            pass
    return record


class WxrFile:
    """A WordPress export file, read in a streaming pass per call.

    `items()` yields one plain dict per `<item>`. `site` is filled in with the
    channel's own data (base URLs, authors, categories, tags, terms) as the
    stream reaches it, which in WordPress's exports is before the first item.
    """

    def __init__(self, path):
        self.path = Path(path)
        self.site: dict = {"authors": {}, "categories": {}, "tags": {}, "terms": {}}

    def items(self) -> Iterator[dict]:
        with open(self.path, "rb") as handle:
            depth_path: list = []
            channel = None
            for event, elem in iterparse(_CleanStream(handle), events=("start", "end")):
                if event == "start":
                    depth_path.append(_tag(elem.tag))
                    if depth_path[-1] == "channel" and channel is None:
                        channel = elem
                    continue
                tag = depth_path.pop()
                if not depth_path or depth_path[-1] != "channel":
                    continue
                if tag == "item":
                    yield _item(elem)
                elif tag == "wp:author":
                    author = {k[len("wp:author_"):]: v for k, v in _children(elem).items()
                              if k.startswith("wp:author_")}
                    self.site["authors"][author.get("login", "")] = author
                elif tag == "wp:category":
                    data = _children(elem)
                    self.site["categories"][data.get("wp:category_nicename", "")] = {
                        "name": data.get("wp:cat_name", ""), "parent": data.get("wp:category_parent", ""),
                    }
                elif tag == "wp:tag":
                    data = _children(elem)
                    self.site["tags"][data.get("wp:tag_slug", "")] = {"name": data.get("wp:tag_name", "")}
                elif tag == "wp:term":
                    data = _children(elem)
                    key = f"{data.get('wp:term_taxonomy', '')}/{data.get('wp:term_slug', '')}"
                    self.site["terms"][key] = {"name": data.get("wp:term_name", ""),
                                               "parent": data.get("wp:term_parent", "")}
                elif len(elem) == 0:
                    self.site[tag[3:] if tag.startswith("wp:") else tag] = elem.text or ""
                else:
                    continue
                if channel is not None:
                    try:
                        channel.remove(elem)   # keep memory flat on large exports
                    except ValueError:
                        pass


# --------------------------------------------------------------------------
# 2. Gutenberg blocks — the block comment grammar, into plain dicts
# --------------------------------------------------------------------------

#: `<!-- wp:name {json} -->`, `<!-- /wp:name -->`, `<!-- wp:name {json} /-->`.
#: WordPress escapes `--` inside attribute JSON, so the first `} -->` ends it.
BLOCK_COMMENT = re.compile(
    r"<!--\s+(?P<closer>/)?wp:(?P<namespace>[a-z][a-z0-9_-]*/)?(?P<name>[a-z][a-z0-9_-]*)"
    r"\s+(?P<attrs>\{.*?\}\s+)?(?P<void>/)?-->",
    re.S,
)


def _new_block(match) -> dict:
    namespace = (match.group("namespace") or "core/")[:-1]
    raw = (match.group("attrs") or "").strip()
    try:
        attrs = json.loads(raw) if raw else {}
    except ValueError:
        attrs = {"_unparsed_attributes": raw}
    return {"name": f"{namespace}/{match.group('name')}", "attrs": attrs,
            "inner_blocks": [], "inner_html": "", "inner_content": []}


def parse_blocks(document: str) -> list:
    """Parse post content into blocks, like WordPress's `parse_blocks()`.

    Each block is `{"name": "core/paragraph", "attrs": {...}, "inner_blocks":
    [...], "inner_html": "...", "inner_content": [str | None]}`, where a None
    in `inner_content` marks where an inner block sits. HTML outside any
    block comes back as a block whose name is None (classic content).
    """
    output: list = []
    stack: list = []
    pos = 0

    def add_text(text):
        if not text:
            return
        if stack:
            stack[-1]["inner_html"] += text
            stack[-1]["inner_content"].append(text)
        else:
            output.append({"name": None, "attrs": {}, "inner_blocks": [],
                           "inner_html": text, "inner_content": [text]})

    def attach(block):
        if stack:
            stack[-1]["inner_blocks"].append(block)
            stack[-1]["inner_content"].append(None)
        else:
            output.append(block)

    for match in BLOCK_COMMENT.finditer(document or ""):
        add_text(document[pos:match.start()])
        pos = match.end()
        name = f"{(match.group('namespace') or 'core/')[:-1]}/{match.group('name')}"
        if match.group("closer"):
            if any(block["name"] == name for block in stack):
                while stack:
                    block = stack.pop()
                    attach(block)
                    if block["name"] == name:
                        break
            continue  # a stray closer is ignored, as WordPress does
        block = _new_block(match)
        if match.group("void"):
            attach(block)
        else:
            stack.append(block)
    add_text(document[pos:] if document else "")
    while stack:          # unclosed blocks are closed at the end
        attach(stack.pop())
    return output


def autop(text: str) -> str:
    """A small `wpautop()`: classic content's blank lines become paragraphs
    and single newlines become <br>, as WordPress does when it displays it."""
    text = (text or "").replace("\r\n", "\n").strip()
    out = []
    for chunk in re.split(r"\n\s*\n", text):
        chunk = chunk.strip()
        if not chunk:
            continue
        if re.match(r"<(p|div|h[1-6]|ul|ol|blockquote|pre|table|figure|hr|address|section|dl)\b", chunk, re.I):
            out.append(chunk)
        else:
            out.append("<p>" + chunk.replace("\n", "<br>\n") + "</p>")
    return "\n".join(out)


# --------------------------------------------------------------------------
# 2b. Shortcodes — `[name attr="v"]inner[/name]`, into plain dicts
# --------------------------------------------------------------------------
#
# Classic content from page builders (WPBakery's `[vc_row]`, a theme's
# `[ut_service_column]`) is nothing but shortcodes, and a WXR file carries
# them unexpanded. WordPress only treats *registered* names as shortcodes and
# leaves `[other text]` alone; an export file does not say what was
# registered, so this parser treats a name as a shortcode when it has a
# closing tag somewhere in the same document, is written self-closing, or
# belongs to a page builder or core family it knows about.

#: `[name attrs]`, `[/name]`, `[name attrs /]`, and `[[escaped]]`.
SHORTCODE_TAG = re.compile(
    r"\[(?P<escape>\[?)(?P<closer>/)?(?P<name>[a-zA-Z_][\w-]*)(?![\w-])"
    r"(?P<attrs>[^\]]*?)(?P<void>/)?\](?P<escape_end>\]?)"
)
#: name="v", name='v', name=v, "v", v — as `shortcode_parse_atts()` reads them.
SHORTCODE_ATTR = re.compile(
    r"""([\w-]+)\s*=\s*"([^"]*)"(?:\s|$)|([\w-]+)\s*=\s*'([^']*)'(?:\s|$)"""
    r"""|([\w-]+)\s*=\s*([^\s'"]+)(?:\s|$)|"([^"]*)"(?:\s|$)|'([^']*)'(?:\s|$)|(\S+)(?:\s|$)"""
)
#: Families whose names are shortcodes even when a tag stands alone: core,
#: WPBakery (`vc_`), Visual Composer (`vcv_`), United Themes (`ut_`), CF7.
KNOWN_SHORTCODE_PREFIXES = ("vc_", "vcv_", "ut_")
KNOWN_SHORTCODES = {
    "caption", "wp_caption", "gallery", "playlist", "audio", "video", "embed",
    "contact-form-7", "contact-form",
}
#: Shortcode attributes that name an image, by attachment id or by URL.
IMAGE_ATTRS = ("image", "images", "img", "avatar", "bg_image", "background_image",
               "parallax_image", "thumbnail", "src")
BACKGROUND_URL = re.compile(r"background-image:\s*url\((['\"]?)([^)'\"]+)\1\)")


def parse_shortcode_attrs(text: str) -> tuple:
    """Attributes into a dict and a list of positional (unnamed) values."""
    named: dict = {}
    positional: list = []
    text = re.sub(r"[ ​]+", " ", text or "")
    for m in SHORTCODE_ATTR.finditer(text.strip()):
        if m.group(1):
            named[m.group(1)] = m.group(2)
        elif m.group(3):
            named[m.group(3)] = m.group(4)
        elif m.group(5):
            named[m.group(5)] = m.group(6)
        elif m.group(7) is not None:
            positional.append(m.group(7))
        elif m.group(8) is not None:
            positional.append(m.group(8))
        elif m.group(9):
            positional.append(m.group(9))
    return named, positional


def is_known_shortcode(name: str) -> bool:
    lowered = name.lower()
    return lowered in KNOWN_SHORTCODES or lowered.startswith(KNOWN_SHORTCODE_PREFIXES)


def parse_shortcodes(document: str) -> list:
    """Classic content into a list of text and shortcode nodes.

    A text node is `{"name": None, "text": "..."}`. A shortcode node is
    `{"name": "vc_row", "attrs": {...}, "positional": [...], "content":
    [nodes], "inner": "raw inner string", "self_closing": bool}`.
    `[[escaped]]` comes back as text with one pair of brackets removed, as
    WordPress renders it. An opening tag with no closing tag is self-closing.
    When nothing in the document is a shortcode, the result is one text node.
    """
    document = document or ""
    matches = list(SHORTCODE_TAG.finditer(document))
    closers: dict = {}
    for m in matches:
        if m.group("closer") and not m.group("escape"):
            closers[m.group("name")] = closers.get(m.group("name"), 0) + 1

    def counts_as_shortcode(m) -> bool:
        name = m.group("name")
        return bool(m.group("void")) or closers.get(name, 0) > 0 or is_known_shortcode(name)

    output: list = []
    stack: list = []

    def add_text(text):
        if not text:
            return
        target = stack[-1]["content"] if stack else output
        if target and target[-1]["name"] is None:
            target[-1]["text"] += text
        else:
            target.append({"name": None, "text": text})

    def attach(node):
        (stack[-1]["content"] if stack else output).append(node)

    pos = 0
    skip_until = -1
    for m in matches:
        if m.start() < skip_until:
            continue
        name = m.group("name")
        if m.group("escape"):
            # `[[name]]` or `[[name]…[/name]]`: literal, minus one bracket layer.
            end = m.end()
            if not m.group("escape_end"):
                closer = re.compile(r"\[/" + re.escape(name) + r"\]\]").search(document, end)
                if closer:
                    end = closer.end()
            add_text(document[pos:m.start()] + document[m.start() + 1:end - 1])
            pos = end
            skip_until = end
            continue
        if not counts_as_shortcode(m):
            continue
        add_text(document[pos:m.start()])
        pos = m.end()
        if m.group("closer"):
            if any(node["name"] == name for node in stack):
                while stack:
                    node = stack.pop()
                    node["inner"] = document[node["_start"]:m.start()]
                    del node["_start"]
                    attach(node)
                    if node["name"] == name:
                        break
                    closers[node["name"]] = closers.get(node["name"], 1) - 1
                closers[name] -= 1
            else:
                add_text(m.group(0))   # a closer with nothing open stays text
            continue
        attrs, positional = parse_shortcode_attrs(m.group("attrs"))
        node = {"name": name, "attrs": attrs, "positional": positional, "content": [],
                "inner": "", "self_closing": False, "_start": m.end()}
        if m.group("void") or closers.get(name, 0) <= 0:
            node["self_closing"] = True
            del node["_start"]
            attach(node)
        else:
            stack.append(node)
    add_text(document[pos:])
    while stack:                      # unclosed openers are closed at the end
        node = stack.pop()
        node["inner"] = document[node["_start"]:]
        del node["_start"]
        attach(node)
    return output or [{"name": None, "text": ""}]


def has_shortcodes(nodes: list) -> bool:
    return any(node["name"] is not None for node in nodes)


def decode_raw_html(payload: str):
    """WPBakery stores `[vc_raw_html]` content as base64(rawurlencode(html)).
    Returns the HTML, or None when the payload is not that."""
    compact = re.sub(r"\s+", "", payload or "")
    if not compact:
        return ""
    try:
        raw = base64.b64decode(compact + "=" * (-len(compact) % 4))
        return unquote(raw.decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None


def shortcode_type(name: str) -> str:
    """`vc_row` as `shortcode-vc_row`; the shortcode name is kept verbatim so
    a destination profile can map each page-builder element by name."""
    return f"shortcode-{name}"


def font_container(value: str) -> dict:
    """WPBakery's `tag:h2|font_size:3em|text_align:center` into a dict."""
    out = {}
    for part in (value or "").split("|"):
        key, _, val = part.partition(":")
        if key:
            out[key.strip()] = unquote(val.strip())
    return out


# --------------------------------------------------------------------------
# 3. Items into bundles
# --------------------------------------------------------------------------

#: WordPress's internal post types: never pages of their own.
INTERNAL_TYPES = {
    "attachment", "revision", "nav_menu_item", "custom_css", "customize_changeset",
    "oembed_cache", "user_request", "wp_block", "wp_template", "wp_template_part",
    "wp_global_styles", "wp_navigation", "wp_font_family", "wp_font_face",
}
#: Statuses that are not content: an editor's never-saved draft, and the bin.
SKIPPED_STATUSES = {"auto-draft", "trash"}
#: Blocks whose inner HTML is classic content, shortcodes included: HTML
#: outside any block (None), the Classic block, and the Shortcode block.
CLASSIC_BLOCKS = {None, "core/freeform", "core/shortcode"}
#: Shortcodes whose inner HTML WordPress or the builder runs through
#: `wpautop()` before display; everything else is kept as written.
AUTOP_SHORTCODES = {"vc_column_text", "vc_message", "vc_toggle", "vc_tta_section"}
#: Where WordPress puts term archives by default. WXR does not record a site's
#: custom category or tag base, so these are an assumption (see the docs).
TERM_BASES = {"category": "/category", "post_tag": "/tag"}
UPLOADS = "/wp-content/uploads/"
SIZE_SUFFIX = re.compile(r"-(\d+x\d+|scaled|rotated)(?=\.[A-Za-z0-9]+$)")
IMG_TAG = re.compile(r"<img\b[^>]*>", re.I)
ATTR = re.compile(r'([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*("([^"]*)"|\'([^\']*)\')')
CAPTION = re.compile(r"<figcaption\b[^>]*>(.*?)</figcaption>", re.I | re.S)


def _attrs(tag: str) -> dict:
    return {m.group(1).lower(): html.unescape(m.group(3) if m.group(3) is not None else m.group(4))
            for m in ATTR.finditer(tag)}


def _plain_text(markup: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", markup or "")).strip()


def _wp_date(value: str):
    """'2026-03-14 09:00:00' as ISO 8601; the all-zero date as None."""
    if not value or value.startswith("0000-00-00"):
        return None
    return value.strip().replace(" ", "T")


def humanize(name: str) -> str:
    local = name.split("/")[-1].replace("-", " ").replace("_", " ")
    return local[:1].upper() + local[1:]


def block_type(name: str) -> str:
    """`core/paragraph` as `wp-paragraph`; `jetpack/markdown` as `wp-jetpack/markdown`."""
    namespace, _, local = name.partition("/")
    return f"wp-{local}" if namespace == "core" else f"wp-{name}"


class _WordPressBundleBuilder:
    """Builds one item's component list, collecting its asset bytes."""

    def __init__(self, exporter: "WordPressToToadshade"):
        self.exporter = exporter
        self.count = 0
        self.assets: dict = {}
        self._by_source: dict = {}

    def next_id(self) -> str:
        self.count += 1
        return f"s{self.count}"

    # -- the post's own fields --------------------------------------------

    def entry(self, item: dict) -> dict:
        props: dict = {"title": item.get("title") or ""}
        if (item.get("excerpt") or "").strip():
            props["excerpt"] = item["excerpt"].strip()

        terms: dict = {}
        for term in item.get("categories", []):
            label = term["name"] or term["nicename"]
            url = self.exporter.term_url(term["domain"], term["nicename"])
            key = {"category": "categories", "post_tag": "tags"}.get(term["domain"], term["domain"])
            terms.setdefault(key, []).append(f"{label} → {url}" if url else label)
        props.update(terms)

        thumbnail = (item.get("postmeta") or {}).get("_thumbnail_id")
        if thumbnail:
            attachment = self.exporter.index()["attachments"].get(_int(thumbnail))
            path = self.exporter.local_path_for_attachment(attachment) if attachment else None
            asset = self.asset(path)
            if asset:
                props["featured_image"] = {
                    "$asset": asset,
                    "alt": attachment.get("alt") or attachment.get("title") or "",
                }
            else:
                props["featured_image_url"] = (attachment or {}).get("url") or f"attachment:{thumbnail}"
                self.exporter.gaps.add("unresolved-asset", "featured_image",
                                       note="attachment file not found under --uploads-dir; written as featured_image_url")
        return {"id": self.next_id(), "type": slugify(item.get("post_type") or "post", "post"),
                "props": props}

    # -- content ----------------------------------------------------------

    def content(self, item: dict) -> list:
        blocks = parse_blocks(item.get("content") or "")
        components = []
        for block in blocks:
            if block["name"] in CLASSIC_BLOCKS:
                components.extend(self.classic(block["inner_html"]))
                continue
            component = self.block(block)
            if component is not None:
                components.append(component)
        return components

    # -- classic content and shortcodes -----------------------------------

    def classic(self, markup: str) -> list:
        """HTML outside any block: one `text` component, unless it holds
        shortcodes, in which case one component per shortcode or text run."""
        if not (markup or "").strip():
            return []
        nodes = parse_shortcodes(markup)
        if not has_shortcodes(nodes):
            return [self.text(autop(markup))]
        return self.nodes(nodes)

    def nodes(self, nodes: list) -> list:
        components = []
        for node in nodes:
            if node["name"] is None:
                # A run of `&nbsp;` or whitespace between shortcodes is not content.
                if _plain_text(node["text"]) or IMG_TAG.search(node["text"]):
                    components.append(self.text(autop(node["text"])))
            else:
                component = self.shortcode(node)
                if component is not None:
                    components.append(component)
        return components

    def shortcode(self, node: dict):
        name = node["name"]
        if name == "vc_raw_html":
            decoded = decode_raw_html(node["inner"])
            if decoded is not None:
                extra = {k: v for k, v in node["attrs"].items() if v}
                return self.text(decoded, label="Raw HTML (vc_raw_html)", extra=extra)

        component = {"id": self.next_id(), "type": shortcode_type(name),
                     "label": humanize(name)}
        props: dict = dict(node["attrs"])
        if node["positional"]:
            props["args"] = node["positional"]
        slots: dict = {}
        images: list = []

        # Images named by attachment id or URL, in any attribute.
        for key in list(props):
            if key in IMAGE_ATTRS and isinstance(props[key], str) and props[key].strip():
                resolved = self.image_attr(props[key])
                if resolved is not None:
                    props[key] = resolved
        # A row or column background in WPBakery's inline `css=` attribute.
        if isinstance(props.get("css"), str):
            for _, url in BACKGROUND_URL.findall(props["css"]):
                asset = self.asset(self.exporter.local_path_for_url(url))
                if asset:
                    props["background_image"] = {"$asset": asset, "alt": ""}
                else:
                    props["background_image_url"] = url.split("?")[0]
                    self.exporter.gaps.add("unresolved-asset", "background_image",
                                           note="file not found under --uploads-dir; written as background_image_url")
                break
        if name in ("caption", "wp_caption") and isinstance(props.get("id"), str):
            resolved = self.image_attr(props["id"])     # `id="attachment_4440"`
            if resolved is not None:
                props["image"] = resolved
        if name == "vc_custom_heading":
            props["heading"] = html.unescape(props.pop("text", ""))
            container = font_container(props.get("font_container", ""))
            if re.fullmatch(r"h[1-6]", container.get("tag", "")):
                props["level"] = int(container["tag"][1])

        if node["content"] and has_shortcodes(node["content"]):
            children = self.nodes(node["content"])
            if children:
                slots["content"] = children
        elif node["inner"].strip():
            inner_html = autop(node["inner"]) if name in AUTOP_SHORTCODES else node["inner"].strip()
            markdown = html_to_markdown(
                inner_html, image=lambda src, alt: self.inline_image(src, alt, images))
            if markdown.strip():
                props["body"] = markdown
                props["body_html"] = inner_html
        if images:
            slots["images"] = images

        component["props"] = props
        if slots:
            component["slots"] = slots
        return component

    def image_attr(self, value: str):
        """An attribute holding `3843`, `3843,3844`, `attachment_3843` or an
        upload URL: an asset reference (or a list of them) when the file is
        local, else None to leave the attribute as it was."""
        value = value.strip()
        ids = re.fullmatch(r"(?:attachment_)?(\d+(?:\s*,\s*\d+)*)", value)
        refs = []
        if ids:
            for attachment_id in re.split(r"\s*,\s*", ids.group(1)):
                attachment = self.exporter.index()["attachments"].get(int(attachment_id))
                asset = self.asset(self.exporter.local_path_for_attachment(attachment))
                if asset:
                    refs.append({"$asset": asset,
                                 "alt": (attachment or {}).get("alt") or (attachment or {}).get("title") or ""})
        elif UPLOADS in value:
            attachment = self.exporter.index()["attachments_by_url"].get(SIZE_SUFFIX.sub("", value.split("?")[0]))
            path = self.exporter.local_path_for_attachment(attachment) or self.exporter.local_path_for_url(value)
            asset = self.asset(path)
            if asset:
                refs.append({"$asset": asset, "alt": (attachment or {}).get("alt", "")})
        if not refs:
            return None
        return refs[0] if len(refs) == 1 and "," not in value else refs

    def block(self, block: dict, depth: int = 0):
        if block["name"] is None:
            if not block["inner_html"].strip():
                return None     # the whitespace between blocks
            return self.text(autop(block["inner_html"]))

        name = block["name"]
        component = {"id": self.next_id(), "type": block_type(name), "label": humanize(name)}
        props = dict(block["attrs"])
        slots: dict = {}
        inner_html = "".join(part for part in block["inner_content"] if part is not None).strip()

        if name == "core/image":
            self.image_block(props, inner_html)
        elif inner_html:
            images: list = []
            markdown = html_to_markdown(
                inner_html, image=lambda src, alt: self.inline_image(src, alt, images))
            if markdown.strip():
                props["body"] = markdown
                props["body_html"] = inner_html
            if images:
                slots["images"] = images

        inner = block["inner_blocks"]
        if name == "core/block" and props.get("ref") and depth < 10:
            # A reusable block: its content lives in a wp_block item.
            inner = parse_blocks(self.exporter.index()["reusable"].get(_int(props["ref"]), ""))
        children = [c for c in (self.block(b, depth + 1) for b in inner) if c is not None]
        if children:
            slots["inner_blocks"] = children

        component["props"] = props
        if slots:
            component["slots"] = slots
        return component

    def text(self, body_html: str, label: str = "Classic content", extra: dict | None = None) -> dict:
        component = {"id": self.next_id(), "type": "text", "label": label}
        images: list = []
        component["props"] = {
            "body": html_to_markdown(body_html, image=lambda src, alt: self.inline_image(src, alt, images)),
            "body_html": body_html,
            **(extra or {}),
        }
        if images:
            component["slots"] = {"images": images}
        return component

    def image_block(self, props: dict, inner_html: str) -> None:
        img = _attrs((IMG_TAG.search(inner_html) or [""])[0]) if IMG_TAG.search(inner_html) else {}
        caption = _plain_text((CAPTION.search(inner_html) or [None, ""])[1]) if CAPTION.search(inner_html) else ""
        attachment_id = props.get("id")
        if not attachment_id:
            match = re.search(r"\bwp-image-(\d+)\b", img.get("class", ""))
            attachment_id = int(match.group(1)) if match else None
        attachment = self.exporter.index()["attachments"].get(_int(attachment_id)) if attachment_id else None

        path = self.exporter.local_path_for_attachment(attachment) if attachment else None
        if path is None and img.get("src"):
            path = self.exporter.local_path_for_url(img["src"])
        alt = img.get("alt") or (attachment or {}).get("alt") or ""
        asset = self.asset(path)
        if asset:
            ref = {"$asset": asset, "alt": alt}
            if caption:
                ref["title"] = caption
            props["image"] = ref
        else:
            props["image_url"] = img.get("src") or (attachment or {}).get("url") or f"attachment:{attachment_id}"
            self.exporter.gaps.add("unresolved-asset", "image",
                                   note="file not found under --uploads-dir; written as image_url")
            if alt:
                props["alt"] = alt
            if caption:
                props["caption"] = caption

    def inline_image(self, src: str, alt: str, sink: list) -> str:
        """An <img> in block or classic HTML: copied in when it is an upload."""
        attachment = self.exporter.index()["attachments_by_url"].get(SIZE_SUFFIX.sub("", src.split("?")[0]))
        path = self.exporter.local_path_for_attachment(attachment) if attachment else None
        asset = self.asset(path or self.exporter.local_path_for_url(src))
        if not asset:
            return src
        sink.append({"id": self.next_id(), "type": "image",
                     "props": {"image": {"$asset": asset, "alt": alt or (attachment or {}).get("alt", "")}}})
        return asset

    def asset(self, path):
        """Read a file into the bundle once, under a unique `assets/` name."""
        if path is None:
            return None
        key = str(path)
        if key not in self._by_source:
            stem = slugify(path.stem, fallback="file")
            suffix = re.sub(r"[^a-z0-9.]", "", path.suffix.lower())
            candidate, n = f"assets/{stem}{suffix}", 2
            while candidate in self.assets:
                candidate = f"assets/{stem}-{n}{suffix}"
                n += 1
            self.assets[candidate] = path.read_bytes()
            self._by_source[key] = candidate
        return self._by_source[key]


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


class WordPressToToadshade(Exporter):
    """One post, page, or custom post type item, one bundle, filed by post
    type (or by permalink with `--layout url`)."""

    name = "wordpress-to-toadshade"
    system = "wordpress"

    def __init__(self, source, root, uploads_dir=None, post_types=None,
                 sections=None, stop_after=None, front_page=None, ids=None, skip_postmeta=None,
                 layout="type"):
        super().__init__(source, root, layout)
        #: Comments the WXR carries that this exporter does not read.
        self.comments_seen = 0
        #: Postmeta key prefixes left out of `meta.postmeta`, for a theme or
        #: plugin that wrote dozens of settings keys per page (`ut_`, `_wpb_`).
        self.skip_postmeta = tuple(p for p in (skip_postmeta or []) if p)
        self.wxr = source if isinstance(source, WxrFile) else WxrFile(source)
        self.uploads_dir = Path(uploads_dir) if uploads_dir else None
        self.post_types = set(post_types) if post_types else None
        #: Only these post IDs, for a hand-picked sample. None means all.
        self.ids = {int(i) for i in ids} if ids else None
        self.sections = dict(sections or {})
        self.stop_after = stop_after
        #: The `page_on_front` option, which WXR does not carry: that item's
        #: alias becomes `/` and its bundle is filed at `home/`.
        self.front_page = int(front_page) if front_page else None
        self._index = None

    # -- fetch ------------------------------------------------------------

    def wanted(self, item: dict) -> bool:
        post_type = item.get("post_type") or ""
        if post_type in INTERNAL_TYPES or item.get("status") in SKIPPED_STATUSES:
            return False
        if self.ids is not None and item.get("post_id") not in self.ids:
            return False
        return not self.post_types or post_type in self.post_types

    def fetch(self) -> Iterator[dict]:
        count = 0
        for item in self.wxr.items():
            if not self.wanted(item):
                continue
            if self.stop_after and count >= self.stop_after:
                return
            count += 1
            yield item

    def index(self) -> dict:
        """One pass over the file for what pages refer to: attachments,
        reusable blocks, and every item's permalink and parent."""
        if self._index is None:
            index = {"attachments": {}, "attachments_by_url": {}, "reusable": {}, "items": {}}
            for item in self.wxr.items():
                post_id, post_type = item.get("post_id"), item.get("post_type")
                meta = item.get("postmeta") or {}
                if post_type == "attachment":
                    attachment = {
                        "id": post_id, "url": item.get("attachment_url") or item.get("guid") or "",
                        "file": meta.get("_wp_attached_file") or "",
                        "alt": meta.get("_wp_attachment_image_alt") or "",
                        "title": item.get("title") or "",
                    }
                    index["attachments"][post_id] = attachment
                    if attachment["url"]:
                        index["attachments_by_url"][SIZE_SUFFIX.sub("", attachment["url"])] = attachment
                elif post_type == "wp_block":
                    index["reusable"][post_id] = item.get("content") or ""
                index["items"][post_id] = {
                    "post_type": post_type, "link": item.get("link") or "",
                    "post_name": item.get("post_name") or "", "post_parent": item.get("post_parent") or 0,
                    "wanted": self.wanted(item),
                }
            self._index = index
        return self._index

    # -- write ------------------------------------------------------------

    def to_bundle(self, item: dict) -> BundleDraft | None:
        builder = _WordPressBundleBuilder(self)
        components = [builder.entry(item)] + builder.content(item)

        alias = self.alias_for(item)
        post_type = item.get("post_type") or "post"
        bundle_type = type_slug(post_type, "post")
        directory, slug = self.place(unquote(alias), "", post_type, type=bundle_type)
        parent, order = self.hierarchy(item)
        self.comments_seen += int(item.get("comment_count") or 0)

        site = self.wxr.site
        author = site["authors"].get(item.get("creator") or "", {})
        postmeta = {k: v for k, v in (item.get("postmeta") or {}).items()
                    if not k.startswith("_") and not k.startswith(self.skip_postmeta)}
        meta = {
            "source": f"wordpress:{item.get('post_id')}",
            "generator": f"{self.name} {__version__}",
            "site": site.get("base_blog_url") or site.get("base_site_url") or site.get("link"),
            "post_id": item.get("post_id"),
            "post_type": post_type,
            "status": item.get("status"),
            "author": item.get("creator"),
            "author_name": author.get("display_name"),
            "date": _wp_date(item.get("post_date_gmt")) and _wp_date(item["post_date_gmt"]) + "+00:00"
                    or _wp_date(item.get("post_date")),
            "modified": _wp_date(item.get("post_modified_gmt")) and _wp_date(item["post_modified_gmt"]) + "+00:00"
                        or _wp_date(item.get("post_modified")),
            "guid": item.get("guid"),
            "link": item.get("link"),
            "post_name": item.get("post_name") or None,
            "post_parent": item.get("post_parent") or None,
            "menu_order": item.get("menu_order") or None,
            "comment_status": item.get("comment_status"),
            "ping_status": item.get("ping_status"),
            "sticky": bool(item.get("is_sticky")) or None,
            "password": item.get("post_password") or None,
            "comment_count": item.get("comment_count") or None,
            "postmeta": postmeta or None,
        }
        meta = {k: v for k, v in meta.items() if v not in (None, "")}

        draft = BundleDraft(
            slug=slug,
            title=item.get("title") or f"{post_type} {item.get('post_id')}",
            alias=alias,
            type=bundle_type,
            components=components,
            assets=builder.assets,
            meta=meta,
            directory=directory,
            parent=parent,
            order=order,
        )
        draft.markdown = drupal_markdown(draft)
        return draft

    def hierarchy(self, item: dict) -> tuple:
        """(`parent`, `order`): the parent item's alias when `post_parent`
        names an item this export has, and `menu_order` for a hierarchical
        type. WordPress stores `menu_order` for every item but only pages (and
        items with a parent or a non-zero value) mean anything by it."""
        items = self.index()["items"]
        parent = None
        parent_id = item.get("post_parent") or 0
        if parent_id and parent_id in items and items[parent_id]["wanted"]:
            parent = self.alias_for({**items[parent_id], "post_id": parent_id})
        menu_order = item.get("menu_order")
        order = None
        if menu_order not in (None, "") and (
                item.get("post_type") == "page" or parent is not None or int(menu_order) != 0):
            order = int(menu_order)
        return parent, order

    def alias_for(self, item: dict) -> str:
        """The permalink's path, relative to the blog's own base path.

        A draft or a site with plain permalinks has `?p=22` for a link; then
        the path is built from `post_name` and its parent pages, or failing
        that `/{post_type}/{id}`.
        """
        if self.front_page and item.get("post_id") == self.front_page:
            return "/"
        link = urlparse(item.get("link") or "")
        path = link.path
        site = self.wxr.site
        base = urlparse(site.get("base_blog_url") or site.get("base_site_url") or "").path.rstrip("/")
        if base and (path == base or path.startswith(base + "/")):
            path = path[len(base):]
        path = path.strip("/")
        if path:
            return "/" + path.replace(" ", "%20")
        if not link.query:
            return "/"
        # Plain permalink: rebuild `/parent/child` from post names, but only if
        # every page in the chain has a name (drafts often do not).
        items = self.index()["items"]
        names, current, seen = [], item, set()
        while current is not None:
            if not current.get("post_name") or current.get("post_id") in seen:
                names = []
                break
            seen.add(current.get("post_id"))
            names.insert(0, current["post_name"])
            parent_id = current.get("post_parent") or 0
            current = {**items[parent_id], "post_id": parent_id} if parent_id in items else None
        if names:
            return "/" + "/".join(names)
        return f"/{slugify(item.get('post_type') or 'post', 'post')}/{item.get('post_id')}"

    def placement_paths(self) -> list:
        items = self.index()["items"]
        wanted = [{"post_id": i, **summary} for i, summary in items.items() if summary["wanted"]]
        aliases = [unquote(self.alias_for(summary)) for summary in wanted]
        return aliases + [f"/{slugify(s['post_type'] or 'post', 'post')}/0" for s in wanted]

    # -- the tree: manifest ----------------------------------------------

    def source_info(self) -> dict:
        site = self.wxr.site
        return {
            "version": site.get("generator") or None,
            "name": site.get("title") or None,
            "url": site.get("base_blog_url") or site.get("base_site_url") or site.get("link") or None,
        }

    def snapshot_info(self) -> dict:
        info = super().snapshot_info()
        exported = self.wxr.site.get("pubDate")
        if exported:
            info["description"] = f"WXR export dated {exported}" + (
                f"; {info['description']}" if info.get("description") else "")
        return info

    def flags(self) -> dict:
        return {
            "post_types": sorted(self.post_types) if self.post_types else None,
            "sections": self.sections or None,
            "ids": sorted(self.ids) if self.ids else None,
            "front_page": self.front_page,
            "skip_postmeta": list(self.skip_postmeta) or None,
            "uploads_dir": self.uploads_dir is not None,
            "stop_after": self.stop_after,
        }

    def finish(self) -> dict:
        counts: dict = {}
        for summary in self.index()["items"].values():
            if summary["post_type"] in INTERNAL_TYPES:
                counts[summary["post_type"]] = counts.get(summary["post_type"], 0) + 1
        for post_type, count in sorted(counts.items()):
            note = "WordPress internal type; not a page"
            if post_type == "attachment":
                note = "read for file lookups; attachments become assets of the pages that use them"
            self.gaps.add("entity-type-skipped", post_type, count=count, note=note)
        if self.comments_seen:
            self.gaps.add("not-exported", "comment", count=self.comments_seen,
                          note="wp:comment elements are not read; counts are in meta.comment_count")
        return super().finish()

    def term_url(self, taxonomy: str, slug: str):
        """Default WordPress archive URL for a category or tag, else None."""
        base = TERM_BASES.get(taxonomy)
        if not base or not slug:
            return None
        parts, seen = [slug], {slug}
        if taxonomy == "category":
            parent = (self.wxr.site["categories"].get(slug) or {}).get("parent")
            while parent and parent not in seen:
                seen.add(parent)
                parts.insert(0, parent)
                parent = (self.wxr.site["categories"].get(parent) or {}).get("parent")
        return base + "/" + "/".join(parts)

    # -- files ------------------------------------------------------------

    def local_path_for_attachment(self, attachment):
        if not attachment:
            return None
        if attachment.get("file"):
            found = _inside(self.uploads_dir, attachment["file"])
            if found:
                return found
        return self.local_path_for_url(attachment.get("url") or "")

    def local_path_for_url(self, src: str):
        """`…/wp-content/uploads/2026/03/x-1024x768.png` to the file on disk,
        falling back to the original when the resized copy is not there."""
        path = unquote(urlparse(src or "").path)
        at = path.find(UPLOADS)
        if at < 0 or self.uploads_dir is None:
            return None
        relative = path[at + len(UPLOADS):]
        return _inside(self.uploads_dir, relative) or _inside(self.uploads_dir, SIZE_SUFFIX.sub("", relative))


# --------------------------------------------------------------------------
# 4. Command line
# --------------------------------------------------------------------------


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="wordpress-to-toadshade",
        description="Export a WordPress WXR file (Tools → Export) to Toadshade page bundles.",
    )
    parser.add_argument("root", metavar="ROOT",
                        help="the tree root: bundles go under ROOT/content/, the manifest at ROOT/toadshade.json")
    parser.add_argument("wxr_file", help="the WordPress export (.xml)")
    add_layout_argument(parser)
    parser.add_argument("--uploads-dir", help="the site's wp-content/uploads directory")
    parser.add_argument("--sections",
                        help="post_type=folder pairs for items whose permalink has no hierarchy, "
                             "e.g. post=blog")
    parser.add_argument("--post-types", help="comma-separated post types to include (default: all "
                                             "except WordPress's internal types)")
    parser.add_argument("--stop-after", type=int, help="stop after this many items")
    parser.add_argument("--ids", metavar="ID,ID,...",
                        help="export only these post IDs (a hand-picked sample)")
    parser.add_argument("--front-page", type=int, metavar="ID",
                        help="post ID of the static front page (the page_on_front option, which "
                             "WXR does not record); its alias becomes / and it is filed at home/")
    parser.add_argument("--skip-postmeta", metavar="PREFIX,PREFIX,...",
                        help="leave postmeta keys with these prefixes out of meta.postmeta, "
                             "e.g. ut_,slide_template for a theme's per-page settings")
    parser.add_argument("--no-render", action="store_true",
                        help="skip writing the {slug}.html previews")
    args = parser.parse_args(argv)

    if not Path(args.wxr_file).is_file():
        parser.error(f"{args.wxr_file} is not a file")

    exporter = WordPressToToadshade(
        source=args.wxr_file,
        root=args.root,
        layout=args.layout,
        uploads_dir=args.uploads_dir,
        post_types=[t.strip() for t in args.post_types.split(",") if t.strip()] if args.post_types else None,
        sections=dict(
            pair.strip().split("=", 1) for pair in (args.sections or "").split(",") if "=" in pair
        ),
        stop_after=args.stop_after,
        front_page=args.front_page,
        ids=[i.strip() for i in args.ids.split(",") if i.strip()] if args.ids else None,
        skip_postmeta=[p.strip() for p in (args.skip_postmeta or "").split(",") if p.strip()],
    )
    exporter.command = command_line(parser.prog, argv)

    count = 0
    for path in exporter.export(render=not args.no_render):
        print(path)
        count += 1

    print(f"\n{count} bundle(s) written to {exporter.content_root}; "
          f"manifest at {exporter.root / 'toadshade.json'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
