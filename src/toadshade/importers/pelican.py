"""pelican-to-toadshade — a Pelican site's Markdown content into page bundles.

Pelican is a static site generator: Markdown files with a `Key: value` header
under `content/`, settings in `pelicanconf.py`, URLs built from format strings
such as `ARTICLE_URL = "{category}/{slug}/"`. This exporter reads the source
tree, not the generated HTML, and writes one bundle per article or page:

    pelican-to-toadshade content/ ~/Sites/mysite --sections page=pages

The split follows `base.py`:

    PelicanSite         reads the settings file and walks the content
                        directory, yielding one plain dict per Markdown file
                        with its metadata parsed the way Pelican parses it.
                        It has never heard of Toadshade.
    PelicanToToadshade  turns one of those dicts into a BundleDraft: an
                        `article` or `page` component carrying the front
                        matter, with the body as a `text` child.

Standard library only. Pelican itself is not imported: its fetch layer is a
header parser, a folder walk and `str.format` on a URL setting, and that is
cheaper to mirror than to bootstrap. The `markdown` package, when installed
(`pip install "toadshade[pelican]"`), adds `body_html`; without it the body is
exported as the Markdown it was written in, which is already what the human
layer wants.

Not read: reStructuredText and HTML content files, the theme, generated
listings (category, tag, author and archive pages), feeds, and anything a
theme keeps in `pelicanconf.py` or renders in the browser.
"""

from __future__ import annotations

import argparse
import copy
import datetime as _dt
import fnmatch
import os
import re
import runpy
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Iterator
from urllib.parse import urlparse

from .. import __version__
from .base import BundleDraft, Exporter, add_layout_argument, command_line, slugify, type_slug
from .drupal import _inside, drupal_markdown

# --------------------------------------------------------------------------
# 1. Pelican's settings and conventions — the fetch layer, free of Toadshade
# --------------------------------------------------------------------------

#: Pelican's own defaults for the settings this exporter reads
#: (`pelican/settings.py`, 4.x). A site's `pelicanconf.py` overrides them.
DEFAULTS = {
    "PATH": "content",
    "ARTICLE_PATHS": [""],
    "ARTICLE_EXCLUDES": [],
    "PAGE_PATHS": ["pages"],
    "PAGE_EXCLUDES": [],
    "STATIC_PATHS": ["images"],
    "IGNORE_FILES": [".#*"],
    "USE_FOLDER_AS_CATEGORY": True,
    "DEFAULT_CATEGORY": "misc",
    "ARTICLE_URL": "{slug}.html",
    "DRAFT_URL": "drafts/{slug}.html",
    "PAGE_URL": "pages/{slug}.html",
    "DRAFT_PAGE_URL": "drafts/pages/{slug}.html",
    "CATEGORY_URL": "category/{slug}.html",
    "CATEGORY_SAVE_AS": "category/{slug}.html",
    "TAG_URL": "tag/{slug}.html",
    "TAG_SAVE_AS": "tag/{slug}.html",
    "AUTHOR_URL": "author/{slug}.html",
    "AUTHOR_SAVE_AS": "author/{slug}.html",
    "FILENAME_METADATA": r"(?P<date>\d{4}-\d{2}-\d{2}).*",
    "PATH_METADATA": "",
    "DEFAULT_DATE": None,
    "DEFAULT_LANG": "en",
    "TIMEZONE": "UTC",
    "SITENAME": "A Pelican Blog",
    "SITEURL": "",
    "AUTHOR": None,
    "SLUGIFY_SOURCE": "title",
    "SLUGIFY_PRESERVE_CASE": False,
    "SLUGIFY_USE_UNICODE": False,
    "SLUG_REGEX_SUBSTITUTIONS": [
        (r"[^\w\s-]", ""),      # remove non-alphabetical/whitespace/'-' chars
        (r"(?u)\A\s*", ""),     # strip leading whitespace
        (r"(?u)\s*\Z", ""),     # strip trailing whitespace
        (r"[-\s]+", "-"),       # reduce multiple whitespace or '-' to single '-'
    ],
    "FORMATTED_FIELDS": ["summary"],
    "MARKDOWN": {
        "extension_configs": {
            "markdown.extensions.codehilite": {"css_class": "highlight"},
            "markdown.extensions.extra": {},
            "markdown.extensions.meta": {},
        },
        "output_format": "html5",
    },
}

