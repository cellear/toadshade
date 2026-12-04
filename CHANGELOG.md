# Changelog

## Unreleased — Drupal destination: Paragraphs and generated config (2026-12-03)

`toadshade-to-default-content` can now carry a page's component tree into
Drupal as Paragraphs instead of flattening it into one body, and can build
the content model it needs from the tree's `_site/schema.json`. Branch
`destinations/paragraphs`; see `AMS/DOC/destinations.md` and
`AMS/DOC/exporter-contract-fielded-cms.md`.

- **Mapping** (`destinations/mapping.py`): a `paragraphs` section (component
  type → `{bundle, props, slots, fields}`), `components_field` (global or per
  bundle spec), a `paragraphs` field type, and `props` on bundle specs to
  rename a prop to its field. Bundle specs are looked up by the bundle's
  top-level `type` first (SPEC 0.2), then the top component's type, then the
  source bundle name. Without a `paragraphs` section nothing changes.
- **Writer**: each component becomes a paragraph record nested inline in its
  host's `entity_reference_revisions` item (`{entity: {_meta, default}}`),
  recursing through slots, in document order; the shape `drush dcer`
  exports and core's recipe importer reads (fixture
  `tests/fixtures/default-content-paragraphs-export/`). Images and files in
  paragraphs are `file` entities the host node depends on. New loss kinds:
  `paragraph-unmapped` (flattened into a `text` paragraph, else the body),
  `paragraph-prop-dropped`, `paragraph-slot-hoisted`, `raw-as-json`.
- **`--generate-config`** (`destinations/drupal_config.py`): from
  `_site/schema.json` (SPEC 7a) writes `config/` into the recipe: node
  types, paragraph types, field storages and instances, form displays with
  the Paragraphs widget, view displays; `$raw` and unknown field types
  become `text_long` holding JSON (`config-raw-field`); a page type with no
  paragraphs field gets `field_components`. `recipe.yml` gains `install`
  and `config: strict: false`. `--write-mapping FILE` writes the derived
  mapping to hand-edit; `--schema`, `--components-field`, `--no-displays`.
- Proved on a Drupal 11.4.14 site with Paragraphs 1.23: the generated recipe
  applies and `tests/fixtures/paragraphs-tree/` imports as 4 nodes with 14
  paragraphs (2 nested) and 2 files. Tests 256 → 274.

## Unreleased — 0.2 draft (SPEC only, 2026-11-07)

`SPEC.md` is now a 0.2 draft. Nothing in this entry is implemented unless it
says so; the draft is what the code should grow into, written after six
sites were exported in October 2026 and every one needed something 0.1 could
not say. Open choices are marked "(draft decision)" in the text.

- **Design rules** (§1): the alias is the identity and the directory is
  advice; nothing may live only in the index; nothing is dropped silently;
  things that belong to a page live in its bundle.
- **Layout** (§2): `content/<type>/<slug>/` (type-first) is the default,
  `--layout url` mirrors the URL tree as 0.1 did. The validator warns when
  directory and alias disagree.
- **Bundle JSON** (§3): new top-level `type`, `parent` (the parent page's
  alias), `order` (position among siblings) and `attached` (entities that
  belong to the page, keyed by entity type; comments first, in the shape the
  `drupal/comments-attached` branch writes). The component vocabulary rule
  is "both": neutral names where the mapping is obvious, source names
  passed through otherwise. The `embed` component from the Backdrop exporter
  is specified. Unknown field types pass through as `$raw` values and are
  listed in the manifest's gaps table. `listing` is named as a candidate.
- **Markdown and preview** (§4, §5): a `## Comments` discussion after the
  components, numbered `C1`, `C1.1`; body headings sit below their
  component's heading; `embed` and `$raw` rendering rules; a tree-level
  `index.html` and `README.md` rendered from the manifest and index.
- **Validation** (§6): duplicate alias is an error; directory-vs-alias,
  unresolved `parent` and a `parent` that names no sibling are warnings;
  `attached` and `$raw` shape checks; `toadshade status` regenerates the
  index and diffs it against the stored one.
