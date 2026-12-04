"""Drupal config and a mapping from a tree's `_site/schema.json` (SPEC 7a).

A fielded CMS (CommonSpot, with its Custom Elements, is the one in mind)
exports pages whose components are elements: one component type per element
type, props keyed by the element's field names, child elements in slots. Its
`_site/schema.json` lists those types and fields. From that this module
derives what a Drupal site needs before the content can land:

    config/node.type.<type>.yml                      one content type per page type
    config/paragraphs.paragraphs_type.<bundle>.yml   one paragraph type per element type
    config/field.storage.<entity>.<field>.yml        one storage per field name and entity type
    config/field.field.<entity>.<bundle>.<field>.yml one instance per field
    config/core.entity_form_display.*.default.yml    form displays (Paragraphs widget on the
    config/core.entity_view_display.*.default.yml    components fields) and view displays

and the mapping (`mapping.py`) that makes `toadshade-to-default-content`
write the same tree into those fields as paragraphs. The recipe that holds
the config says `strict: false`, so a type or field that already exists on
the destination is left as it is rather than failing the apply.

What the schema must say is written down in `AMS/DOC/exporter-contract-fielded-cms.md`;
the short version: a type is a page type when `pages` is true (or
`entity_type` is `node`), an element type when `entity_type` is `paragraph`
or `component` is true, and each field has a `type` from the list below,
`label`, `cardinality` (-1 unlimited), `required`, and for references
`target_type` and `target_bundles`. A field typed `$raw` (or of a type this
module does not know) becomes a `text_long` field holding the value as JSON,
and the report says so.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

#: Source field type names → Drupal field type. Drupal's own names pass
#: through; the rest are the words fielded CMSs and their exporters use.
DRUPAL_TYPES = {
    "string": "string", "plain": "string", "text_plain": "string", "textfield": "string", "varchar": "string",
    "string_long": "string_long", "textarea": "string_long", "text_long_plain": "string_long",
    "text": "text", "text_long": "text_long", "text_with_summary": "text_with_summary",
    "html": "text_long", "richtext": "text_long", "rich_text": "text_long", "wysiwyg": "text_long",
    "formatted_text": "text_long", "formattedtext": "text_long", "markdown": "text_long",
    "integer": "integer", "int": "integer", "number": "integer", "list_integer": "list_integer",
    "decimal": "decimal", "number_decimal": "decimal", "float": "float", "number_float": "float",
    "boolean": "boolean", "bool": "boolean", "checkbox": "boolean",
    "datetime": "datetime", "date": "datetime", "daterange": "datetime", "timestamp": "timestamp",
    "link": "link", "url": "link",
    "image": "image",
    "file": "file", "document": "file", "attachment": "file",
    "entity_reference": "entity_reference", "reference": "entity_reference", "taxonomy_term_reference": "entity_reference",
    "entity_reference_revisions": "entity_reference_revisions", "paragraphs": "entity_reference_revisions",
    "components": "entity_reference_revisions", "elements": "entity_reference_revisions",
    "list_string": "list_string", "select": "list_string", "list": "list_string", "options": "list_string",
    "email": "email", "telephone": "telephone", "phone": "telephone",
}

#: Drupal field type → the mapping's field spec type (`mapping.FIELD_TYPES`).
MAPPING_TYPES = {
    "string": "string", "string_long": "string", "email": "string", "telephone": "string", "list_string": "string",
    "text": "text", "text_long": "text", "text_with_summary": "text",
    "integer": "integer", "list_integer": "integer", "timestamp": "integer",
    "decimal": "decimal", "float": "decimal",
    "boolean": "boolean",
    "datetime": "date",
    "link": "link",
    "image": "image",
    "file": "file",
    "entity_reference": "entity_reference",
    "entity_reference_revisions": "paragraphs",
}

#: Which module provides each field type (`core` for the ones in the kernel).
FIELD_MODULES = {
    "string": "core", "string_long": "core", "integer": "core", "decimal": "core", "float": "core",
    "boolean": "core", "email": "core", "entity_reference": "core", "timestamp": "core",
    "text": "text", "text_long": "text", "text_with_summary": "text",
    "datetime": "datetime", "link": "link", "image": "image", "file": "file",
    "entity_reference_revisions": "entity_reference_revisions",
    "list_string": "options", "list_integer": "options", "telephone": "telephone",
}

ENTITY_MODULES = {"node": "node", "paragraph": "paragraphs"}
ENTITY_BUNDLE_CONFIG = {"node": "node.type.{bundle}", "paragraph": "paragraphs.paragraphs_type.{bundle}"}

WIDGETS = {
    "string": ("string_textfield", "core", {"size": 60, "placeholder": ""}),
    "string_long": ("string_textarea", "core", {"rows": 5, "placeholder": ""}),
    "text": ("text_textfield", "text", {"size": 60, "placeholder": ""}),
    "text_long": ("text_textarea", "text", {"rows": 5, "placeholder": ""}),
    "text_with_summary": ("text_textarea_with_summary", "text", {"rows": 9, "summary_rows": 3, "placeholder": "", "show_summary": False}),
    "integer": ("number", "core", {"placeholder": ""}),
    "decimal": ("number", "core", {"placeholder": ""}),
    "float": ("number", "core", {"placeholder": ""}),
    "timestamp": ("datetime_timestamp", "core", {}),
    "boolean": ("boolean_checkbox", "core", {"display_label": True}),
    "datetime": ("datetime_default", "datetime", {}),
    "link": ("link_default", "link", {"placeholder_url": "", "placeholder_title": ""}),
    "image": ("image_image", "image", {"progress_indicator": "throbber", "preview_image_style": "thumbnail"}),
    "file": ("file_generic", "file", {"progress_indicator": "throbber"}),
    "entity_reference": ("entity_reference_autocomplete", "core", {"match_operator": "CONTAINS", "match_limit": 10, "size": 60, "placeholder": ""}),
    "entity_reference_revisions": ("paragraphs", "paragraphs", {
        "title": "Paragraph", "title_plural": "Paragraphs", "edit_mode": "closed", "closed_mode": "summary",
        "autocollapse": "none", "closed_mode_threshold": 0, "add_mode": "dropdown", "form_display_mode": "default",
        "default_paragraph_type": "", "features": {"add_above": "0", "collapse_edit_all": "collapse_edit_all", "duplicate": "duplicate"},
    }),
    "list_string": ("options_select", "options", {}),
    "list_integer": ("options_select", "options", {}),
    "email": ("email_default", "core", {"placeholder": "", "size": 60}),
    "telephone": ("telephone_default", "telephone", {"placeholder": ""}),
}

FORMATTERS = {
    "string": ("string", "core", {"link_to_entity": False}),
    "string_long": ("basic_string", "core", {}),
    "text": ("text_default", "text", {}),
    "text_long": ("text_default", "text", {}),
    "text_with_summary": ("text_default", "text", {}),
    "integer": ("number_integer", "core", {"thousand_separator": "", "prefix_suffix": True}),
    "decimal": ("number_decimal", "core", {"thousand_separator": "", "decimal_separator": ".", "scale": 2, "prefix_suffix": True}),
    "float": ("number_decimal", "core", {"thousand_separator": "", "decimal_separator": ".", "scale": 2, "prefix_suffix": True}),
    "timestamp": ("timestamp", "core", {"date_format": "medium", "custom_date_format": "", "timezone": "", "tooltip": {"date_format": "long", "custom_date_format": ""}, "time_diff": {"enabled": False, "future_format": "@interval hence", "past_format": "@interval ago", "granularity": 2, "refresh": 60}}),
    "boolean": ("boolean", "core", {"format": "default", "format_custom_false": "", "format_custom_true": ""}),
    "datetime": ("datetime_default", "datetime", {"timezone_override": "", "format_type": "medium"}),
    "link": ("link", "link", {"trim_length": 80, "url_only": False, "url_plain": False, "rel": "", "target": ""}),
    "image": ("image", "image", {"image_link": "", "image_style": "", "image_loading": {"attribute": "lazy"}}),
    "file": ("file_default", "file", {"use_description_as_link_text": True}),
    "entity_reference": ("entity_reference_label", "core", {"link": True}),
    "entity_reference_revisions": ("entity_reference_revisions_entity_view", "entity_reference_revisions", {"view_mode": "default", "link": ""}),
    "list_string": ("list_default", "options", {}),
    "list_integer": ("list_default", "options", {}),
    "email": ("basic_string", "core", {}),
    "telephone": ("basic_string", "core", {}),
}

IMAGE_EXTENSIONS = "png gif jpg jpeg webp svg"
FILE_EXTENSIONS = "txt pdf doc docx xls xlsx ppt pptx csv zip mp3 mp4 m4a wav"
#: Node field names the standard profile already has; never prefixed on a node.
NODE_FIELDS = {"body"}


def machine_name(text: str, limit: int = 32) -> str:
    name = re.sub(r"[^a-z0-9_]+", "_", str(text).strip().lower()).strip("_")
    name = re.sub(r"_+", "_", name)
    if not name:
        name = "x"
    if name[0].isdigit():
        name = "f_" + name
    return name[:limit].rstrip("_")


def field_name(source: str, entity_type: str = "node") -> str:
    """A Drupal field name for a source field: `field_` + machine name, 32 chars.
    A node's `body` stays `body`, the standard profile's text_with_summary field."""
    name = machine_name(source)
    if entity_type == "node" and name in NODE_FIELDS:
        return name
    if not name.startswith("field_"):
        name = "field_" + name
    return name[:32].rstrip("_")


def find_schema(content_root, site_dir=None) -> Optional[Path]:
    """`_site/schema.json` next to the content root (SPEC 7a layout), inside
    it (October layout), or in an explicit `--site-dir`."""
    root = Path(content_root)
    candidates = []
    if site_dir:
        candidates.append(Path(site_dir) / "schema.json")
    candidates += [root.parent / "_site" / "schema.json", root / "_site" / "schema.json"]
    for path in candidates:
        if path.is_file():
            return path
    return None


@dataclass
class TypeInfo:
    key: str                 # the schema's `type`: the component type / bundle type in the tree
    entity_type: str         # node or paragraph
    bundle: str              # the Drupal bundle machine name
    label: str
    description: str = ""
    fields: dict = field(default_factory=dict)   # source field name → FieldInfo


@dataclass
class FieldInfo:
    source: str
    name: str                # Drupal field name
    drupal_type: str
    label: str
    cardinality: int = 1
    required: bool = False
    target_type: Optional[str] = None
    target_bundles: list = field(default_factory=list)   # Drupal bundle machine names
    allowed_values: list = field(default_factory=list)
    raw: bool = False        # `$raw` or unknown: text_long holding JSON
    source_type: str = ""


@dataclass
class GeneratedConfig:
    config: dict = field(default_factory=dict)    # config name → data
    mapping: dict = field(default_factory=dict)   # a mapping.py document
    install: list = field(default_factory=list)   # modules recipe.yml must install
    losses: list = field(default_factory=list)    # (kind, detail) for the report
    notes: list = field(default_factory=list)     # one-line summaries for the report
    types: list = field(default_factory=list)     # TypeInfo, pages first


def load_schema(path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("types"), list):
        raise ValueError(f"{path}: a schema is an object with a `types` list (SPEC 7a)")
    return data


def is_page_type(entry: dict) -> bool:
    return bool(entry.get("pages")) or entry.get("entity_type") == "node"


def is_component_type(entry: dict) -> bool:
    if entry.get("pages"):
        return False
    return entry.get("entity_type") == "paragraph" or bool(entry.get("component"))


def generate(
    schema: dict,
    components_field: str = "field_components",
    files_dir: str = "toadshade",
    langcode: str = "en",
    displays: bool = True,
    text_format: Optional[str] = None,
) -> GeneratedConfig:
    """Config and a mapping for every page type and element type in a schema."""
    out = GeneratedConfig()
    entries = [e for e in schema.get("types") or [] if isinstance(e, dict) and e.get("type")]

    # Pass 1: the types, so references between them resolve whatever the order.
    bundle_for: dict = {}   # schema type key → (entity_type, bundle)
    types: list = []
    for entry in entries:
        if is_page_type(entry):
            entity_type = "node"
        elif is_component_type(entry):
            entity_type = "paragraph"
        else:
            out.losses.append(("config-type-skipped", f"`{entry['type']}` ({entry.get('entity_type') or 'no entity_type'}, pages {bool(entry.get('pages'))}) is neither a page type nor an element type; no config written"))
            continue
        bundle = machine_name(entry.get("bundle") or entry["type"])
        bundle_for[str(entry["type"])] = (entity_type, bundle)
        if entry.get("bundle"):
            bundle_for.setdefault(str(entry["bundle"]), (entity_type, bundle))
        types.append(TypeInfo(
            key=str(entry["type"]), entity_type=entity_type, bundle=bundle,
            label=str(entry.get("label") or entry["type"]), description=str(entry.get("description") or ""),
        ))
    paragraph_bundles = [t.bundle for t in types if t.entity_type == "paragraph"]

    def resolve_bundles(names, want: str) -> list:
        found = []
        for name in names or []:
            hit = bundle_for.get(str(name))
            if hit is not None and hit[0] == want:
                found.append(hit[1])
            else:
                found.append(machine_name(name))
        return found

    # Pass 2: the fields. One storage per (entity type, field name); a second
    # type under the same name gets a longer name and a note.
    storages: dict = {}   # (entity_type, name) → FieldInfo (the first one)
    by_key = {e["type"]: e for e in entries}
    for info in types:
        entry = by_key[info.key]
        fields = entry.get("fields") or {}
        if not isinstance(fields, dict):
            out.losses.append(("config-fields-unreadable", f"`{info.key}`: `fields` is not an object; the type gets no fields"))
            fields = {}
        for source, spec in fields.items():
            spec = spec if isinstance(spec, dict) else {"type": str(spec)}
            source_type = str(spec.get("type") or "").strip()
            raw = spec.get("toadshade") == "$raw"
            drupal_type = DRUPAL_TYPES.get(source_type.lower()) if not raw else None
            if drupal_type is None:
                raw = True
                drupal_type = "text_long"
                why = "`$raw` passthrough" if spec.get("toadshade") == "$raw" else f"unknown type `{source_type}`"
                out.losses.append(("config-raw-field", f"`{info.key}.{source}` is a {why}; created as `text_long`, values are written as JSON"))
            name = field_name(source, info.entity_type)
            if drupal_type == "entity_reference_revisions":
                target_type, target_bundles = "paragraph", resolve_bundles(spec.get("target_bundles"), "paragraph") or list(paragraph_bundles)
            elif drupal_type == "entity_reference":
                target_type = str(spec.get("target_type") or "node")
                target_bundles = resolve_bundles(spec.get("target_bundles"), target_type)
            else:
                target_type, target_bundles = None, []
            cardinality = spec.get("cardinality", 1)
            try:
                cardinality = int(cardinality)
            except (TypeError, ValueError):
                cardinality = 1
            if cardinality == 0:
                cardinality = 1
            finfo = FieldInfo(
                source=source, name=name, drupal_type=drupal_type, label=str(spec.get("label") or source),
                cardinality=cardinality, required=bool(spec.get("required", False)),
                target_type=target_type, target_bundles=target_bundles,
                allowed_values=_allowed_values(spec.get("allowed_values")), raw=raw, source_type=source_type,
            )
            existing = storages.get((info.entity_type, name))
            if existing is not None and (existing.drupal_type != drupal_type or existing.target_type != target_type):
                renamed = field_name(f"{info.bundle}_{source}", info.entity_type)
                out.losses.append(("config-field-renamed", f"`{info.key}.{source}` is a {drupal_type} but `{name}` on {info.entity_type} is already a {existing.drupal_type}; created as `{renamed}`"))
                finfo.name = renamed
                name = renamed
            storages.setdefault((info.entity_type, name), finfo)
            info.fields[source] = finfo
        # A page type with no components field gets one, so its components have somewhere to go.
        if info.entity_type == "node" and not any(f.drupal_type == "entity_reference_revisions" for f in info.fields.values()) and paragraph_bundles:
            finfo = FieldInfo(source=components_field, name=components_field, drupal_type="entity_reference_revisions",
                              label="Components", cardinality=-1, target_type="paragraph", target_bundles=list(paragraph_bundles))
            storages.setdefault(("node", components_field), finfo)
            info.fields[components_field] = finfo
            out.notes.append(f"`{info.key}` has no components field in the schema; `{components_field}` was added, accepting every paragraph type.")

    out.types = types

    # Pass 3: config.
    modules = {"node", "field", "text", "path"}
    for info in types:
        out.config[ENTITY_BUNDLE_CONFIG[info.entity_type].format(bundle=info.bundle)] = bundle_config(info, langcode)
        if info.entity_type == "paragraph":
            modules.update({"paragraphs", "entity_reference_revisions"})
    for (entity_type, name), finfo in storages.items():
        out.config[f"field.storage.{entity_type}.{name}"] = storage_config(entity_type, finfo, langcode)
        module = FIELD_MODULES[finfo.drupal_type]
        if module != "core":
            modules.add(module)
        if finfo.drupal_type in ("image", "file"):
            modules.add("file")
        if finfo.drupal_type == "entity_reference_revisions":
            modules.update({"paragraphs", "entity_reference_revisions"})
    for info in types:
        for finfo in info.fields.values():
            out.config[f"field.field.{info.entity_type}.{info.bundle}.{finfo.name}"] = instance_config(info, finfo, files_dir, langcode)
        if displays:
            out.config[f"core.entity_form_display.{info.entity_type}.{info.bundle}.default"] = form_display(info, langcode)
            out.config[f"core.entity_view_display.{info.entity_type}.{info.bundle}.default"] = view_display(info, langcode)
    out.install = sorted(modules)

    # Pass 4: the mapping.
    out.mapping = build_mapping(types, components_field, text_format)
    pages = sum(1 for t in types if t.entity_type == "node")
    out.notes.insert(0, f"Config generated from the schema: {pages} content type(s), {len(types) - pages} paragraph type(s), {len(storages)} field storage(s), {len(out.config)} config file(s); recipe installs {', '.join(out.install)}.")
    return out


def _allowed_values(values) -> list:
    if isinstance(values, dict):
        return [{"value": str(k), "label": str(v)} for k, v in values.items()]
    if isinstance(values, list):
        out = []
        for v in values:
            if isinstance(v, dict) and "value" in v:
                out.append({"value": str(v["value"]), "label": str(v.get("label", v["value"]))})
            else:
                out.append({"value": str(v), "label": str(v)})
        return out
    return []


# -- config documents ---------------------------------------------------------


def bundle_config(info: TypeInfo, langcode: str) -> dict:
    if info.entity_type == "node":
        return {
            "langcode": langcode, "status": True, "dependencies": {},
            "name": info.label, "type": info.bundle, "description": info.description or None, "help": None,
            "new_revision": True, "preview_mode": 1, "display_submitted": True,
        }
    return {
        "langcode": langcode, "status": True, "dependencies": {},
        "id": info.bundle, "label": info.label, "icon_uuid": None, "icon_default": None,
        "description": info.description or None, "behavior_plugins": {},
    }


def storage_settings(finfo: FieldInfo) -> dict:
    t = finfo.drupal_type
    if t == "string":
        return {"max_length": 255, "is_ascii": False, "case_sensitive": False}
    if t == "string_long":
        return {"case_sensitive": False}
    if t == "text":
        return {"max_length": 255}
    if t == "integer":
        return {"unsigned": False, "size": "normal"}
    if t == "decimal":
        return {"precision": 10, "scale": 2}
    if t == "datetime":
        return {"datetime_type": "date"}
    if t == "image":
        return {"target_type": "file", "display_field": False, "display_default": False, "uri_scheme": "public",
                "default_image": {"uuid": None, "alt": "", "title": "", "width": None, "height": None}}
    if t == "file":
        return {"target_type": "file", "display_field": False, "display_default": False, "uri_scheme": "public"}
    if t in ("entity_reference", "entity_reference_revisions"):
        return {"target_type": finfo.target_type or "node"}
    if t in ("list_string", "list_integer"):
        return {"allowed_values": finfo.allowed_values, "allowed_values_function": ""}
    return {}


def storage_config(entity_type: str, finfo: FieldInfo, langcode: str) -> dict:
    module = FIELD_MODULES[finfo.drupal_type]
    depends = sorted({ENTITY_MODULES[entity_type]} | ({module} if module != "core" else set()))
    if finfo.drupal_type in ("image", "file"):
        depends = sorted(set(depends) | {"file"})
    return {
        "langcode": langcode, "status": True, "dependencies": {"module": depends},
        "id": f"{entity_type}.{finfo.name}", "field_name": finfo.name, "entity_type": entity_type,
        "type": finfo.drupal_type, "settings": storage_settings(finfo), "module": module,
        "locked": False, "cardinality": finfo.cardinality, "translatable": True, "indexes": {},
        "persist_with_no_fields": False, "custom_storage": False,
    }


def instance_settings(finfo: FieldInfo, files_dir: str) -> dict:
    t = finfo.drupal_type
    if t in ("text", "text_long"):
        return {"allowed_formats": []}
    if t == "text_with_summary":
        return {"display_summary": True, "required_summary": False, "allowed_formats": []}
    if t == "boolean":
        return {"on_label": "On", "off_label": "Off"}
    if t in ("integer", "decimal", "float"):
        return {"min": None, "max": None, "prefix": "", "suffix": ""}
    if t == "link":
        return {"title": 1, "link_type": 17}
    if t == "image":
        return {"handler": "default:file", "handler_settings": {}, "file_directory": files_dir, "file_extensions": IMAGE_EXTENSIONS,
                "max_filesize": "", "max_resolution": "", "min_resolution": "", "alt_field": True, "alt_field_required": False,
                "title_field": True, "title_field_required": False,
                "default_image": {"uuid": None, "alt": "", "title": "", "width": None, "height": None}}
    if t == "file":
        return {"handler": "default:file", "handler_settings": {}, "file_directory": files_dir, "file_extensions": FILE_EXTENSIONS,
                "max_filesize": "", "description_field": True}
    if t == "entity_reference_revisions":
        return {"handler": "default:paragraph", "handler_settings": {
            "target_bundles": {b: b for b in finfo.target_bundles}, "negate": 0,
            "target_bundles_drag_drop": {b: {"weight": i, "enabled": True} for i, b in enumerate(finfo.target_bundles)},
        }}
    if t == "entity_reference":
        settings: dict = {"target_bundles": {b: b for b in finfo.target_bundles} or None}
        if finfo.target_type == "taxonomy_term":
            settings["sort"] = {"field": "name", "direction": "asc"}
            settings["auto_create"] = False
            settings["auto_create_bundle"] = ""
        else:
            settings["sort"] = {"field": "_none", "direction": "ASC"}
            settings["auto_create"] = False
            settings["auto_create_bundle"] = ""
        return {"handler": f"default:{finfo.target_type}", "handler_settings": settings}
    return {}


def instance_config(info: TypeInfo, finfo: FieldInfo, files_dir: str, langcode: str) -> dict:
    config = [f"field.storage.{info.entity_type}.{finfo.name}", ENTITY_BUNDLE_CONFIG[info.entity_type].format(bundle=info.bundle)]
    if finfo.drupal_type == "entity_reference_revisions":
        config += [f"paragraphs.paragraphs_type.{b}" for b in finfo.target_bundles]
    elif finfo.drupal_type == "entity_reference" and finfo.target_type in ENTITY_BUNDLE_CONFIG:
        config += [ENTITY_BUNDLE_CONFIG[finfo.target_type].format(bundle=b) for b in finfo.target_bundles]
    elif finfo.drupal_type == "entity_reference" and finfo.target_type == "taxonomy_term":
        config += [f"taxonomy.vocabulary.{b}" for b in finfo.target_bundles]
    depends: dict = {"config": sorted(set(config))}
    module = FIELD_MODULES[finfo.drupal_type]
    if module != "core":
        depends["module"] = [module]
    description = ""
    if finfo.raw:
        description = f"Source field type `{finfo.source_type or 'unknown'}`, passed through as JSON by toadshade-to-default-content."
    return {
        "langcode": langcode, "status": True, "dependencies": depends,
        "id": f"{info.entity_type}.{info.bundle}.{finfo.name}", "field_name": finfo.name,
        "entity_type": info.entity_type, "bundle": info.bundle, "label": finfo.label, "description": description,
        "required": finfo.required, "translatable": False, "default_value": [], "default_value_callback": "",
        "settings": instance_settings(finfo, files_dir), "field_type": finfo.drupal_type,
    }


def form_display(info: TypeInfo, langcode: str) -> dict:
    content: dict = {}
    modules: set = set()
    weight = 0
    if info.entity_type == "node":
        content["title"] = {"type": "string_textfield", "weight": weight, "region": "content", "settings": {"size": 60, "placeholder": ""}, "third_party_settings": {}}
        weight += 1
    for finfo in info.fields.values():
        widget, module, settings = WIDGETS[finfo.drupal_type]
        content[finfo.name] = {"type": widget, "weight": weight, "region": "content", "settings": settings, "third_party_settings": {}}
        if module != "core":
            modules.add(module)
        weight += 1
    if info.entity_type == "node":
        for name, widget, settings in (
            ("status", "boolean_checkbox", {"display_label": True}),
            ("uid", "entity_reference_autocomplete", {"match_operator": "CONTAINS", "match_limit": 10, "size": 60, "placeholder": ""}),
            ("created", "datetime_timestamp", {}),
            ("promote", "boolean_checkbox", {"display_label": True}),
            ("sticky", "boolean_checkbox", {"display_label": True}),
            ("path", "path", {}),
        ):
            content[name] = {"type": widget, "weight": weight, "region": "content", "settings": settings, "third_party_settings": {}}
            weight += 1
        modules.add("path")
    depends = {"config": sorted([f"field.field.{info.entity_type}.{info.bundle}.{f.name}" for f in info.fields.values()] + [ENTITY_BUNDLE_CONFIG[info.entity_type].format(bundle=info.bundle)])}
    if modules:
        depends["module"] = sorted(modules)
    return {
        "langcode": langcode, "status": True, "dependencies": depends,
        "id": f"{info.entity_type}.{info.bundle}.default", "targetEntityType": info.entity_type, "bundle": info.bundle,
        "mode": "default", "content": content, "hidden": {},
    }


def view_display(info: TypeInfo, langcode: str) -> dict:
    content: dict = {}
    modules: set = set()
    weight = 0
    label = "above" if info.entity_type == "node" else "hidden"
    for finfo in info.fields.values():
        formatter, module, settings = FORMATTERS[finfo.drupal_type]
        content[finfo.name] = {"type": formatter, "label": "hidden" if finfo.drupal_type == "entity_reference_revisions" else label,
                               "weight": weight, "region": "content", "settings": settings, "third_party_settings": {}}
        if module != "core":
            modules.add(module)
        weight += 1
    hidden: dict = {}
    if info.entity_type == "node":
        content["links"] = {"weight": weight, "region": "content", "settings": {}, "third_party_settings": {}}
    depends = {"config": sorted([f"field.field.{info.entity_type}.{info.bundle}.{f.name}" for f in info.fields.values()] + [ENTITY_BUNDLE_CONFIG[info.entity_type].format(bundle=info.bundle)])}
    if modules:
        depends["module"] = sorted(modules)
    return {
        "langcode": langcode, "status": True, "dependencies": depends,
        "id": f"{info.entity_type}.{info.bundle}.default", "targetEntityType": info.entity_type, "bundle": info.bundle,
        "mode": "default", "content": content, "hidden": hidden,
    }


# -- the mapping ---------------------------------------------------------------


def build_mapping(types: list, components_field: str, text_format: Optional[str]) -> dict:
    """A `mapping.py` document for the generated model: bundle specs for page
    types, paragraph specs for element types, one field spec per field."""
    bundles: dict = {}
    paragraphs: dict = {}
    fields: dict = {}
    conflicts: set = set()

    def field_spec(finfo: FieldInfo) -> dict:
        spec: dict = {"type": MAPPING_TYPES[finfo.drupal_type]}
        if finfo.drupal_type == "entity_reference":
            spec["target"] = finfo.target_type or "node"
        return spec

    for info in types:
        props = {src: f.name for src, f in info.fields.items() if f.drupal_type != "entity_reference_revisions"}
        slots = {src: f.name for src, f in info.fields.items() if f.drupal_type == "entity_reference_revisions"}
        local_fields: dict = {}
        for finfo in info.fields.values():
            spec = field_spec(finfo)
            if finfo.name in fields and fields[finfo.name] != spec:
                local_fields[finfo.name] = spec
                conflicts.add(finfo.name)
            else:
                fields.setdefault(finfo.name, spec)
        if info.entity_type == "node":
            entry: dict = {"type": info.bundle}
            if props:
                entry["props"] = props
            if slots:
                entry["slots"] = slots
                entry["components_field"] = next(iter(slots.values()))
            if local_fields:
                entry["fields"] = local_fields
            bundles[info.key] = entry
        else:
            entry = {"bundle": info.bundle}
            if props:
                entry["props"] = props
            if slots:
                entry["slots"] = slots
            if local_fields:
                entry["fields"] = local_fields
            paragraphs[info.key] = entry
    mapping: dict = {
        "_note": "Generated by toadshade-to-default-content --generate-config from _site/schema.json. Edit and pass back with --mapping.",
        "components_field": components_field,
        "bundles": bundles,
        "paragraphs": paragraphs,
        "fields": fields,
    }
    if text_format:
        mapping["formats"] = {"*": text_format}
    return mapping
