"""wagtail-to-toadshade — a Wagtail site's database into page bundles.

Wagtail keeps its pages in storage a script can read without Django:

    wagtailcore_page          the tree (materialized `path`, `depth`, `url_path`),
                              `slug`, `title`, `live`, `show_in_menus`, timestamps
    {app}_{model}             one table per page model, keyed by `page_ptr_id`,
                              holding that model's own fields
    StreamField columns       plain JSON: a list of {"type", "value", "id"} blocks
    wagtailcore_revision      `content` is a JSON serialisation of the whole page,
                              one row per save; `live_revision_id` and
                              `latest_revision_id` on the page point into it
    wagtailimages_image       the image library; `file` is relative to MEDIA_ROOT

What the database does *not* hold is the StreamField block *definitions*. The
JSON says a block is of type `paragraph`; that `paragraph` is a RichTextBlock
and `code` a StructBlock lives in the project's Python. So this exporter
infers block kinds from the shape of each value (a string with tags is rich
text, a dict is a struct, a dict key named `image` holding an integer is an
image) and records what it assumed in the bundle's `meta`. Drupal and
Backdrop keep field definitions in data; Wagtail keeps them in code. That is
worth knowing when comparing what each system's export can carry.

    wagtail-to-toadshade content/ --db sqlite:///db.sqlite3 --media-dir media/

The split follows `base.py`:

    WagtailDatabase     knows the tables above; yields plain dicts and has never
                        heard of Toadshade.
    WagtailToToadshade  turns one page dict into a BundleDraft: an entry
                        component for the page's own fields, then one component
                        per StreamField block.

Scope: the live (published) content of live pages, as the model tables hold it.
When a page has a newer draft than its live revision, the fields that differ go
in `meta.draft`. A `sqlite:///` URL needs nothing beyond the standard library;
`postgresql://` needs `pip install "toadshade[wagtail]"` (psycopg) and is written
against Postgres's catalog but has not been run against a real Postgres yet.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import html
import json
import os
import re
import sys
from pathlib import Path
from typing import Iterator
from urllib.parse import unquote, urlparse

from .. import __version__
from .base import BundleDraft, Exporter, add_layout_argument, command_line, markdown_for, slugify, type_slug
from .drupal import _inside, html_to_markdown

# --------------------------------------------------------------------------
# 1. Reading the database — the fetch layer, free of Toadshade
# --------------------------------------------------------------------------


def connect(dsn: str):
    """Open a DB-API connection from `sqlite:///path.db` or
    `postgresql://user:pass@host:port/db` (password may also come from
    WAGTAIL_DB_PASSWORD)."""
    parsed = urlparse(dsn)
    if parsed.scheme == "sqlite":
        import sqlite3  # noqa: PLC0415

        path = dsn.split("://", 1)[1]
        return sqlite3.connect(path[1:] if path.startswith("/") else path)
    if parsed.scheme in ("postgresql", "postgres"):
        try:
            import psycopg  # noqa: PLC0415
        except ImportError as exc:  # pragma: no cover - environment-specific
            raise SystemExit(
                "Reading Postgres needs psycopg:\n    pip install 'toadshade[wagtail]'"
            ) from exc
        password = (unquote(parsed.password) if parsed.password is not None
                    else os.environ.get("WAGTAIL_DB_PASSWORD", ""))
        return psycopg.connect(
            host=parsed.hostname or "localhost", port=parsed.port or 5432,
            user=unquote(parsed.username or ""), password=password,
            dbname=parsed.path.lstrip("/"),
        )
    raise SystemExit(f"unsupported database URL {dsn!r}; use sqlite:///path.db or postgresql://user@host/db")


def _plain(value):
    """Database values as JSON-friendly Python values."""
    if isinstance(value, memoryview):
        value = bytes(value)
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, _dt.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=_dt.timezone.utc)
        return value.isoformat()
    if isinstance(value, _dt.date):
        return value.isoformat()
    return value


def _timestamp(value):
    """Django's SQLite datetimes ('2026-10-14 06:43:19.045000', stored in UTC)
    as ISO 8601 with an explicit offset; other values pass through `_plain`."""
    value = _plain(value)
    if isinstance(value, str) and re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}", value):
        value = value.replace(" ", "T", 1)
        if not re.search(r"(Z|[+-]\d{2}:?\d{2})$", value):
            value += "+00:00"
    return value


def _is_stream(value) -> bool:
    """A StreamField value: a list whose items are {"type", "value"} blocks."""
    return isinstance(value, list) and all(
        isinstance(item, dict) and "type" in item and "value" in item for item in value
    )


class WagtailDatabase:
    """Wagtail's SQL storage, read directly. Yields plain dicts."""

    def __init__(self, connection, image_table: str = "wagtailimages_image",
                 document_table: str = "wagtaildocs_document"):
        self.connection = connection
        self.image_table = image_table
        self.document_table = document_table
        self.dialect = "sqlite" if type(connection).__module__.startswith("sqlite3") else "postgres"
        self._tables = None
        self._columns: dict = {}
        self._foreign_keys: dict = {}
        self._content_types = None
        self._site = None
        self._pages = None

    # -- plumbing ---------------------------------------------------------

    def query(self, sql: str, params=()) -> list:
        if self.dialect == "postgres":
            sql = sql.replace("?", "%s")
        cursor = self.connection.cursor()
        cursor.execute(sql, params)
        names = [column[0] for column in cursor.description or []]
        rows = [dict(zip(names, (_plain(v) for v in row))) for row in cursor.fetchall()]
        cursor.close()
        return rows

    def tables(self) -> set:
        if self._tables is None:
            if self.dialect == "sqlite":
                rows = self.query("SELECT name FROM sqlite_master WHERE type = 'table'")
            else:
                rows = self.query("SELECT table_name AS name FROM information_schema.tables "
                                  "WHERE table_schema = current_schema()")
            self._tables = {row["name"] for row in rows}
        return self._tables

    def columns(self, table: str) -> dict:
        """Column name to declared type, lower-cased."""
        if table not in self._columns:
            if self.dialect == "sqlite":
                rows = self.query(f'PRAGMA table_info("{table}")')
                self._columns[table] = {row["name"]: (row["type"] or "").lower() for row in rows}
            else:
                rows = self.query("SELECT column_name, data_type FROM information_schema.columns "
                                  "WHERE table_schema = current_schema() AND table_name = ?", (table,))
                self._columns[table] = {row["column_name"]: row["data_type"].lower() for row in rows}
        return self._columns[table]

    def foreign_keys(self, table: str) -> dict:
        """Column name to the table it references. Django declares these."""
        if table not in self._foreign_keys:
            if self.dialect == "sqlite":
                rows = self.query(f'PRAGMA foreign_key_list("{table}")')
                self._foreign_keys[table] = {row["from"]: row["table"] for row in rows}
            else:
                rows = self.query(
                    "SELECT kcu.column_name, ccu.table_name AS foreign_table "
                    "FROM information_schema.table_constraints tc "
                    "JOIN information_schema.key_column_usage kcu ON tc.constraint_name = kcu.constraint_name "
                    "JOIN information_schema.constraint_column_usage ccu ON ccu.constraint_name = tc.constraint_name "
                    "WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_name = ?", (table,))
                self._foreign_keys[table] = {row["column_name"]: row["foreign_table"] for row in rows}
        return self._foreign_keys[table]

    # -- site-wide facts --------------------------------------------------

    def content_types(self) -> dict:
        if self._content_types is None:
            self._content_types = {
                row["id"]: (row["app_label"], row["model"])
                for row in self.query("SELECT id, app_label, model FROM django_content_type")
            }
        return self._content_types

    def site(self) -> dict:
        """The default Site: hostname, port, name, and its root page's url_path."""
        if self._site is None:
            rows = self.query("SELECT s.id, s.hostname, s.port, s.site_name, s.root_page_id, p.url_path "
                              "FROM wagtailcore_site s JOIN wagtailcore_page p ON p.id = s.root_page_id "
                              "ORDER BY s.is_default_site DESC, s.id LIMIT 1")
            if rows:
                self._site = rows[0]
            else:  # no Site row: treat the first depth-2 page as the root
                rows = self.query("SELECT id, url_path FROM wagtailcore_page WHERE depth = 2 ORDER BY path LIMIT 1")
                self._site = {"root_page_id": rows[0]["id"] if rows else None,
                              "url_path": rows[0]["url_path"] if rows else "/"}
        return self._site

    def alias_for(self, url_path: str) -> str:
        """`/home/projects/toadshade/` to `/projects/toadshade`: the Site root's
        own url_path is not part of the public URL."""
        root = self.site().get("url_path") or "/"
        if url_path.startswith(root):
            url_path = url_path[len(root):]
        return "/" + url_path.strip("/") if url_path.strip("/") else "/"

    # -- pages ------------------------------------------------------------

    def page_rows(self) -> list:
        """Every page below the tree root, in tree order."""
        if self._pages is None:
            self._pages = self.query("SELECT * FROM wagtailcore_page WHERE depth > 1 ORDER BY path")
        return self._pages

    def pages(self, models=None, include_unpublished: bool = False) -> Iterator[dict]:
        for row in self.page_rows():
            if not include_unpublished and not row["live"]:
                continue
            app, model = self.content_types().get(row["content_type_id"], ("", ""))
            if models and model not in models and f"{app}.{model}" not in models:
                continue
            yield self.record(row, app, model)

    def specific(self, row: dict, app: str, model: str) -> dict:
        """The page model's own row, with the FK and type information needed
        to read it: `fields`, `kinds` (scalar, image, document, page, stream)."""
        table = f"{app}_{model}"
        fields, kinds = {}, {}
        if table not in self.tables():
            return {"fields": fields, "kinds": kinds}
        rows = self.query(f'SELECT * FROM "{table}" WHERE page_ptr_id = ?', (row["id"],))
        if not rows:
            return {"fields": fields, "kinds": kinds}
        types, references = self.columns(table), self.foreign_keys(table)
        for column, value in rows[0].items():
            if column == "page_ptr_id":
                continue
            target = references.get(column)
            if target == self.image_table:
                fields[column[:-3] if column.endswith("_id") else column] = self.image(value)
                kinds[column[:-3] if column.endswith("_id") else column] = "image"
                continue
            if target == self.document_table:
                fields[column[:-3] if column.endswith("_id") else column] = self.document(value)
                kinds[column[:-3] if column.endswith("_id") else column] = "document"
                continue
            if target == "wagtailcore_page":
                name = column[:-3] if column.endswith("_id") else column
                fields[name] = self.page_alias(value)
                kinds[name] = "page"
                continue
            declared = types.get(column, "")
            if isinstance(value, str) and declared in ("text", "jsonb", "json") and value[:1] in "[{":
                try:
                    parsed = json.loads(value)
                except ValueError:
                    parsed = None
                if _is_stream(parsed):
                    fields[column], kinds[column] = parsed, "stream"
                    continue
            if _is_stream(value):
                fields[column], kinds[column] = value, "stream"
                continue
            if declared == "bool" and value in (0, 1):
                value = bool(value)
            elif declared in ("datetime", "timestamp with time zone", "timestamp without time zone"):
                value = _timestamp(value)
            fields[column], kinds[column] = value, "scalar"
        return {"fields": fields, "kinds": kinds}

    def record(self, row: dict, app: str, model: str) -> dict:
        page = {
            "id": row["id"],
            "app": app,
            "model": model,
            "title": row["title"],
            "slug": row["slug"],
            "url_path": row["url_path"],
            "alias": self.alias_for(row["url_path"]),
            "depth": row["depth"],
            "live": bool(row["live"]),
            "has_unpublished_changes": bool(row["has_unpublished_changes"]),
            "show_in_menus": bool(row["show_in_menus"]),
            "seo_title": row.get("seo_title") or "",
            "search_description": row.get("search_description") or "",
            "first_published_at": _timestamp(row.get("first_published_at")),
            "last_published_at": _timestamp(row.get("last_published_at")),
            "latest_revision_created_at": _timestamp(row.get("latest_revision_created_at")),
            "go_live_at": _timestamp(row.get("go_live_at")),
            "expire_at": _timestamp(row.get("expire_at")),
            "locked": bool(row.get("locked")),
            "owner_id": row.get("owner_id"),
            "locale": self.locale(row.get("locale_id")),
            "translation_key": row.get("translation_key"),
            "alias_of": self.page_alias(row["alias_of_id"]) if row.get("alias_of_id") else None,
            "revisions": self.revision_count(row["id"]),
        }
        page.update(self.specific(row, app, model))
        page["draft"] = self.draft(row)
        return page

    def locale(self, locale_id):
        if locale_id is None or "wagtailcore_locale" not in self.tables():
            return None
        rows = self.query("SELECT language_code FROM wagtailcore_locale WHERE id = ?", (locale_id,))
        return rows[0]["language_code"] if rows else None

    def page_alias(self, page_id):
        """A page id to its public alias, or None when the page is gone."""
        if page_id is None:
            return None
        rows = self.query("SELECT url_path, depth FROM wagtailcore_page WHERE id = ?", (page_id,))
        if not rows:
            return None
        if rows[0]["depth"] == 1:
            return "<tree root>"   # Wagtail's invisible root, never a page; permissions hang off it
        return self.alias_for(rows[0]["url_path"])

    def page_aliases(self) -> list:
        return [self.alias_for(row["url_path"]) for row in self.page_rows()]

    # -- revisions --------------------------------------------------------

    def revision_count(self, page_id) -> int:
        if "wagtailcore_revision" not in self.tables():
            return 0
        rows = self.query("SELECT count(*) AS n FROM wagtailcore_revision WHERE object_id = ?", (str(page_id),))
        return rows[0]["n"] if rows else 0

    def revision_content(self, revision_id):
        if revision_id is None or "wagtailcore_revision" not in self.tables():
            return None
        rows = self.query("SELECT content FROM wagtailcore_revision WHERE id = ?", (revision_id,))
        if not rows:
            return None
        content = rows[0]["content"]
        return json.loads(content) if isinstance(content, str) else content

    #: Revision keys that change on every save without being content.
    BOOKKEEPING = {
        "pk", "path", "depth", "numchild", "url_path", "content_type", "live", "has_unpublished_changes",
        "first_published_at", "last_published_at", "latest_revision", "latest_revision_created_at",
        "live_revision", "expired", "locked", "locked_at", "locked_by", "owner", "locale",
        "translation_key", "alias_of", "wagtail_admin_comments",
    }

    def draft(self, row: dict):
        """The fields of the latest revision that differ from the live one, when
        a page has unsaved-to-live edits. None otherwise."""
        live_id, latest_id = row.get("live_revision_id"), row.get("latest_revision_id")
        if not row.get("has_unpublished_changes") or latest_id is None or latest_id == live_id:
            return None
        live, latest = self.revision_content(live_id) or {}, self.revision_content(latest_id) or {}
        changed = {}
        for key in sorted(set(live) | set(latest)):
            if key in self.BOOKKEEPING or live.get(key) == latest.get(key):
                continue
            value = latest.get(key)
            if isinstance(value, str) and value[:1] in "[{":
                try:
                    parsed = json.loads(value)
                    value = parsed if _is_stream(parsed) else value
                except ValueError:
                    pass
            changed[key] = value
        return changed or None

    # -- images and documents --------------------------------------------

    def image(self, image_id):
        """One image library row, with its tags and rendition filter specs."""
        if image_id is None:
            return None
        rows = self.query(f'SELECT * FROM "{self.image_table}" WHERE id = ?', (image_id,))
        if not rows:
            return None
        image = rows[0]
        focal = {k: image.get(f"focal_point_{k}") for k in ("x", "y", "width", "height")}
        record = {
            "id": image["id"], "title": image.get("title") or "", "file": image.get("file") or "",
            "width": image.get("width"), "height": image.get("height"),
            "file_size": image.get("file_size"), "file_hash": image.get("file_hash") or "",
            "description": image.get("description") or "", "created_at": _timestamp(image.get("created_at")),
            "collection_id": image.get("collection_id"),
            "focal_point": focal if any(v is not None for v in focal.values()) else None,
            "tags": self.tags(image["id"]),
            "renditions": self.renditions(image["id"]),
        }
        return record

    def renditions(self, image_id) -> list:
        table = f"{self.image_table.rsplit('_', 1)[0]}_rendition"
        if table not in self.tables():
            return []
        rows = self.query(f'SELECT filter_spec FROM "{table}" WHERE image_id = ? ORDER BY id', (image_id,))
        return sorted({row["filter_spec"] for row in rows})

    def tags(self, image_id) -> list:
        if "taggit_taggeditem" not in self.tables():
            return []
        rows = self.query(
            "SELECT t.name FROM taggit_taggeditem ti JOIN taggit_tag t ON t.id = ti.tag_id "
            "JOIN django_content_type ct ON ct.id = ti.content_type_id "
            "WHERE ti.object_id = ? AND ct.model = 'image' ORDER BY t.name", (image_id,))
        return [row["name"] for row in rows]

    def document(self, document_id):
        if document_id is None or self.document_table not in self.tables():
            return None
        rows = self.query(f'SELECT id, title, file FROM "{self.document_table}" WHERE id = ?', (document_id,))
        return rows[0] if rows else None


