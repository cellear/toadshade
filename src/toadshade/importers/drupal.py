"""drupal-to-toadshade — Drupal 10/11 entities into page bundles.

The reverse of Drupal-Canvas-Page-Migrate: read a Drupal site's database and
write one bundle per node, taxonomy term, and user, filed by path alias.

It reads the database directly rather than going through JSON:API, so the site
does not have to be running — a restored backup is enough. The split follows
`base.py` exactly:

    DrupalDatabase    knows Drupal's SQL storage: the serialized `config`
                      table, `{entity}_field_data`, `{entity}__{field}`,
                      `path_alias`, `file_managed`. Yields plain dicts and has
                      never heard of Toadshade.
    DrupalToToadshade turns one of those dicts into a BundleDraft.

Scope, deliberately: the default revision in the default language. Paragraphs
and media are embedded in the entity that references them rather than
exported as pages of their own. Every field is kept, user fields included —
filtering personal data is a separate decision, not this tool's.

    drupal-to-toadshade content/ --db mysql://drupal@localhost/drupal \\
        --files-dir /var/www/site/web/sites/default/files

MySQL/MariaDB needs `pip install "toadshade[drupal]"`. A `sqlite:///site.db`
URL works with the standard library alone, which is how the tests run.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import decimal
import hashlib
import os
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable, Iterator
from urllib.parse import unquote, urlparse

from .. import __version__
from .base import (
    BundleDraft, Exporter, add_layout_argument, command_line, markdown_for, slugify, type_slug,
)

# --------------------------------------------------------------------------
# 1. PHP's serialize() format, which is how Drupal stores configuration
# --------------------------------------------------------------------------


def php_unserialize(data):
    """Decode a PHP-serialized value. Arrays with keys 0..n-1 become lists.

    Covers what Drupal's `config` table actually contains — strings, ints,
    floats, booleans, null, arrays, and the occasional plain object (read as a
    dict). String lengths are byte counts, so the input is handled as bytes.
    """
    if isinstance(data, memoryview):
        data = bytes(data)
    if isinstance(data, str):
        data = data.encode("utf-8")
    value, _end = _unserialize(data, 0)
    return value


def _read_until(data: bytes, pos: int, stop: bytes):
    end = data.index(stop, pos)
    return data[pos:end].decode("ascii"), end + len(stop)


def _unserialize(data: bytes, pos: int):
    kind = data[pos:pos + 1]
    if kind == b"N":
        return None, pos + 2
    if kind in (b"i", b"b", b"d"):
        raw, pos = _read_until(data, pos + 2, b";")
        if kind == b"i":
            return int(raw), pos
        if kind == b"b":
            return raw == "1", pos
        return float(raw), pos
    if kind == b"s":
        length, pos = _read_until(data, pos + 2, b":")
        start = pos + 1                       # opening quote
        end = start + int(length)
        return data[start:end].decode("utf-8", errors="replace"), end + 2
    if kind == b"a":
        count, pos = _read_until(data, pos + 2, b":")
        return _read_items(data, pos + 1, int(count))
    if kind == b"O":
        length, pos = _read_until(data, pos + 2, b":")
        pos += 1 + int(length) + 2            # "ClassName":
        count, pos = _read_until(data, pos, b":")
        return _read_items(data, pos + 1, int(count))
    raise ValueError(f"unsupported PHP serialize token {kind!r} at byte {pos}")


def _read_items(data: bytes, pos: int, count: int):
    items = {}
    for _ in range(count):
        key, pos = _unserialize(data, pos)
        items[key], pos = _unserialize(data, pos)
    if list(items) == list(range(count)):
        return list(items.values()), pos + 1  # closing brace
    return items, pos + 1


# --------------------------------------------------------------------------
# 2. Formatted text: HTML into Markdown
# --------------------------------------------------------------------------

HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
BLOCKS = {
    "p", "div", "section", "article", "header", "footer", "aside", "main",
    "nav", "figure", "figcaption", "table", "tr", "dl", "dt", "dd", "address",
}
INLINE = {"strong": "**", "b": "**", "em": "*", "i": "*", "code": "`", "s": "~~", "del": "~~"}
SKIP = {"script", "style"}
_BR = "\x00"


class _MarkdownWriter(HTMLParser):
    """Collect Markdown blocks from HTML. Forgiving: never raises on bad markup.

    Keeps what a reviewer needs to read the copy — paragraphs, headings,
    links, emphasis, lists, quotes, images. Tables and embeds fall through as
    plain text; the untouched HTML is kept alongside for anything lost here.
    """

    def __init__(self, image=None, embed=None):
        super().__init__(convert_charrefs=True)
        self.image = image          # callback(src, alt) -> src to write
        self.embed = embed          # callback(src, title) -> Markdown for an <iframe>, or None
        self.blocks: list = []      # (markdown, is_list_item)
        self.parts: list = []
        self.prefix = ""
        self.lists: list = []       # [tag, items so far]
        self.links: list = []       # (index into parts, href)
        self.quote = 0
        self.pre = False
        self.skip = 0

    def flush(self):
        text = "".join(self.parts)
        self.parts = []
        text = re.sub(r"[ \t\r\n\f\xa0]+", " ", text).replace(_BR, "\n")
        text = "\n".join(line.strip() for line in text.split("\n")).strip()
        if not text:
            return
        prefix, self.prefix = self.prefix, ""
        text = prefix + text
        if self.quote:
            text = "\n".join("> " * self.quote + line for line in text.split("\n"))
        self.blocks.append((text, bool(prefix) and bool(self.lists)))

    def handle_starttag(self, tag, attrs):
        if tag in SKIP:
            self.skip += 1
        if self.skip:
            return
        attrs = dict(attrs)
        if tag in HEADINGS:
            self.flush()
            self.prefix = "#" * int(tag[1]) + " "
        elif tag in ("ul", "ol"):
            self.flush()
            self.lists.append([tag, 0])
        elif tag == "li":
            self.flush()
            if not self.lists:
                self.lists.append(["ul", 0])
            self.lists[-1][1] += 1
            kind, n = self.lists[-1]
            indent = "  " * (len(self.lists) - 1)
            self.prefix = indent + (f"{n}. " if kind == "ol" else "- ")
        elif tag == "blockquote":
            self.flush()
            self.quote += 1
        elif tag == "pre":
            self.flush()
            self.pre = True
        elif tag == "br":
            self.parts.append("\n" if self.pre else _BR)
        elif tag == "hr":
            self.flush()
            self.blocks.append(("---", False))
        elif tag == "a":
            self.links.append((len(self.parts), attrs.get("href")))
        elif tag == "img":
            src, alt = attrs.get("src") or "", attrs.get("alt") or ""
            if src and self.image:
                src = self.image(src, alt)
            if src:
                self.parts.append(f"![{alt}]({src})")
        elif tag == "iframe":
            # An embed (a video player, a map) has no text of its own. The
            # caller decides what stands in for it; by default it vanishes.
            src = attrs.get("src") or ""
            text = self.embed(src, attrs.get("title") or "") if src and self.embed else None
            if text:
                self.parts.append(text)
        elif tag in INLINE and not self.pre:
            self.parts.append(INLINE[tag])
        elif tag in BLOCKS:
            self.flush()

    def handle_endtag(self, tag):
        if tag in SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag in HEADINGS or tag == "li":
            self.flush()
            self.prefix = ""
        elif tag in ("ul", "ol"):
            self.flush()
            if self.lists:
                self.lists.pop()
        elif tag == "blockquote":
            self.flush()
            self.quote = max(0, self.quote - 1)
        elif tag == "pre":
            self.end_pre()
        elif tag == "a":
            if self.links:
                start, href = self.links.pop()
                if href and start <= len(self.parts):
                    self.parts.insert(start, "[")
                    self.parts.append(f"]({href})")
        elif tag in INLINE and not self.pre:
            self.parts.append(INLINE[tag])
        elif tag in BLOCKS:
            self.flush()

    def end_pre(self):
        text = "".join(self.parts).strip("\n")
        self.parts = []
        self.pre = False
        if text.strip():
            self.blocks.append((f"```\n{text}\n```", False))

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)

    def close(self):
        super().close()
        if self.pre:
            self.end_pre()
        self.flush()


def html_to_markdown(html: str, image=None, embed=None) -> str:
    """HTML in, Markdown out. Consecutive list items are kept on adjacent lines.

    `image(src, alt)` is called for every <img> and returns the src to write,
    which is how an inline image gets repointed at its copy in `assets/`.
    `embed(src, title)` is called for every <iframe> and returns the Markdown
    that stands in for it (a link, say), or None to drop it.
    """
    writer = _MarkdownWriter(image, embed)
    try:
        writer.feed(html or "")
        writer.close()
    except Exception:
        pass  # a body that defeats the parser still yields what came before
    out = []
    for i, (text, item) in enumerate(writer.blocks):
        if i:
            out.append("\n" if item and writer.blocks[i - 1][1] else "\n\n")
        out.append(text)
    return "".join(out)


# --------------------------------------------------------------------------
# 2b. Text format filters that change what the stored text *means*
# --------------------------------------------------------------------------
#
# A Drupal text format is a list of filters applied at render time. Most only
# restrict or decorate HTML, but three turn non-HTML into HTML, and a body
# stored under such a format is not HTML until they have run: `plain_text`
# keeps "two newlines" as its paragraph break, and a `<b>` typed into it is
# literal text. Those three are reimplemented here, in Drupal's order, so
# that `body_html` is what the site shows and `body` keeps its paragraphs.
# Everything else (allowed tags, captions, alignment) is left to the HTML.

BLOCK_START = re.compile(
    r"^\s*<(p|div|section|article|blockquote|pre|table|ul|ol|dl|h[1-6]|hr|figure|iframe)\b", re.I
)
URL = re.compile(r"(?<![\w\"'=/])((?:https?://|www\.)[^\s<>\"']+)")
URL_TRAILING = ".,;:!?)]}'\""
TAG_SPLIT = re.compile(r"(<[^>]*>)")


def html_escape(text: str) -> str:
    """Drupal's `filter_html_escape`: tags typed into plain text stay visible."""
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#039;"))


