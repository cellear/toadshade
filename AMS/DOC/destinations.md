# Destinations: the `toadshade-to-X` family

## Why a third package, and why this name

Toadshade already has a naming problem. SPEC §7 calls the tools that *read* a
system and *write* bundles "exporters" (`X-to-toadshade`), and the tools that
read bundles and build pages somewhere else "importers" (destination-side).
The package that holds the exporters is nevertheless called
`src/toadshade/importers/`, because from the point of view of the Toadshade
tree they import content into it. Both readings are defensible; together they
mean that "importer" names opposite directions depending on who is talking.

Rather than extend that, the reverse direction lives in a package with a word
that is not already taken: **`src/toadshade/destinations/`**. A destination
reads a content tree and writes whatever some receiving system imports. SPEC
§9 already uses the word ("destination profiles"), and it reads correctly in a
sentence either way round: `toadshade-to-default-content` is the Default
Content destination.

The naming of the tools themselves mirrors the exporter family:
`toadshade-to-{destination}`, so `ls` of the console scripts shows the two
families and the arrow in each name says which way the content flows.

## The contract

`destinations/base.py` holds the half every destination needs, which is
reading:

- `ContentIndex.load(root)` walks the tree with the shared `find_bundles()`,
  keeps every bundle, and indexes them by alias so a prop like
  `"/bandmember/willie"` can be resolved to the bundle it points at (and to
  that bundle's title, for a link label).
- `ContentIndex.select(only)` picks the bundles to convert, by alias or by
  directory, while the whole tree stays loaded so links still resolve.
- `Report` keeps, per bundle, what was written and what the mapping could not
  carry, each loss tagged with a short kind (`fields-flattened`,
  `embed-raw`, …) so the losses can be counted by kind. `Report.markdown()`
  writes the table. For a migration this is the deliverable: it says what the
  receiving system's content model made the tool throw away.
- `Destination.run()` loads, selects, calls `convert(bundle)` for each, then
  `finish()`, and returns the report.

A subclass implements `convert()` (one bundle into in-memory records) and
`finish()` (write them under `out_dir`). That is the whole contract.

## The first one: `toadshade-to-default-content`

`destinations/default_content.py`. Drupal's one portable content format,
read by both the contrib `default_content` module (2.0.x) and core's recipe
system (`core/lib/Drupal/Core/DefaultContent`, Drupal 10.3+):

```
out/
├── recipe.yml                     ← so the folder is a recipe as it stands
├── config/                        ← only with --generate-config (below)
│   ├── node.type.cs_page.yml
│   ├── paragraphs.paragraphs_type.faq.yml
│   └── field.storage.node.field_main.yml …
└── content/
    ├── node/<uuid>.yml
    ├── taxonomy_term/<uuid>.yml
    ├── file/<uuid>.yml
    └── file/1986-12-19-omni-flyer.jpg   ← next to its YAML, named basename(uri)
```

Each YAML file has `_meta` (type, bundle, uuid, language, `depends`) and
`default` (field values: one list per field, one map per item). The shape was
checked key for key against files exported by Drupal 11.4 itself with
`drush dcer` (see `tests/test_default_content.py::test_node_has_the_shape_drupal_exports`).

### The generic mapping

The tool aims at a plain Drupal site, not at one configured to match the
source. Every option has a default that fits the standard profile:

| In the bundle | In Default Content | Option |
|---|---|---|
| a `taxonomy_term-*` bundle | a `taxonomy_term` in one vocabulary | `--vocabulary tags` |
| a `user-*` bundle | skipped, or a `user` with name, status, timezone and no credentials | `--users skip\|entities` |
| any other bundle | a `node` of one type | `--node-type article` |
| the component tree | one HTML body (`body` on a node, `description` on a term): `body_html` where present, the Markdown `body` rendered where not, headings from `heading`/`title`, other props as a `<dl>`, embeds as their original markup, local media as `<audio>`/`<video>` | `--text-format full_html` |
| the first image | the node type's image field, with alt, title, width, height | `--image-field field_image`, `--no-image-field` |
| every other image or file | a `file` entity, shown as `<img>`/`<a>` in the body | |
| inline `<img src="/files/…">` in `body_html` | repointed at the file entity when the image is in the bundle's `assets/` | |
| a prop that is another bundle's alias | a term in the set → the node type's term field; anything else → a link with the target's title | `--tags-field field_tags`, `--no-tags-field` |
| `alias` | a `path` item; `/` is dropped (the front page is site config) | |
| `meta.status/created/promote/sticky/weight/uid` | the matching base fields; `uid` becomes `entity:` only when the user bundle was converted | |
| `menu` and `view` components | a bracketed note in the body | |
| everything else in `meta` | dropped, and listed | |

UUIDs are `uuid5` of `kind:alias`, so a re-run over a changed tree updates the
same entities, and files are `uuid5` of their SHA-256, so the same photo in six
bundles is one file entity (SPEC §7). Two different files with the same name
get an eight-character hash prefix, because both importers look for the file
next to its YAML under exactly `basename(uri)`.

### The mapping file (`--mapping FILE`)

`destinations/mapping.py`. When the destination has been modelled on the
source, a JSON mapping says where each bundle and prop goes and the
converter writes typed field items instead of a `<dl>`: `bundles` (keyed by
the bundle's top-level `type`, else the top component's type, else the
source bundle name → node type or vocabulary, slot → field, prop → field
renames, `drop`, `ignore`), `fields` (field name → type: string, decimal,
integer, boolean, date, link, entity_reference, text, image, file,
paragraphs), `formats`, `users`, `roles`, `menus`, `timezone`. The module
docstring is the reference; `tests/fixtures/default-content-mapping.json`
and `paragraphs-mapping.json` are worked examples. Everything is optional.

### Paragraphs (added 2026-12-03)

A mapping with a `paragraphs` section writes a page's components as
Paragraphs rather than one body. The destination needs the contrib
`paragraphs` module (and `entity_reference_revisions`), nothing else: core's
Default Content importer accepts a nested entity map wherever it accepts a
uuid, so each paragraph is written inline in its host's field item,

```yaml
field_main:
- entity:
    _meta: {version: '1.0', entity_type: paragraph, uuid: …, bundle: faq, default_langcode: en}
    default:
      status: [{value: true}]
      field_question: [{value: Where are we?}]
      field_answer: [{value: '<p>On the <strong>hill</strong>.</p>', format: basic_html}]
```

nested to any depth (a `columns` paragraph holds `field_left` and
`field_right` lists of the same shape). That is the shape `drush dcer`
exports; the real export of one node with nested paragraphs from a Drupal
11.4.14 site is the fixture `tests/fixtures/default-content-paragraphs-export/`
and `test_paragraph_items_have_the_shape_dcer_exports` checks ours against
it. No `target_revision_id` is written (the importer saves the new paragraph
and fills it in); file dependencies are declared on the host node, as dcer
does. Paragraph uuids are `uuid5("paragraph:<alias>#<component id>")`, so a
re-run updates in place.

How the tree is routed:

| In the bundle | In Default Content | Mapping |
|---|---|---|
| the top component is the page (its type is the bundle `type`, props are the page's fields) | a node; its props → typed fields (`props` renames), each slot → the `paragraphs` field the bundle spec names, or `components_field` when it names none; a `body` slot stays the body unless named | `bundles.<type>.slots`, `.components_field`, global `components_field` |
| the top component is itself a mapped paragraph type (no wrapper) | the whole component list → `components_field` | |
| a component with a paragraph spec | one paragraph of that `bundle`; `props` → fields (text with the `<name>_html` companion or `body_html`, image, file, string, integer, decimal, boolean, date, link, entity_reference; a field with no spec is typed from the value); `slots` → nested `paragraphs` fields | `paragraphs.<component type>` |
| a `$raw` prop | JSON in a text (`<pre>`) or string field; `raw-as-json` | |
| a prop the spec does not name | dropped; `paragraph-prop-dropped` (companions `<name>_html`, `format`, an image's `width`/`height` are not reported) | |
| a slot the spec does not name | its children follow the paragraph as siblings; `paragraph-slot-hoisted` (a prose type's `images` slot is the inline images, consumed) | |
| a component type with no paragraph spec | flattened by the generic path into one `text` paragraph when `paragraphs.text` is mapped, else into the node body; `paragraph-unmapped` | |
| images and files inside paragraphs | `file` entities, deduplicated by content; the node depends on them | |

### `--generate-config`: the content model from `_site/schema.json` (added 2026-12-03)

`destinations/drupal_config.py`. When the destination is an empty Drupal
site, the tree's `_site/schema.json` (SPEC 7a; found beside or inside the
content root, or with `--schema FILE`) is enough to build the model:

```
toadshade-to-default-content TREE/content out/ --generate-config \
    --write-mapping out/mapping.json --recipe my-site --text-format basic_html
ddev drush recipe:apply /path/to/out
```

writes into `config/` one `node.type` per page type (`pages: true` or
`entity_type: node`), one `paragraphs.paragraphs_type` per element type
(`entity_type: paragraph` or `component: true`), a `field.storage` per field
name and entity type, a `field.field` per field, a form display (Paragraphs
widget on `entity_reference_revisions` fields) and a view display per
bundle; `recipe.yml` gets `install` (the modules the field types need,
`paragraphs` and `entity_reference_revisions` among them) and
`config: {strict: false}` so config that already exists on the site is left
alone. Field names are `field_` + the source name as a machine name (a
node's `body` stays `body`); component types resolve to paragraph bundles
through the schema. Source field types map to Drupal's (`string`,
`string_long`, `text_long`, `text_with_summary`, `integer`, `decimal`,
`boolean`, `datetime` (date-only, matching the mapping's `date`), `link`,
`image`, `file`, `entity_reference`, `entity_reference_revisions`,
`list_string`, `email`, with the words fielded CMSs use as aliases); a
`$raw` or unknown type becomes `text_long` holding JSON and is reported as
`config-raw-field`; a second type under the same field name on the same
entity type is renamed `field_<bundle>_<name>` (`config-field-renamed`);
other entity types (comments, users) are `config-type-skipped`. A page type
with no paragraphs field gets `--components-field` (default
`field_components`) accepting every paragraph type. The same pass derives
the mapping (`--write-mapping`); a `--mapping` you pass still wins, so the
loop is generate, hand-edit, rerun.

Verified on the scratch Drupal 11.4.14 site (`d11-default-content`,
Paragraphs 1.23): the recipe for `tests/fixtures/paragraphs-tree/` applied
cleanly and imported 4 nodes, 14 paragraphs (2 nested), 2 files. Two things
learned there: core validates recipe config strictly (a node type's
`description` and `help` must be `null`, not `''`), and core's importer
**skips silently** an entity whose uuid already exists, so a tree whose
aliases match content already on the site (`/`, `/contact`) imports fewer
nodes than the report counts; the report cannot see the destination.

### Importing the result

With core alone: `drush recipe:apply /path/to/out`. The recipe has no config,
so it only creates the content; the node type, vocabulary and text format must
already exist (on a Drupal 11.4 standard install created with
`drush site:install standard`, the content types did **not** exist until
`drush recipe:apply core/recipes/article_content_type` and friends were run).
With the contrib module: put `content/` inside a module and enable it.

### What it does not do

- No destination profile (SPEC §9). Fields that have no destination field are
  flattened into the body as a `<dl>`; the report counts them.
- Markdown is rendered by a sixty-line converter (paragraphs, headings, flat
  lists, quotes, inline marks). It is only reached when a text component has
  no `body_html`.
- Terms get no entity references, no image field, no parents (`parent: 0`).
- Users get no password, email or roles.
- Revisions, translations, redirects, `attached` comments and the `_site/`
  sidecars other than `menus.json` and `schema.json` are not read.
- Links inside paragraph text are not checked by `dead_links` (only the body
  is scanned).
- `--generate-config` writes no text formats, vocabularies or roles; the
  recipe assumes `--text-format` exists (the standard profile's
  `basic_html`/`full_html`), and `entity_reference` fields to vocabularies
  depend on `taxonomy.vocabulary.*` that something else must create.

Last updated: 2026-12-03 by claude