MARKDOWN_EXTENSIONS = (".md", ".markdown", ".mkd", ".mdown")

#: Front-matter keys Pelican gives a meaning to. Everything else is a free
#: attribute (`Cover:`, `Featured:`), which is how themes extend the header.
LIST_KEYS = {"tags", "authors"}
DATE_KEYS = {"date", "modified"}
#: Keys where Pelican keeps the first definition and warns about the rest.
FIRST_ONLY = {"tags", "date", "modified", "status", "category", "author",
              "save_as", "url", "authors", "slug"}


def read_settings(path=None) -> dict:
    """Pelican's defaults, updated by a `pelicanconf.py` if one is given.

    The settings file is Python and is run as Pelican runs it, from its own
    directory (so `publishconf.py`'s `from pelicanconf import *` works).
    """
    settings = copy.deepcopy(DEFAULTS)
    if path is None:
        return settings
    path = Path(path).resolve()
    cwd, syspath = os.getcwd(), list(sys.path)
    os.chdir(path.parent)
    sys.path.insert(0, str(path.parent))
    try:
        namespace = runpy.run_path(str(path))
    finally:
        os.chdir(cwd)
        sys.path[:] = syspath
    settings.update({k: v for k, v in namespace.items() if k.isupper()})
    # Pelican makes article and page paths mutually exclusive.
    for kind, other in (("ARTICLE", "PAGE"), ("PAGE", "ARTICLE")):
        for folder in settings[f"{other}_PATHS"]:
            if folder and folder not in settings[f"{kind}_EXCLUDES"]:
                settings[f"{kind}_EXCLUDES"].append(folder)
    return settings


def pelican_slugify(value, settings: dict) -> str:
    """Pelican's `utils.slugify` with the site's substitutions and flags."""
    value = str(value or "")
    if settings.get("SLUGIFY_USE_UNICODE"):
        value = unicodedata.normalize("NFKD", value)
    else:
        value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    for pattern, replacement in settings.get("SLUG_REGEX_SUBSTITUTIONS") or ():
        value = re.sub(pattern, replacement, value, flags=re.IGNORECASE)
    if not settings.get("SLUGIFY_PRESERVE_CASE"):
        value = value.lower()
    return value.strip()


# python-markdown's `meta` extension grammar, which Pelican uses as-is.
META_RE = re.compile(r"^[ ]{0,3}(?P<key>[A-Za-z0-9_-]+):\s*(?P<value>.*)")
META_MORE_RE = re.compile(r"^([ ]{4,}|\t)(?P<value>.*)")
BEGIN_RE = re.compile(r"^-{3}(\s.*)?$")
END_RE = re.compile(r"^(-{3}|\.{3})(\s.*)?$")


def split_header(text: str) -> tuple:
    """A Markdown file into (`{key: [values]}`, body), as python-markdown's
    meta extension reads it: lower-cased keys, four-space continuation lines,
    the header ending at the first blank line or a `---` fence."""
    lines = text.splitlines()
    meta: dict = {}
    i, key = 0, None
    if lines and BEGIN_RE.match(lines[0]):
        i = 1
    while i < len(lines):
        line = lines[i]
        if line.strip() == "" or END_RE.match(line):
            i += 1
            break
        match = META_RE.match(line)
        if match:
            key = match.group("key").lower().strip()
            meta.setdefault(key, []).append(match.group("value").strip())
        else:
            more = META_MORE_RE.match(line)
            if more and key:
                meta[key].append(more.group("value").strip())
            else:
                break  # not a header line: the body starts here
        i += 1
    if not meta:
        return {}, text
    return meta, "\n".join(lines[i:])


def ensure_list(value) -> list:
    """Pelican's `ensure_metadata_list`: a list stays a list; a string splits
    on semicolons if it has any, else on commas."""
    if isinstance(value, str):
        value = value.split(";") if ";" in value else value.split(",")
    return [str(v).strip() for v in value if str(v).strip()]