# --------------------------------------------------------------------------
# 2. Rich text: Wagtail's stored form into real URLs
# --------------------------------------------------------------------------

#: Draftail's per-block bookkeeping attribute. Not content.
BLOCK_KEY = re.compile(r'\s+data-block-key="[^"]*"')
TAG = re.compile(r"<(a|embed)\b([^>]*)>", re.I)
ATTR = re.compile(r'([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*"([^"]*)"')
HTMLISH = re.compile(r"<[a-zA-Z][^>]*>")


def _attrs(markup: str) -> dict:
    return {m.group(1).lower(): html.unescape(m.group(2)) for m in ATTR.finditer(markup)}


def expand_rich_text(markup: str, page_url, image, document) -> str:
    """Wagtail stores `<a linktype="page" id="4">` and
    `<embed embedtype="image" id="2" format="left" alt="…"/>` and expands them
    when rendering. Do the same with callbacks: `page_url(id)` returns a URL,
    `image(id, alt)` returns an `<img>` tag or '', `document(id)` a URL."""

    def replace(match):
        tag, attrs = match.group(1).lower(), _attrs(match.group(2))
        if tag == "a" and attrs.get("linktype") == "page":
            url = page_url(attrs.get("id"))
            return f'<a href="{html.escape(url or "#")}">'
        if tag == "a" and attrs.get("linktype") == "document":
            url = document(attrs.get("id"))
            return f'<a href="{html.escape(url or "#")}">'
        if tag == "embed" and attrs.get("embedtype") == "image":
            return image(attrs.get("id"), attrs.get("alt", ""), attrs.get("format", ""))
        if tag == "embed" and attrs.get("embedtype") == "media":
            url = attrs.get("url", "")
            return f'<p><a href="{html.escape(url)}">{html.escape(url)}</a></p>'
        return match.group(0)

    return TAG.sub(replace, BLOCK_KEY.sub("", markup or ""))


