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
- Revisions, translations, menus, redirects, comments and the `_site/`
  sidecars are not read.

Last updated: 2026-11-01 by claude
