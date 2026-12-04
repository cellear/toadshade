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
        "node-gig":         {"type": "gig", "props": {"venue": "field_venue_name"}},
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

Bundle specs are keyed by the bundle's top-level `type` when it has one (SPEC
0.2), else by the top component's type (`node-gig`), and fall back to the
source bundle name (`gig`) so a tree whose components carry no prefix still
maps. A bundle spec's `props` renames a prop to the field it lands in; a prop
not named there lands in the field of the same name. Field specs are global,
not per bundle, because the source systems this is written for (Backdrop,
Drupal 7) share one storage per field name across bundles; a `fields` key
inside a bundle spec overrides them where that is not true.

Paragraphs. When the destination holds a page's structured content as
Paragraphs (`entity_reference_revisions` fields pointing at `paragraph`
entities), a `paragraphs` section says which paragraph type each component
type becomes and where its props and slots go, and `components_field` names
the node field the top-level components land in:

    {
      "components_field": "field_components",
      "bundles": {
        "commonspot-page": {"type": "fielded_page", "slots": {"main": "field_components", "aside": "field_sidebar"}}
      },
      "paragraphs": {
        "text":           {"bundle": "text",    "props": {"body_html": "field_text"}},
        "commonspot-faq": {"bundle": "faq",     "props": {"question": "field_question", "answer": "field_answer"}},
        "columns":        {"bundle": "columns", "slots": {"left": "field_left", "right": "field_right"}},
        "image":          {"bundle": "picture", "props": {"image": "field_picture"}}
      },
      "fields": {
        "field_components": {"type": "paragraphs"},
        "field_sidebar":    {"type": "paragraphs"},
        "field_left":       {"type": "paragraphs"},
        "field_right":      {"type": "paragraphs"},
        "field_text":       {"type": "text"},
        "field_question":   {"type": "string"},
        "field_answer":     {"type": "text"},
        "field_picture":    {"type": "image"}
      }
    }

A paragraph spec is keyed by component type. `props` maps a prop name to a
field on the paragraph; `slots` maps a slot name to a `paragraphs` field on
it, so nesting recurses. A paragraph field with no spec in `fields` is typed
from its value (an image asset is `image`, a boolean `boolean`, a `body_html`
prop `text`, and so on). `components_field` may be set globally or per bundle
spec; a bundle spec's `slots` may also name a `paragraphs` field directly.
Without a `paragraphs` section nothing changes: the component tree is
flattened into the body as before.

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
    paragraphs                          {"entity": {"_meta": {...}, "default": {...}}}, one nested
                                        paragraph record per child component, in document order
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

#: Field spec types the converter knows how to write.
FIELD_TYPES = {"string", "decimal", "integer", "boolean", "date", "link", "entity_reference", "text", "image", "file", "paragraphs"}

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
    props: dict = field(default_factory=dict)      # prop name → field name, when they differ
    drop: list = field(default_factory=list)       # child component types placed by config instead
    ignore: list = field(default_factory=list)     # props to leave out silently
    fields: dict = field(default_factory=dict)     # per-bundle FieldSpec overrides
    components_field: Optional[str] = None         # paragraphs field for slots the spec does not name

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
            props=dict(data.get("props") or {}),
            drop=list(data.get("drop") or []),
            ignore=list(data.get("ignore") or []),
            fields={name: FieldSpec.from_dict(name, spec) for name, spec in (data.get("fields") or {}).items()},
            components_field=data.get("components_field"),
        )


@dataclass
class ParagraphSpec:
    """How one component type becomes a paragraph."""

    key: str                                        # component type
    bundle: str                                     # paragraph type (bundle) on the destination
    props: dict = field(default_factory=dict)       # prop name → field on the paragraph
    slots: dict = field(default_factory=dict)       # slot name → `paragraphs` field on the paragraph
    fields: dict = field(default_factory=dict)      # per-paragraph FieldSpec overrides

    @classmethod
    def from_dict(cls, key: str, data: dict) -> "ParagraphSpec":
        if not isinstance(data, dict) or not str(data.get("bundle", "")).strip():
            raise ValueError(f"mapping: paragraph `{key}` needs a `bundle` (the paragraph type it becomes)")
        props = data.get("props") or {}
        slots = data.get("slots") or {}
        for label, table in (("props", props), ("slots", slots)):
            if not isinstance(table, dict) or not all(isinstance(v, str) and v for v in table.values()):
                raise ValueError(f"mapping: paragraph `{key}` `{label}` must map names to field names")
        return cls(
            key=key,
            bundle=str(data["bundle"]).strip(),
            props=dict(props),
            slots=dict(slots),
            fields={name: FieldSpec.from_dict(name, spec) for name, spec in (data.get("fields") or {}).items()},
        )

    def text_field(self, mapping: "Mapping") -> Optional[str]:
        """The first prop target typed `text`: where flattened prose can go."""
        for prop, name in self.props.items():
            spec = mapping.field_spec(name, self)
            if (spec is not None and spec.type == "text") or (spec is None and prop in ("body_html", "body")):
                return name
        return None


@dataclass
class Mapping:
    bundles: dict = field(default_factory=dict)
    fields: dict = field(default_factory=dict)
    formats: dict = field(default_factory=dict)
    users: dict = field(default_factory=dict)      # alias → existing uid on the destination
    roles: dict = field(default_factory=dict)      # source role → destination role id
    menus: dict = field(default_factory=dict)      # source menu name → destination menu id
    timezone: Optional[str] = None
    paragraphs: dict = field(default_factory=dict)  # component type → ParagraphSpec
    components_field: Optional[str] = None         # default node field for top-level components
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
            paragraphs={key: ParagraphSpec.from_dict(key, spec) for key, spec in (data.get("paragraphs") or {}).items()},
            components_field=data.get("components_field"),
            source=source,
        )

    # -- lookups ------------------------------------------------------------

    def bundle_spec(self, component_type: str, source_bundle: str = "", bundle_type: Optional[str] = None) -> Optional[BundleSpec]:
        """The spec for a bundle's `type` (0.2), else for its top component
        (`node-gig`), else for its source bundle name (`gig`)."""
        spec = self.bundles.get(bundle_type) if bundle_type else None
        if spec is None:
            spec = self.bundles.get(component_type)
        if spec is None and source_bundle:
            spec = self.bundles.get(source_bundle)
        return spec

    def paragraph_spec(self, component_type: str) -> Optional[ParagraphSpec]:
        return self.paragraphs.get(component_type)

    def components_field_for(self, bundle: Optional[BundleSpec]) -> Optional[str]:
        """The node field top-level components land in: the bundle spec's,
        else the mapping's. None when this tree is not written as paragraphs."""
        if not self.paragraphs:
            return None
        if bundle is not None and bundle.components_field:
            return bundle.components_field
        return self.components_field

    def field_spec(self, name: str, bundle=None) -> Optional[FieldSpec]:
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
        return not (self.bundles or self.fields or self.formats or self.users or self.roles or self.menus or self.paragraphs)