# --------------------------------------------------------------------------
# 3. Pages into bundles
# --------------------------------------------------------------------------

#: Struct keys whose integer value is an image id. Wagtail's own ImageBlock
#: and ImageChooserBlock use `image`; a project's blocks may add names.
IMAGE_KEYS = {"image"}
#: Struct keys whose value is preformatted text, shown monospaced.
CODE_KEYS = {"code"}
#: Markdown's "which language" slot follows the fence; these keys name it.
LANGUAGE_KEYS = {"language", "lang"}
NOT_FOR_REVIEWERS = {"body_html", "format"}


def humanize(name: str) -> str:
    words = name.replace("_", " ").replace("-", " ").strip()
    return words[:1].upper() + words[1:]


def default_type(model: str) -> str:
    """`postpage` as `post`, `archivepage` as `archive`; a model that is just
    `page` stays `page`."""
    stem = model[:-4] if model.endswith("page") and len(model) > 4 else model
    return slugify(stem, fallback="page")


class _WagtailBundleBuilder:
    """Builds one page's component list, collecting its asset bytes."""

    def __init__(self, exporter: "WagtailToToadshade"):
        self.exporter = exporter
        self.count = 0
        self.assets: dict = {}
        self.asset_meta: dict = {}
        self.block_ids: dict = {}
        self.block_kinds: dict = {}
        self.notes: list = []
        self._by_source: dict = {}

    def next_id(self) -> str:
        self.count += 1
        return f"s{self.count}"

    # -- the page's own fields --------------------------------------------

    def entry(self, page: dict) -> tuple:
        """The entry component and the StreamField columns left for `blocks`."""
        props: dict = {"title": page["title"]}
        if page.get("seo_title"):
            props["seo_title"] = page["seo_title"]
        if page.get("search_description"):
            props["search_description"] = page["search_description"]
        streams = []
        fields, kinds = page.get("fields") or {}, page.get("kinds") or {}
        alts = {k: v for k, v in fields.items() if kinds.get(k) == "scalar"
                and (k.endswith("_alt") or k.endswith("_alt_text"))}
        for name, value in fields.items():
            kind = kinds.get(name, "scalar")
            if kind == "stream":
                streams.append((name, value))
            elif kind == "image":
                alt_key = next((k for k in (f"{name}_alt", f"{name}_alt_text") if k in alts), None)
                alt = alts.get(alt_key) if alt_key else None
                self.image_prop(props, name, value, alt or None)  # an empty column means "none given"
            elif kind == "document":
                self.document_prop(props, name, value)
            elif name in alts:
                continue  # consumed as the image's alt text
            else:
                props[name] = value
        return {"id": self.next_id(), "type": self.exporter.type_for(page), "props": props}, streams

    def image_prop(self, props: dict, name: str, image, alt) -> None:
        if image is None:
            return
        asset = self.asset_for_image(image)
        if alt is None:
            fallback = image.get("description") or image.get("title") or ""
            if fallback:
                self.notes.append(f"{name}: alt text taken from the image's "
                                  f"{'description' if image.get('description') else 'title'}")
            alt = fallback
        if asset:
            props[name] = {"$asset": asset, "alt": alt}
        else:
            props[f"{name}_url"] = self.exporter.media_url(image.get("file", ""))
            self.exporter.gaps.add("unresolved-asset", "image",
                                   note=f"image file not found under --media-dir; written as {name}_url")
            if alt:
                props[f"{name}_alt"] = alt

    def document_prop(self, props: dict, name: str, document) -> None:
        if document is None:
            return
        path = _inside(self.exporter.media_dir, document.get("file", ""))
        asset = self.asset(path)
        if asset:
            props[name] = {"$asset": asset, "title": document.get("title", "")}
        else:
            props[f"{name}_url"] = self.exporter.media_url(document.get("file", ""))
            self.exporter.gaps.add("unresolved-asset", "document",
                                   note=f"document file not found under --media-dir; written as {name}_url")

    # -- StreamField blocks -----------------------------------------------

    def blocks(self, stream: list, field: str) -> list:
        components = []
        for block in stream:
            component = self.block(block)
            if component is not None:
                components.append(component)
                if block.get("id"):
                    self.block_ids[component["id"]] = block["id"]
        return components

    def block(self, block: dict):
        btype = block.get("type") or "block"
        value = block.get("value")
        component = {"id": self.next_id(), "type": slugify(btype, fallback="block"), "label": humanize(btype)}
        props: dict = {}
        slots: dict = {}

        if isinstance(value, str):
            if HTMLISH.search(value):
                self.rich_text(props, slots, value)
                kind = "rich-text"
            else:
                props["body"] = value
                kind = "text"
        elif isinstance(value, dict):
            kind = "struct"
            self.struct(props, slots, value)
        elif isinstance(value, list):
            if _is_stream(value):
                kind = "stream"
                children = self.blocks(value, btype)
                if children:
                    slots["items"] = children
            else:
                kind = "list"
                props["items"] = value
        else:
            kind = "scalar"
            props["value"] = value
        self.block_kinds.setdefault(btype, kind)

        component["props"] = props
        if slots:
            component["slots"] = slots
        return component

    def struct(self, props: dict, slots: dict, value: dict) -> None:
        for key, item in value.items():
            if key in IMAGE_KEYS and isinstance(item, int):
                image = self.exporter.database.image(item)
                # Decorative means an empty alt on purpose; otherwise a missing
                # alt_text falls back to the image library's description.
                alt = "" if value.get("decorative") else (value.get("alt_text") or None)
                self.image_prop(props, key, image, alt)
            elif key == "alt_text":
                continue  # folded into the image reference above
            elif key in CODE_KEYS and isinstance(item, str):
                # The code *is* this block's body. Written as `body` (the one
                # prop name the preview shows as prose rather than as a details
                # row) with `format: text/plain`, plus a `<pre>` body_html so the
                # preview keeps the whitespace. SPEC section 5 has no
                # preformatted-text convention of its own; this is the workaround.
                code = item.replace("\r\n", "\n")
                props["body"] = code
                props["format"] = "text/plain"
                language = next((value[k] for k in LANGUAGE_KEYS if value.get(k)), "")
                cls = f' class="language-{html.escape(str(language))}"' if language else ""
                props["body_html"] = f"<pre><code{cls}>{html.escape(code)}</code></pre>"
            elif isinstance(item, str) and HTMLISH.search(item):
                self.rich_text(props, slots, item, key)
            elif _is_stream(item):
                children = self.blocks(item, key)
                if children:
                    slots[key] = children
            else:
                props[key] = item

    def rich_text(self, props: dict, slots: dict, markup: str, key: str = "body") -> None:
        images: list = []
        exporter = self.exporter

        def embed(image_id, alt, _format):
            image = exporter.database.image(int(image_id)) if str(image_id).isdigit() else None
            asset = self.asset_for_image(image) if image else None
            if not asset:
                return ""
            alt = alt or image.get("description") or image.get("title") or ""
            images.append({"id": self.next_id(), "type": "image",
                           "props": {"image": {"$asset": asset, "alt": alt}}})
            return f'<img src="{asset}" alt="{html.escape(alt)}">'

        def document(document_id):
            doc = exporter.database.document(int(document_id)) if str(document_id).isdigit() else None
            if not doc:
                return None
            asset = self.asset(_inside(exporter.media_dir, doc.get("file", "")))
            return asset or exporter.media_url(doc.get("file", ""))

        expanded = expand_rich_text(markup, exporter.database.page_alias, embed, document)
        markdown = html_to_markdown(expanded)
        if key == "body":
            props["body"], props["body_html"], props["format"] = markdown, expanded, "wagtail-richtext"
        else:
            props[key] = markdown
            props[f"{key}_html"] = expanded
        if images:
            slots["images" if key == "body" else f"{key}_images"] = images

    # -- assets -----------------------------------------------------------

    def asset_for_image(self, image: dict):
        if image and image.get("id") is not None:
            self.exporter.used_images.add(image["id"])
        path = _inside(self.exporter.media_dir, image.get("file", "")) if image else None
        asset = self.asset(path)
        if asset:
            self.asset_meta[asset] = {
                k: v for k, v in image.items()
                if k in ("id", "title", "description", "width", "height", "file_size", "file_hash",
                         "created_at", "focal_point", "tags", "renditions", "collection_id")
                and v not in (None, "", [], {})
            }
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


