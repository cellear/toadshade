# Exporter contract: a fielded CMS to Toadshade, so it lands as Paragraphs

For whoever writes `commonspot-to-toadshade` (or any exporter from a CMS
whose pages are built from fielded elements). If the output keeps to this
page, `toadshade-to-default-content --generate-config` builds the Drupal
content model from it and imports every page as a node whose elements are
Paragraphs, and the report names exactly what did not fit. Normative text is
SPEC.md (0.2 draft): §2 layout, §3 components, vocabulary, `$raw`, §7a the
tree and `_site/schema.json`. This page is what the destination actually
reads.

## The tree

```
TOADSHADE/
├── toadshade.json              manifest (SPEC 7a; not read by the destination yet)
├── content/<type>/<slug>/      one bundle per page, type-first
│   ├── <slug>.json
│   ├── <slug>.md
│   ├── <slug>.html
│   └── assets/
└── _site/
    ├── schema.json             read by --generate-config
    └── entities/<type>/<bundle>.json   shared elements and everything that is not a page
```

The destination takes `content/` and looks for `_site/schema.json` beside it.

## The bundle

- `type`: the page type's machine name, the same word as the folder under
  `content/` and as the `type` of its entry in `schema.json`. Lower case,
  `[a-z0-9_]`, 32 characters or fewer, because it becomes a Drupal bundle
  name as it stands (`cs_page`, not `CommonSpot Page`). Also prefer it when
  the source has one page template per type; when the source has only
  "pages", use `page`.
- `alias`: the page's URL path. It is the page's identity: two pages with
  the same alias become one node. The front page is `/`.
- `components`: **either** one wrapper component whose `type` equals the
  bundle `type`, whose `props` are the page's own fields (title, subtitle,
  metadata) and whose `slots` are the page's regions holding the elements,
  **or**, when the page type has no fields of its own, the elements
  themselves as the top-level list. Pick one per page type and keep to it.
  A slot named `body` goes to the node body, not to paragraphs, unless the
  mapping says otherwise.
- `meta`: `source` (`commonspot:page/101`), `status`, `created`, `changed`,
  `uid` as the account's alias. Other keys are kept and listed as dropped.

## Components: one type per element type

- `type`: a neutral name where the mapping is obvious (SPEC §3 vocabulary):
  `text` for prose, `image` for one picture, `embed` for a player,
  `columns` with `column` children for a layout container. Otherwise the
  source's own element name, prefixed with the source where it would be
  ambiguous: `commonspot-faq`, `commonspot-callout`, `commonspot-map`. The
  same string must appear as a `type` in `schema.json`; the paragraph type
  is derived from it (`commonspot_faq`) unless the schema entry gives a
  `bundle` (`faq`).
