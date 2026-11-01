# Handoff: dreamspeak.com exported with `backdrop-to-toadshade`

**Date:** 2026-10-31
**Author:** claude (the "dreamspeak" agent of the six-site Toadshade export)
**Branch:** `export/dreamspeak`, from d456f4f (`claude/backdrop-and-wordpress-exporters`).
**State:** done. One code commit, 5ccdb57, 126 tests passing. The export itself lives in
the site, not here: `~/Sites/AA-WEBMASTER/wm_dreamspeak.com/TOADSHADE/` (gitignored there),
with step-by-step handoffs in `~/Sites/AA-WEBMASTER/wm_dreamspeak.com/HANDOFF/`.
**Prior handoffs:** `handoff-2026-09-13-backdrop-wordpress-exporters-claude.md` (the exporter
this ran), `handoff-2026-09-12-drupal-exporter-claude.md`.

## What happened

The Backdrop exporter ran against a real site (Backdrop 1.35.2, 86 nodes, 60 terms, 19 users,
153 files, a fielded `gig` vocabulary full of pasted archive.org and Bandcamp players) without
a single failure. The output showed four quality problems, fixed in 5ccdb57 with fixture cases:

- short `text` fields with no format became `text` components, now props;
- a text value that is only an `<iframe>`/`<audio>`/`<video>` player became an empty `text`
  component, now an **`embed`** component (`url`/`media`, `provider`, `caption`, `body_html`,
  `format`), with local media copied as an asset;
- blank text deltas became components (shared builder fix, Drupal too);
- user bundles' meta carried `pass`/`mail`/`init`; now dropped unless
  `--include-account-secrets`; `--active-users-only` skips blocked accounts (both exporters).

Also fixed: child outline numbers now run across all of a parent's slots, in
`base.markdown_for` and `render.py` (the 09-12 "outline numbers repeat across slots" item).

Full export: 152 bundles in 0.7 s, 0 errors, 200 warnings (all missing alt text, a data
problem on the site). Plus a hand-composed `home/` bundle for the front page, which is a
Backdrop Layout and has no entity, and `_site/` sidecars (menus, redirects, users, taxonomy,
comments, blocks, layouts, views, text formats, schema, assets index) built by a script kept
with the export (`TOADSHADE/tools/build_site_sidecars.py`). That script imports `toadshade`
and could become a Backdrop tool in this repo.

## Proposed, not done (shared code; see the site's step 4 and 5 handoffs for detail)

- `embed` as a SPEC §3/§5 convention; move `players()`, `provider()` and `embed()` from
  `backdrop.py` (lines 347-426) into `drupal.py`'s `_BundleBuilder` so Drupal gets it too.
- Reference props as `Label → /alias` link strings (`drupal.py` `_BundleBuilder.field()`,
  the `references.append(page_url(...))` line) so reviewers see names, not bare aliases.
- Renderer: skip a `body_html` that sanitizes to whitespace (every `embed` leaves `<p></p>`).
- Backdrop `date` fields: emit date-only when granularity is day, or append the site offset.
- Document the renderer's reserved prop names (`heading`, `title`, `body`, `body_html`,
  `format`, `*video*`) in SPEC §5.

## Files

| File | Change |
|---|---|
| `src/toadshade/importers/backdrop.py` | `players`, `provider`, `_BackdropBundleBuilder.field/embed`; two CLI flags |
| `src/toadshade/importers/drupal.py` | skip blank text deltas; `SECRET_META`; `include_secrets`, `active_users_only`; two CLI flags |
| `src/toadshade/importers/base.py`, `src/toadshade/render.py` | child numbering across slots |
| `tests/fixtures/make_backdrop1.py` and generated fixtures | `field_embed`, `field_venue`, blocked user, tiny mp3 |
| `tests/test_backdrop.py`, `tests/test_drupal.py`, `tests/test_bundle.py` | 7 new tests, 4 updated |
| `AMS/DOC/importers.md`, `CHANGELOG.md` | the section "Text fields, players and account data" and an entry |
| this file | |