DATE_FORMATS = (
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M", "%Y/%m/%d %H:%M", "%Y/%m/%d", "%d %B %Y", "%B %d, %Y",
    "%B %d %Y", "%d %b %Y", "%b %d, %Y", "%Y-%m-%d %H:%M:%S %z",
)


def parse_date(value, timezone=None):
    """A Pelican date string as a datetime, in the site's TIMEZONE when the
    string has none. Returns None when it cannot be read."""
    if isinstance(value, _dt.datetime):
        moment = value
    else:
        text = re.sub(" +", " ", str(value or "").strip().replace("_", " "))
        moment = None
        for fmt in DATE_FORMATS:
            try:
                moment = _dt.datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        if moment is None:
            try:
                moment = _dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                return None
    if moment.tzinfo is None and timezone:
        try:
            from zoneinfo import ZoneInfo  # noqa: PLC0415 - Python 3.9+

            moment = moment.replace(tzinfo=ZoneInfo(timezone))
        except Exception:  # unknown zone or no tz database: stay naive
            pass
    return moment


def process_metadata(raw: dict, settings: dict) -> dict:
    """python-markdown's `{key: [values]}` into Pelican's typed metadata."""
    out: dict = {}
    formatted = set(settings.get("FORMATTED_FIELDS") or ())
    for name, values in raw.items():
        if name in formatted:
            out[name] = "\n".join(values)       # Pelican renders this; we keep the Markdown
        elif name in FIRST_ONLY or len(values) == 1:
            out[name] = values[0]
        else:
            out[name] = list(values)
    for name in LIST_KEYS & set(out):
        out[name] = ensure_list(out[name])
    if "author" in out and not str(out["author"]).strip():
        del out["author"]
    for name in ("status", "slug", "category"):
        if name in out and not str(out[name]).strip():
            del out[name]
    return out


def path_to_url(path: str) -> str:
    return str(path).replace(os.sep, "/")


