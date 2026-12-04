# Toadshade

**One page, one directory.** Prose in Markdown, structure in JSON, images
alongside, and a double-clickable HTML preview generated from the two.

```
TOADSHADE/
├── toadshade.json              ← where this tree came from   (the exporter writes this once)
├── index.json                  ← what is in it               (derived; `toadshade index`)
├── content/page/trail-guide/
│   ├── trail-guide.md          ← what the page says          (a human writes this)
│   ├── trail-guide.json        ← what the page is            (an importer reads this)
│   ├── trail-guide.html        ← what a reviewer opens       (generated)
│   └── assets/
│       ├── trailhead.jpg
│       └── boardwalk.jpg
└── _site/schema.json           ← the source's content model
```

No database. No hand-maintained index. No export step. The tree is
definitive: `tree` shows you the content, `git diff` shows you one page, and
`mv` moves a page. A `toadshade.json` manifest says where the tree came from,
a derived `index.json` lists what is in it, and `toadshade status` checks the
listing against the tree, so nothing can live only in the index. Comments
travel inside the page they belong to (`attached`), and whatever a site keeps
outside its pages travels in `_site/`. The folder already is the map.

---

## Why

Content portability formats keep making the same trade. Either the format is
readable and vague — Markdown with front matter, which no importer can trust
past the first custom component — or it is precise and unreadable, like
Portable Text, whose own documentation says it is for tooling rather than for
people.

Toadshade stops trying to be one file. The prose lives in Markdown where a
person can edit it. The structure lives in JSON where a schema can check it.
And because "readable" in practice means *a non-technical reviewer can open the
thing and see the page*, the format specifies a third file: a self-contained
HTML preview, generated, that opens from `file://` and reads like a web page,
with its images at a size you can actually judge.

That last file is the part most formats leave as somebody else's problem, and
it is the one that decides whether the human layer survives contact with a
real project. Ours didn't, the first time. See [SPEC.md](SPEC.md) §5.

## Install

```bash
pip install toadshade          # or: git clone && pip install -e .
```

No required dependencies. `render` and the structural half of `validate` are
standard library only, so the tool runs from a bare checkout on any machine
with Python 3.9+. Install the `schema` extra to add full JSON Schema checking:

```bash
pip install "toadshade[schema]"
```

## Use

```bash
toadshade list     TOADSHADE/          # show every bundle and its alias
toadshade validate TOADSHADE/          # errors and warnings, exit 1 on error
toadshade render   TOADSHADE/          # write {slug}.html next to each bundle, refresh index.json
toadshade index    TOADSHADE/          # regenerate index.json from the bundles
toadshade status   TOADSHADE/          # what changed since index.json was written; exit 1 on drift
toadshade new      content/page pricing  # scaffold an empty bundle
```

Every command takes a tree root (the folder with `toadshade.json` and
`content/`), a bare directory of bundles as in 0.1, or a single bundle.

Try it on the worked example in this repo:

```bash
toadshade validate examples -v
toadshade render examples
open examples/trail-guide/trail-guide.html
```

## The format in one screen

```json
{
  "toadshade": "0.1",
  "slug": "trail-guide",
  "title": "Trail Guide",
  "alias": "/visit/trail-guide",
  "components": [
    {
      "id": "s1",
      "type": "hero",
      "label": "Banner",
      "props": {
        "heading": "Trail Guide",
        "body": "Eleven miles of marked trail, dawn to dusk.",
        "featured_image": { "$asset": "assets/trailhead.jpg", "alt": "Trailhead signpost" }
      }
    },
    {
      "id": "s2",
      "type": "section",
      "props": { "heading": "Pick a trail" },
      "slots": {
        "content": [
          { "id": "s2a", "type": "card-grid", "slots": { "cards": [] } }
        ]
      }
    }
  ]
}
```

`props` are values. `slots` are ordered lists of child components. An
`{"$asset": "assets/x.jpg", "alt": "..."}` object is a reference to a file
inside the bundle. That is the entire model — the full rules are in
[SPEC.md](SPEC.md).

## The HTML generator

`src/toadshade/render.py` is the whole preview generator: one file, standard
library only, a few hundred lines including its CSS, and it reads top to
bottom — load the JSON, walk the component tree emitting a `<section>` each,
wrap it in a page with inlined styles, write the file. The page looks like a
plain web page; a **Show structure** switch reveals each component's number,
type and id. It is meant to be read and changed by whoever is using it. Run it
on its own if you like:

```bash
python src/toadshade/render.py examples/trail-guide
```

## Importers and exporters

Toadshade is a format, not a pipeline.

**Into Toadshade** — `X-to-toadshade` exporters, following the shape of
Dogsheep's `X-to-sqlite` family, with the source-specific fetching kept
separate from the bundle writing so the hard part stays reusable. The contract
is in [`src/toadshade/importers/base.py`](src/toadshade/importers/base.py) and
the rationale is in [AMS/DOC/importers.md](AMS/DOC/importers.md).

The first one is built:

