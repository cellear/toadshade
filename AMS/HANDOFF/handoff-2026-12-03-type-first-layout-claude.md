# Handoff: SPEC 0.2 in code — type-first layout, keys, manifest, index, schema

Date: 2026-12-03 · Author: claude · Branch: `layout/type-first`
(worktree `~/Sites/GITHUB/toadshade-wt/type-first`, branched from `main` at
c29e716). Nothing pushed; no other worktree or branch touched; nothing run
against a live site (fixtures only). Venv: `uv venv .venv --python 3.11 &&
uv pip install -e ".[dev,default-content]" --python .venv/bin/python`.

## What was attempted and the outcome

Make the code match SPEC 0.2 §2, §3 (top-level keys), §6 and §7a (manifest
and index), plus the Drupal `_site/schema.json` writer. All seven deliverables
of the brief are done; nothing skipped. Tests: **256 → 291**, all green
(`.venv/bin/pytest -q`, ~9 s).

## Commits

| Hash | What |
|---|---|
| 9f1bccb | Bundle keys (`type`, `parent`, `order`, `"toadshade": "0.2"`), schema, `--layout type\|url` with `TypePlacement`, tree root + `finish()` writing manifest/index/`_site/schema.json`, `Gaps`, Drupal `$raw` passthrough and `schema()`, per-exporter `type`/`parent`/`order`, `tree.py`; tests moved to `--layout url` under `tree/content` |
| f04f4e8 | `toadshade index` / `status`, `render` refreshes the index, validator checks 8–12 and `validate_tree()`, `validate` accepts tree root / content dir / one bundle, case-exact bundle detection, `tests/test_tree.py` (34 tests) |
| (this) | Docs: `AMS/DOC/importers.md`, `CHANGELOG.md`, `README.md`, this handoff |

The brief asked for a commit per deliverable. Deliverables 1–3 and the writer
half of 4 and 6 are in one commit because the manifest/index/schema writers
live in the same `Exporter.finish()` as the layout change; splitting the diff
would have meant committing a `base.py` that did not import.

## What changed, by file

- `src/toadshade/importers/base.py`: `FORMAT_VERSION = "0.2"`; `BundleDraft.type`
  (default `page`), `.parent`, `.order`; `to_json()` in the SPEC's key order
  (`toadshade, slug, type, title, alias, parent?, order?, meta?, components,
  attached?`). `Exporter(source, root, layout="type")` — the positional is the
  **tree root**; `content_root` / `site_dir` are properties (`root/content`,
  `root/_site`); `content_root=` keyword still accepted (names the tree root).
  `place()`, `placement` (lazy, by layout), `placement_paths()`,
  `make_placement()`, `finish()` (schema → manifest → index), `manifest()`,
  `schema()` / `schema_document()`, hooks `source_info()`, `snapshot_info()`,
  `flags()`, `system` attribute. `Gaps` accumulator. `TypePlacement`.
  `type_slug()` (keeps underscores). CLI helpers `add_layout_argument()`,
  `command_line()`, `redact_url()`, `git_commit()`.
- `src/toadshade/tree.py` (new): `locate()` → `Tree(root, content, bundle)`,
  `read_manifest()`, `content_hash()`, `build_index()`, `write_index()`,
  `read_index()`, `diff_index()`.
- `src/toadshade/bundle.py`: `is_bundle()` compares `{slug}.json` exactly via
  `os.listdir` (macOS case-insensitivity made `TOADSHADE/toadshade.json` a
  bundle). Used by `Bundle.load` and `find_bundles`.
- `src/toadshade/validate.py`: `_check_type`, `_check_hierarchy`, `_check_raw`;
  `TreeReport`, `validate_tree()`, `placement_mismatch()`.
- `src/toadshade/cli.py`: `validate` via `validate_tree`; `index`, `status`;
  `render` writes the index when the root is a tree (or an index exists);
  `list` uses `locate()`; `new` template is 0.2 with `type: page`.
- `schema/bundle.schema.json`: `type`, `parent`, `order`, `$defs.raw`;
  `if toadshade == "0.1" … else required type`.