class PelicanSite:
    """A Pelican site on disk: its settings and its Markdown content.

    `records()` yields one plain dict per article or page, with the header
    parsed, the slug and URL computed as Pelican would compute them, and the
    body left as Markdown. Nothing here knows about Toadshade.
    """

    def __init__(self, site_dir, settings="pelicanconf.py"):
        self.site_dir = Path(site_dir).resolve()
        self.settings_path = None
        if settings:
            candidate = self.site_dir / settings
            if candidate.is_file():
                self.settings_path = candidate
            elif settings != "pelicanconf.py":
                raise FileNotFoundError(f"settings file {candidate} does not exist")
        self.settings = read_settings(self.settings_path)
        self.content_dir = (self.site_dir / self.settings["PATH"]).resolve()
        self.skipped: list = []     # content files this exporter does not read
        self._records = None

    # -- walking --------------------------------------------------------------

    def files(self, folders: list, excludes: list) -> Iterator[Path]:
        """Every file under `folders` (relative to PATH), skipping `excludes`,
        hidden names and IGNORE_FILES, in a stable order."""
        ignores = list(self.settings.get("IGNORE_FILES") or ())
        excluded = {Path(e) for e in excludes if e}

        def hidden(name: str) -> bool:
            return name.startswith(".") or name == "__pycache__" or any(
                fnmatch.fnmatch(name, pattern) for pattern in ignores)

        seen = set()
        for folder in folders:
            base = (self.content_dir / folder).resolve() if folder else self.content_dir
            if not base.is_dir():
                continue
            for root, dirs, names in os.walk(base):
                root_path = Path(root)
                dirs[:] = sorted(
                    d for d in dirs
                    if not hidden(d) and root_path.joinpath(d).relative_to(self.content_dir) not in excluded)
                for name in sorted(names):
                    path = root_path / name
                    relative = path.relative_to(self.content_dir)
                    if hidden(name) or path in seen or any(
                            parent in excluded for parent in [relative, *relative.parents]):
                        continue
                    seen.add(path)
                    yield path

    def records(self) -> list:
        if self._records is None:
            self._records = []
            for kind, paths_key, excludes_key in (("article", "ARTICLE_PATHS", "ARTICLE_EXCLUDES"),
                                                  ("page", "PAGE_PATHS", "PAGE_EXCLUDES")):
                for path in self.files(self.settings[paths_key], self.settings[excludes_key]):
                    if path.suffix.lower() in MARKDOWN_EXTENSIONS:
                        self._records.append(self.record(kind, path))
                    elif path.suffix.lower() in (".rst", ".html", ".htm"):
                        self.skipped.append(str(path.relative_to(self.content_dir)))
        return self._records

    # -- one file -------------------------------------------------------------

    def record(self, kind: str, path: Path) -> dict:
        settings = self.settings
        source = path.relative_to(self.content_dir)
        text = path.read_text(encoding="utf-8")
        raw, body = split_header(text)
        metadata = process_metadata(raw, settings)

        # Pelican's path metadata: FILENAME_METADATA, PATH_METADATA, then the
        # folder as category. The header wins over all of them.
        checks = [(settings.get("FILENAME_METADATA"), path.stem),
                  (settings.get("PATH_METADATA"), path_to_url(source))]
        if settings.get("USE_FOLDER_AS_CATEGORY"):
            checks.append((r"(?P<category>.*)", source.parent.name))
        for pattern, data in checks:
            match = re.match(pattern, data) if pattern and data else None
            for key, value in (match.groupdict() if match else {}).items():
                if value is not None and key.lower() not in metadata:
                    metadata[key.lower()] = value
        if "category" not in metadata and settings.get("DEFAULT_CATEGORY"):
            metadata["category"] = settings["DEFAULT_CATEGORY"]
        if "date" not in metadata and settings.get("DEFAULT_DATE") == "fs":
            metadata["date"] = _dt.datetime.fromtimestamp(path.stat().st_mtime)
            metadata.setdefault("modified", metadata["date"])
        elif "date" not in metadata and settings.get("DEFAULT_DATE"):
            metadata["date"] = settings["DEFAULT_DATE"]

        for key in DATE_KEYS & set(metadata):
            parsed = parse_date(metadata[key], settings.get("TIMEZONE"))
            if parsed is not None:
                metadata[key] = parsed
        metadata.setdefault("status", "published")
        metadata.setdefault("lang", settings.get("DEFAULT_LANG") or "en")
        if "title" not in metadata:
            metadata["title"] = path.stem
        if "slug" not in metadata:
            basis = path.stem if settings.get("SLUGIFY_SOURCE") == "basename" else metadata["title"]
            metadata["slug"] = pelican_slugify(basis, settings) or slugify(path.stem)

        authors = metadata.get("authors") or ensure_list(metadata.get("author") or "") \
            or ensure_list(settings.get("AUTHOR") or "")
        category = metadata.get("category") if kind == "article" else None

        record = {
            "kind": kind,
            "path": path,
            "source": path_to_url(source),
            "site_source": path_to_url(path.relative_to(self.site_dir)) if self.site_dir in path.parents else str(path),
            "metadata": metadata,
            "body": body,
            "category": self.term("CATEGORY", category) if category else None,
            "tags": [self.term("TAG", t) for t in metadata.get("tags") or []],
            "authors": [self.term("AUTHOR", a) for a in authors],
        }
        record["url"] = self.url_for(record)
        return record

    def term(self, setting: str, name: str) -> dict:
        """A category, tag or author as Pelican's URL objects see it."""
        slug = pelican_slugify(name, self.settings)
        url = None
        if self.settings.get(f"{setting}_SAVE_AS"):
            url = self.settings.get(f"{setting}_URL", "").format(slug=slug, name=name)
        return {"name": name, "slug": slug, "url": url}

    def url_for(self, record: dict) -> str:
        """`ARTICLE_URL.format(...)` with the values Pelican's `url_format`
        supplies, or the header's `Url:` override."""
        metadata = record["metadata"]
        if metadata.get("url"):
            return str(metadata["url"])
        draft = str(metadata.get("status", "")).lower() == "draft"
        key = {"article": "DRAFT_URL" if draft else "ARTICLE_URL",
               "page": "DRAFT_PAGE_URL" if draft else "PAGE_URL"}[record["kind"]]
        values = dict(metadata)
        values.update({
            "path": record["source"],
            "slug": metadata.get("slug", ""),
            "lang": metadata.get("lang", "en"),
            "date": metadata["date"] if isinstance(metadata.get("date"), _dt.datetime)
                    else _dt.datetime.now(),
            "author": record["authors"][0]["slug"] if record["authors"] else "",
            "category": record["category"]["slug"] if record["category"] else "",
        })
        try:
            return path_to_url(self.settings[key].format(**values))
        except (KeyError, IndexError, ValueError):
            return path_to_url(f"{record['kind']}/{metadata.get('slug', '')}.html")

    # -- files the content refers to -------------------------------------------

    def local_file(self, target: str, source_dir: Path):
        """A link target from a content file to the file on disk, or None.

        Handles Pelican's `{static}x` / `{attach}x` syntax (relative to the
        content root when it starts with `/`, else to the file's own folder),
        site-absolute URLs, SITEURL-prefixed URLs, and plain relative paths,
        which browsers resolve against the page but STATIC_PATHS keep at the
        same place under the content root.
        """
        target = (target or "").strip().strip("<>").split("#")[0].split("?")[0]
        if not target:
            return None
        siteurl = (self.settings.get("SITEURL") or "").rstrip("/")
        if siteurl and target.startswith(siteurl + "/"):
            target = target[len(siteurl):]
        if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I):
            return None                               # http, mailto, data: — not ours
        token = re.match(r"^\{(static|attach|filename)\}(.*)$", target)
        if token:
            target = token.group(2)
            roots = [self.content_dir] if target.startswith("/") else [source_dir]
        else:
            roots = [self.content_dir, source_dir]
        relative = target.lstrip("/")
        for root in roots:
            found = _inside(root, relative)
            if found:
                return found
        return None