def wagtail_markdown(draft: BundleDraft) -> str:
    """The human layer: no HTML or format names, labels as headings, and code
    blocks as fenced Markdown rather than a one-line `**code:**` prop."""

    def for_reviewers(components):
        out = []
        for component in components:
            component = dict(component)
            props = {k: v for k, v in (component.get("props") or {}).items() if k not in NOT_FOR_REVIEWERS}
            original = component.get("props") or {}
            if original.get("format") == "text/plain" and isinstance(props.get("body"), str):
                language = next((original[k] for k in LANGUAGE_KEYS if original.get(k)), "")
                for k in LANGUAGE_KEYS:
                    props.pop(k, None)
                props["body"] = f"```{language}\n{props['body']}\n```"
            if component.get("label") and not (props.get("heading") or props.get("title")):
                props = {"heading": component["label"], **props}
            component["props"] = props
            if component.get("slots"):
                component["slots"] = {name: for_reviewers(children)
                                      for name, children in component["slots"].items()}
            out.append(component)
        return out

    return markdown_for(BundleDraft(slug=draft.slug, title=draft.title, alias=draft.alias,
                                    components=for_reviewers(draft.components)))


class WagtailToToadshade(Exporter):
    """One live page, one bundle, filed by page model (or by its URL with
    `--layout url`)."""

    name = "wagtail-to-toadshade"
    system = "wagtail"

    def __init__(self, source, root, media_dir=None, media_url="/media/", models=None,
                 types=None, sections=None, include_unpublished=False, stop_after=None,
                 image_table="wagtailimages_image", layout="type", site_dir=None):
        super().__init__(source, root, layout)
        #: Where `write_site_sidecars` writes, when asked: a path, or True for
        #: the tree's own `_site/`. None writes no sidecars.
        self.sidecars = site_dir
        self.image_table = image_table
        self.database = source if isinstance(source, WagtailDatabase) else WagtailDatabase(source, image_table)
        self.media_dir = Path(media_dir) if media_dir else None
        self._media_url = media_url.rstrip("/") + "/"
        self.models = set(models) if models else None
        self.types = dict(types or {})
        self.sections = dict(sections or {})
        self.include_unpublished = include_unpublished
        self.stop_after = stop_after
        self._sibling_order = None
        #: Image ids any exported page referenced; `write_site_sidecars` uses
        #: it to tell library images no page uses.
        self.used_images: set = set()

    # -- fetch ------------------------------------------------------------

    def fetch(self) -> Iterator[dict]:
        count = 0
        for page in self.database.pages(self.models, self.include_unpublished):
            if self.stop_after and count >= self.stop_after:
                return
            count += 1
            yield page

    # -- write ------------------------------------------------------------

    def type_for(self, page: dict) -> str:
        return (self.types.get(page["model"]) or self.types.get(f"{page['app']}.{page['model']}")
                or default_type(page["model"]))

    def media_url(self, relative: str) -> str:
        return self._media_url + relative.lstrip("/")

    def to_bundle(self, page: dict) -> BundleDraft | None:
        builder = _WagtailBundleBuilder(self)
        entry, streams = builder.entry(page)
        components = [entry]
        stream_fields = {}
        for field, stream in streams:
            children = builder.blocks(stream, field)
            stream_fields[field] = [c["id"] for c in children]
            components.extend(children)

        bundle_type = self.type_for(page)
        directory, slug = self.place(page["alias"], page["app"], page["model"], type=bundle_type)
        parent, order = self.hierarchy(page)

        site = self.database.site()
        meta = {
            "source": f"wagtail:page:{page['id']}",
            "generator": f"{self.name} {__version__}",
            "site": f"{site.get('hostname')}:{site.get('port')}" if site.get("hostname") else None,
            "model": f"{page['app']}.{page['model']}",
            "page_id": page["id"],
            "slug": page["slug"],
            "url_path": page["url_path"],
            "live": page["live"],
            "has_unpublished_changes": page["has_unpublished_changes"] or None,
            "show_in_menus": page["show_in_menus"] or None,
            "first_published_at": page["first_published_at"],
            "last_published_at": page["last_published_at"],
            "latest_revision_created_at": page["latest_revision_created_at"],
            "go_live_at": page["go_live_at"],
            "expire_at": page["expire_at"],
            "locked": page["locked"] or None,
            "owner": page["owner_id"],
            "locale": page["locale"],
            "translation_key": page["translation_key"],
            "alias_of": page["alias_of"],
            "revisions": page["revisions"] or None,
            "draft": page["draft"],
            "stream_fields": stream_fields or None,
            "blocks": builder.block_ids or None,
            "block_kinds": builder.block_kinds or None,
            "assets": builder.asset_meta or None,
            "notes": builder.notes or None,
        }
        meta = {k: v for k, v in meta.items() if v not in (None, "")}

        draft = BundleDraft(
            slug=slug,
            title=page["title"] or f"{page['model']} {page['id']}",
            alias=page["alias"],
            type=type_slug(bundle_type, "page"),
            components=components,
            assets=builder.assets,
            meta=meta,
            directory=directory,
            parent=parent,
            order=order,
        )
        draft.markdown = wagtail_markdown(draft)
        return draft

    def hierarchy(self, page: dict) -> tuple:
        """(`parent`, `order`) from the materialized tree: the parent page's
        alias (none for the site root, whose parent is Wagtail's invisible
        root) and the page's 1-based position among its siblings in tree
        order, which is the order Wagtail shows them in."""
        if self._sibling_order is None:
            self._sibling_order = {}
            counters: dict = {}
            for row in self.database.page_rows():
                parent_path = row["path"][:-4]
                counters[parent_path] = counters.get(parent_path, 0) + 1
                self._sibling_order[row["id"]] = counters[parent_path]
        parent = None
        if page["depth"] > 2:
            parent_url_path = page["url_path"].rstrip("/").rsplit("/", 1)[0] + "/"
            parent = self.database.alias_for(parent_url_path)
        return parent, self._sibling_order.get(page["id"])

    def placement_paths(self) -> list:
        return self.database.page_aliases()

    # -- the tree: manifest and sidecars -----------------------------------

    def source_info(self) -> dict:
        site = self.database.site()
        url = None
        if site.get("hostname"):
            port = site.get("port")
            url = f"http{'s' if port == 443 else ''}://{site['hostname']}" + (
                f":{port}" if port not in (None, 80, 443) else "")
        return {"version": None, "name": site.get("site_name") or site.get("hostname") or None, "url": url}

    def snapshot_info(self) -> dict:
        return {"taken": None, "description": f"{self.system} database read live"}

    def flags(self) -> dict:
        return {
            "models": sorted(self.models) if self.models else None,
            "types": self.types or None,
            "sections": self.sections or None,
            "include_unpublished": self.include_unpublished,
            "image_table": self.image_table,
            "media_dir": self.media_dir is not None,
            "site_dir": str(self.sidecars) if self.sidecars else None,
            "stop_after": self.stop_after,
        }

    def finish(self) -> dict:
        if self.sidecars:
            target = self.site_dir if self.sidecars is True else Path(self.sidecars)
            written = write_site_sidecars(self.database, target, self.media_dir, self.used_images)
            self.sidecar_counts = written
            for name in written:
                path = target / name
                try:
                    relative = path.resolve().relative_to(self.root.resolve()).as_posix()
                except ValueError:
                    relative = str(path)
                self.site_other.append(relative)
        return super().finish()