- **The tree** (new §7a): `toadshade.json` manifest written once by the
  exporter (source, snapshot, exporter and commit, command, layout, flags,
  what is in `_site/`, a machine-readable gaps table); derived `index.json`
  (path, slug, alias, title, type, parent, order, content hash);
  `_site/entities/<type>/<bundle>.json` in one record shape for entities
  that belong to no page; `_site/schema.json` generated from the source's
  field configuration; the October sidecars (`site.json`, `menus.json`,
  `users.json`, `redirects.json`, `taxonomy/`) described as first instances
  that may remain as conveniences.
- **Roadmap** (§9): implement 0.2; reconcile the attached-comment shape with
  the entity record shape; discover Drupal entity types from `key_value`; a
  personal-data flag (data is kept by default); a documented `meta` subset;
  dates with offsets.
- `README.md`: the "no manifest" paragraph replaced; status updated.

Not done here: `schema/bundle.schema.json` still describes 0.1 plus
`attached`; it needs `type`, `parent`, `order` and `$raw` when the code
catches up.

## 0.1.0 — unreleased

First cut. Extracted from a Drupal Canvas page-import pipeline built in 2026,
generalized into a format with no Drupal in it.

- `SPEC.md` — the format, version 0.1.
- `schema/bundle.schema.json` — JSON Schema for the machine layer.
- `toadshade validate` — structural checks with errors and warnings; optional
  JSON Schema validation when `jsonschema` is installed.
- `toadshade render` — self-contained, double-clickable HTML preview laid out
  like a plain web page, with a CSS-only **Show structure** switch for
  component numbers, types and ids. Sanitized `body_html`, readable dates.
  Standard library only. (Began as a proof sheet; SPEC §5 amended.)
- `toadshade list` / `toadshade new`.
- `toadshade.importers.Exporter` — the `X-to-toadshade` contract.
- **`apple-notes-to-toadshade`** — the first working exporter. A port of
  Simon Willison's `apple-notes-to-sqlite` that imports his `extract_notes()`
  AppleScript driver unchanged and replaces only his one-line SQLite write
  with a bundle writer. Also reads his `--dump` JSONL from a file or stdin,
  so it works without importing anything.
- **`drupal-to-toadshade`** — Drupal 10/11 nodes, terms and users, read
  straight from the database (MySQL via the `drupal` extra, or SQLite).
  Paragraphs and media embedded, files copied into `assets/`, bundles filed
  by path alias, with `--sections` for sites whose URLs are flat. Text
  formats are honoured: a body stored under a format that enables
  `filter_autop`, `filter_url` or `filter_html_escape` (`plain_text`,
  `restricted_html`) is turned into HTML the way the site shows it, so its
  paragraphs and links survive; HTML formats are left untouched. `<iframe>`
  embeds become a link in `body` plus a `video_url` (YouTube, Vimeo) or
  `embed_url` prop. A `comment` field's settings go to `meta`, not the page.
- **`backdrop-to-toadshade`** — Backdrop CMS 1.x nodes, terms and users, from
  the database plus the JSON config directory (`--config-dir`, or the
  `config_active` table). MySQL via the `backdrop` extra, or SQLite. Its
  fetch layer yields the Drupal exporter's record shape, so the whole Drupal
  bundle layer is reused; `drupal.py` gained injectable descriptors,
  database and builder classes (no behaviour change).
- **`wordpress-to-toadshade`** — a WordPress WXR export (Tools → Export) into
  bundles, streamed with the standard library. Gutenberg blocks become
  `wp-*` components with their attributes as props, Markdown and HTML bodies,
  and inner blocks in a slot; classic content becomes one text component.
  Featured images and image blocks resolve through attachments and
  `--uploads-dir`. Filed by permalink with the shared
  `base.AliasPlacement` (moved out of the Drupal exporter).
- **`attached`** — a bundle's JSON may carry entities that belong to the
  page without being components, keyed by entity type. First use:
  **comments**. `drupal-to-toadshade` and `backdrop-to-toadshade` write
  each page's comments (published or not) into `attached.comment` with
  `id`, `uuid`, `bundle`, `subject`, `author` (name, account URL, mail,
  homepage, hostname), dates, `status`, `thread`, `parent`, `order`,
  `field_name` and `fields` (text as `{value, format, body_html}`).
  Threading is in named fields, never array position. The Markdown layer
  gets a "Comments" section (`### C1.`, `#### C1.1.`), the preview a
  threaded discussion, `toadshade validate` a schema entry plus a warning
  for a `parent` that names no sibling. `--no-attached` skips them.