def autop(text: str) -> str:
    """Drupal's `filter_autop`, the short version: blank lines separate
    paragraphs, single newlines become <br>, chunks that already start with a
    block element are left alone."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return ""
    out = []
    for chunk in re.split(r"\n{2,}", text):
        chunk = chunk.strip()
        if not chunk:
            continue
        if BLOCK_START.match(chunk):
            out.append(chunk)
        else:
            out.append("<p>" + chunk.replace("\n", "<br>\n") + "</p>")
    return "\n".join(out)


def linkify(html: str) -> str:
    """Drupal's `filter_url`, the short version: bare http(s):// and www.
    addresses in text become links. Text already inside <a> is left alone, and
    nothing inside a tag is touched."""
    out, in_link = [], 0
    for token in TAG_SPLIT.split(html or ""):
        if token.startswith("<"):
            lowered = token.lower()
            if lowered.startswith("<a ") or lowered == "<a>":
                in_link += 1
            elif lowered.startswith("</a"):
                in_link = max(0, in_link - 1)
            out.append(token)
        elif in_link or not token:
            out.append(token)
        else:
            out.append(URL.sub(_link_match, token))
    return "".join(out)


def _link_match(match) -> str:
    url = match.group(1)
    trailing = ""
    while url and url[-1] in URL_TRAILING:
        trailing, url = url[-1] + trailing, url[:-1]
    href = url if url.lower().startswith("http") else f"http://{url}"
    return f'<a href="{href}">{url}</a>{trailing}'


#: Filter ids that turn stored text into HTML, in the order Drupal runs them.
TEXT_TO_HTML_FILTERS = (
    ("filter_html_escape", html_escape),
    ("filter_url", linkify),
    ("filter_autop", autop),
)


def render_text_format(text: str, enabled_filters) -> str:
    """Apply the text-to-HTML filters a format enables. A format with none of
    them (basic_html, full_html) returns the text unchanged."""
    enabled = set(enabled_filters or ())
    for filter_id, function in TEXT_TO_HTML_FILTERS:
        if filter_id in enabled:
            text = function(text)
    return text


VIDEO_HOST = re.compile(r"(^|\.)(youtube(-nocookie)?\.com|youtu\.be|vimeo\.com)$", re.I)


def is_video_url(url: str) -> bool:
    host = (urlparse(url or "").hostname or "").lower()
    return bool(VIDEO_HOST.search(host))


# --------------------------------------------------------------------------
# 3. Reading Drupal's database — the fetch layer, free of Toadshade
# --------------------------------------------------------------------------

#: Where each content entity type keeps its rows. Adding a fielded entity type
#: is one entry here. `path` is None for types that never have their own URL.
#: `meta` lists base columns that describe the entity rather than being its
#: content (author, promotion, account settings): kept, but in the bundle's
#: meta instead of on the page. `files` lists multi-column base fields that
#: point at a managed file, like a media item's thumbnail.
ENTITY_TYPES = {
    "node": {
        "base": "node", "data": "node_field_data", "id": "nid", "revision": "vid",
        "bundle": "type", "label": "title", "path": "/node/{id}",
        "references": {"uid": "user"}, "meta": ("uid", "promote", "sticky"),
    },
    "taxonomy_term": {
        "base": "taxonomy_term_data", "data": "taxonomy_term_field_data", "id": "tid",
        "revision": "revision_id", "bundle": "vid", "label": "name",
        "path": "/taxonomy/term/{id}", "meta": ("weight",),
        "multi": {"parent": ("entity_reference", "taxonomy_term")},
    },
    "user": {
        "base": "users", "data": "users_field_data", "id": "uid", "revision": None,
        "bundle": None, "label": "name", "path": "/user/{id}",
        "meta": ("mail", "init", "pass", "timezone", "access", "login",
                 "preferred_langcode", "preferred_admin_langcode"),
        "multi": {"roles": ("entity_reference", "user_role")},
    },
    "media": {
        "base": "media", "data": "media_field_data", "id": "mid", "revision": "vid",
        "bundle": "bundle", "label": "name", "path": "/media/{id}",
        "references": {"uid": "user"}, "meta": ("uid",), "files": ("thumbnail",),
    },
    "paragraph": {
        "base": "paragraphs_item", "data": "paragraphs_item_field_data", "id": "id",
        "revision": "revision_id", "bundle": "type", "label": None, "path": None,
    },
    # Comments are never pages of their own (`path` is None): they are read
    # per host entity by `comments_for()` and written into the host's bundle
    # under `attached`. `pid` is the parent comment, `thread` Drupal's
    # vancode string that orders a whole thread.
    "comment": {
        "base": "comment", "data": "comment_field_data", "id": "cid", "revision": None,
        "bundle": "comment_type", "label": "subject", "path": None,
        "references": {"uid": "user"},
    },
}

#: Referenced entities of these types are embedded in the referencing record.
EMBEDDED_TYPES = {"media", "paragraph"}
MAX_DEPTH = 10
IDENTIFIER = re.compile(r"^[A-Za-z0-9_]+$")


def dedicated_table_name(entity_type: str, field_name: str, storage_uuid: str = "") -> str:
    """The `{entity}__{field}` table, including Drupal's rule for long names.

    Mirrors DefaultTableMapping: past 48 characters the name becomes the
    entity type (trimmed to 34) plus ten hex digits of a hash of the field
    storage's UUID.
    """
    name = f"{entity_type}__{field_name}"
    if len(name) > 48:
        digest = hashlib.sha256((storage_uuid or "").encode("utf-8")).hexdigest()[:10]
        name = f"{entity_type[:34]}__{digest}"
    return name


def connect(dsn: str, extra: str = "drupal", password_env: str = "DRUPAL_DB_PASSWORD"):
    """Open a DB-API connection from `mysql://user:pass@host:port/db` or
    `sqlite:///path.db`. The MySQL password may come from `password_env`.
    `extra` names the pip extra to suggest when PyMySQL is missing."""
    parsed = urlparse(dsn)
    if parsed.scheme == "sqlite":
        import sqlite3  # noqa: PLC0415

        path = dsn.split("://", 1)[1]
        return sqlite3.connect(path[1:] if path.startswith("/") else path)
    if parsed.scheme in ("mysql", "mariadb"):
        try:
            import pymysql  # noqa: PLC0415
        except ImportError as exc:  # pragma: no cover - environment-specific
            raise SystemExit(
                "Reading MySQL/MariaDB needs PyMySQL:\n"
                f"    pip install 'toadshade[{extra}]'"
            ) from exc
        password = (
            unquote(parsed.password) if parsed.password is not None
            else os.environ.get(password_env, "")
        )
        return pymysql.connect(
            host=parsed.hostname or "localhost",
            port=parsed.port or 3306,
            user=unquote(parsed.username or ""),
            password=password,
            database=parsed.path.lstrip("/"),
            charset="utf8mb4",
        )
    raise SystemExit(f"unsupported database URL {dsn!r}; use mysql://user@host/database")


def _plain(value):
    """Database values as JSON-friendly Python values."""
    if isinstance(value, memoryview):
        value = bytes(value)
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, decimal.Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (_dt.datetime, _dt.date)):
        return value.isoformat()
    return value


class DrupalDatabase:
    """Read-only access to a Drupal 10/11 database. Yields plain dicts."""

    FIELD_ROW_COLUMNS = {"bundle", "deleted", "entity_id", "revision_id", "langcode", "delta"}
    #: Where each entity type keeps its rows. A subclass reading another
    #: storage (Backdrop's, say) swaps this table and the queries that use it.
    descriptors = ENTITY_TYPES

    def __init__(self, connection, prefix: str = ""):
        self.connection = connection
        self.prefix = prefix
        is_sqlite = type(connection).__module__.startswith("sqlite3")
        self.placeholder = "?" if is_sqlite else "%s"
        self._config: dict = {}
        self._field_rows: dict = {}
        self._references: dict = {}
        self._files: dict = {}
        self._aliases: dict | None = None
        self._comments: dict | None = None

    # -- plumbing ---------------------------------------------------------

    def table(self, name: str) -> str:
        if not IDENTIFIER.match(name):
            raise ValueError(f"refusing unsafe table name {name!r}")
        return self.prefix + name

    def query(self, sql: str, params=()) -> list:
        cursor = self.connection.cursor()
        try:
            cursor.execute(sql.replace("%s", self.placeholder), tuple(params))
            columns = [d[0] for d in cursor.description or ()]
            return [
                {c: _plain(v) for c, v in zip(columns, row)} for row in cursor.fetchall()
            ]
        finally:
            cursor.close()

    def optional_query(self, sql: str, params=()) -> list:
        """A query against a table a site may not have (no Paragraphs, say)."""
        try:
            return self.query(sql, params)
        except Exception:
            return []

    # -- configuration ----------------------------------------------------

    def config(self, name: str):
        if name not in self._config:
            rows = self.optional_query(
                f"SELECT data FROM {self.table('config')} WHERE collection = %s AND name = %s",
                ("", name),
            )
            self._config[name] = php_unserialize(rows[0]["data"]) if rows else None
        return self._config[name]

    def config_prefix(self, prefix: str) -> dict:
        rows = self.optional_query(
            f"SELECT name, data FROM {self.table('config')} "
            "WHERE collection = %s AND name LIKE %s ORDER BY name",
            ("", prefix + "%"),
        )
        return {
            row["name"]: php_unserialize(row["data"])
            for row in rows if row["name"].startswith(prefix)
        }

    def text_format_filters(self, format_name) -> set:
        """The ids of the filters a text format enables, from
        `filter.format.{name}`. Empty for an unknown or missing format, which
        leaves the stored text exactly as it is."""
        if not format_name:
            return set()
        config = self.config(f"filter.format.{format_name}") or {}
        filters = config.get("filters") or {}
        if not isinstance(filters, dict):
            return set()
        return {
            filter_id for filter_id, settings in filters.items()
            if not isinstance(settings, dict) or settings.get("status", True) in (True, 1, "1")
        }

    def field_definitions(self, entity_type: str, bundle: str) -> list:
        """Configurable fields on one bundle, in form-display order."""
        storages = {
            cfg.get("field_name"): cfg
            for cfg in self.config_prefix(f"field.storage.{entity_type}.").values()
        }
        display = self.config(f"core.entity_form_display.{entity_type}.{bundle}.default") or {}
        weights = display.get("content") or {}

        definitions = []
        for cfg in self.config_prefix(f"field.field.{entity_type}.{bundle}.").values():
            name = cfg.get("field_name")
            storage = storages.get(name)
            if not storage:
                continue
            handler = ((cfg.get("settings") or {}).get("handler_settings") or {})
            target_bundles = handler.get("target_bundles") if isinstance(handler, dict) else None
            definitions.append({
                "name": name,
                "type": storage.get("type") or cfg.get("field_type"),
                "label": cfg.get("label") or name,
                "description": cfg.get("description") or None,
                "cardinality": storage.get("cardinality", 1),
                "required": bool(cfg.get("required", False)),
                "target_type": (storage.get("settings") or {}).get("target_type"),
                "target_bundles": sorted(target_bundles) if isinstance(target_bundles, dict) else None,
                "settings": storage.get("settings") or {},
                "table": dedicated_table_name(entity_type, name, storage.get("uuid", "")),
            })

        def order(definition):
            placed = weights.get(definition["name"])
            if isinstance(placed, dict):
                return (0, placed.get("weight") or 0, definition["name"])
            return (1, 0, definition["name"])   # hidden on the form: last

        return sorted(definitions, key=order)

    def bundles_present(self, entity_type: str) -> list:
        """The bundles that have at least one row, from the data table."""
        desc = self.descriptors.get(entity_type)
        if not desc:
            return []
        if not desc["bundle"]:
            return [entity_type] if self.optional_query(
                f"SELECT 1 FROM {self.table(desc['data'])} LIMIT 1") else []
        rows = self.optional_query(
            f"SELECT DISTINCT {desc['bundle']} AS bundle FROM {self.table(desc['data'])} ORDER BY 1")
        return [row["bundle"] for row in rows if row.get("bundle")]

    def bundle_info(self, entity_type: str, bundle: str) -> dict:
        """Label and description of a bundle from its config entity, when
        the site has one (`node.type.*`, `taxonomy.vocabulary.*`,
        `media.type.*`, `comment.type.*`, `paragraphs.paragraphs_type.*`)."""
        prefixes = {
            "node": "node.type.", "taxonomy_term": "taxonomy.vocabulary.", "media": "media.type.",
            "comment": "comment.type.", "paragraph": "paragraphs.paragraphs_type.",
        }
        cfg = self.config(prefixes[entity_type] + bundle) if entity_type in prefixes else None
        cfg = cfg if isinstance(cfg, dict) else {}
        label = cfg.get("name") or cfg.get("label") or bundle.replace("_", " ").capitalize()
        info = {"label": label, "description": cfg.get("description") or None}
        if cfg.get("target_entity_type_id"):
            info["target_entity_type"] = cfg["target_entity_type_id"]
        return info

    def count(self, entity_type: str) -> int:
        """How many entities of one type the site has (default language)."""
        return len(self._select(entity_type))

    def populated(self, definition: dict, entity_type: str, bundle: str) -> int:
        """How many entities of one bundle carry at least one value of a
        field. Reads the same cached rows the export did."""
        rows = self.field_rows(definition["table"])
        return sum(1 for entity_rows in rows.values()
                   if any(r.get("bundle") == bundle for r in entity_rows))

    def field_rows(self, table: str) -> dict:
        """Every live row of one field table, grouped by entity id."""
        if table not in self._field_rows:
            grouped: dict = {}
            for row in self.optional_query(
                f"SELECT * FROM {self.table(table)} WHERE deleted = 0 ORDER BY entity_id, delta"
            ):
                grouped.setdefault(row["entity_id"], []).append(row)
            self._field_rows[table] = grouped
        return self._field_rows[table]

    # -- paths and files --------------------------------------------------

    def aliases(self) -> dict:
        """{system path: {langcode: alias}} for every active alias."""
        if self._aliases is None:
            self._aliases = {}
            for row in self.optional_query(
                f"SELECT path, alias, langcode FROM {self.table('path_alias')} "
                "WHERE status = 1 ORDER BY id"
            ):
                self._aliases.setdefault(row["path"], {})[row["langcode"]] = row["alias"]
        return self._aliases

    def alias_for(self, path: str, langcode: str | None = None):
        by_language = self.aliases().get(path) or {}
        for candidate in (langcode, "und", "zxx"):
            if candidate in by_language:
                return by_language[candidate]
        return next(iter(by_language.values()), None)

    def front_page(self):
        return ((self.config("system.site") or {}).get("page") or {}).get("front")

    def is_front(self, path: str, alias=None) -> bool:
        front = self.front_page()
        return bool(front) and front in (path, alias)

    def file(self, fid):
        if fid not in self._files:
            rows = self.optional_query(
                f"SELECT * FROM {self.table('file_managed')} WHERE fid = %s", (fid,)
            )
            self._files[fid] = rows[0] if rows else None
        return self._files[fid]

    def reference(self, entity_type: str, entity_id):
        """What a reference to a page-like entity points at: label and URL."""
        key = (entity_type, entity_id)
        if key not in self._references:
            desc = self.descriptors.get(entity_type)
            if not desc or not desc["path"]:
                self._references[key] = None
            else:
                rows = self.optional_query(
                    f"SELECT {desc['label']} AS label, langcode FROM {self.table(desc['data'])} "
                    f"WHERE {desc['id']} = %s AND default_langcode = 1",
                    (entity_id,),
                )
                path = desc["path"].format(id=entity_id)
                row = rows[0] if rows else {}
                alias = self.alias_for(path, row.get("langcode"))
                self._references[key] = {
                    "entity_type": entity_type, "id": entity_id, "exists": bool(rows),
                    "label": row.get("label"), "path": path, "alias": alias,
                    "front": self.is_front(path, alias),
                }
        return self._references[key]

    # -- entities ---------------------------------------------------------

    def _select(self, entity_type: str, where: str = "", params=()) -> list:
        desc = self.descriptors[entity_type]
        return self.optional_query(
            f"SELECT d.*, b.uuid AS uuid FROM {self.table(desc['data'])} d "
            f"JOIN {self.table(desc['base'])} b ON b.{desc['id']} = d.{desc['id']} "
            f"WHERE d.default_langcode = 1 {where} ORDER BY d.{desc['id']}",
            params,
        )

    def fetch_entities(self, entity_type: str, bundles=None) -> Iterator[dict]:
        """Yield every entity of one type, default revision and language only."""
        desc = self.descriptors[entity_type]
        for row in self._select(entity_type):
            if entity_type == "user" and not row["uid"]:
                continue  # uid 0 is the anonymous user, not a person
            bundle = row[desc["bundle"]] if desc["bundle"] else entity_type
            if bundles and bundle not in bundles:
                continue
            yield self.record(entity_type, row)

    def load_entity(self, entity_type: str, entity_id, depth: int = 0):
        rows = self._select(entity_type, f"AND d.{self.descriptors[entity_type]['id']} = %s", (entity_id,))
        return self.record(entity_type, rows[0], depth) if rows else None

    # -- attached entities ------------------------------------------------

    def comments_for(self, entity_type: str, entity_id) -> list:
        """Every comment on one entity, published or not, as records in
        thread order. Each carries its `field_name`, so a host with two
        comment fields can tell them apart. Empty when the site has no
        Comment module."""
        if "comment" not in self.descriptors:
            return []
        if self._comments is None:
            self._comments = {}
            for row in self._select("comment"):
                key = (row.get("entity_type"), row.get("entity_id"))
                self._comments.setdefault(key, []).append(row)
        rows = self._comments.get((entity_type, entity_id), [])
        # Drupal orders a thread by the vancode minus its trailing slash, so
        # that "01/" sorts before its reply "01.00/".
        rows = sorted(rows, key=lambda r: (r.get("thread") or "").rstrip("/"))
        return [self.record("comment", row) for row in rows]

    def record(self, entity_type: str, row: dict, depth: int = 0) -> dict:
        desc = self.descriptors[entity_type]
        entity_id = row[desc["id"]]
        bundle = row[desc["bundle"]] if desc["bundle"] else entity_type
        langcode = row.get("langcode")
        path = desc["path"].format(id=entity_id) if desc["path"] else None
        alias = self.alias_for(path, langcode) if path else None

        record = {
            "entity_type": entity_type,
            "bundle": bundle,
            "id": entity_id,
            "revision_id": row.get(desc["revision"]) if desc["revision"] else None,
            "uuid": row.get("uuid"),
            "langcode": langcode,
            "label": row.get(desc["label"]) if desc["label"] else None,
            "path": path,
            "alias": alias,
            "front": bool(path) and self.is_front(path, alias),
            "base": {k: v for k, v in row.items() if k != "uuid"},
            "base_references": {
                column: self.reference(target, row[column])
                for column, target in (desc.get("references") or {}).items()
                if row.get(column)
            },
            "base_files": {
                name: self.file(row[f"{name}__target_id"])
                for name in desc.get("files", ())
                if row.get(f"{name}__target_id")
            },
            "fields": [],
        }

        definitions = self.field_definitions(entity_type, bundle)
        for name, (field_type, target_type) in (desc.get("multi") or {}).items():
            definitions.append({
                "name": name, "type": field_type, "label": name, "cardinality": -1,
                "target_type": target_type, "table": f"{entity_type}__{name}",
            })

        for definition in definitions:
            values = [
                self._enrich(definition, value, depth)
                for value in self.field_values(definition, entity_id, langcode)
            ]
            record["fields"].append({**definition, "values": values})
        return record

    def field_values(self, definition: dict, entity_id, langcode) -> list:
        prefix = definition["name"] + "_"
        values = []
        for row in self.field_rows(definition["table"]).get(entity_id, []):
            if langcode and row.get("langcode") not in (langcode, None):
                continue  # a translation's copy of the value
            value = {
                column[len(prefix):]: v for column, v in row.items()
                if column.startswith(prefix) and column not in self.FIELD_ROW_COLUMNS
            }
            if "target_id" in value and not value["target_id"]:
                continue  # e.g. a term's parent 0: "no parent", not a reference
            values.append(value)
        return values

    def _enrich(self, definition: dict, value: dict, depth: int) -> dict:
        """Resolve what a raw field value points at: files, embedded
        paragraphs and media, and the URLs of referenced pages."""
        field_type, target_type = definition["type"], definition["target_type"]
        if field_type in ("image", "file"):
            value["file"] = self.file(value.get("target_id"))
        elif field_type in ("entity_reference", "entity_reference_revisions"):
            if target_type in EMBEDDED_TYPES and target_type in self.descriptors and depth < MAX_DEPTH:
                value["entity"] = self.load_entity(target_type, value.get("target_id"), depth + 1)
            elif target_type in self.descriptors:
                value["target"] = self.reference(target_type, value.get("target_id"))
        elif field_type == "link":
            uri = value.get("uri") or ""
            match = re.match(r"^entity:([a-z_]+)/(\d+)$", uri)
            if match:
                value["target"] = self.reference(match.group(1), int(match.group(2)))
            elif uri.startswith("internal:"):
                value["alias"] = self.alias_for(uri[len("internal:"):])
        return value


# --------------------------------------------------------------------------
# 4. Records into bundles
# --------------------------------------------------------------------------

#: Row columns that are storage bookkeeping rather than content.
BOOKKEEPING = {
    "uuid", "langcode", "default_langcode", "revision_translation_affected",
    "revision_default", "parent_id", "parent_type", "parent_field_name",
    "behavior_settings",
}
#: Kept in `meta` for a page, dropped for embedded paragraphs and media.
META_COLUMNS = ("status", "created", "changed")
TIMESTAMP_COLUMNS = {"created", "changed", "access", "login"}
TEXT_TYPES = {"text", "text_long", "text_with_summary"}
FILE_TYPES = {"image", "file"}
#: Field types whose values the builder has a rule for even when they have
#: more than a `value` column. Anything else with extra columns is passed
#: through as `$raw` (SPEC §3). Single-column types never need listing.
SCALAR_TYPES = {
    "boolean", "timestamp", "smartdate", "daterange", "datetime", "created", "changed",
    "string", "string_long", "integer", "decimal", "float", "email", "telephone", "uri",
    "list_string", "list_integer", "list_float", "language", "uuid",
    # Backdrop's date types, which its builder turns into ISO strings.
    "date", "datestamp",
}
#: Props the Markdown layer leaves out: machine detail, not reviewable prose.
NOT_FOR_REVIEWERS = {"body_html", "format"}
#: Account columns that are credentials or personal data, not content. Left
#: out of a user bundle's meta unless the exporter is told to include them.
SECRET_META = ("pass", "mail", "init")

DEFAULT_ENTITY_TYPES = ("node", "taxonomy_term", "user")
DEFAULT_FILES_URL = "/sites/default/files"


def _iso(value):
    """A Unix timestamp as ISO 8601 UTC. Zero ("never") becomes None."""
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return value
    if not seconds:
        return None
    return _dt.datetime.fromtimestamp(seconds, tz=_dt.timezone.utc).isoformat()


def page_url(target: dict) -> str:
    """The public URL of a record or reference: front page, alias, or path."""
    if target.get("front"):
        return "/"
    return target.get("alias") or target.get("path") or ""


def base_value(record: dict, column: str):
    """A base column's value as exported: references as URLs, times as ISO."""
    reference = record["base_references"].get(column)
    if reference:
        return page_url(reference)
    value = record["base"].get(column)
    return _iso(value) if column in TIMESTAMP_COLUMNS else value