# --------------------------------------------------------------------------
# 4. Site-wide sidecars: what no page bundle can hold
# --------------------------------------------------------------------------

#: `auth_user` columns that are account data rather than a credential.
USER_COLUMNS = ("id", "username", "email", "first_name", "last_name", "is_staff", "is_superuser",
                "is_active", "date_joined", "last_login")


def write_site_sidecars(database: WagtailDatabase, site_dir, media_dir=None, used_images=(),
                        generator: str = "wagtail-to-toadshade") -> dict:
    """Write JSON files under `site_dir` for the things Toadshade 0.1 has no
    bundle for: the Site rows, menus, redirects, users and groups, image
    tags, the image library (with the originals no page references), and
    every page's revision history. Returns {file: item count}.

    The password hash is left out on purpose: a sidecar is for reading and
    sharing, and a destination that needs logins creates them.
    """
    site_dir = Path(site_dir)
    media_dir = Path(media_dir) if media_dir else None
    tables = database.tables()
    written: dict = {}

    def dump(name: str, data, count: int) -> None:
        path = site_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        written[name] = count

    stamp = {"generator": f"{generator} {__version__}", "generated": _dt.datetime.now(_dt.timezone.utc)
             .isoformat(timespec="seconds")}

    # site.json: Site rows, locales, collections, workflows
    sites = []
    for row in database.query("SELECT * FROM wagtailcore_site ORDER BY id"):
        sites.append({**row, "root_page_alias": database.page_alias(row.get("root_page_id")),
                      "is_default_site": bool(row.get("is_default_site"))})
    locales = database.query("SELECT * FROM wagtailcore_locale ORDER BY id") if "wagtailcore_locale" in tables else []
    collections = database.query("SELECT id, path, depth, name FROM wagtailcore_collection ORDER BY path") \
        if "wagtailcore_collection" in tables else []
    workflows = []
    if "wagtailcore_workflow" in tables:
        for wf in database.query("SELECT * FROM wagtailcore_workflow ORDER BY id"):
            tasks = database.query(
                "SELECT t.id, t.name, t.active FROM wagtailcore_workflowtask wt "
                "JOIN wagtailcore_task t ON t.id = wt.task_id WHERE wt.workflow_id = ? ORDER BY wt.sort_order", (wf["id"],)) \
                if "wagtailcore_workflowtask" in tables else []
            pages = database.query("SELECT page_id FROM wagtailcore_workflowpage WHERE workflow_id = ?", (wf["id"],)) \
                if "wagtailcore_workflowpage" in tables else []
            workflows.append({**wf, "active": bool(wf.get("active")), "tasks": tasks,
                              "pages": [database.page_alias(p["page_id"]) for p in pages]})
    dump("site.json", {**stamp, "sites": sites, "locales": locales, "collections": collections,
                       "workflows": workflows}, len(sites))

    # menus.json: the one menu Wagtail stores, as a flag on pages
    main_menu = [{"title": row["title"], "alias": database.alias_for(row["url_path"]), "page_id": row["id"]}
                 for row in database.page_rows() if row["show_in_menus"] and row["live"]]
    dump("menus.json", {**stamp, "source": "wagtailcore_page.show_in_menus, in tree order",
                        "menus": {"main": main_menu}}, len(main_menu))

    # redirects.json: wagtail.contrib.redirects rows
    redirects = []
    if "wagtailredirects_redirect" in tables:
        for row in database.query("SELECT * FROM wagtailredirects_redirect ORDER BY id"):
            redirects.append({"old_path": row.get("old_path"), "is_permanent": bool(row.get("is_permanent")),
                              "to_url": row.get("redirect_link") or None,
                              "to_page": database.page_alias(row.get("redirect_page_id")),
                              "site_id": row.get("site_id")})
    dump("redirects.json", {**stamp, "source": "wagtailredirects_redirect", "redirects": redirects}, len(redirects))

    # users.json and groups.json
    users, groups = [], []
    if "auth_user" in tables:
        columns = [c for c in USER_COLUMNS if c in database.columns("auth_user")]
        for row in database.query(f"SELECT {', '.join(columns)} FROM auth_user ORDER BY id"):
            user = {k: (bool(v) if k.startswith("is_") else _timestamp(v)) for k, v in row.items()}
            if "auth_user_groups" in tables:
                user["groups"] = [g["name"] for g in database.query(
                    "SELECT g.name FROM auth_user_groups ug JOIN auth_group g ON g.id = ug.group_id "
                    "WHERE ug.user_id = ? ORDER BY g.name", (row["id"],))]
            if "wagtailusers_userprofile" in tables:
                profile = database.query("SELECT * FROM wagtailusers_userprofile WHERE user_id = ?", (row["id"],))
                if profile:
                    user["profile"] = {k: v for k, v in profile[0].items() if k not in ("id", "user_id")}
            users.append(user)
    if "auth_group" in tables:
        for group in database.query("SELECT id, name FROM auth_group ORDER BY id"):
            page_perms = database.query(
                "SELECT p.codename, gp.page_id FROM wagtailcore_grouppagepermission gp "
                "JOIN auth_permission p ON p.id = gp.permission_id WHERE gp.group_id = ? ORDER BY gp.id", (group["id"],)) \
                if "wagtailcore_grouppagepermission" in tables else []
            collection_perms = database.query(
                "SELECT p.codename, gc.collection_id FROM wagtailcore_groupcollectionpermission gc "
                "JOIN auth_permission p ON p.id = gc.permission_id WHERE gc.group_id = ? ORDER BY gc.id", (group["id"],)) \
                if "wagtailcore_groupcollectionpermission" in tables else []
            model_perms = database.query(
                "SELECT p.codename FROM auth_group_permissions gp JOIN auth_permission p ON p.id = gp.permission_id "
                "WHERE gp.group_id = ? ORDER BY p.codename", (group["id"],)) if "auth_group_permissions" in tables else []
            groups.append({**group,
                           "page_permissions": [{"permission": r["codename"], "page": database.page_alias(r["page_id"])
                                                 or f"page:{r['page_id']}"} for r in page_perms],
                           "collection_permissions": [{"permission": r["codename"], "collection_id": r["collection_id"]}
                                                      for r in collection_perms],
                           "model_permissions": [r["codename"] for r in model_perms]})
    dump("users.json", {**stamp, "note": "password hashes left out on purpose", "users": users}, len(users))
    dump("groups.json", {**stamp, "groups": groups}, len(groups))

    # taxonomy/image-tags.json
    tags = []
    if "taggit_tag" in tables:
        for tag in database.query("SELECT id, name, slug FROM taggit_tag ORDER BY name"):
            images = database.query(
                "SELECT ti.object_id FROM taggit_taggeditem ti JOIN django_content_type ct ON ct.id = ti.content_type_id "
                "WHERE ti.tag_id = ? AND ct.model = 'image' ORDER BY ti.object_id", (tag["id"],))
            tags.append({**tag, "images": [r["object_id"] for r in images]})
    dump("taxonomy/image-tags.json", {**stamp, "source": "taggit, applied to wagtailimages", "tags": tags}, len(tags))

    # images.json and images/: the whole library; originals no page references
    used = set(used_images)
    library, copied = [], 0
    referenced_files: set = set()
    for row in database.query(f'SELECT id FROM "{database.image_table}" ORDER BY id'):
        image = database.image(row["id"])
        referenced_files.add(image["file"])
        entry = {**image, "in_bundles": image["id"] in used}
        if not entry["in_bundles"]:
            source = _inside(media_dir, image["file"]) if media_dir else None
            if source:
                target = site_dir / "images" / Path(image["file"]).name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source.read_bytes())
                entry["copied_to"] = f"images/{target.name}"
                copied += 1
            else:
                entry["missing_file"] = True
        library.append(entry)
    orphan_files: list = []
    rendition_table = f"{database.image_table.rsplit('_', 1)[0]}_rendition"
    if rendition_table in tables:
        referenced_files |= {r["file"] for r in database.query(f'SELECT file FROM "{rendition_table}"')}
    if "wagtaildocs_document" in tables:
        referenced_files |= {r["file"] for r in database.query("SELECT file FROM wagtaildocs_document")}
    if media_dir and media_dir.is_dir():
        for path in sorted(p for p in media_dir.rglob("*") if p.is_file() and p.name != ".DS_Store"):
            relative = path.relative_to(media_dir).as_posix()
            if relative not in referenced_files:
                orphan_files.append(relative)
    dump("images.json", {**stamp, "images": library, "unreferenced_copied": copied,
                         "files_on_disk_not_in_database": orphan_files}, len(library))

    # revisions/: every page's full history, newest last
    count = 0
    if "wagtailcore_revision" in tables:
        for row in database.page_rows():
            revisions = database.query(
                "SELECT id, created_at, user_id, content FROM wagtailcore_revision WHERE object_id = ? ORDER BY id",
                (str(row["id"]),))
            if not revisions:
                continue
            history = []
            for rev in revisions:
                content = rev["content"]
                content = json.loads(content) if isinstance(content, str) else content
                for key, value in list(content.items()):
                    if isinstance(value, str) and value[:1] in "[{":
                        try:
                            parsed = json.loads(value)
                            if _is_stream(parsed):
                                content[key] = parsed
                        except ValueError:
                            pass
                history.append({"id": rev["id"], "created_at": _timestamp(rev["created_at"]), "user_id": rev["user_id"],
                                "is_live": rev["id"] == row.get("live_revision_id"),
                                "is_latest": rev["id"] == row.get("latest_revision_id"), "content": content})
            dump(f"revisions/{row['id']}-{slugify(row['slug'], 'page')}.json",
                 {**stamp, "page_id": row["id"], "alias": database.alias_for(row["url_path"]), "revisions": history},
                 len(history))
            count += len(history)
    written["revisions/"] = count
    return written