# --------------------------------------------------------------------------
# 2. Records into bundles
# --------------------------------------------------------------------------

#: Header keys that are the page's identity or bookkeeping, not its content.
META_KEYS = {"slug", "status", "lang", "translation", "template", "save_as", "url", "date", "modified"}
#: Header keys the entry component places itself, so they are not repeated.
PLACED_KEYS = {"title", "summary", "category", "tags", "author", "authors", "cover", "cover_alt"} | META_KEYS

MD_IMAGE = re.compile(r"!\[(?P<alt>[^\]]*)\]\((?P<target><[^>]*>|[^)\s]+)(?P<rest>\s+[^)]*)?\)")
HTML_IMG = re.compile(r"<img\b[^>]*>", re.I)
ATTR = re.compile(r'([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*("([^"]*)"|\'([^\']*)\')')
MD_LINK = re.compile(r"(?<!!)\[(?P<text>[^\]]*)\]\((?P<target>\{(?:static|attach|filename)\}[^)\s]+)(?P<rest>\s+[^)]*)?\)")
PELICAN_TOKEN = re.compile(r"\{(?P<what>filename|static|attach|index|category|tag|author)\}(?P<value>[^)\s\"'<>]*)")


def iso(value):
    if isinstance(value, _dt.datetime):
        return value.isoformat()
    return value


def markdown_to_html(text: str, settings: dict):
    """Render with the `markdown` package and the site's configured
    extensions (minus `meta`), or return None when it is not installed."""
    try:
        import markdown  # noqa: PLC0415
    except ImportError:
        return None
    config = settings.get("MARKDOWN") or {}
    configs = {k: v for k, v in (config.get("extension_configs") or {}).items() if "meta" not in k}
    extensions = [e for e in (config.get("extensions") or list(configs)) if "meta" not in e]
    for attempt in (extensions, ["markdown.extensions.extra"]):
        try:
            return markdown.markdown(text, extensions=attempt, extension_configs=configs,
                                     output_format=config.get("output_format") or "html5")
        except Exception:
            configs = {}
    return None


