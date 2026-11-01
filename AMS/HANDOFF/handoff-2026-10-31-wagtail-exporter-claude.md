# Handoff: `wagtail-to-toadshade`

**Date:** 2026-10-31
**Author:** claude (the "wro" agent of the AA-WEBMASTER Toadshade export effort)
**Branch:** `export/wro`, a worktree at `~/Sites/GITHUB/toadshade-wt/wro`, branched from
`claude/backdrop-and-wordpress-exporters` at d456f4f. Not pushed (Luke pushes).
**State:** 143 tests pass (119 existing + 24 new). The exporter has run against the real
welcomerobotoverlords.com Wagtail database (first five pages): 0 errors, 0 warnings.
**Prior handoffs:** `handoff-2026-09-13-backdrop-wordpress-exporters-claude.md`.
**Docs:** `AMS/DOC/importers.md`, "The fifth one".

## What was built

`src/toadshade/importers/wagtail.py`: `WagtailDatabase` (fetch layer, plain dicts) and
`WagtailToToadshade` (bundle layer), console script `wagtail-to-toadshade`, optional extra
`wagtail = ["psycopg[binary]"]`. Fixture `tests/fixtures/make_wagtail7.py` → `wagtail7.sql` +
`wagtail-media/`; `tests/test_wagtail.py`. README and CHANGELOG entries.

## Decisions

- **Database, not Django.** Reasons in the DOC section; in short, everything but the block
  definitions is readable, and the missing block definitions are themselves the finding.
- **Live content from the model tables**, drafts as a diff in `meta.draft`.
- **Block type names kept** (`paragraph`, `code`...); entry component typed by model minus
  `page`, overridable with `--types`.
- **Reused** `base.AliasPlacement`, `drupal.html_to_markdown`, `drupal._inside`,
  `base.markdown_for`. Did not touch `render.py`.
- **A code block gets `body_html` `<pre><code>`** so the preview keeps whitespace. The format
  itself has no preformatted-text convention (SPEC §5); that is a SPEC question, not fixed here.
- **Image alt rules:** a `cover_alt` column is the cover's alt; an empty one falls back to the
  image's `description`, then `title`, and the fallback is noted in `meta.notes`. An ImageBlock
  with `decorative: true` keeps an empty alt on purpose (the validator warns; that is right).

## Known gaps / follow-ups

- Postgres path untested. Snippets and `wagtail.contrib.settings` not read.
- Family issues reproduced here: rich-text `<h2>`s inside a body collide with the Markdown
  outline's `##`; outline numbers restart per slot.
- `drupal.py` is now a library for four exporters (`html_to_markdown`, `_inside`); moving
  those to a neutral module is overdue.
- Reinstall (`uv pip install -e .`) after pulling, or the new console script is missing.

## Running it on the WRO site

```bash
cd ~/Sites/GITHUB/toadshade-wt/wro
.venv/bin/wagtail-to-toadshade ~/Sites/AA-WEBMASTER/wm_welcome_robot_overlords/wagtail/TOADSHADE/content \
  --db sqlite:////Users/lukemccormick/Sites/AA-WEBMASTER/wm_welcome_robot_overlords/wagtail/db.sqlite3 \
  --media-dir ~/Sites/AA-WEBMASTER/wm_welcome_robot_overlords/wagtail/media \
  --types sectionindexpage=section-index,standardpage=standard-page --stop-after 5
.venv/bin/toadshade validate ~/Sites/AA-WEBMASTER/wm_welcome_robot_overlords/wagtail/TOADSHADE/content
```