# --------------------------------------------------------------------------
# 4. Command line
# --------------------------------------------------------------------------


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="wagtail-to-toadshade",
        description="Export a Wagtail site's pages, read straight from its database, to Toadshade bundles.",
    )
    parser.add_argument("root", metavar="ROOT",
                        help="the tree root: bundles go under ROOT/content/, the manifest at ROOT/toadshade.json")
    parser.add_argument("--db", required=True,
                        help="sqlite:///path/to/db.sqlite3 or postgresql://user:pass@host/db "
                             "(password may come from WAGTAIL_DB_PASSWORD)")
    add_layout_argument(parser)
    parser.add_argument("--media-dir", help="the project's MEDIA_ROOT; image files are copied from here")
    parser.add_argument("--media-url", default="/media/",
                        help="MEDIA_URL, used for files that are not under --media-dir (default /media/)")
    parser.add_argument("--models", help="comma-separated page models to include, e.g. postpage,standardpage "
                                         "(default: every page model)")
    parser.add_argument("--types", help="model=component-type pairs, e.g. sectionindexpage=section-index "
                                        "(default: the model name without its 'page' suffix)")
    parser.add_argument("--sections", help="model=folder pairs for one-level URLs that should be filed "
                                           "under a folder, as for the other exporters")
    parser.add_argument("--include-unpublished", action="store_true",
                        help="also export pages that are not live (their last saved content)")
    parser.add_argument("--image-table", default="wagtailimages_image",
                        help="the image model's table when the project uses a custom image model")
    parser.add_argument("--site-dir", nargs="?", const=True, metavar="DIR",
                        help="also write JSON sidecars (site, menus, redirects, users, groups, image tags, "
                             "image library, revisions) for what no bundle holds; into ROOT/_site/ "
                             "when no DIR is given")
    parser.add_argument("--stop-after", type=int, help="stop after this many pages")
    parser.add_argument("--no-render", action="store_true", help="skip writing the {slug}.html previews")
    args = parser.parse_args(argv)

    if args.media_dir and not Path(args.media_dir).is_dir():
        parser.error(f"{args.media_dir} is not a directory")

    def pairs(text):
        return dict(pair.strip().split("=", 1) for pair in (text or "").split(",") if "=" in pair)

    connection = connect(args.db)
    exporter = WagtailToToadshade(
        source=WagtailDatabase(connection, args.image_table),
        root=args.root,
        layout=args.layout,
        site_dir=args.site_dir,
        media_dir=args.media_dir,
        media_url=args.media_url,
        models=[m.strip() for m in args.models.split(",") if m.strip()] if args.models else None,
        types=pairs(args.types),
        sections=pairs(args.sections),
        include_unpublished=args.include_unpublished,
        stop_after=args.stop_after,
        image_table=args.image_table,
    )
    exporter.command = command_line(parser.prog, argv)

    count = 0
    for path in exporter.export(render=not args.no_render):
        print(path)
        count += 1
    print(f"\n{count} bundle(s) written to {exporter.content_root}; "
          f"manifest at {exporter.root / 'toadshade.json'}", file=sys.stderr)
    for name, n in (getattr(exporter, "sidecar_counts", None) or {}).items():
        print(f"{n:>5}  _site/{name}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
