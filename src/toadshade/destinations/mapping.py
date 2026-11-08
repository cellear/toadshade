"""A mapping file: how a Toadshade tree lands on a destination that was built to fit it.

`toadshade-to-default-content` on its own writes for a plain Drupal site:
every page an `article`, every term in `tags`, every field flattened into the
body. That is the honest baseline, and the report counts what it loses. When
the destination has been modelled on the source (the dreamspeak-model recipe:
a `gig` type with `field_venue_name`, a `gig` vocabulary with `field_hide`),
a mapping file says where each bundle and each prop goes, and the converter
writes typed field items instead of a `<dl>`.

The file is JSON. Everything in it is optional; an empty mapping is the
generic behaviour.

    {
      "bundles": {
        "node-gig":         {"type": "gig"},
        "node-pile":        {"type": "page", "collapse": true},
        "taxonomy_term-gig": {"vocabulary": "gig"},
        "layout-moscone_flipped": {
          "type": "landing",
          "slots": {"top": "field_hero", "content": "body"},
          "drop": ["block", "menu", "view"],
          "ignore": ["layout", "path", "slogan"]
        }
      },
      "fields": {
        "field_venue_name": {"type": "string"},
        "field_gig_date":   {"type": "date"},
        "field_recording_url": {"type": "link"},
        "field_band_member_at_gig": {"type": "entity_reference", "target": "taxonomy_term"},
        "field_gig_image":  {"type": "image"},
        "field_mp3_field":  {"type": "file"},
        "field_iframe":     {"type": "text", "format": "iframable"},
        "field_hide":       {"type": "boolean", "unpublish": true},
        "field_order":      {"type": "decimal"}
      },
      "formats": {"filtered_html": "basic_html", "iframe": "iframable", "*": "basic_html"},
      "users": {"/accounts/admin": 1},
      "roles": {"editor": "content_editor"},
      "menus": {"main-menu": "main", "menu-footer-menu": "footer"},
      "timezone": "America/Los_Angeles"
    }

Bundle specs are keyed by the top component's type (`node-gig`) and fall back
to the source bundle name (`gig`) so a tree whose components carry no prefix
still maps. Field specs are global, not per bundle, because the source
systems this is written for (Backdrop, Drupal 7) share one storage per field
name across bundles; a `fields` key inside a bundle spec overrides them where
that is not true.

Field spec types and what the converter writes for each:

    string, decimal, integer, boolean   {"value": v}
    date                                {"value": "YYYY-MM-DD"}; `timezone` (or the mapping's)
                                        shifts a UTC wall-clock time first
    link                                {"uri": url, "title": label, "options": {}}
    entity_reference                    {"entity": uuid} when the alias is a bundle of the
                                        `target` kind in this conversion; otherwise reported
    text                                {"value": html, "format": f} from text/embed children
    image                               {"entity": uuid, "alt", "title", "width", "height"}
    file                                {"entity": uuid, "display": true, "description": ""}
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

#: Field spec types the converter knows how to write.
FIELD_TYPES = {"string", "decimal", "integer", "boolean", "date", "link", "entity_reference", "text", "image", "file"}

#: Which component types can feed a slot-mapped field.
SLOT_TYPES = {"image": {"image", "hero"}, "file": {"file"}, "text": {"text", "embed"}}


@dataclass
class FieldSpec:
    name: str
    type: str
    target: str = "taxonomy_term"      # entity_reference: the kind the field accepts
    format: Optional[str] = None       # text: the destination format for every item
    unpublish: bool = False            # boolean: a true value also unpublishes the entity
    timezone: Optional[str] = None     # date: zone the stored wall-clock time is shifted to

    @classmethod
    def from_dict(cls, name: str, data: dict) -> "FieldSpec":
        kind = str(data.get("type", "")).strip()
        if kind not in FIELD_TYPES:
            raise ValueError(f"mapping: field `{name}` has unknown type `{kind}`; one of {sorted(FIELD_TYPES)}")
        return cls(
            name=name,
            type=kind,
            target=str(data.get("target", "taxonomy_term")),
            format=data.get("format"),
            unpublish=bool(data.get("unpublish", False)),
            timezone=data.get("timezone"),
        )


@dataclass
class BundleSpec:
    key: str
    type: Optional[str] = None          # node type
    vocabulary: Optional[str] = None    # or vocabulary, for term bundles
    collapse: bool = False              # generic body-only mapping, into `type`
    slots: dict = field(default_factory=dict)      # slot name → field name (`body` = the body)
    drop: list = field(default_factory=list)       # child component types placed by config instead
    ignore: list = field(default_factory=list)     # props to leave out silently
    fields: dict = field(default_factory=dict)     # per-bundle FieldSpec overrides

    @property
    def bundle(self) -> Optional[str]:
        return self.type or self.vocabulary

    @classmethod
    def from_dict(cls, key: str, data: dict) -> "BundleSpec":
        return cls(
            key=key,
            type=data.get("type"),
            vocabulary=data.get("vocabulary"),
            collapse=bool(data.get("collapse", False)),
            slots=dict(data.get("slots") or {}),
            drop=list(data.get("drop") or []),
            ignore=list(data.get("ignore") or []),
            fields={name: FieldSpec.from_dict(name, spec) for name, spec in (data.get("fields") or {}).items()},
        )


@dataclass
class Mapping:
    bundles: dict = field(default_factory=dict)
    fields: dict = field(default_factory=dict)
    formats: dict = field(default_factory=dict)
    users: dict = field(default_factory=dict)      # alias → existing uid on the destination
    roles: dict = field(default_factory=dict)      # source role → destination role id
    menus: dict = field(default_factory=dict)      # source menu name → destination menu id
    timezone: Optional[str] = None
    source: Optional[Path] = None

    @classmethod
    def load(cls, path) -> "Mapping":
        path = Path(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls.from_dict(data, source=path)

    @classmethod
    def from_dict(cls, data: dict, source: Optional[Path] = None) -> "Mapping":
        if not isinstance(data, dict):
            raise ValueError("mapping: the file must hold one JSON object")
        return cls(
            bundles={key: BundleSpec.from_dict(key, spec) for key, spec in (data.get("bundles") or {}).items()},
            fields={name: FieldSpec.from_dict(name, spec) for name, spec in (data.get("fields") or {}).items()},
            formats=dict(data.get("formats") or {}),
            users={str(k): v for k, v in (data.get("users") or {}).items()},
            roles=dict(data.get("roles") or {}),
            menus=dict(data.get("menus") or {}),
            timezone=data.get("timezone"),
            source=source,
        )

    # -- lookups ------------------------------------------------------------

    def bundle_spec(self, component_type: str, source_bundle: str = "") -> Optional[BundleSpec]:
        """The spec for a top component (`node-gig`), else for its bundle name (`gig`)."""
        spec = self.bundles.get(component_type)
        if spec is None and source_bundle:
            spec = self.bundles.get(source_bundle)
        return spec

    def field_spec(self, name: str, bundle: Optional[BundleSpec] = None) -> Optional[FieldSpec]:
        if bundle is not None and name in bundle.fields:
            return bundle.fields[name]
        spec = self.fields.get(name)
        if spec is not None and spec.type == "date" and spec.timezone is None and self.timezone:
            spec = FieldSpec(spec.name, spec.type, spec.target, spec.format, spec.unpublish, self.timezone)
        return spec

    def format_for(self, source_format, default: str) -> str:
        """The destination text format for a source one: mapped, `*`, or the tool default."""
        if source_format and source_format in self.formats:
            return str(self.formats[source_format])
        if "*" in self.formats:
            return str(self.formats["*"])
        return default

    def is_empty(self) -> bool:
        return not (self.bundles or self.fields or self.formats or self.users or self.roles or self.menus)
