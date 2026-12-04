# Exporters: the `X-to-toadshade` family

## The idea, and where it comes from

Simon Willison's [Dogsheep](https://dogsheep.github.io/) is a family of tools
named `X-to-sqlite` — `twitter-to-sqlite`, `github-to-sqlite`,
`healthkit-to-sqlite`, and a dozen more. Each one reads a personal-data source
and writes a SQLite database, which Datasette then browses.

Reading the source of `github-to-sqlite` shows why the family works. The
functions that talk to GitHub — `fetch_repos()`, `fetch_issues()`, pagination,
auth, rate limits — are cleanly separate from the `save_*()` functions that
call `sqlite-utils`. The genuinely difficult, tediously-earned code is the
fetching. The saving is a few lines.

That means the fetch layer is reusable by anyone who wants the same data in a
different shape. Which is the entire opportunity: **the same fetch layer that
feeds `X-to-sqlite` can feed `X-to-toadshade`**, and the two families are
complements rather than competitors. SQLite for things you want to query;
Toadshade for things you want to *read*, review, and import somewhere as pages.

## The contract

Subclass `Exporter`, implement two methods, and you have an exporter.

```python
from toadshade.importers import Exporter, BundleDraft


class MyThingToToadshade(Exporter):
    name = "mything-to-toadshade"

    def fetch(self):
        """Yield raw records. No Toadshade types in here, on purpose."""
        for record in read_the_source(self.source):
            yield record

    def to_bundle(self, record):
        """One record in, one BundleDraft out. Return None to skip."""
        return BundleDraft(
            slug=slugify(record["id"]),
            title=record["title"],
            alias=f"/things/{slugify(record['id'])}",
            components=[
                {
                    "id": "s1",
                    "type": "rich-text",
                    "props": {"heading": record["title"], "body": record["body"]},
                }
            ],
            assets={"assets/cover.jpg": record["cover_bytes"]},
            meta={"source": f"mything:{record['id']}"},
        )
```

Then:

```python
for path in MyThingToToadshade(source="export.zip", content_root="content").export():
    print(path)
```

`export()` calls `fetch()`, passes each record through `to_bundle()`, writes
the JSON, the Markdown, and the assets, and renders the HTML preview. When the
records run out it calls `finish()`, which writes the tree-level files (next
section).

### The tree, the layout, and the manifest (0.2, added 2026-12-03)

An exporter writes a **tree** (SPEC §7a), not a bare directory of bundles. The
positional argument of every `X-to-toadshade` command is the tree root
(`TOADSHADE/` in the October exports):

```
TOADSHADE/
├── toadshade.json          manifest, written once at the end of the run
├── index.json              derived listing (path, slug, alias, title, type, parent, order, hash)
├── content/<type>/<slug>/  the bundles
└── _site/schema.json       the source's content model, when the exporter has one
```

`Exporter(source, root, layout="type")`; `self.content_root` is `root/content`
and `self.site_dir` is `root/_site`. The 0.1 keyword `content_root=` is still
accepted and now names the tree root.

**Layout.** `--layout type` (default) files `content/<type>/<slug>/`:
`TypePlacement` takes the bundle's `type` as the folder and the alias's last
segment, slugified, as the slug (`/` → `home`; `-2`, `-3` when two pages of
one type end the same way). `--layout url` is 0.1's `AliasPlacement`
unchanged: directories mirror the URL, a parent page moves one level down
(`about/about/`), `--sections` gathers flat URLs under a folder. `sections`
is a URL-layout option only. An exporter calls
`self.place(alias, entity_type, bundle, type=…)` and gets `(directory, slug)`
for whichever layout is on; it overrides `placement_paths()` so the URL layout
knows the parents in advance.

**`type`.** Each exporter fills `BundleDraft.type` from what it knows:

| Exporter | `type` |
|---|---|
| Drupal, Backdrop | a node's bundle (`article`, `meeting`); `user`; otherwise `{entity_type}-{bundle}` (`taxonomy_term-tags`, `media-image`), the same word the component type uses |
| WordPress | `post_type` (`post`, `page`, `trail`) |
| Wagtail | the `--types` name, else the model without its `page` suffix |
| Pelican | `article` or `page` |
| Apple Notes | `page` |

`type_slug()` keeps underscores, so a type name is the source's machine name
lowercased, not a URL slug.

**`parent` and `order`.** The parent page's alias and the page's position
among siblings, where the source has them: WordPress `post_parent` (when the
parent is in the export) and `menu_order` (for pages, and for anything with a
parent or a non-zero value); the Wagtail tree (parent `url_path` → alias,
1-based position in tree order; the site root has no parent); a Drupal or
Backdrop term's parent term and `weight`. Nodes have no hierarchy in Drupal
and get neither.