class _BundleBuilder:
    """Builds one bundle's component tree, collecting its asset bytes."""

    def __init__(self, exporter: "DrupalToToadshade"):
        self.exporter = exporter
        self.count = 0
        self.assets: dict = {}       # bundle path -> bytes
        self.meta: dict = {}         # settings that describe the page, not its content
        self._by_source: dict = {}   # file on disk -> bundle path
        self._depth = 0              # 1 while building the page's own component
        self.where = None            # the page's folder glob, for the gaps table

    def next_id(self) -> str:
        self.count += 1
        return f"s{self.count}"

    # -- components -------------------------------------------------------

    def component(self, record: dict) -> dict:
        self._depth += 1
        try:
            return self._component(record)
        finally:
            self._depth -= 1

    def _component(self, record: dict) -> dict:
        desc = self.exporter.descriptors[record["entity_type"]]
        component = {"id": self.next_id(), "type": f"{record['entity_type']}-{record['bundle']}"}
        if self._depth == 1 and self.where is None and self.exporter.layout == "type":
            self.where = f"content/{self.exporter.type_name(record['entity_type'], record['bundle'])}/*"
        props: dict = {}
        slots: dict = {}
        if record.get("label") is not None:
            props["title"] = record["label"]

        skip = {desc["id"], desc["revision"], desc["bundle"], desc["label"],
                *BOOKKEEPING, *META_COLUMNS, *desc.get("meta", ())}
        groups: dict = {}
        for column, value in record["base"].items():
            if column in skip:
                continue
            if "__" in column:
                name, part = column.split("__", 1)
                groups.setdefault(name, {})[part] = value
                continue
            value = base_value(record, column)
            if value is not None:
                props[column] = value

        # Base fields stored as several columns: a term's description, a
        # media item's thumbnail. A thumbnail that is the item's own image
        # file adds nothing, so it is left out.
        field_uris = {
            (value.get("file") or {}).get("uri")
            for field in record["fields"] if field["type"] in FILE_TYPES
            for value in field["values"]
        }
        for name, parts in groups.items():
            if name in record["base_files"]:
                uri = (record["base_files"][name] or {}).get("uri")
                if uri and uri not in field_uris:
                    self.base_file(name, parts, uri, record.get("label"), props)
            elif "value" in parts and "format" in parts:
                if parts["value"]:
                    slots[name] = [self.text(parts, name.replace("_", " ").capitalize())]
            elif any(v is not None for v in parts.values()):
                props[name] = {k: v for k, v in parts.items() if v is not None}

        for field in record["fields"]:
            self.field(field, props, slots)

        component["props"] = props
        if slots:
            component["slots"] = slots
        return component

    def field(self, field: dict, props: dict, slots: dict) -> None:
        field_type, name, values = field["type"], field["name"], field["values"]
        if not values:
            return
        single = field["cardinality"] == 1

        if field_type == "comment":
            # A comment field holds the thread's settings (open, closed,
            # hidden), not anything a reader sees. The page's settings go to
            # meta; an embedded paragraph's are dropped with the rest of its
            # bookkeeping.
            if self._depth == 1:
                settings = [self.scalar(field_type, v) for v in values]
                self.meta[name] = settings[0] if single else settings
            return
        if field_type in TEXT_TYPES:
            # An empty delta (a widget left blank, a cleared body) is not a
            # component; a reviewer should not see "## 1.3. Body" over nothing.
            values = [v for v in values if (v.get("value") or "").strip()]
            if values:
                slots[name] = [self.text(v, field["label"]) for v in values]
        elif field_type in FILE_TYPES:
            slots[name] = [self.file(field_type, v, field["label"]) for v in values]
        elif field_type in ("entity_reference", "entity_reference_revisions"):
            children, references = [], []
            for value in values:
                if value.get("entity"):
                    children.append(self.component(value["entity"]))
                elif value.get("target"):
                    references.append(page_url(value["target"]))
                else:
                    references.append(str(value.get("target_id")))
            if children:
                slots[name] = children
            if references:
                props[name] = references[0] if single else references
        elif field_type == "link":
            links, options = [], []
            for value in values:
                if value.get("target"):
                    url = page_url(value["target"])
                else:
                    uri = value.get("uri") or ""
                    url = value.get("alias") or (uri[len("internal:"):] if uri.startswith("internal:") else uri)
                links.append(f"{value['title']} → {url}" if value.get("title") else url)
                try:
                    options.append(php_unserialize(value["options"]) if value.get("options") else None)
                except (ValueError, IndexError):
                    options.append(value.get("options"))
            props[name] = links[0] if single else links
            if any(options):
                props[f"{name}_options"] = options[0] if single else options
        elif field_type not in SCALAR_TYPES and any(set(v) != {"value"} for v in values):
            # A type with its own columns and no rule here: passed through
            # raw with its type name, never guessed at (SPEC §3), and listed
            # in the manifest's gaps table.
            props[name] = {"$raw": {"type": field_type, "values": [dict(v) for v in values]}}
            self.exporter.raw_types.add(field_type)
            self.exporter.gaps.add(
                "field-type-passthrough", field_type, where=self.where,
                note=f"{name} written as $raw: no rule for this field type",
            )
        else:
            scalars = [self.scalar(field_type, v) for v in values]
            props[name] = scalars[0] if single else scalars

    @staticmethod
    def scalar(field_type: str, value: dict):
        if set(value) != {"value"}:
            if field_type == "smartdate":
                # Smart Date stores Unix timestamps; ISO is what a reviewer reads.
                value = {k: _iso(v) if k in ("value", "end_value") else v for k, v in value.items()}
            return {k: v for k, v in value.items() if v is not None}
        raw = value["value"]
        if field_type == "boolean":
            return bool(int(raw or 0))
        if field_type == "timestamp":
            return _iso(raw)
        return raw

    def text(self, value: dict, label: str) -> dict:
        component = {"id": self.next_id(), "type": "text", "label": label}
        # What the site shows: the stored text after the filters that turn it
        # into HTML (plain_text's paragraphs and links). For an HTML format
        # nothing changes and body_html is the stored markup, untouched.
        html = render_text_format(
            value.get("value") or "",
            self.exporter.db.text_format_filters(value.get("format")),
        )
        images: list = []
        embeds: list = []

        def embed(src, title):
            embeds.append(src)
            return f"[{title or 'Embedded content'}]({src})"

        props = {
            "body": html_to_markdown(
                html, image=lambda src, alt: self.inline_image(src, alt, images), embed=embed,
            ),
            "body_html": html,
        }
        if value.get("format"):
            props["format"] = value["format"]
        if value.get("summary"):
            props["summary"] = value["summary"]
        # An <iframe> is dropped by the preview's sanitizer (SPEC §5), so its
        # address is kept as a prop: `video_url` for a video host, which the
        # renderer shows as a play link, `embed_url` for anything else.
        videos = [src for src in embeds if is_video_url(src)]
        others = [src for src in embeds if not is_video_url(src)]
        if videos:
            props["video_url" if len(videos) == 1 else "video_urls"] = videos[0] if len(videos) == 1 else videos
        if others:
            props["embed_url" if len(others) == 1 else "embed_urls"] = others[0] if len(others) == 1 else others
        component["props"] = props
        if images:
            component["slots"] = {"images": images}
        return component

    def file(self, field_type: str, value: dict, label: str) -> dict:
        component = {"id": self.next_id(), "type": field_type, "label": label}
        uri = (value.get("file") or {}).get("uri")
        asset = self.asset(self.exporter.local_path_for_uri(uri)) if uri else None
        title = value.get("title") or value.get("description")

        props: dict = {}
        if asset:
            ref = {"$asset": asset}
            if field_type == "image":
                ref["alt"] = value.get("alt") or ""
            if title:
                ref["title"] = title
            props[field_type] = ref
        else:
            # Not on disk, so a plain string — never a reference that fails.
            props[f"{field_type}_url"] = uri or f"file:{value.get('target_id')}"
            self.exporter.gaps.add(
                "unresolved-asset", field_type, where=self.where,
                note=f"file not found under --files-dir; written as {field_type}_url",
            )
            if value.get("alt"):
                props["alt"] = value["alt"]
            if title:
                props["title"] = title
        for key in ("width", "height"):
            if value.get(key) is not None:
                props[key] = value[key]
        component["props"] = props
        return component

    def base_file(self, name: str, parts: dict, uri: str, label, props: dict) -> None:
        asset = self.asset(self.exporter.local_path_for_uri(uri))
        if asset:
            ref = {"$asset": asset, "alt": parts.get("alt") or label or ""}
            if parts.get("title"):
                ref["title"] = parts["title"]
            props[name] = ref
        else:
            props[f"{name}_url"] = uri
            self.exporter.gaps.add(
                "unresolved-asset", name, where=self.where,
                note=f"file not found under --files-dir; written as {name}_url",
            )

    def inline_image(self, src: str, alt: str, sink: list) -> str:
        """An <img> in body HTML: copy it into the bundle when it's a site file."""
        asset = self.asset(self.exporter.local_path_for_url(src))
        if not asset:
            return src
        sink.append({
            "id": self.next_id(),
            "type": "image",
            "props": {"image": {"$asset": asset, "alt": alt}},
        })
        return asset

    # -- attached entities ------------------------------------------------

    #: Comment base columns that are the record's own keys, or Drupal's
    #: bookkeeping, rather than content to list under `fields`.
    COMMENT_COLUMNS = {
        "cid", "comment_type", "langcode", "status", "uid", "pid", "entity_id",
        "entity_type", "field_name", "subject", "name", "mail", "homepage",
        "hostname", "created", "changed", "thread", "default_langcode", "uuid",
    }

    def attached_comments(self, records: list) -> list:
        """Comment records into the `attached.comment` shape: one flat list in
        thread order, threading in named fields (`parent`, `order`), never in
        the array position alone."""
        comments = [self.attached_comment(record) for record in records]
        # `order` is 1-based among siblings (same parent) in thread order.
        counters: dict = {}
        for comment in comments:
            key = (comment["field_name"], comment["parent"])
            counters[key] = counters.get(key, 0) + 1
            comment["order"] = counters[key]
        return comments

    def attached_comment(self, record: dict) -> dict:
        base = record["base"]
        account = record["base_references"].get("uid")
        author = {"name": base.get("name") or (account or {}).get("label")}
        if account:
            author["uid"] = page_url(account)
        # Kept on purpose: an anonymous commenter's mail and hostname are the
        # only identity the site has for them. Filtering is a separate step.
        for column in ("mail", "homepage", "hostname"):
            if base.get(column):
                author[column] = base[column]
        comment = {
            "id": record["id"],
            "uuid": record.get("uuid"),
            "bundle": record["bundle"],
            "subject": record.get("label"),
            "author": author,
            "created": _iso(base.get("created")),
            "changed": _iso(base.get("changed")),
            "status": base.get("status"),
            "langcode": record.get("langcode"),
            "thread": base.get("thread"),
            "parent": base.get("pid") or None,
            "order": None,
            "field_name": base.get("field_name"),
            "fields": self.attached_fields(record),
        }
        return {k: v for k, v in comment.items() if v is not None or k in ("parent", "order")}

    def attached_fields(self, record: dict) -> dict:
        """The comment's fields in the shape the node builder gives props,
        with text fields flattened to `{value, format, body_html}` (Markdown,
        format name, the HTML as the site shows it), and files as asset
        references, so a comment's inline image lands in `assets/` too."""
        fields: dict = {}
        for column, value in record["base"].items():
            if column not in self.COMMENT_COLUMNS and value is not None:
                fields[column] = value
        props: dict = {}
        slots: dict = {}
        for field in record["fields"]:
            self.field(field, props, slots)
        fields.update(props)
        single = {f["name"]: f["cardinality"] == 1 for f in record["fields"]}
        for name, children in slots.items():
            flat = [self.flatten(child) for child in children]
            fields[name] = flat[0] if single.get(name) and len(flat) == 1 else flat
        return fields

    @staticmethod
    def flatten(component: dict) -> dict:
        """A child component as a plain value: a `text` becomes its body
        triple, an `image`/`file` its props, anything else the component
        minus its id."""
        props = dict(component.get("props") or {})
        slots = component.get("slots") or {}
        if component.get("type") == "text":
            value = {"value": props.pop("body", ""), "format": props.pop("format", None),
                     "body_html": props.pop("body_html", "")}
            value.update(props)
            if slots.get("images"):
                value["images"] = [c["props"].get("image") for c in slots["images"]]
            return value
        if component.get("type") in FILE_TYPES:
            return props
        return {k: v for k, v in component.items() if k != "id"}

    # -- assets -----------------------------------------------------------

    def asset(self, path) -> str | None:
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