- **`pelican-to-toadshade`** — a Pelican static site's Markdown source
  (`content/` plus `pelicanconf.py`) into bundles, standard library only and
  without importing Pelican. The `Key: value` header, folder-as-category,
  filename dates, generated slugs and the `ARTICLE_URL`-style URL settings are
  read as Pelican reads them. Articles and pages become `article` / `page`
  components with the body as a `text` child whose `body` is the Markdown as
  written; `body_html` with the `pelican` extra (the `markdown` package).
  `{static}` / `{attach}` / `{filename}` links resolve; images and documents
  are copied into `assets/`; each file's last git commit goes in `meta.git`.
- `wordpress-to-toadshade` reads **shortcodes** in classic content: WPBakery
  rows, columns, headings and base64 `[vc_raw_html]`, theme shortcode packs,
  `[caption]`, and the Shortcode block become `shortcode-{name}` components
  (attributes as props, nested shortcodes in a `content` slot, images named
  by attachment id or URL copied into `assets/`). New options `--front-page`,
  `--ids` and `--skip-postmeta`. Built against a 2017 WPBakery agency site.
- **`wagtail-to-toadshade`** — a Wagtail 7 site's pages, read straight from
  its database (SQLite via the standard library; Postgres via the `wagtail`
  extra, untested). The tree comes from `wagtailcore_page`, each model's
  fields from its own table (image columns found through the declared foreign
  keys), StreamField JSON becomes one component per block with its kind
  inferred from the value's shape, rich text has Draftail's bookkeeping
  stripped and page links / image embeds expanded, originals are copied into
  `assets/`, and a draft newer than the live revision is recorded in
  `meta.draft`. Filed by `url_path` minus the Site root's, through
  `base.AliasPlacement`. `--site-dir` writes JSON sidecars for what no bundle
  holds: Site rows, menus, redirects, users (no password hashes), groups and
  permissions, image tags, the image library with unreferenced originals, and
  every page's revision history.
- Worked example bundle with nested slots, image and non-image assets.
- **`toadshade-to-default-content`** — the first destination (the reverse
  direction, `src/toadshade/destinations/`): a content tree written as Drupal
  Default Content, `content/<entity_type>/<uuid>.yml` with `_meta` and
  `default` as the contrib module and core's recipe importer expect, files
  beside their YAML and deduplicated by content hash, a `recipe.yml` so the
  folder applies with `drush recipe:apply`. Generic mapping onto one node
  type, one vocabulary and one image field; everything that does not fit goes
  into the body and into a mapping report. `destinations.Destination` and
  `ContentIndex` are the shared reading half. `default-content` extra (PyYAML).
- Exporting a real Backdrop site (dreamspeak.com): short text fields with
  no format are props; a text value that is only an `<iframe>`/`<audio>`
  player becomes an `embed` component (URL, provider, caption, original
  markup; a local media file is copied as an asset); blank text deltas are
  skipped. `drupal-to-toadshade` and `backdrop-to-toadshade` leave `pass`,
  `mail` and `init` out of user meta unless `--include-account-secrets`, and
  take `--active-users-only`. Child components are numbered straight through
  all slots in both the Markdown layer and the preview.

### Fixed along the way

- The default Markdown writer rendered list props as Python reprs
  (`['a', 'b']`, `False`) and put a horizontal rule after every nested child.
- The HTML preview showed scalar lists as a JSON blob; they now render as
  lists, and `checklist` components get checkboxes.
- The default Markdown writer wrote every `$asset` as an `<img>`, including
  text files and PDFs, and did not escape quotes in `alt`. Documents are now
  links and `alt` is escaped.

### Known gaps

- No Markdown → JSON round-tripping. The human layer can drift; `validate`
  reports it as a warning and nothing promotes edits back.
- No destination profiles — component type and prop names are whatever the
  destination system calls them.
- One reference importer (Drupal Canvas), one exporter (Apple Notes).
- The Apple Notes exporter does not capture folders — the upstream
  AppleScript does not select them — so bundles are filed by year
  instead of by the note's folder.