- `importers/drupal.py`: `type_name()`, `hierarchy()` (term parent alias +
  weight), `placement_paths()`, `source_info`/`flags`/`finish()`
  (`entity-type-skipped`), `schema()`; `field_definitions()` now carries
  `description`, `required`, `target_bundles`, `settings`;
  `DrupalDatabase.bundles_present()`, `bundle_info()`, `count()`,
  `populated()`; builder: `SCALAR_TYPES`, `$raw` branch, `unresolved-asset`
  gaps, `self.where` (the page's folder glob for the gaps table).
  `--layout`, positional `ROOT`, `exporter.command`.
- `importers/backdrop.py`: overrides of `bundles_present`, `bundle_info`,
  `populated`; definitions carry `required`/`description`/`target_bundles`;
  `system = "backdrop"`, `source_info`; CLI as Drupal.
- `importers/wordpress.py`: `type = post_type`, `hierarchy()`
  (`post_parent` → alias when the parent is in the export; `menu_order` for
  pages, or for anything with a parent or non-zero value), gaps
  (`unresolved-asset` ×3 sites, `entity-type-skipped` internal types,
  `not-exported comment` from `comment_count`), `source_info` from the
  channel, `snapshot_info` with the WXR `pubDate`.
- `importers/wagtail.py`: `type = type_for(page)`, `hierarchy()` (parent
  `url_path` → alias, 1-based sibling position from `page_rows()` order; depth-2
  pages have no parent), gaps for missing image/document files, `finish()`
  writes the sidecars first so the manifest lists them; `--site-dir [DIR]`
  (`nargs="?"`, default the tree's `_site/`).
- `importers/pelican.py`: `type = kind`, gaps `not-exported <suffix> content
  files`, `source_info` from `SITENAME`/`SITEURL`.
- `importers/apple_notes.py`: `type = "page"`; slug uniqueness now comes from
  the placement (`-2` within the folder), alias follows the final slug.
- Tests: fixtures in `test_drupal/backdrop/wordpress/wordpress_shortcodes/
  pelican/wagtail.py` export with `layout="url"` into `tmp_path/"tree"` and
  return `tree/content`, so every 0.1 path assertion still holds; inline
  exporter constructions likewise. `test_wxr.py` round-trip reads
  `back/content/post/hello/`. `test_apple_notes.py` uses `root=` and gains a
  type-first test. New `tests/test_tree.py`.
- Docs: `AMS/DOC/importers.md` (new section "The tree, the layout, and the
  manifest", layout paragraphs per exporter, command lines), `CHANGELOG.md`
  (new top entry; the SPEC-only entry now points at it), `README.md` (tree
  drawing, commands, exporter examples, Status; the two dead `docs/` links
  now point at `AMS/DOC/`).

Not touched: `destinations/default_content.py`, `destinations/mapping.py`,
`destinations/wxr.py`, `render.py`, `SPEC.md`, `examples/`. No merge
touchpoints with the destinations branch beyond `CHANGELOG.md`.

## Decisions made where the SPEC or brief was silent

1. **The positional argument is the tree root, for both layouts.**
   `drupal-to-toadshade TOADSHADE/` writes `TOADSHADE/content/…`,
   `TOADSHADE/toadshade.json`, `TOADSHADE/index.json`, `TOADSHADE/_site/`.
   So `--layout url` reproduces 0.1's placement rules exactly but one level
   down (`ROOT/content/about/team/` instead of `ROOT/about/team/`). The SPEC's
   example command (`drupal-to-toadshade TOADSHADE/ …`) and its "(draft
   decision)" on the tree root both point this way. Site scripts on the
   `export/*` branches that construct an exporter with `content_root=` get the
   same behaviour (the keyword names the tree root now) and will find their
   bundles one level deeper.
2. **`type` names for the Drupal family**: a node's bundle alone (`article`,
   `meeting`, as in SPEC §2's sfdug example), `user` for users, and
   `{entity_type}-{bundle}` otherwise (`taxonomy_term-tags`, `media-image`,
   `comment`). Underscores are kept (`type_slug()`), so the bundle's `type`,
   the folder, the component type `taxonomy_term-tags` and the schema entry
   are one word. The schema pattern allows `[a-z0-9_-]`.
3. **Slug of an unaliased page** follows the brief literally: the alias's
   last segment, so a node with no alias lands at `content/article/5/`.
   `node-5` would read better; one-line change in `TypePlacement.place()` if
   wanted.
4. **WordPress `order`**: written for every `page`, and for other post types
   only when `menu_order` is non-zero or the item has a parent. WordPress
   stores `menu_order` for every row, but a `0` on every blog post is noise.
   `parent` is written only when the parent item is in the export.
5. **Wagtail `order`** is the 1-based position among siblings in tree order
   (what the admin shows), not the base-36 path step. The site root (depth 2)
   has no `parent`; Wagtail's invisible root is not a page.
6. **Drupal `$raw`** applies to field types outside `SCALAR_TYPES` whose
   values have columns other than `value`. Single-column types keep the
   scalar rule; `daterange`, `smartdate` and Backdrop's dates keep theirs.
   This changes output for e.g. `geofield`/`address` fields on real sites
   (previously a bare dict). The fixture has none; the test drives the
   builder directly.
7. **Gaps `where`** is `content/<type>/*` for Drupal-family rows in the type
   layout and `null` otherwise; `what` is the field type / entity type /
   post type, one row per (kind, what, where), counted.
8. **`index.json` has a `generated` timestamp** (SPEC example) **and**
   `status` ignores it, so the SPEC's "byte-identical on an unchanged tree"
   holds for `bundles` but not for the file. One of the two SPEC sentences
   has to give; I kept the example's shape.
9. **`toadshade render` refreshes the index only in a tree** (manifest or
   `content/` present, or an existing `index.json`), so a 0.1 bare directory
   does not sprout an `index.json` on render. `toadshade index` is the
   explicit way.
10. **Validator check 9 with no manifest**: warn only when *neither* layout
    fits, naming both expectations. `examples/trail-guide` (alias
    `/visit/trail-guide` at `examples/trail-guide/`) therefore warns under
    `toadshade validate examples`; valid (0 errors), as the SPEC promises for
    0.1 trees. Validating the bundle directory itself skips the check.
11. **Manifest `exporter.version`** is the package `__version__` (`0.1.0`);
    the SPEC example shows `0.2.0`. Bumping `pyproject.toml` is Luke's call.
12. **Backdrop also fills `schema.json`** since it inherits the Drupal
    writer and the overrides were small; WordPress, Wagtail, Pelican and
    Apple Notes return `None` (manifest `site.schema: null`).
13. **`locate()` tells a manifest from a bundle JSON by the absence of a
    `slug` key**, so a bundle literally named `toadshade` still works.

## Open questions for Luke

- Decision 1 (tree root as positional) is the one most likely to surprise
  scripts. Alternative: keep the positional as the content root and put the
  manifest in its parent — rejected because the SPEC puts `toadshade.json`
  above `content/`.
- `content/article/5/` vs `content/article/node-5/` (decision 3).
- Should `examples/trail-guide` move to `examples/content/page/trail-guide/`
  with a hand-written manifest, so the README's `toadshade validate examples`
  is warning-free and the example shows 0.2? Left at 0.1 on purpose: it is
  the test that 0.1 bundles still validate.
- `_site/schema.json` for Wagtail/WordPress/Pelican: the base writer is
  ready; each needs a `schema()` that infers from its own source.

## Current state and blockers

Branch `layout/type-first`, three commits, 291 tests passing, not pushed.
No blockers. Rendering (`index.html`, `README.md`, `$raw` details row) and
`_site/entities/` were out of scope and are untouched.

## How to resume

```bash
cd ~/Sites/GITHUB/toadshade-wt/type-first
.venv/bin/pytest -q                                   # 291 passed
S=/tmp/x && .venv/bin/python -c "import sqlite3;c=sqlite3.connect('$S.db');c.executescript(open('tests/fixtures/drupal10.sql').read());c.commit()"
.venv/bin/drupal-to-toadshade $S --db sqlite:///$S.db --files-dir tests/fixtures/drupal-files
.venv/bin/toadshade validate $S && .venv/bin/toadshade status $S
```

Scratch exports used while working:
`/private/tmp/claude-501/s/156425367498/scratchpad/type-first/{drupal,bd}/`.

## References

- `SPEC.md` §2, §3, §6, §7a, §9 (unchanged on this branch)
- `AMS/DOC/importers.md` — "The tree, the layout, and the manifest"
- `AMS/HANDOFF/handoff-2026-11-07-spec-0.2-draft-claude.md` (the design)
- `AMS/HANDOFF/handoff-2026-11-08-attached-comments-claude.md` (the `attached` shape this builds on)