class _PelicanBundleBuilder:
    """Builds one record's component tree, collecting its asset bytes."""

    def __init__(self, exporter: "PelicanToToadshade", record: dict):
        self.exporter = exporter
        self.record = record
        self.count = 0
        self.assets: dict = {}
        self._by_source: dict = {}

    def next_id(self) -> str:
        self.count += 1
        return f"s{self.count}"

    def build(self) -> dict:
        record, metadata = self.record, self.record["metadata"]
        props: dict = {"title": str(metadata.get("title", ""))}
        if str(metadata.get("summary", "")).strip():
            props["summary"] = str(metadata["summary"]).strip()
        for key in ("date", "modified"):
            if metadata.get(key) is not None:
                props[key] = iso(metadata[key])
        if record["category"]:
            props["category"] = self.term_text(record["category"])
        if record["tags"]:
            props["tags"] = [self.term_text(t) for t in record["tags"]]
        if record["authors"]:
            props["authors"] = [self.term_text(a) for a in record["authors"]]

        cover = metadata.get("cover")
        if cover:
            asset = self.asset(self.exporter.site.local_file(str(cover), record["path"].parent))
            if asset:
                props["cover"] = {"$asset": asset, "alt": str(metadata.get("cover_alt") or "")}
            else:
                props["cover_url"] = str(cover)
                if metadata.get("cover_alt"):
                    props["cover_alt"] = str(metadata["cover_alt"])

        for key, value in metadata.items():
            if key not in PLACED_KEYS:
                props[key] = value if isinstance(value, list) else str(value)

        component = {"id": self.next_id(), "type": record["kind"], "props": props}
        text = self.text(record["body"])
        if text is not None:
            component["slots"] = {"body": [text]}
        return component

    @staticmethod
    def term_text(term: dict) -> str:
        return f"{term['name']} → /{term['url'].strip('/')}" if term.get("url") else term["name"]

    # -- the body ---------------------------------------------------------

    def text(self, body: str):
        if not body.strip():
            return None
        component = {"id": self.next_id(), "type": "text", "label": "Body"}
        images: list = []
        files: list = []
        body = self.repoint(body, images, files)
        component["props"] = {"body": body}
        html = markdown_to_html(body, self.exporter.site.settings)
        if html is not None:
            component["props"]["body_html"] = html
            component["props"]["format"] = "markdown"
        slots = {}
        if images:
            slots["images"] = images
        if files:
            slots["attachments"] = files
        if slots:
            component["slots"] = slots
        return component

    def repoint(self, body: str, images: list, files: list) -> str:
        """Images and Pelican's `{static}`/`{attach}`/`{filename}` links in the
        Markdown source: files found on disk are copied into `assets/` and
        the Markdown now points at the copy; links to other content files
        become their URLs; nothing is invented for what is not there."""
        source_dir = self.record["path"].parent
        site = self.exporter.site

        def image(target: str, alt: str) -> str:
            asset = self.asset(site.local_file(target, source_dir))
            if not asset:
                return target
            images.append({"id": self.next_id(), "type": "image",
                           "props": {"image": {"$asset": asset, "alt": alt}}})
            return asset

        def md_image(match):
            target = image(match.group("target").strip("<>"), match.group("alt"))
            return f"![{match.group('alt')}]({target}{match.group('rest') or ''})"

        def html_image(match):
            attrs = {m.group(1).lower(): (m.group(3) if m.group(3) is not None else m.group(4))
                     for m in ATTR.finditer(match.group(0))}
            if not attrs.get("src"):
                return match.group(0)
            target = image(attrs["src"], attrs.get("alt", ""))
            return match.group(0).replace(attrs["src"], target, 1)

        def md_link(match):
            path = site.local_file(match.group("target"), source_dir)
            if path is None or path.suffix.lower() in MARKDOWN_EXTENSIONS:
                return match.group(0)      # a {filename} link: resolved below
            asset = self.asset(path)
            files.append({"id": self.next_id(), "type": "file",
                          "props": {"file": {"$asset": asset, "title": match.group("text")}}})
            return f"[{match.group('text')}]({asset}{match.group('rest') or ''})"

        def token(match):
            what, value = match.group("what"), match.group("value")
            if what == "index":
                return "/"
            if what in ("category", "tag", "author"):
                term = site.term(what.upper(), value)
                return "/" + (term["url"] or "").strip("/") if term["url"] else value
            path = site.local_file(f"{{{what}}}{value}", source_dir)
            if path is None:
                return value
            if what == "filename" or path.suffix.lower() in MARKDOWN_EXTENSIONS:
                alias = self.exporter.alias_for_path(path)
                return alias if alias else value
            return "/" + path_to_url(path.relative_to(site.content_dir))

        body = MD_IMAGE.sub(md_image, body)
        body = HTML_IMG.sub(html_image, body)
        body = MD_LINK.sub(md_link, body)
        return PELICAN_TOKEN.sub(token, body)

    # -- assets -----------------------------------------------------------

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