```bash
pip install "toadshade[apple-notes]"
apple-notes-to-toadshade TOADSHADE/        # or: apple-notes-to-sqlite --dump | ... -
```

Every exporter writes a tree: bundles under `TOADSHADE/content/<type>/<slug>/`
by content type (`--layout url` mirrors the URL tree instead), the manifest
`toadshade.json`, the derived `index.json`, and `_site/schema.json` where the
source's field configuration can be read (Drupal, Backdrop).

`apple-notes-to-toadshade` is a port of Simon Willison's
[`apple-notes-to-sqlite`](https://datasette.io/tools/apple-notes-to-sqlite).
It imports his `extract_notes()` — the AppleScript driver, the streaming
reassembly, the mac_roman decoding — completely unchanged, and replaces the
one line that wrote to SQLite. Your notes come out as a folder tree of pages,
each with its lists, checklists and inline images intact, each with an HTML
preview you can double-click. Nothing is uploaded.

`backdrop-to-toadshade` reads a Backdrop CMS 1.x site (database plus its JSON
config directory) and reuses the Drupal exporter's whole bundle layer:

```bash
pip install "toadshade[backdrop]"
backdrop-to-toadshade TOADSHADE/ --db mysql://user@host/db \
    --config-dir files/config_<hash>/active --files-dir files
```

`wordpress-to-toadshade` reads a WordPress export file (Tools → Export) with
nothing but the standard library, turning Gutenberg blocks, and the
shortcodes of page-builder content, into components:

```bash
wordpress-to-toadshade TOADSHADE/ export.xml --uploads-dir wp-content/uploads --front-page 3712
```

`pelican-to-toadshade` reads a Pelican static site's Markdown source and
`pelicanconf.py`, standard library only, without importing Pelican:

```bash
pelican-to-toadshade TOADSHADE/ ~/Sites/mysite
pip install "toadshade[pelican]"      # optional: adds body_html via the markdown package
```

`wagtail-to-toadshade` reads a Wagtail site's database directly (SQLite with
nothing but the standard library; Postgres with the `wagtail` extra), copying
image originals from `MEDIA_ROOT`. StreamField blocks become one component
each, typed by their block name; a page's own fields become an entry component:

```bash
wagtail-to-toadshade TOADSHADE/ --db sqlite:///db.sqlite3 --media-dir media/ --site-dir
```

**Out of Toadshade** — destination-side importers. The reference
implementation is
[Drupal-Canvas-Page-Migrate](https://github.com/cellear/Drupal-Canvas-Page-Migrate):
a Drupal Migrate source and destination pair that walks a content root, builds
Canvas pages, and resolves `$asset` references to media entities by SHA-256
content hash, so the same photo colocated in six bundles becomes one media
entity on import.

The first one in this repo is `toadshade-to-default-content`, which writes a
content tree as Drupal **Default Content** (the YAML-per-entity folder that
both the contrib `default_content` module and core's recipe system import),
with a `recipe.yml` so the output applies with `drush recipe:apply`:

```bash
pip install "toadshade[default-content]"      # PyYAML
toadshade-to-default-content content/ out/ --report out/MAPPING-REPORT.md
```

It maps every bundle onto a plain site's content model (one node type, one
vocabulary, one image field) and reports what that flattened; with `--mapping`
it targets a Drupal site modelled on the source instead.

The second is `toadshade-to-wxr`, which writes a tree as a WordPress eXtended
RSS file (WXR 1.2) for `wp import`: custom post types with meta, custom
taxonomies, Gutenberg blocks, attachments, menus, deterministic ids, and a
`redirects.json` of every path that moved. Standard library only:

```bash
toadshade-to-wxr content/ wxr/site.wxr --mapping mapping.json --site-dir _site \
    --base-url https://example.ddev.site --uploads-dir wxr/uploads --report wxr/MAPPING-REPORT.md
```

The contract is
[`src/toadshade/destinations/base.py`](src/toadshade/destinations/base.py) and
the rationale, including why the package is called `destinations`, is in
[AMS/DOC/destinations.md](AMS/DOC/destinations.md).

## Status

[SPEC.md](SPEC.md) is a **0.2 draft** (2026-11-07) written after six real
sites were exported in October 2026. The code now writes 0.2: the type-first
layout and `--layout url`, `type`/`parent`/`order`, `attached` comments
(Drupal and Backdrop), the `toadshade.json` manifest with its gaps table, the
derived `index.json` with `toadshade index` / `status`, the tree-level
validator checks, `$raw` passthrough, and `_site/schema.json` for the Drupal
family. Still ahead of the code: `_site/entities/`, the tree's own
`index.html` / `README.md`, and the rest of SPEC §9. Markdown → JSON
round-tripping is still the oldest gap.

## Prior art

Kirby, Grav and Hugo page bundles for file-per-page with colocated assets.
Gutenberg's `block.json` and Markdoc for schema-validated component trees.
Portable Text for a JSON document model. Dogsheep for the exporter family
shape. Details and honest comparisons in [AMS/DOC/prior-art.md](AMS/DOC/prior-art.md).

## License

MIT. See [LICENSE](LICENSE).