def drupal_markdown(draft: BundleDraft) -> str:
    """The generic human layer, minus HTML and format names, with field
    labels as headings where a component has no title of its own."""

    def for_reviewers(components):
        out = []
        for component in components:
            component = dict(component)
            props = {
                k: v for k, v in (component.get("props") or {}).items()
                if k not in NOT_FOR_REVIEWERS
            }
            if component.get("label") and not (props.get("heading") or props.get("title")):
                props = {"heading": component["label"], **props}
            component["props"] = props
            if component.get("slots"):
                component["slots"] = {
                    name: for_reviewers(children)
                    for name, children in component["slots"].items()
                }
            out.append(component)
        return out

    return markdown_for(BundleDraft(
        slug=draft.slug, title=draft.title, alias=draft.alias,
        components=for_reviewers(draft.components), attached=draft.attached,
    ))


# --------------------------------------------------------------------------
# 5. The exporter
# --------------------------------------------------------------------------


class DrupalToToadshade(Exporter):
    """One node, term, or user, one bundle, filed by content type (or by
    its path alias with `--layout url`)."""

    name = "drupal-to-toadshade"
    system = "drupal"
    #: The swappable pieces. `backdrop.py` replaces all four; the bundle
    #: layer below reads the source only through them.
    database_class = DrupalDatabase
    builder_class = _BundleBuilder
    descriptors = ENTITY_TYPES
    source_prefix = "drupal"

    def __init__(
        self, source, root, files_dir=None, private_dir=None,
        files_url=DEFAULT_FILES_URL, entity_types=DEFAULT_ENTITY_TYPES,
        bundles=None, stop_after=None, prefix="", sections=None,
        include_secrets=False, active_users_only=False, attached=True,
        layout="type",
    ):
        super().__init__(source, root, layout)
        #: Field types written as `$raw` this run, for `_site/schema.json`.
        self.raw_types: set = set()
        #: Read each page's comments into its bundle's `attached`. On by
        #: default; `--no-attached` skips them.
        self.attached = attached
        #: How many attached comments the run wrote, for the summary line.
        self.attached_count = 0
        #: Keep `pass`, `mail` and `init` in user bundles' meta. Off by default:
        #: a password hash and an email address are not page content, and a
        #: bundle tree tends to get copied around.
        self.include_secrets = include_secrets
        #: Skip blocked accounts (status 0): spam registrations, mostly.
        self.active_users_only = active_users_only
        if isinstance(source, DrupalDatabase):
            self.db = source
        elif isinstance(source, str):
            self.db = self.database_class(connect(source), prefix)
        else:
            self.db = self.database_class(source, prefix)
        self.files_dir = Path(files_dir) if files_dir else None
        self.private_dir = Path(private_dir) if private_dir else None
        self.files_url = files_url.rstrip("/") + "/"
        self.entity_types = list(entity_types)
        self.bundles = set(bundles) if bundles else None
        self.stop_after = stop_after
        #: {"session": "meetings"} or {"node.session": "meetings"}; URL layout only
        self.sections = dict(sections or {})

    # -- fetch ------------------------------------------------------------

    def fetch(self) -> Iterable[dict]:
        count = 0
        for entity_type in self.entity_types:
            for record in self.db.fetch_entities(entity_type, self.bundles):
                if (self.active_users_only and entity_type == "user"
                        and not record["base"].get("status")):
                    continue
                if self.stop_after and count >= self.stop_after:
                    return
                count += 1
                if self.attached:
                    comments = self.db.comments_for(entity_type, record["id"])
                    if comments:
                        record["attached"] = {"comment": comments}
                yield record

    # -- write ------------------------------------------------------------

    def to_bundle(self, record: dict) -> BundleDraft | None:
        builder = self.builder_class(self)
        component = builder.component(record)

        alias = page_url(record).replace(" ", "%20")
        if alias != "/":
            alias = "/" + alias.strip("/")
        bundle_type = self.type_name(record["entity_type"], record["bundle"])
        directory, slug = self.place(alias, record["entity_type"], record["bundle"], type=bundle_type)
        parent, order = self.hierarchy(record)

        meta = {
            "source": f"{self.source_prefix}:{record['entity_type']}/{record['id']}",
            "generator": f"{self.name} {__version__}",
            "entity_type": record["entity_type"],
            "bundle": record["bundle"],
            "id": record["id"],
            "revision_id": record["revision_id"],
            "uuid": record["uuid"],
            "langcode": record["langcode"],
            "path": record["path"],
        }
        for column in (*META_COLUMNS, *self.descriptors[record["entity_type"]].get("meta", ())):
            meta[column] = base_value(record, column)
        if not self.include_secrets:
            for column in SECRET_META:
                meta.pop(column, None)
        # Field-level settings the builder set aside (comment settings, say).
        for key, value in builder.meta.items():
            meta.setdefault(key, value)
        meta = {k: v for k, v in meta.items() if v is not None}

        attached = {}
        for entity_type, records in (record.get("attached") or {}).items():
            if entity_type == "comment" and records:
                attached["comment"] = builder.attached_comments(records)
                self.attached_count += len(records)

        title = record.get("label") or f"{record['bundle']} {record['id']}"
        draft = BundleDraft(
            slug=slug,
            title=str(title),
            alias=alias,
            type=bundle_type,
            components=[component],
            assets=builder.assets,
            meta=meta,
            directory=directory,
            attached=attached,
            parent=parent,
            order=order,
        )
        draft.markdown = drupal_markdown(draft)
        return draft

    @staticmethod
    def type_name(entity_type: str, bundle: str) -> str:
        """The bundle's `type` (SPEC §3): a node's bundle name on its own
        (`article`, `meeting`), the entity type alone when it has no bundles
        of its own (`user`), and `{entity_type}-{bundle}` otherwise
        (`taxonomy_term-tags`, `media-image`), so one word means one thing
        across the tree."""
        if entity_type == "node" or entity_type == bundle or not bundle:
            return type_slug(bundle or entity_type, fallback="page")
        return type_slug(f"{entity_type}-{bundle}", fallback="page")

    def hierarchy(self, record: dict) -> tuple:
        """(`parent`, `order`) for the page: a taxonomy term's parent term
        and weight. Nodes have no hierarchy in Drupal, so (None, None)."""
        if record["entity_type"] != "taxonomy_term":
            return None, None
        parent = None
        for field in record["fields"]:
            if field["name"] == "parent":
                for value in field["values"]:
                    if value.get("target") and value["target"].get("exists"):
                        parent = page_url(value["target"])
                        break
        weight = record["base"].get("weight")
        order = int(weight) if isinstance(weight, (int, float)) or (isinstance(weight, str) and weight.lstrip("-").isdigit()) else None
        return parent, order

    def placement_paths(self) -> list:
        aliases = [a for by_lang in self.db.aliases().values() for a in by_lang.values()]
        # System paths (/node/5) hold bundles too: /node/0, /user/0, ...
        return aliases + [d["path"].format(id=0) for d in self.descriptors.values() if d["path"]]

    # -- the tree: manifest and schema ------------------------------------

    def source_info(self) -> dict:
        site = self.db.config("system.site") or {}
        return {"version": None, "name": site.get("name") if isinstance(site, dict) else None, "url": None}

    def snapshot_info(self) -> dict:
        info = super().snapshot_info()
        if info.get("description") is None:
            info["description"] = f"{self.system} database read live"
        return info

    def flags(self) -> dict:
        return {
            "entity_types": list(self.entity_types),
            "bundles": sorted(self.bundles) if self.bundles else None,
            "sections": self.sections or None,
            "include_account_secrets": self.include_secrets,
            "active_users_only": self.active_users_only,
            "attached": self.attached,
            "files_dir": self.files_dir is not None,
            "stop_after": self.stop_after,
        }

    def finish(self) -> dict:
        for entity_type, desc in self.descriptors.items():
            if not desc["path"] or entity_type in self.entity_types:
                continue
            count = self.db.count(entity_type)
            if count:
                note = "not in --entity-types"
                if entity_type in EMBEDDED_TYPES:
                    note += "; embedded where a page references it, no bundles of its own"
                self.gaps.add("entity-type-skipped", entity_type, count=count, note=note)
        return super().finish()

    def schema(self) -> list:
        """`_site/schema.json` `types` (SPEC §7a): one entry per entity type
        and bundle the site has, whether or not it was exported, with each
        field's type, label, cardinality, required, targets and how many
        records carry it."""
        types = []
        comment_fields: list = []   # (entity_type, bundle, comment_type or None)
        for entity_type, desc in self.descriptors.items():
            for bundle in self.db.bundles_present(entity_type):
                info = self.db.bundle_info(entity_type, bundle)
                fields = {}
                for definition in self.db.field_definitions(entity_type, bundle):
                    entry = {
                        "type": definition["type"],
                        "label": definition["label"],
                        "cardinality": definition.get("cardinality", 1),
                        "required": bool(definition.get("required", False)),
                    }
                    if definition.get("description"):
                        entry["description"] = definition["description"]
                    if definition.get("target_type"):
                        entry["target_type"] = definition["target_type"]
                    if definition.get("target_bundles"):
                        entry["target_bundles"] = definition["target_bundles"]
                    allowed = (definition.get("settings") or {}).get("allowed_values")
                    if allowed:
                        entry["allowed_values"] = allowed
                    entry["populated"] = self.db.populated(definition, entity_type, bundle)
                    if definition["type"] in self.raw_types:
                        entry["toadshade"] = "$raw"
                    if definition["type"] == "comment":
                        comment_fields.append(
                            (entity_type, bundle, (definition.get("settings") or {}).get("comment_type")))
                    fields[definition["name"]] = entry
                types.append({
                    "type": self.type_name(entity_type, bundle),
                    "entity_type": entity_type,
                    "bundle": bundle,
                    "label": info["label"],
                    "description": info.get("description"),
                    "pages": bool(desc["path"]) and entity_type in self.entity_types,
                    "count": self.db.count(entity_type) if not desc["bundle"] else None,
                    "fields": fields,
                    "_target_entity_type": info.get("target_entity_type"),
                })
        # Which page types each comment type is attached to.
        for entry in types:
            target = entry.pop("_target_entity_type", None)
            if entry["entity_type"] != "comment":
                continue
            hosts = sorted({
                self.type_name(host_type, host_bundle)
                for host_type, host_bundle, comment_type in comment_fields
                if comment_type == entry["bundle"] or (comment_type is None and host_type == (target or host_type))
            })
            entry["attached_to"] = hosts
        for entry in types:
            if entry.get("count") is None:
                entry.pop("count", None)
        return types

    # -- files ------------------------------------------------------------

    def local_path_for_uri(self, uri: str):
        """`public://2026-03/x.jpg` to the file on disk, if it is there."""
        scheme, _, rest = (uri or "").partition("://")
        root = {"public": self.files_dir, "private": self.private_dir}.get(scheme)
        return _inside(root, rest)

    def local_path_for_url(self, src: str):
        """A site-relative file URL, including image-style derivatives, to the
        original file on disk."""
        path = unquote(urlparse(src).path)
        if path.startswith("/system/files/"):
            return _inside(self.private_dir, path[len("/system/files/"):])
        if not path.startswith(self.files_url):
            return None
        rest = path[len(self.files_url):]
        style = re.match(r"^styles/[^/]+/(public|private)/(.+)$", rest)
        if style:
            root = self.files_dir if style.group(1) == "public" else self.private_dir
            return _inside(root, style.group(2))
        return _inside(self.files_dir, rest)