def git_info(path: Path):
    """The last commit that touched `path`, when it is in a git checkout."""
    try:
        done = subprocess.run(
            ["git", "log", "-1", "--format=%H%x09%cI", "--", path.name],
            cwd=str(path.parent), capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode or "\t" not in done.stdout:
        return None
    commit, date = done.stdout.strip().split("\t", 1)
    return {"commit": commit, "date": date}


# --------------------------------------------------------------------------
# 3. The exporter
# --------------------------------------------------------------------------


def alias_from_url(url: str) -> str:
    """Pelican's `notes/foo/` or `foo.html` as a Toadshade alias."""
    path = "/" + (url or "").strip("/")
    if path.endswith("/index.html"):
        path = path[: -len("index.html")]
    path = path.rstrip("/") or "/"
    return path.replace(" ", "%20")


def placement_path(alias: str) -> str:
    """The alias with a trailing `.html` dropped, so `/foo.html` is filed at
    `foo/` rather than `foo-html/`. The alias itself is unchanged."""
    return re.sub(r"\.html?$", "", alias, flags=re.I) or "/"


class PelicanToToadshade(Exporter):
    """One article or page, one bundle, filed by kind (or by its Pelican URL
    with `--layout url`)."""

    name = "pelican-to-toadshade"
    system = "pelican"

    def __init__(self, source, root, settings="pelicanconf.py", kinds=None,
                 sections=None, stop_after=None, git=True, layout="type"):
        super().__init__(source, root, layout)
        self.site = source if isinstance(source, PelicanSite) else PelicanSite(source, settings)
        self.kinds = set(kinds) if kinds else None
        self.sections = dict(sections or {})
        self.stop_after = stop_after
        self.git = git
        self._aliases = None

    # -- fetch ------------------------------------------------------------

    def wanted(self, record: dict) -> bool:
        return not self.kinds or record["kind"] in self.kinds

    def fetch(self) -> Iterator[dict]:
        count = 0
        for record in self.site.records():
            if not self.wanted(record):
                continue
            if self.stop_after and count >= self.stop_after:
                return
            count += 1
            yield record

    # -- write ------------------------------------------------------------

    def to_bundle(self, record: dict) -> BundleDraft | None:
        builder = _PelicanBundleBuilder(self, record)
        component = builder.build()
        alias = alias_from_url(record["url"])
        bundle_type = type_slug(record["kind"], "page")
        directory, slug = self.place(placement_path(alias), "", record["kind"], type=bundle_type)
        metadata = record["metadata"]
        settings = self.site.settings

        meta = {
            "source": f"pelican:{record['site_source']}",
            "generator": f"{self.name} {__version__}",
            "site": settings.get("SITENAME"),
            "kind": record["kind"],
            "status": metadata.get("status"),
            "slug": metadata.get("slug"),
            "url": record["url"],
            "lang": metadata.get("lang"),
            "translation": metadata.get("translation"),
            "template": metadata.get("template"),
            "save_as": metadata.get("save_as"),
            "category": record["category"]["name"] if record["category"] else None,
            "date": iso(metadata.get("date")),
            "modified": iso(metadata.get("modified")),
        }
        if self.git:
            meta["git"] = git_info(record["path"])
        meta = {k: v for k, v in meta.items() if v not in (None, "", [], {})}

        draft = BundleDraft(
            slug=slug,
            title=str(metadata.get("title") or record["path"].stem),
            alias=alias,
            type=bundle_type,
            components=[component],
            assets=builder.assets,
            meta=meta,
            directory=directory,
        )
        draft.markdown = drupal_markdown(draft)
        return draft

    def placement_paths(self) -> list:
        return [placement_path(alias_from_url(r["url"])) for r in self.site.records() if self.wanted(r)]

    # -- the tree: manifest ----------------------------------------------

    def source_info(self) -> dict:
        settings = self.site.settings
        return {"version": None, "name": settings.get("SITENAME") or None,
                "url": settings.get("SITEURL") or None}

    def snapshot_info(self) -> dict:
        return {"taken": None, "description": f"Pelican source tree {self.site.site_dir}, read as it was on disk"}

    def flags(self) -> dict:
        return {
            "kinds": sorted(self.kinds) if self.kinds else None,
            "sections": self.sections or None,
            "settings": self.site.settings_path.name if self.site.settings_path else None,
            "git": self.git,
            "stop_after": self.stop_after,
        }

    def finish(self) -> dict:
        by_suffix: dict = {}
        for skipped in self.site.skipped:
            suffix = Path(skipped).suffix.lstrip(".") or "file"
            by_suffix[suffix] = by_suffix.get(suffix, 0) + 1
        for suffix, count in sorted(by_suffix.items()):
            self.gaps.add("not-exported", f"{suffix} content files", count=count,
                          note="only Markdown content files are read")
        return super().finish()

    def alias_for_path(self, path: Path):
        """The alias of another content file, for `{filename}` links."""
        if self._aliases is None:
            self._aliases = {str(r["path"]): alias_from_url(r["url"]) for r in self.site.records()}
        return self._aliases.get(str(path))


# --------------------------------------------------------------------------
# 4. Command line
# --------------------------------------------------------------------------


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="pelican-to-toadshade",
        description="Export a Pelican site's Markdown articles and pages to Toadshade page bundles.",
    )
    parser.add_argument("root", metavar="ROOT",
                        help="the tree root: bundles go under ROOT/content/, the manifest at ROOT/toadshade.json")
    parser.add_argument("site_dir", help="the Pelican project (holds pelicanconf.py and content/)")
    add_layout_argument(parser)
    parser.add_argument("--settings", default="pelicanconf.py",
                        help="settings file, relative to the site (default pelicanconf.py; "
                             "Pelican's defaults are used when it is absent)")
    parser.add_argument("--kinds", help="comma-separated: article,page (default: both)")
    parser.add_argument("--sections",
                        help="kind=folder pairs for pages whose URL has no hierarchy, e.g. page=pages")
    parser.add_argument("--stop-after", type=int, help="stop after this many files")
    parser.add_argument("--no-git", action="store_true",
                        help="do not record each file's last git commit in meta")
    parser.add_argument("--no-render", action="store_true",
                        help="skip writing the {slug}.html previews")
    args = parser.parse_args(argv)

    if not Path(args.site_dir).is_dir():
        parser.error(f"{args.site_dir} is not a directory")
    try:
        site = PelicanSite(args.site_dir, args.settings)
    except FileNotFoundError as exc:
        parser.error(str(exc))
    if not site.content_dir.is_dir():
        parser.error(f"content directory {site.content_dir} does not exist (PATH setting)")

    exporter = PelicanToToadshade(
        source=site,
        root=args.root,
        layout=args.layout,
        kinds=[k.strip() for k in args.kinds.split(",") if k.strip()] if args.kinds else None,
        sections=dict(
            pair.strip().split("=", 1) for pair in (args.sections or "").split(",") if "=" in pair
        ),
        stop_after=args.stop_after,
        git=not args.no_git,
    )
    exporter.command = command_line(parser.prog, argv)

    count = 0
    for path in exporter.export(render=not args.no_render):
        print(path)
        count += 1

    for skipped in site.skipped:
        print(f"skipped (not Markdown): {skipped}", file=sys.stderr)
    print(f"\n{count} bundle(s) written to {exporter.content_root}; "
          f"manifest at {exporter.root / 'toadshade.json'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