**The manifest.** `Exporter.manifest()` builds `toadshade.json` from hooks an
exporter overrides: `system` (the short source name), `source_info()`
(version, name, url), `snapshot_info()` (default: the source file's mtime),
`flags()`. `main()` sets `exporter.command` with `command_line(prog, argv)`,
which removes URL passwords. Gaps go through `self.gaps.add(kind, what,
where=None, note=None, count=1)` and come out as the SPEC's table: today
`unresolved-asset` (all file-copying exporters), `entity-type-skipped`
(Drupal family, WordPress internal types), `not-exported` (Pelican non-Markdown
files, WordPress comments), `field-type-passthrough` (Drupal `$raw`, below).

**`$raw`.** The Drupal builder passes a field type it has no rule for through
as `{"$raw": {"type": …, "values": [...]}}` when its values have columns
other than `value` (`geofield`, `address`); single-column types and the known
multi-column ones (`SCALAR_TYPES`: `smartdate`, `daterange`, Backdrop dates)
keep their rules. Each such type is one gaps row and is marked
`"toadshade": "$raw"` in `schema.json`.

**`_site/schema.json`.** `Exporter.schema()` returns the `types` list or
None; the base wraps it with the header. The Drupal family implements it: one
entry per entity type and bundle present in the database (exported or not),
`label`/`description` from the bundle's config entity when there is one,
`pages` (exported as bundles?), `fields` with `type`, `label`, `cardinality`,
`required`, `target_type`, `target_bundles`, `allowed_values`, `populated`
(entities of that bundle carrying the field, from the rows the export already
read), and `attached_to` on comment types. Other exporters return None for
now.

**Tools.** `toadshade validate|render|list|index|status` take a tree root, a
bare bundle directory, or one bundle (`tree.locate()`). `validate` adds the
tree checks (duplicate alias, directory vs alias under the manifest's layout,
unresolved `parent`); `index` regenerates `index.json`; `status` diffs it
against the bundles and exits 1 on drift; `render` refreshes the index in a
tree.

### Rules

**Keep `fetch()` free of Toadshade.** It should yield plain dicts and be
importable by someone who has never heard of this format. If you find yourself
importing `BundleDraft` inside `fetch()`, the split has leaked.

**Put provenance in `meta`.** `{"source": "twitter:1234567890"}` costs nothing
and makes a bundle traceable back to the record it came from. Nothing
interprets `meta`; it is for humans and for your own re-runs.

**Assets are bytes, keyed by path.** `{"assets/cover.jpg": b"..."}`. The
exporter writes them verbatim. Don't fetch them lazily at render time — a
bundle that needs the network to be complete is not a bundle.

**Write a better Markdown layer if you can.** `BundleDraft.markdown` defaults
to a serviceable generated one, but an exporter that understands its source
usually knows how to lay the prose out better than a generic walker does.

**Idempotence is your problem.** `export()` overwrites. If re-running should
preserve local edits, diff before writing or write to a staging root.

## Naming

`{source}-to-toadshade`, lowercase, hyphenated, matching the Dogsheep
convention so the family is greppable. Where a Dogsheep tool already exists for
the source, match its source name exactly — `github-to-sqlite` →
`github-to-toadshade` — so the two are obviously siblings.

These PyPI names were free as of September 2026: `twitter-to-toadshade`,
`x-to-toadshade`, `github-to-toadshade`, `takeout-to-toadshade`.

## Wish list

Not a changelog — none of these exist yet.

| Exporter | Source | Why it's interesting |
|---|---|---|
| `github-to-toadshade` | Repos, issues, gists | Issues as pages, readable offline, diffable |
| `takeout-to-toadshade` | Google Takeout | The canonical "get my data out" archive, currently unreadable |
| `twitter-to-toadshade` | Twitter/X archive | Threads become pages; the archive's JSON is not for humans |
| `wordpress-to-toadshade` | WXR export | The most common CMS migration on earth |
| `joomla-to-toadshade` | Joomla database | Because somebody has to |
| `notion-to-toadshade` | Notion export | Blocks map to components almost directly |
| `figma-to-toadshade` | `.fig` file | Already prototyped; parses offline, no API |

`apple-notes-to-toadshade` and `drupal-to-toadshade` are absent from this list
because they are built — see below.

The Figma one has a working ancestor: an offline `.fig` parser that walked
75,000 nodes, pulled text overrides out of component instances, extracted
image hashes, and emitted page bundles — no Figma API, no network. That code
is the origin of this format.


---

## The first one: `apple-notes-to-toadshade`

Shipped in this repo at `src/toadshade/importers/apple_notes.py`, and the
proof that the split above is real rather than aspirational.

### What was reused, and what was written

`apple-notes-to-sqlite` is about 120 lines. Nearly all of it is
`extract_notes()` and `count_notes()`: two AppleScript programs, a
`subprocess` pipeline against `osascript`, a randomly generated delimiter so
note bodies cannot collide with the field markers, streaming line-by-line
reassembly, and the discovery that `osascript` emits **mac_roman**. None of
that is obvious, and all of it had to be found by experiment.

Its writing layer is one line:

```python
db["notes"].insert(note, pk="id", replace=True)
```

So the port imports the first part unchanged —

```python
from apple_notes_to_sqlite.cli import extract_notes
```

— and replaces that single line with an HTML-to-component-tree builder and a
bundle writer. The AppleScript was not touched, read closely, or
reimplemented. That is the whole argument for the family: **the expensive half
is source-specific and reusable; the cheap half is what decides the output
format.**

### Two ways to run it

```bash
# live: reads Apple Notes directly, macOS only, prompts for permission
pip install "toadshade[apple-notes]"
apple-notes-to-toadshade content/

# piped: nothing imported, works from any dump in the same shape
apple-notes-to-sqlite --dump | apple-notes-to-toadshade content/ -

# from a saved dump, with a limit while you are experimenting
apple-notes-to-toadshade content/ notes.jsonl --stop-after 20
```

The second form matters more than it looks. `--dump` already emits
newline-delimited JSON, so the exporter has a documented input shape that
anything can produce — and you can inspect exactly what you are about to
export before a single file is written.

### What a note becomes

Each note is one bundle at `notes/<year>/<slug>/`, so the directory tree and
the URL tree agree, as SPEC §1 requires.

The note's HTML body is parsed into a component tree rather than stored as a
blob:

| In Apple Notes | In the bundle |
|---|---|
| `<h1>` … `<h6>` | opens a `section`, heading becomes its `heading` prop |
| paragraphs | the enclosing section's `body` prop, or a `note-text` component |
| `<ul>` / `<ol>` | a `note-list` component in the section's `content` slot |
| `<ul class="checklist">` | a `checklist` component, rendered with checkboxes |
| inline images (data URIs) | decoded to real bytes in `assets/`, referenced by `$asset` |
| remote images | kept as an `image_url` string, never a dangling `$asset` |

Duplicate titles get distinct slugs (`ideas`, `ideas-2`), untitled notes
become "Untitled note", and a note whose date is unparseable is filed under
`notes/undated/` rather than dropped. Provenance goes in `meta`:
`{"source": "apple-notes:x-coredata://...", "created": ..., "updated": ...}`.

### What it does not do

The upstream AppleScript does not select each note's **folder**, so folder
hierarchy is unavailable and bundles are filed by year instead. Recovering it
means extending the AppleScript — which would be a change to Simon's tool, or
a fork of that one function, and is deliberately not done here: the point of
this port is that it did not need to touch the fetch layer at all.

Attachments that Notes stores outside the HTML body are likewise not
retrieved. Inline images are.

### Privacy

Nothing is uploaded. The exporter writes to the content root you name and
makes no network calls. The tests in `tests/test_apple_notes.py` run against a
synthetic fixture in `tests/fixtures/` — no real notes were read to build
this.


---

## The second one: `drupal-to-toadshade`

Shipped at `src/toadshade/importers/drupal.py`. It runs in the opposite
direction from
[Drupal-Canvas-Page-Migrate](https://github.com/cellear/Drupal-Canvas-Page-Migrate):
it reads a Drupal 10/11 database and writes one bundle for each node,
taxonomy term and user.

### Reading the database directly

The exporter reads the database rather than JSON:API, so a restored backup is
enough and the site doesn't need to be running. `DrupalDatabase` is the fetch
layer. It knows Drupal's SQL storage and nothing about Toadshade:

- **Configuration** is the PHP-serialized `config` table:
  - `field.storage.*` gives each field's type and cardinality
  - `field.field.*` gives each field's label
  - `core.entity_form_display.*` gives field order
  - A small stdlib `php_unserialize()` reads these rows.
- **Entities** come from `{type}_field_data`, restricted to
  `default_langcode = 1`. That table already holds the default revision.
- **Field values** come from the `{type}__{field}` tables. Deleted rows and
  translation rows are ignored. Drupal's hashed name for tables over 48
  characters is handled.
- **URLs** come from `path_alias` (active aliases only). The front page is
  read from `system.site`.
- **Files** come from `file_managed`. Their `public://` URIs are resolved
  against `--files-dir`.

`ENTITY_TYPES` is a table of where each entity type keeps its rows. Supporting
another fielded entity type means adding one entry there.

### What an entity becomes

| In Drupal | In the bundle |
|---|---|
| the entity | one top-level component typed `{entity_type}-{bundle}`, e.g. `node-article` |
| label, scalar fields, content base columns | props on that component |
| bookkeeping base columns (`uid`, `promote`, `sticky`, user account columns, term `weight`) | the bundle's `meta`: kept, but not shown as page content |
| a media item's thumbnail | a `thumbnail` asset, unless it is the item's own image file |
| formatted text (`text`, `text_long`, `text_with_summary`) | a `text` child in a slot named after the field: Markdown in `body`, the HTML in `body_html`, plus `format` and `summary` |
| text formats whose filters turn text into HTML (`filter_html_escape`, `filter_url`, `filter_autop`: `plain_text`, `restricted_html`) | applied first, read from `filter.format.*`, so `body_html` is what the site renders and `body` keeps its paragraphs; formats without them (`basic_html`, `full_html`) leave the stored markup untouched |
| `<iframe>` embeds in body HTML | a `[title](src)` link in `body`; the address as a `video_url` prop (YouTube, Vimeo) or `embed_url` (anything else); the preview's sanitizer drops the iframe itself |
| `comment` fields (the thread's open/closed/hidden setting) | the bundle's `meta`, keyed by field name; dropped on embedded paragraphs and media |
| image / file fields | `image` / `file` children with a `$asset` reference; a file missing from disk becomes an `image_url` / `file_url` string |
| Paragraphs, media | embedded as `paragraph-{bundle}` / `media-{bundle}` children, recursively |
| references to nodes, terms, users | the target's URL as a string prop, e.g. `field_tags: ["/tags/ferns"]` |
| links | `title → url`, with `internal:` and `entity:` URIs resolved to aliases |
| Smart Date | a dict prop with `value` / `end_value` as ISO 8601, plus `duration`, `rrule`, `timezone` when set |
| inline `<img>` in body HTML | copied into `assets/` (image-style URLs map back to the original), repointed in the Markdown |

The Markdown layer leaves out `body_html` and `format`, so reviewers never see
raw tags. The HTML preview renders `body_html` as sanitized HTML (SPEC §5).

Every column is exported, including user `mail`, `init` and the `pass` hash.
Account columns go in `meta`. Filtering personal data is a separate decision,
not the exporter's.

### Where bundles land

By default (`--layout type`) bundles are filed by content type:
`content/article/spring-bloom-report/`, `content/taxonomy_term-tags/ferns/`,
`content/user/ranger-jo/`. The slug is the alias's last segment; a page with
no alias gets its id (`content/article/5/`), the front page `home`. Two
pages of one type with the same tail get `-2`, `-3`.

With `--layout url` bundles are filed by path alias as 0.1 did. A page with no
alias uses its system path (`node/5/`), and the front page becomes `home/`.
Bundles never nest, so a page whose alias is also a parent moves one level
down: `/about` is written to `about/about/`, next to `about/team/`. Aliases
that slugify to the same name get `-2`, `-3`.

Many Drupal sites have flat URLs: Pathauto's `/[node:title]` puts every node
at the top level. In the URL layout, `--sections session=meetings,person=people`
files each one-level alias under its bundle's folder, e.g. `/matt-glaman` goes
to `people/matt-glaman/`. Use `node.session=…` to name the entity type too.
The JSON `alias` stays the real URL, and pages with a real hierarchy keep it.

### Running it

```bash
pip install "toadshade[drupal]"      # PyMySQL, for MySQL/MariaDB
drupal-to-toadshade TOADSHADE/ \
    --db mysql://drupal@127.0.0.1:3306/drupal \
    --files-dir ~/Sites/mysite/web/sites/default/files
# password in the URL, or in DRUPAL_DB_PASSWORD

# useful flags
--layout type|url   --entity-types node,taxonomy_term,user   --bundles article,page
--sections session=meetings,person=people      # URL layout only
--prefix drupal_   --private-dir …   --stop-after 20   --no-render
```

A `sqlite:///site.db` URL needs no extra. The tests run that way, against
`tests/fixtures/drupal10.sql`, a synthetic Drupal 10 database built by
`tests/fixtures/make_drupal10.py`.

### Attached comments (added 2026-11-08)

A comment belongs to the page it is on, so it lives in that page's bundle
(SPEC rule 1, "one page, one directory"), under a new top-level JSON key
`attached`, keyed by entity type:

```json
"attached": {
  "comment": [
    {
      "id": 1, "uuid": "…", "bundle": "comment", "subject": "Lovely report",
      "author": {"name": "ranger-jo", "uid": "/staff/ranger-jo", "hostname": "192.0.2.10"},
      "created": "2026-03-14T09:21:41+00:00", "changed": "…", "status": 1, "langcode": "en",
      "thread": "01/", "parent": null, "order": 1, "field_name": "comment",
      "fields": {
        "comment_body": {"value": "Saw *trilliums* on the ridge trail.", "format": "basic_html",
                         "body_html": "<p>Saw <em>trilliums</em> on the ridge trail.</p>"}
      }
    }
  ]
}
```

- Read from `comment_field_data` (joined to `comment` for the uuid), matched
  on `entity_type`, `entity_id` and `field_name`; `comment_body` and any
  other field on the comment bundle come through `field_definitions()` like
  node fields. Unpublished comments are included with `status: 0`.
- **Threading is in named fields.** `parent` is the parent comment's id or
  null; `order` is the 1-based position among siblings (same `field_name`
  and `parent`) in Drupal's thread order; `thread` is Drupal's vancode
  string as stored. The list is written in thread order too, but nothing
  may rely on array position alone.
- `author.name` is the name column (the username for an account, what an
  anonymous visitor typed otherwise); `author.uid` is the account's URL,
  present only when there is one. `mail`, `homepage` and `hostname` are
  **kept** — an anonymous commenter's only identity. Filtering them is a
  separate decision, as with user `mail` (see `--include-account-secrets`).
- Text fields flatten to `{value, format, body_html}`: `value` is Markdown
  (what a component's `body` holds), `body_html` the HTML after the text
  format's filters, as the site shows it. Files become `$asset` references
  and are copied into the bundle's `assets/`.
- The comment *field* on the host still goes to `meta` (open / closed).
- Markdown layer: a `## Comments` section after the components, one heading
  per comment numbered by thread position (`### C1.`, `#### C1.1.` for a
  reply — the C keeps it distinct from component numbers) with author, date
  and the body as Markdown. Its meta line is `*comment: `1` · by … *`, not
  `id:`, so `toadshade validate`'s Markdown join is not confused.
- HTML preview: a threaded discussion section after the components, bodies
  sanitized like any `body_html`, unpublished comments badged.
- `toadshade validate` accepts `attached` (schema: `attachedEntity`, `id`
  required), errors on a duplicate id or a non-list, and warns when a
  `parent` is not among its siblings.
- On by default; `--no-attached` skips. The run summary prints the count.

Checked against sfdug.org's local copy (Drupal CMS 2 on 11.4, Comment
enabled and four test comments added locally only): 4 comments on one
Meeting node, 0 errors. Rendering a comment's own entity-reference or
paragraph fields is untested; they come through `flatten()` as the
component minus its id.

### What it does not do (yet)

- No revisions other than the default, and no translations.
- No Canvas pages (`canvas_page` and its component tree). That's the backlog
  item that would make a full round trip through Canvas possible.
- No Drupal 7. (Backdrop, below, is a Drupal 7 fork and shows most of what
  a Drupal 7 reader would need.)
- Only the three text-to-HTML filters are reimplemented. Filters that
  restrict or decorate HTML (`filter_html`'s allowed tags, `filter_caption`,
  `filter_align`, `filter_html_image_secure`) are not applied; `body_html`
  carries their `data-caption` / `data-align` attributes as stored.


---

## The third one: `backdrop-to-toadshade`

Shipped at `src/toadshade/importers/backdrop.py`. It reads a Backdrop CMS 1.x
site and writes one bundle for each node, taxonomy term and user, exactly as
`drupal-to-toadshade` does.

### Same bundle layer, different fetch layer

Backdrop forked Drupal 7, so its content storage is Drupal 7's, and its
configuration is not in the database at all. The exporter is small because
of one design choice: **`BackdropDatabase` yields the same record dicts as
`DrupalDatabase.record()`**. The whole Drupal bundle layer (components, text,
assets, inline images, Markdown, placement by alias, `--sections`) then runs
unchanged.

To make that possible, `drupal.py` got a minimal refactor, with no behaviour
change and all Drupal tests still green:
- `DrupalDatabase.descriptors` and `DrupalToToadshade.descriptors` hold the
  per-entity-type table (previously the global `ENTITY_TYPES`).
- `DrupalToToadshade.database_class`, `builder_class` and `source_prefix`
  are class attributes that a subclass swaps.
- `connect()` takes the pip extra and password variable to mention.
- `parents()` derives the `/node/0`-style system paths from the descriptors.

### Where Backdrop keeps things

Checked against Backdrop's source (`hook_schema()` in
`core/modules/*/*.install` and `field_sql_storage.module`, 1.35.x):

| What | Backdrop | Read as |
|---|---|---|
| nodes | `node` (current `vid`, `title`, `tnid`…); no uuid column | base row |
| field values | `field_data_{field}`: `entity_type`, `bundle`, `deleted`, `entity_id`, `revision_id`, `language`, `delta`, `{field}_{column}` | shared by all entity types, so filtered by `entity_type`; `deleted = 0`; `language` in (entity's, `und`) |
| older revisions | `node_revision`, `field_revision_{field}` | never read |
| terms | `taxonomy_term_data` (`vocabulary` is a machine name; `description` + `format` columns) | `description__value` / `__format`, so it becomes a text slot |
| term parents | `taxonomy_term_hierarchy` | the Drupal 10 `parent` multi-field |
| users | `users` (`picture` fid, `signature` + `signature_format`, serialized `data`) | picture asset, signature text slot, `data` decoded into meta |
| roles | `users_roles` (`role` is a machine name) | the `roles` multi-field |
| files | `file_managed` (`uri`, `timestamp`, `type`) | unchanged |
| aliases | `url_alias` (`source`, `alias`, `langcode`), stored **without** leading slashes; newest `pid` wins | `/node/1` → `/about` |
| field definitions | `field.field.{field}.json` (type, cardinality as a string, settings, `deleted`) | active config directory |
| field instances | `field.instance.{entity}.{bundle}.{field}.json` (label, `widget.weight`, `deleted`) | order = widget weight |
| front page | `system.core.json` → `site_frontpage`, a normal path like `node/1` | `home/` |

Configuration normally lives in files (`$config_directories['active']` in
`settings.php`, usually `files/config_<hash>/active`). A site that sets
`config_active_class` to `ConfigDatabaseStorage` keeps the same JSON in a
`config_active` table; the exporter reads that when `--config-dir` is
omitted.

Backdrop field types are renamed into the Drupal 10 shape in the fetch layer:
`taxonomy_term_reference` and `entityreference` → `entity_reference`
(`tid` → `target_id`), `link_field` → `link` (`url` → `uri`, `attributes` →
`options`), `list_boolean` → `boolean`, image/file `fid` → `target_id`,
`email` → `value`, date `value2` → `end_value`. The original type is kept as
`storage_type`. Date values become ISO 8601 (`datestamp` from Unix time,
`datetime` by replacing the space with `T`, without inventing a timezone).

Translations: the translation module stores each translation as its own node
with `tnid` pointing at the source. Those nodes are skipped (source language
only, matching the Drupal exporter's scope); `tnid` is kept in `meta`.

### Text fields, players and account data (added 2026-10-31)

Running the exporter on a real site, dreamspeak.com (Backdrop 1.35.2, 86
nodes, 60 terms, a fielded `gig` vocabulary full of pasted archive.org and
Bandcamp players), showed four things the first cut got wrong. All are in
`_BackdropBundleBuilder` or the shared layer, each with a fixture case:

- **Short text with no format is a prop.** Backdrop's "Text (short)" (`text`)
  is Drupal 10's `string` when its `_format` column is NULL: a venue name, a
  city. It used to become a `text` component with a `body` of "The Omni".
  Now `props.field_venue_name = "The Omni"`.
- **A text value that is only a player becomes an `embed` component.** An
  `<iframe>`, `<audio>` or `<video>` with no prose around it gives
  `{"type": "embed", "props": {"url", "provider", "caption", "body_html",
  "format"}}`. A local file (`<audio><source src="/files/mp3/x.mp3">`) is
  copied into `assets/` as `media: {"$asset": …}` instead of `url`. The
  original markup stays in `body_html`, which the preview sanitizes to
  nothing, so the URL row is what a reviewer sees. `players()` and
  `provider()` are plain functions in `backdrop.py`.
- **Blank deltas are skipped.** A multi-value text field with four rows of
  which three are empty gave three empty `text` components. The shared
  builder now drops text values with no content (Drupal too).
- **Credentials are left out of user meta by default.** `pass`, `mail` and
  `init` were copied into every user bundle's `meta`. They are now dropped
  unless `--include-account-secrets` is passed (both exporters). A second
  flag, `--active-users-only`, skips blocked accounts, which on a real site
  are spam registrations awaiting approval.

Also fixed while here, in the format tooling rather than the exporter: child
components are numbered straight through all of a parent's slots, in both
the Markdown layer (`base.markdown_for`) and the preview (`render.py`). A
component with a body slot and an images slot used to have two "1.1"s.

### Running it

```bash
pip install "toadshade[backdrop]"      # PyMySQL, for MySQL/MariaDB
backdrop-to-toadshade TOADSHADE/ \
    --db mysql://backdrop@127.0.0.1:3306/backdrop \
    --config-dir ~/Sites/mysite/files/config_abc123/active \
    --files-dir ~/Sites/mysite/files
# password in the URL, or in BACKDROP_DB_PASSWORD

# useful flags
--entity-types node,taxonomy_term,user   --bundles post,page
--sections post=blog,page=pages
--prefix bd_   --private-dir …   --files-url /files   --stop-after 20   --no-render
```

Public file URLs are `/files/…` by default (`file_public_path` is `files`),
and image-style derivatives `/files/styles/{style}/public/…` map back to the
original file for inline images.

The tests run against `tests/fixtures/backdrop1.sql`,
`tests/fixtures/backdrop-config/` and `tests/fixtures/backdrop-files/`, all
built by `tests/fixtures/make_backdrop1.py`.

### What it does not do (yet)

- **Layouts and Views are not read.** Backdrop's Layout module places blocks
  and Views listings on paths; that is site building, not content. A page
  whose only content is a layout (the standard profile's `home` path) has no
  entity and produces no bundle.
- No revisions other than the current one, and no translation nodes.
- Contrib field types not listed above export as generic dict/scalar props.
  Contrib Paragraphs for Backdrop is not embedded.
- Comments (added 2026-11-08): read from Backdrop's `comment` table and
  `field_data_comment_body` into `attached.comment`, exactly as the Drupal
  exporter does (see "Attached comments" above). `BackdropDatabase.
  comments_for()` synthesizes `entity_type`/`entity_id`/`field_name` and the
  `comment_node_{type}` bundle from `nid`; there is no uuid. Checked against
  dreamspeak.com: 14 comments on 3 nodes.


---

## The fourth one: `wordpress-to-toadshade`

Shipped at `src/toadshade/importers/wordpress.py`. It reads the file that
WordPress's **Tools → Export** writes (WXR 1.0–1.2) and writes one bundle
per post, page, or custom post type item. No database, no running site.

### The split

- **`WxrFile`** streams the XML with `xml.etree.ElementTree.iterparse` and
  yields one plain dict per `<item>`: every `wp:` field, `content`,
  `excerpt`, `creator`, `guid`, `categories` (domain, nicename, name),
  `postmeta` (PHP-serialized values decoded) and a `comment_count`.
  Channel data (base URLs, authors, categories, tags, terms) fills
  `WxrFile.site`. Namespaces are matched by rule, so `http` and `https`
  variants and WXR 1.0–1.2 all read the same. Control characters that are
  invalid in XML are dropped from the stream first, because real exports
  contain them.
- **`parse_blocks()`** is WordPress's block comment grammar in plain Python:
  `<!-- wp:name {json} -->…<!-- /wp:name -->`, self-closing `/-->`,
  nesting, namespaces, stray closers ignored, unclosed blocks closed at the
  end, HTML outside blocks returned as a block named `None`.
- **`WordPressToToadshade`** makes one extra streaming pass (`index()`) for
  what pages refer to: attachments, reusable blocks, and every item's
  permalink and parent. Memory stays proportional to that index, not to
  post content.

### What an item becomes

| In WordPress | In the bundle |
|---|---|
| the item's own fields | the first component, typed by post type (`post`, `page`, `trail`): `title`, `excerpt`, terms, `featured_image` |
| a block | a component typed `wp-{name}` (`core/` dropped, other namespaces kept: `wp-jetpack/markdown`), labelled with the block's name |
| block attributes (JSON) | props, unchanged |
| block inner HTML | `body` (Markdown, via the Drupal exporter's `html_to_markdown`) plus `body_html`, when it has any text |
| inner blocks | a slot named `inner_blocks` |
| `core/block` (a reusable block) | its `wp_block` content parsed into `inner_blocks` |
| `core/image` | an `image` asset, resolved through the attachment (`id` or `wp-image-N`), with alt from the `<img>` or the attachment and the figcaption as `title`; unresolvable becomes `image_url` (+ `alt`, `caption`) |
| classic (non-block) content without shortcodes | one `text` component; `body_html` gets a small `wpautop()` so paragraphs survive |
| classic content **with shortcodes** (also `core/freeform` and `core/shortcode` blocks) | one component per shortcode or text run, via `parse_shortcodes()` (see below) |
| a shortcode `[name attr="v"]…[/name]` | a component typed `shortcode-{name}` (`shortcode-vc_row`, `shortcode-ut_service_column`), attributes as props, positional attributes as `args`; nested shortcodes in a `content` slot, otherwise its inner HTML as `body` + `body_html` |
| `[vc_raw_html]` (WPBakery, base64 of URL-encoded HTML) | decoded into a `text` component labelled `Raw HTML (vc_raw_html)`, with its `el_class`/`css` as props |
| `[vc_custom_heading text="…" font_container="tag:h2|…"]` | `heading` and `level` props |
| `[vc_column_text]` | `body` after `wpautop()`, as WPBakery displays it |
| an image attribute (`image`, `images`, `avatar`, `bg_image`, …; `[caption id="attachment_N"]`) holding an attachment id, a list of ids, or an upload URL | an asset reference (or list) when the file is local; the attribute is left as written otherwise. Icon-font names (`icon="fa-plane"`) are not images |
| `background-image: url(…)` inside a `css=` attribute | `background_image` asset, or `background_image_url`; the `css` string is kept |
| `[[escaped]]` | literal text with one bracket layer removed, as WordPress renders it |
| `<img>` inside any HTML | copied from uploads into `assets/`, as an `images` slot (the Drupal exporter's convention) |
| `_thumbnail_id` | `featured_image` asset, or `featured_image_url` |
| categories, tags | `categories` / `tags` props in SPEC's `Label → /url` shape, with `/category/{parents}/{slug}` and `/tag/{slug}` |
| custom taxonomies | a prop named after the taxonomy, labels only |
| author, dates, id, guid, status, link, parent, menu order, comment status, custom postmeta | `meta`; `_`-prefixed postmeta is WordPress-internal and skipped |

Skipped: `attachment` (used only for lookups), `revision`, `nav_menu_item`,
`wp_block`, `wp_template`, `wp_template_part`, `wp_global_styles`,
`wp_navigation`, `custom_css`, `customize_changeset`, `oembed_cache`,
`user_request`, the font types, and items with status `auto-draft` or
`trash`. Drafts, pending, future and private items are exported, with their
status in `meta`.

### Where bundles land

The alias is the path of the item's `<link>` (its permalink), relative to the
blog's base path. By default bundles are filed by post type
(`content/page/team/`, `content/post/spring-bloom-report/`); the bundle's
`parent` is the `post_parent` page's alias and `order` its `menu_order`. With
`--layout url` placement uses `base.AliasPlacement`, the rules the Drupal
exporter uses: parents move one level down, collisions get `-2`, and
`--sections post=blog` files one-level permalinks under a folder. Date-based
permalinks (`/2026/03/14/slug`) are a real hierarchy and are kept.

A draft, or a site with plain permalinks, has `?p=22` for a link. Then the
path is rebuilt from `post_name` and the `post_parent` chain
(`/about/team`), or, if any name in the chain is empty, `/{post_type}/{id}`.

### Shortcodes

WordPress only expands *registered* shortcodes and leaves `[other text]`
alone, and an export file does not say what was registered. So
`parse_shortcodes()` treats `[name …]` as a shortcode when the same document
has a `[/name]` closer, when it is written self-closing (`[name /]`), or when
the name belongs to a known family (`vc_*` WPBakery, `vcv_*` Visual
Composer, `ut_*` United Themes, and core's `caption`, `gallery`, `audio`,
`video`, `embed`, `playlist`, `contact-form-7`). A known opener with no
closer is self-closing, as WordPress treats it. `[TBD]` in a sentence stays
text. Same-name nesting pairs inner-first, which differs from WordPress
(first opener to first closer); page builders never nest a name in itself.

A page built with WPBakery therefore comes out as `shortcode-vc_row` →
`content` → `shortcode-vc_column` → `content` → the elements, which is the
page's real structure, and the thing the previous version flattened into one
`text` component full of literal `[vc_row]` markup.

### Running it

```bash
wordpress-to-toadshade TOADSHADE/ export.xml \
    --uploads-dir ~/Sites/mysite/wp-content/uploads \
    --layout url --sections post=blog  --post-types post,page  --stop-after 20  --no-render \
    --front-page 3712  --ids 3712,53  --skip-postmeta ut_,slide_template
```

`--uploads-dir` maps any `…/wp-content/uploads/…` URL (absolute or
root-relative) to a local file and falls back from a resized copy
(`-1024x768`, `-scaled`) to the original. `--front-page ID` gives the
`page_on_front` page the alias `/` (filed at `home/`); WordPress's own
exporter already writes the home URL as that page's `<link>`, so the flag
matters for exports made another way or with plain permalinks. `--ids`
exports a hand-picked sample. `--skip-postmeta` drops postmeta keys by prefix
from `meta.postmeta`, for a theme that wrote eighty settings keys per page.

The tests run against `tests/fixtures/wordpress.wxr.xml` (blocks) and
`tests/fixtures/wordpress-shortcodes.wxr.xml` (WPBakery and theme
shortcodes), sharing `tests/fixtures/wordpress-uploads/`; both are built by
the `make_wordpress_*_wxr.py` scripts beside them.

### What it does not do (yet)

- **Term URLs assume the default bases** (`/category/`, `/tag/`). WXR does
  not record a custom category or tag base.
- **Block and shortcode attributes are shown in the preview's details list**
  (`id`, `sizeSlug`, `css`, `font_container`…). They are faithful but noisy
  for a reviewer; WPBakery's `css=` strings especially.
- Shortcodes keep their attributes but are not *rendered*: a `[ut_count_up
  to="1270"]` is a component with `to: 1270`, not a number that counts up.
  Images on hosts that no longer exist stay URLs. `[gallery ids="…"]` keeps
  the ids as text unless the attribute is one of the image attributes.
  `core/cover` and `core/media-text` images are only picked up through their
  inner `<img>`.
- A list block's items are separate components, so the preview shows one
  bullet list per item.
- `custom_css` posts (the theme's Additional CSS) are in the WXR but skipped
  as an internal type; a site that depends on them wants a sidecar.
- Phase 2: reading the WordPress database directly. Also not read: comments
  (counted in `meta`), menus, widgets, site options.

---

## The fifth one: `pelican-to-toadshade`

Shipped at `src/toadshade/importers/pelican.py`. It reads a
[Pelican](https://getpelican.com) static site's **source** — Markdown files
with a `Key: value` header under `content/`, settings in `pelicanconf.py` —
and writes one bundle per article or page. No Pelican install, no build, no
generated HTML.

### Why it does not import Pelican

`apple-notes-to-toadshade` reuses Simon Willison's fetch layer because that
code was hard to write. Pelican's fetch layer is not: a header parser (the
python-markdown `meta` grammar), a folder walk, and `str.format` on a URL
setting. Importing Pelican would pull in Jinja, docutils and its settings
bootstrap to save fifty lines. So `PelicanSite` mirrors those fifty lines
with the standard library and documents, in `DEFAULTS`, exactly which Pelican
settings it honours.

### Where Pelican keeps things

| What | Pelican | Read as |
|---|---|---|
| settings | `pelicanconf.py`, a Python file | run with `runpy` from its own folder (so `publishconf.py` works too); upper-case names override `DEFAULTS` |
| content | `PATH` (default `content/`), `ARTICLE_PATHS`, `PAGE_PATHS`, each excluding the other | `*.md`, `*.markdown`, `*.mkd`, `*.mdown`; `.rst` and `.html` are reported as skipped |
| header | `Key: value` lines, four-space continuations, ends at the first blank line or `---` | lower-cased; `tags`/`authors` split on `;` else `,`; a repeated free key becomes a list; Pelican's first-wins keys keep the first |
| path metadata | `FILENAME_METADATA` (default: a leading `YYYY-MM-DD` is the date), `PATH_METADATA`, `USE_FOLDER_AS_CATEGORY` | applied only where the header is silent; `DEFAULT_CATEGORY` last |
| slug | `Slug:` else `slugify(title)` with `SLUG_REGEX_SUBSTITUTIONS` | `pelican_slugify`, Pelican's rules (underscores survive) |
| dates | strings, in `TIMEZONE` | ISO 8601 with the zone attached via `zoneinfo`; `DEFAULT_DATE = "fs"` uses the file's mtime |
| URL | `ARTICLE_URL`, `PAGE_URL`, `DRAFT_URL`, `DRAFT_PAGE_URL`, or a `Url:` override | `str.format` with the same values Pelican supplies (`slug`, `category` slug, `author` slug, `date`, `lang`, `path`) |
| categories, tags, authors | pages at `CATEGORY_URL` etc., unless `*_SAVE_AS` is `""` | `Label → /url` when the page exists, else the label alone |
| links | `{static}x`, `{attach}x`, `{filename}x`, `{index}`, `{category}x`, `{tag}x`, `{author}x` | files copied into `assets/`, other content files become their alias, the rest become URLs |

### What a file becomes

| In Pelican | In the bundle |
|---|---|
| an article or page | one bundle; the first component is typed `article` or `page` |
| `Title`, `Summary`, `Date`, `Modified` | props (`summary` stays Markdown; Pelican would render it) |
| category, tags, authors | `category`, `tags`, `authors` props in the `Label → /url` shape |
| `Cover` / `Cover_alt` (a theme convention, used on Luke's sites) | `cover` asset with `alt`; `cover_url` when the file is missing |
| any other header key (`Featured: true`) | a prop, verbatim |
| `Slug`, `Status`, `Lang`, `Translation`, `Template`, `Save_as`, `Url` | `meta` |
| the Markdown body | a `text` child in a `body` slot: `body` is the Markdown **as written**, repointed at `assets/`; `body_html` and `format: markdown` when the `markdown` package is installed (`toadshade[pelican]`) |
| `![]()` and `<img>` whose file exists | copied into `assets/`, listed in an `images` slot |
| `{static}` / `{attach}` links to non-image files | copied, listed in an `attachments` slot as `file` components |
| the file's last git commit | `meta.git` (`commit`, `date`), unless `--no-git` |

Drafts and hidden content are exported with their status in `meta`; a draft's
alias is its `DRAFT_URL`, as Pelican would publish it. Bundles are filed by
kind (`content/article/`, `content/page/`) by default; with `--layout url`
they follow the URL through `base.AliasPlacement`, so `{category}/{slug}/`
gives a real tree and `--sections page=pages` gathers flat page URLs. A
trailing `.html` is kept in the alias but dropped from the directory name
(`/foo.html` → `foo/`).


---

## The fifth one: `wagtail-to-toadshade`

Shipped at `src/toadshade/importers/wagtail.py`. It reads a Wagtail site's
database and writes one bundle per live page. It is the first exporter whose
source is also a planned *destination* (a `toadshade-to-wagtail` importer), so
it keeps Wagtail's own names for block types.

### Reading the database directly

Wagtail is Django, and Django's storage is readable without Django:

| What | Where | Read as |
|---|---|---|
| the tree | `wagtailcore_page`: materialized `path`, `depth`, `url_path`, `slug`, `title`, `live`, `show_in_menus`, timestamps, `live_revision_id`, `latest_revision_id` | one record per page below the root, in tree order |
| a page model's fields | `{app}_{model}` keyed by `page_ptr_id`; the model comes from `django_content_type` | `fields` plus a `kinds` map |
| which columns are images / documents / pages | the `REFERENCES` clauses Django emits (SQLite `PRAGMA foreign_key_list`, Postgres `information_schema`) | `cover_id` → the image row; a sibling `cover_alt` column is its alt text |
| StreamField | a `text` column holding a JSON list of `{"type", "value", "id"}` | parsed; one component per block |
| drafts | `wagtailcore_revision.content`, a JSON serialisation of the whole page | the fields where the latest revision differs from the live one → `meta.draft` |
| images | `wagtailimages_image` (`file` relative to `MEDIA_ROOT`, `description`, `file_hash`, focal point), `wagtailimages_rendition`, taggit tags | original copied into `assets/`; everything else under `meta.assets` |
| the public URL | `url_path` with the default Site's root `url_path` stripped | `alias` |

What the database does **not** hold is the StreamField block *definitions*.
The JSON says a block is a `paragraph`; that `paragraph` is a RichTextBlock and
`code` a StructBlock with `language` and `code` lives in the project's
`blocks.py`. Drupal and Backdrop keep field definitions in data; WordPress
writes its block grammar into the content; Wagtail keeps schema in code. So the
exporter infers each block's kind from the value's shape and writes what it
assumed to `meta.block_kinds`:

| Value | Kind | Component |
|---|---|---|
| string containing tags | rich text | `body` (Markdown), `body_html` (Draftail's `data-block-key` stripped; `<a linktype="page">`, `<a linktype="document">`, `<embed embedtype="image">` expanded), `format: wagtail-richtext`; embedded images also become `image` children in an `images` slot |
| other string | text | `body` |
| dict | struct | one prop per key; a key named `image` holding an integer is an image reference (`alt_text` folds into it, `decorative` keeps an empty alt); a key named `code` is written as `body` with `format: text/plain` and a `<pre><code>` `body_html`, the one rename the exporter makes, because the preview would otherwise print the code twice (once as the `<pre>`, once collapsed in the details list); a string value with tags is converted like rich text |
| list of blocks (StreamBlock or ListBlock) | stream | children in an `items` slot |
| other list | list | `items` prop |

The entry component is typed by the model name without its `page` suffix
(`postpage` → `post`); `--types sectionindexpage=section-index` renames.

### Running it

```bash
pelican-to-toadshade TOADSHADE/ ~/Sites/mysite            # reads mysite/pelicanconf.py
pelican-to-toadshade TOADSHADE/ ~/Sites/mysite --settings publishconf.py \
    --kinds article --layout url --sections page=pages --stop-after 20 --no-render --no-git
pip install "toadshade[pelican]"                        # adds body_html
```

The tests run against `tests/fixtures/pelican-site/`, built by
`tests/fixtures/make_pelican_site.py`. Checked against a real site: Luke's
`welcomerobotoverlords.com` source (9 Markdown files, 3 covers) exports in
under a second with 0 errors and 0 warnings.

### What it does not do (yet)

- **Anything outside the Markdown.** A Pelican theme can put page content in
  `pelicanconf.py` (data the templates loop over), in JSON rendered by
  browser JavaScript, or in the templates themselves. `lukemccormick.com` is
  entirely such a site: zero Markdown files, two pages. No generic exporter
  can find that content; a site-local script that writes `BundleDraft`s is
  the honest answer, and that site has one.
- reStructuredText and HTML content files (reported, not read).
- Generated listings: category, tag, author and archive pages, feeds.
- Pelican plugins that add metadata or rewrite content at build time.
- `Summary` stays Markdown rather than Pelican's rendered HTML.

wagtail-to-toadshade TOADSHADE/ --db sqlite:///db.sqlite3 --media-dir media/
# useful flags
--types sectionindexpage=section-index,standardpage=standard-page
--models postpage,standardpage   --include-unpublished   --image-table myapp_customimage
--layout url --sections post=blog   --stop-after 5   --no-render
--site-dir [DIR]     # JSON sidecars for what no bundle holds (below); TOADSHADE/_site/ by default
# Postgres (untested so far): pip install "toadshade[wagtail]"
--db postgresql://user:pass@host/db      # or WAGTAIL_DB_PASSWORD
```

The tests run against `tests/fixtures/wagtail7.sql` and
`tests/fixtures/wagtail-media/`, both built by `tests/fixtures/make_wagtail7.py`
(invented content; the table shapes were copied from a real Wagtail 7.1 project
on SQLite).

### Site-wide sidecars (`--site-dir`)

Toadshade 0.1 has no bundle for a Site record, a menu, users, redirects,
tags, an image library or a revision history. `--site-dir DIR` writes them as
JSON beside the content root, from the same database read: `site.json`
(Site rows with the root page's alias, locales, collections, workflows),
`menus.json` (pages flagged `show_in_menus`, in tree order), `redirects.json`
(`wagtail.contrib.redirects` rows, page targets as aliases), `users.json`
(accounts without password hashes, with group names and the Wagtail profile),
`groups.json` (page, collection and model permissions by codename),
`taxonomy/image-tags.json`, `images.json` (the whole library with the metadata
an `$asset` cannot carry, `in_bundles` per image, and the files under
`MEDIA_ROOT` that no row references) plus `images/` (originals no page uses),
and `revisions/<page_id>-<slug>.json` (every page's history with StreamField
JSON parsed, flagged `is_live` / `is_latest`). Things that exist only in code
(templates, settings, URL patterns) cannot be read from a database; the WRO
export describes them in a hand-written `_site/code.json`. Since 0.2 the
sidecars are written by `finish()` before the manifest, so `toadshade.json`
lists them under `site.other`; `--site-dir` with no value means the tree's
own `_site/`. Wagtail pages carry `parent` (the parent page's alias) and
`order` (position among siblings in tree order).

### What it does not do (yet)

- Only the live content of live pages in the bundles, plus the draft diff.
  Full history is in the `revisions/` sidecar, not in the bundle.
- Block kinds are inferred. A project block whose image key is not `image`,
  or whose code key is not `code`, needs an entry in `IMAGE_KEYS` / `CODE_KEYS`.
- Renditions are not copied (the format wants originals); their filter specs
  are listed in `meta.assets`.
- Postgres is written against the catalog but has not been run.
- Snippets, documents as page fields, and `wagtail.contrib.settings` are read
  only where a page's own table references them.

Last updated: 2026-12-03 by claude (0.2 tree: layout, type/parent/order, manifest, index, schema.json)