- `props`: keyed by the element's **field names**, as the source spells them
  (`question`, `answer`, `Zoom Level` is fine; the destination makes machine
  names). Values:
  - plain text, numbers, booleans, ISO dates, URLs: as scalars; a list when
    the field is multi-valued;
  - formatted text: the HTML in `<name>_html` and a Markdown rendering in
    `<name>` (for the neutral `text` component that is `body_html` and
    `body`, plus `format` for the source's format name). The destination
    writes `<name>_html` when present, else renders `<name>` with its
    sixty-line converter and reports `markdown-rendered`;
  - an image or file: an asset reference `{"$asset": "assets/x.png", "alt":
    "…", "title": "…"}`, the file copied into `assets/`; `width`/`height`
    as sibling props when known. Inline images in formatted text: copy them
    to `assets/`, list them in an `images` slot as `image` components, and
    the destination repoints the `<img src>`;
  - a reference to another page: the string `Label → /alias`, or the alias
    alone; the destination resolves it through the tree;
  - a field type you have no rule for: `{"$raw": {"type": "<source type>",
    "values": [ {…every stored column…} ]}}`. Never drop it, never guess.
- `slots`: keyed by the element's **container field names**, holding child
  elements in order. A slot the schema does not list is not lost: its
  children are written after their parent as siblings and reported
  `paragraph-slot-hoisted`.
- `id`: unique in the bundle (`s1`, `s2`…). Paragraph uuids are derived
  from alias and id, so keep ids stable between runs.

## `_site/schema.json`

One entry per type, pages and elements alike. Exactly these keys are read:

```json
{
  "toadshade": "0.2",
  "generated": "2026-12-03T00:00:00+00:00",
  "source": "commonspot 10.x example.edu",
  "types": [
    {
      "type": "cs_page",                 "entity_type": "node",      "pages": true,
      "bundle": "cs_page", "label": "Page", "description": "…",
      "fields": {
        "subtitle": {"type": "string",     "label": "Subtitle", "cardinality": 1, "required": false, "populated": 212},
        "main":     {"type": "paragraphs", "label": "Main",     "cardinality": -1, "target_bundles": ["text", "commonspot-faq", "columns"]}
      }
    },
    {
      "type": "commonspot-faq",          "entity_type": "paragraph",
      "bundle": "faq", "label": "FAQ",
      "fields": {
        "question": {"type": "string",    "label": "Question", "cardinality": 1, "required": true},
        "answer":   {"type": "text_long", "label": "Answer",   "cardinality": 1}
      }
    },
    {
      "type": "commonspot-map",          "entity_type": "paragraph", "bundle": "map", "label": "Map",
      "fields": {
        "location": {"type": "geofield", "label": "Location", "toadshade": "$raw"},
        "zoom":     {"type": "integer",  "label": "Zoom"}
      }
    }
  ]
}
```

- A type is a **page type** when `pages` is `true` (or `entity_type` is
  `node`); an **element type** when `entity_type` is `paragraph` or
  `component` is `true`. Anything else (comments, users, redirects) is
  skipped with `config-type-skipped`.
- `type` is the component/bundle type string used in the bundles. `bundle`,
  optional, is the Drupal machine name to use instead of one derived from
  `type`. `label` and `description` are shown to editors.
- `fields.<name>` is keyed by the source field name, the same key as the
  prop. `type` is one of: `string`, `string_long`, `text_long`,
  `text_with_summary`, `integer`, `decimal`, `float`, `boolean`,
  `datetime`, `link`, `image`, `file`, `entity_reference` (with
  `target_type` and `target_bundles`), `paragraphs` (with `target_bundles`
  listing element `type`s; this marks a slot), `list_string` (with
  `allowed_values`), `email`, `telephone`; the words fielded CMSs use
  (`html`, `richtext`, `wysiwyg`, `plain`, `textarea`, `int`, `bool`,
  `checkbox`, `date`, `url`, `document`, `reference`, `select`,
  `components`, `elements`) are accepted as aliases. Anything else, or
  `"toadshade": "$raw"`, becomes a `text_long` field holding the value as
  JSON, reported `config-raw-field`, so an editor can see what was there.
- `cardinality` is `1` or `-1` (unlimited) or a number; `required` a
  boolean; `populated` how many records carry the field (not read, but
  write it: it is what tells a human whether an empty field matters).
- A page type with no `paragraphs` field gets `field_components` and all
  element types go there; a page type with several `paragraphs` fields is
  fine, each slot of the wrapper maps to the field of the same name.

## Shared (global) elements

An element that is placed on many pages (a footer block, a shared callout,
a "global custom element" in CommonSpot terms) is not a page. Write it once
in `_site/entities/<type>/<bundle>.json` in the SPEC 7a record shape, and on
each page that shows it write the element **inline as an ordinary
component**, with a prop `shared: "<record id>"` pointing at the record. The
destination does not read `_site/entities/` yet; the inline copy is what
keeps the content from being lost, and the prop is what a later version will
use to make it one reusable paragraph (or a block) instead of N copies. Until
then the report lists `shared` as `paragraph-prop-dropped` on each page.

## What the report will say

Every bundle gets a line of what was written (`node \`cs_page\``, `6
paragraph(s)`, `2 file(s)`), and every loss has a kind. The ones this
contract can trigger:

| Kind | Cause | Fix on the exporter side |
|---|---|---|
| `paragraph-unmapped` | a component type with no `schema.json` entry (or no mapping) | add the element type to the schema |
| `paragraph-prop-dropped` | a prop with no field on its paragraph type | add the field to the schema entry |
| `paragraph-slot-hoisted` | a slot with no `paragraphs` field | add a `paragraphs` field of that name |
| `raw-as-json` / `config-raw-field` | a `$raw` or unknown field type | expected; Luke decides per type |
| `markdown-rendered` | formatted text with no `<name>_html` | write the HTML companion |
| `reference-link-only`, `reference-unresolved` | a reference to a page not in the tree, or not an alias | export the target too, or write the alias |
| `asset-missing`, `asset-unreferenced` | `$asset` without a file, or a file no component names | copy the file; drop the file |
| `alias-dropped` | alias `/` (the front page is site config) | expected; `--front-alias` gives it a path |
| `bundle-collapsed` | a bundle `type` with no page type in the schema | add the page type |

Not covered by this version and listed as such: `attached` comments (not
written by this destination), `_site/entities/` records, menus beyond
`_site/menus.json`, redirects, revisions, translations.

Last updated: 2026-12-03 by claude
