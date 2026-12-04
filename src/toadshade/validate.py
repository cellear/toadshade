"""Validate a Toadshade bundle.

Two levels of checking, per SPEC section 6:

* **errors**   — the bundle will not import correctly
* **warnings** — a human should look at this, but it will import

The structural checks below are the valuable ones and use nothing but the
standard library. If `jsonschema` happens to be installed, the JSON layer is
additionally checked against ``schema/bundle.schema.json``; if it is not, that
one check is skipped and reported as such. Nothing else degrades.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from .bundle import Bundle, SLUG_RE
from .tree import locate

#: The schema lives at `schema/bundle.schema.json` in a checkout and is
#: force-included into the wheel at `toadshade/schema/`, so look in both.
_HERE = Path(__file__).resolve()
SCHEMA_PATH = next(
    (
        candidate
        for candidate in (
            _HERE.parent / "schema" / "bundle.schema.json",
            _HERE.parents[2] / "schema" / "bundle.schema.json",
        )
        if candidate.exists()
    ),
    _HERE.parent / "schema" / "bundle.schema.json",
)

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".avif"}


@dataclass
class Report:
    bundle: Path
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    skipped: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)


def validate_bundle(bundle: Bundle) -> Report:
    report = Report(bundle=bundle.path)
    data = bundle.data

    _check_schema(data, report)
    _check_slug(bundle, report)
    _check_type(data, report)
    _check_alias(data, report)
    _check_hierarchy(data, report)
    _check_ids(bundle, report)
    _check_assets(bundle, report)
    _check_raw(bundle, report)
    _check_attached(data, report)
    _check_markdown_join(bundle, report)

    return report


@dataclass
class TreeReport:
    """`validate_tree()`'s result: one `Report` per bundle, plus findings
    that belong to the tree rather than to any one bundle (SPEC §6, 8–10)."""

    root: Path
    layout: str | None
    reports: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and all(r.ok for r in self.reports)

    @property
    def error_count(self) -> int:
        return len(self.errors) + sum(len(r.errors) for r in self.reports)

    @property
    def warning_count(self) -> int:
        return len(self.warnings) + sum(len(r.warnings) for r in self.reports)


def validate_tree(root) -> TreeReport:
    """Validate every bundle under `root` (a tree root, a bare content
    directory, or one bundle) and then the tree as a whole: aliases must be
    unique (error), each bundle's directory should agree with its alias under
    the manifest's layout (warning), and a `parent` should name a bundle in
    the tree (warning)."""
    tree = locate(root)
    manifest = tree.manifest() or {}
    layout = manifest.get("layout") if manifest.get("layout") in ("type", "url") else None
    flags = manifest.get("flags") if isinstance(manifest.get("flags"), dict) else {}
    sections = flags.get("sections") if isinstance(flags.get("sections"), dict) else {}

    result = TreeReport(root=Path(root), layout=layout)
    bundles = tree.bundles()
    result.reports = [validate_bundle(bundle) for bundle in bundles]

    by_alias: dict = {}
    for bundle in bundles:
        alias = bundle.data.get("alias")
        if isinstance(alias, str):
            by_alias.setdefault(alias, []).append(bundle)
    for alias, holders in sorted(by_alias.items()):
        if len(holders) > 1:
            where = ", ".join(str(b.path.relative_to(tree.base)) if _under(b.path, tree.base) else str(b.path)
                              for b in holders)
            result.errors.append(f"alias {alias!r} is used by {len(holders)} bundles: {where}")

    if tree.bundle is None:
        for bundle, report in zip(bundles, result.reports):
            mismatch = placement_mismatch(bundle, tree.content, layout, sections)
            if mismatch:
                report.warn(mismatch)
    for bundle, report in zip(bundles, result.reports):
        parent = bundle.data.get("parent")
        if isinstance(parent, str) and parent and parent not in by_alias:
            report.warn(f"parent {parent!r} names no bundle in the tree")
    return result


def _under(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


# -- placement (SPEC §6, check 9) --------------------------------------------

_SLUG_STRIP = re.compile(r"[^a-z0-9]+")
_TYPE_STRIP = re.compile(r"[^a-z0-9_]+")


def _slug(text: str, fallback: str = "page", keep_underscore: bool = False) -> str:
    normalized = unicodedata.normalize("NFKD", text or "")
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii").lower()
    out = (_TYPE_STRIP if keep_underscore else _SLUG_STRIP).sub("-", ascii_only).strip("-")
    out = re.sub(r"-{2,}", "-", out)
    return (out or fallback)[:60].strip("-") or fallback


def _same_slug(actual: str, expected: str) -> bool:
    """`expected`, or `expected-2`, `expected-3`: a collision suffix."""
    return actual == expected or bool(re.fullmatch(re.escape(expected) + r"-\d+", actual))


def expected_type_path(data: dict) -> list:
    alias = data.get("alias") or "/"
    segments = [s for s in alias.strip("/").split("/") if s]
    return [_slug(data.get("type") or "page", keep_underscore=True),
            _slug(segments[-1]) if segments else "home"]


def expected_url_paths(data: dict, sections: dict) -> list:
    """The directories the URL layout allows: the alias itself, the alias
    with its last segment repeated (a parent moved one level down), and, for
    a one-level alias, under any configured section folder."""
    alias = data.get("alias") or "/"
    segments = [_slug(s) for s in alias.strip("/").split("/") if s] or ["home"]
    options = [segments, segments + [segments[-1]]]
    if alias != "/" and len(segments) == 1:
        for folder in (sections or {}).values():
            parts = [_slug(part, "section") for part in str(folder).split("/") if part]
            options.append(parts + segments)
    return options


def _fits(actual: list, expected: list) -> bool:
    return len(actual) == len(expected) and actual[:-1] == expected[:-1] and _same_slug(actual[-1], expected[-1])


def placement_mismatch(bundle: Bundle, content_root: Path, layout: str | None, sections: dict | None = None):
    """A warning when the bundle's place on disk contradicts its JSON under
    `layout`; None when it agrees. With no layout known, both are tried and
    the message says what each would have wanted."""
    if not _under(bundle.path, content_root):
        return None
    actual = list(bundle.path.resolve().relative_to(Path(content_root).resolve()).parts)
    data = bundle.data
    type_path = expected_type_path(data)
    url_paths = expected_url_paths(data, sections or {})
    fits_type = _fits(actual, type_path)
    fits_url = any(_fits(actual, option) for option in url_paths)
    where = "/".join(actual)
    if layout == "type":
        if fits_type:
            return None
        return (f"directory {where!r} does not match the type-first layout: expected "
                f"{'/'.join(type_path)!r} (type {data.get('type')!r}, alias {data.get('alias')!r})")
    if layout == "url":
        if fits_url:
            return None
        return (f"directory {where!r} does not match the URL layout: expected "
                f"{'/'.join(url_paths[0])!r} for alias {data.get('alias')!r}")
    if fits_type or fits_url:
        return None
    return (f"directory {where!r} matches neither layout: type-first wants {'/'.join(type_path)!r}, "
            f"URL wants {'/'.join(url_paths[0])!r} (no manifest to say which)")


# --------------------------------------------------------------------------


def _check_schema(data: dict, report: Report) -> None:
    """Optional: validate the JSON layer against the published schema.

    Skipped, never fatal, if `jsonschema` is absent or too old. The schema is
    written against draft 2020-12 and uses `$defs`, which a pre-4.0 jsonschema
    cannot resolve — running it under an older draft would report confusing
    false errors, so this skips instead.
    """
    try:
        import jsonschema  # noqa: PLC0415
    except ImportError:
        report.skipped.append("JSON Schema check (pip install 'toadshade[schema]')")
        return

    validator_cls = getattr(jsonschema, "Draft202012Validator", None)
    if validator_cls is None:
        installed = getattr(jsonschema, "__version__", "unknown")
        report.skipped.append(
            f"JSON Schema check (jsonschema {installed} is too old; needs >= 4.0)"
        )
        return

    if not SCHEMA_PATH.exists():
        report.skipped.append(f"JSON Schema check (missing {SCHEMA_PATH.name})")
        return

    try:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        problems = sorted(validator_cls(schema).iter_errors(data), key=lambda e: list(e.path))
    except Exception as exc:  # a broken schema must not take the CLI down
        report.skipped.append(f"JSON Schema check ({type(exc).__name__}: {exc})")
        return

    for problem in problems:
        location = "/".join(str(p) for p in problem.path) or "(root)"
        report.error(f"schema: {location}: {problem.message}")


def _check_slug(bundle: Bundle, report: Report) -> None:
    slug = bundle.slug
    if not SLUG_RE.match(slug):
        report.error(f"slug {slug!r} is not lowercase-kebab-case")
    if bundle.data.get("slug") != slug:
        report.error(
            f'slug key is {bundle.data.get("slug")!r} but the directory is {slug!r}'
        )
    if not bundle.md_path.exists():
        report.warn(f"no {slug}.md — the bundle has no human layer")


def _check_type(data: dict, report: Report) -> None:
    """0.2 bundles name their content type; 0.1 bundles may not (SPEC §3)."""
    version = str(data.get("toadshade") or "")
    page_type = data.get("type")
    if page_type is None:
        if version and version != "0.1":
            report.error("type is missing (required for 0.2 bundles)")
        return
    if not isinstance(page_type, str) or not page_type.strip():
        report.error("type must be a non-empty string")


def _check_hierarchy(data: dict, report: Report) -> None:
    parent = data.get("parent")
    if parent is not None:
        if not isinstance(parent, str) or not parent.startswith("/") or " " in parent:
            report.error(f"parent {parent!r} must be a root-relative alias")
        elif parent == data.get("alias"):
            report.error("parent names the page itself")
    order = data.get("order")
    if order is not None and (isinstance(order, bool) or not isinstance(order, int)):
        report.error(f"order {order!r} must be an integer")


def _check_raw(bundle: Bundle, report: Report) -> None:
    """A `$raw` passthrough has a `type` string and a `values` list; nothing
    inside `values` is checked, which is the point (SPEC §3)."""
    def visit(value, where):
        if isinstance(value, dict):
            if "$raw" in value:
                raw = value["$raw"]
                if not isinstance(raw, dict):
                    report.error(f"{where}: $raw must be an object")
                    return
                if not isinstance(raw.get("type"), str) or not raw["type"].strip():
                    report.error(f"{where}: $raw has no type string")
                if not isinstance(raw.get("values"), list):
                    report.error(f"{where}: $raw has no values list")
                return
            for key, inner in value.items():
                visit(inner, f"{where}.{key}")
        elif isinstance(value, list):
            for i, inner in enumerate(value):
                visit(inner, f"{where}[{i}]")

    for component, _number, _depth in bundle.walk():
        for prop, value in (component.get("props") or {}).items():
            visit(value, f"{component.get('id')}.{prop}")


def _check_alias(data: dict, report: Report) -> None:
    alias = data.get("alias")
    if not isinstance(alias, str) or not alias:
        report.error("alias is missing")
        return
    if not alias.startswith("/"):
        report.error(f"alias {alias!r} must start with /")
    if alias != "/" and alias.endswith("/"):
        report.error(f"alias {alias!r} must not end with /")
    if " " in alias:
        report.error(f"alias {alias!r} contains a space")


def _check_ids(bundle: Bundle, report: Report) -> None:
    seen = {}
    for component, number, _depth in bundle.walk():
        cid = component.get("id")
        if not cid:
            report.error(f"component {number} ({component.get('type')}) has no id")
            continue
        if cid in seen:
            report.error(f"duplicate id {cid!r} at components {seen[cid]} and {number}")
        else:
            seen[cid] = number
        if not component.get("type"):
            report.error(f"component {number} (id {cid}) has no type")


def _check_assets(bundle: Bundle, report: Report) -> None:
    for component, prop, ref in bundle.assets():
        where = f"{component.get('id')}.{prop}"
        path = ref.get("$asset", "")

        if not path.startswith("assets/"):
            report.error(f"{where}: asset path {path!r} must start with 'assets/'")
            continue
        resolved = (bundle.path / path).resolve()
        if not str(resolved).startswith(str(bundle.path.resolve())):
            report.error(f"{where}: asset path {path!r} escapes the bundle")
            continue
        if not resolved.exists():
            report.error(f"{where}: asset {path!r} does not exist")
            continue
        if resolved.suffix.lower() in IMAGE_SUFFIXES and not ref.get("alt", "").strip():
            report.warn(f"{where}: image {path!r} has no alt text")


def _check_attached(data: dict, report: Report) -> None:
    """`attached` holds entities that belong to the page, keyed by entity
    type. Threading is in named fields, so a `parent` that names no sibling
    is a thread with a hole in it: a warning, since the page still imports."""
    attached = data.get("attached")
    if not isinstance(attached, dict):
        return
    for entity_type, items in attached.items():
        if not isinstance(items, list):
            report.error(f"attached.{entity_type} must be a list")
            continue
        ids = [item.get("id") for item in items if isinstance(item, dict)]
        seen = set()
        for item_id in ids:
            if item_id in seen:
                report.error(f"attached.{entity_type}: duplicate id {item_id!r}")
            seen.add(item_id)
        for item in items:
            if not isinstance(item, dict):
                continue
            parent = item.get("parent")
            if parent is not None and parent not in seen:
                report.warn(
                    f"attached.{entity_type} {item.get('id')!r}: parent {parent!r} "
                    f"is not among its siblings"
                )


def _check_markdown_join(bundle: Bundle, report: Report) -> None:
    if not bundle.md_path.exists():
        return
    md_ids = set(bundle.markdown_ids())
    if not md_ids:
        report.warn(f"{bundle.md_path.name} declares no component ids in meta lines")
        return
    json_ids = {c.get("id") for c, _n, _d in bundle.walk() if c.get("id")}

    for missing in sorted(json_ids - md_ids):
        report.warn(f"component {missing!r} is in the JSON but not the Markdown")
    for orphan in sorted(md_ids - json_ids):
        report.warn(f"component {orphan!r} is in the Markdown but not the JSON")