def _inside(root, relative: str):
    """`root / relative` if it is an existing file that stays inside root."""
    if root is None or not relative:
        return None
    root = Path(root).resolve()
    candidate = (root / relative).resolve()
    if root not in candidate.parents or not candidate.is_file():
        return None
    return candidate


# --------------------------------------------------------------------------
# 6. Command line
# --------------------------------------------------------------------------


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="drupal-to-toadshade",
        description="Export Drupal 10/11 entities to Toadshade page bundles.",
        epilog="The MySQL password can be given in DRUPAL_DB_PASSWORD instead of the URL.",
    )
    parser.add_argument("root", metavar="ROOT",
                        help="the tree root: bundles go under ROOT/content/, the manifest at ROOT/toadshade.json")
    parser.add_argument("--db", required=True,
                        help="mysql://user[:pass]@host[:port]/database, or sqlite:///file.db")
    add_layout_argument(parser)
    parser.add_argument("--files-dir", help="the site's public files directory (sites/default/files)")
    parser.add_argument("--private-dir", help="the site's private files directory")
    parser.add_argument("--files-url", default=DEFAULT_FILES_URL,
                        help=f"URL path of the public files directory (default {DEFAULT_FILES_URL})")
    parser.add_argument("--entity-types", default=",".join(DEFAULT_ENTITY_TYPES),
                        help="comma-separated entity types to export")
    parser.add_argument("--bundles", help="comma-separated bundles to include (default: all)")
    parser.add_argument("--sections",
                        help="bundle=folder pairs for pages whose URL has no hierarchy, "
                             "e.g. session=meetings,person=people")
    parser.add_argument("--prefix", default="", help="database table prefix")
    parser.add_argument("--stop-after", type=int, help="stop after this many entities")
    parser.add_argument("--no-render", action="store_true",
                        help="skip writing the {slug}.html previews")
    parser.add_argument("--include-account-secrets", action="store_true",
                        help="keep users' password hashes and email addresses in bundle meta")
    parser.add_argument("--active-users-only", action="store_true",
                        help="skip blocked user accounts")
    parser.add_argument("--no-attached", action="store_true",
                        help="do not write each page's comments into its bundle's `attached`")
    args = parser.parse_args(argv)

    entity_types = [t.strip() for t in args.entity_types.split(",") if t.strip()]
    unknown = [t for t in entity_types if t not in ENTITY_TYPES or not ENTITY_TYPES[t]["path"]]
    if unknown:
        parser.error(f"cannot export entity type(s) {', '.join(unknown)} as pages")

    exporter = DrupalToToadshade(
        source=args.db,
        root=args.root,
        layout=args.layout,
        files_dir=args.files_dir,
        private_dir=args.private_dir,
        files_url=args.files_url,
        entity_types=entity_types,
        bundles=[b.strip() for b in args.bundles.split(",")] if args.bundles else None,
        stop_after=args.stop_after,
        prefix=args.prefix,
        sections=dict(
            pair.strip().split("=", 1) for pair in (args.sections or "").split(",") if "=" in pair
        ),
        include_secrets=args.include_account_secrets,
        active_users_only=args.active_users_only,
        attached=not args.no_attached,
    )
    exporter.command = command_line(parser.prog, argv)

    count = 0
    for path in exporter.export(render=not args.no_render):
        print(path)
        count += 1

    print(f"\n{count} bundle(s) written to {exporter.content_root}, "
          f"{exporter.attached_count} attached comment(s); manifest at {exporter.root / 'toadshade.json'}",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
