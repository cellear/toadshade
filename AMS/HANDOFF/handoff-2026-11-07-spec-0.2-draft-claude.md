# Handoff: SPEC 0.2 draft

Date: 2026-11-07 (finished 2026-11-08) · Author: claude · Branch: `spec/0.2-draft`
(worktree `~/Sites/GITHUB/toadshade-wt/spec-0.2`, branched from `integrate/2026-11-01`
at 6c5f5c4). Nothing pushed; no other worktree touched; no code changed.

## What was attempted and the outcome

Turn `SPEC.md` 0.1 into a 0.2 draft that implements the decisions Luke made after the
October 2026 exports (type-first layout, alias authority, `parent`/`order`, manifest plus
derived index, `attached`, `_site/`, raw passthrough, vocabulary "both", `embed`,
`schema.json`), without rewriting what still holds. Done, in one commit (`53b4c03`) covering
`SPEC.md`, `README.md` and `CHANGELOG.md`, plus this handoff.

Inputs read: the worktree's `SPEC.md`, `README.md`, `CHANGELOG.md`, `AMS/AGENT.md`,
`AMS/DOC/importers.md`, `AMS/DOC/destinations.md`, `schema/bundle.schema.json`,
`examples/trail-guide/`; `backdrop.py` `embed()`; Luke's generic-entities notes
(`AA-WEBMASTER/DOC/2026-11-07-toadshade-generic-entities-notes.md`); the export summary
§3, §5, §6 and the format-samples summary §3; the dreamspeak step-5 handoff for the
`embed` shape; the sfdug hand-built `_site/schema.json`; the dreamspeak and
newviewmarketing `comments.json` sidecars; and, late, the finished `drupal/comments-attached`
branch (head 9423a29): `attached_comment()` in `drupal.py`, `markdown_for_comments` and
`render_comments`, its `importers.md` section and tests.

## What changed, section by section (`SPEC.md`)

- **Header and intro.** "Version 0.2 draft, 2026-11-07". The tree drawing now shows the
  tree root (`toadshade.json`, `index.json`, `index.html`, `README.md`, `content/<type>/`,
  `_site/`). The "no database, no manifest, no central index" line became "no database, no
  hand-maintained index, no export step; the tree is definitive, the index derived and
  checked".
- **§1 Design rules.** "The filesystem carries the sitemap" became "The alias is the
  identity; the directory is advice". Two new rules: "Nothing lives only in the index" and
  "Nothing is dropped silently" (with the six-sites evidence line). Rule one now covers
  attached entities. The double-click rule extends to `index.html`.
- **§2 Bundle directory.** New subsection "Where bundles sit: two layouts": type-first
  default with the folder name equal to the bundle's `type`; `--layout url` as 0.1 did,
  parent-moves-down convention named; the 0.1 example without a type folder stays valid.
- **§3 Machine layer.** Example updated to 0.2 with `type`, `parent`, `order`, `attached`.
  Top-level table gains `type` (required for 0.2), `parent` (the parent page's alias),
  `order`, `attached`. New subsections: *Vocabulary* ("both", with the exporters' actual
  names; `listing` as a candidate); *The `embed` component* (shape from `backdrop.py` and
  the dreamspeak handoff, plus the players-only rule); *References* (`Label → /alias`
  strings in props; `{"target": {...}}` objects in records); *Raw passthrough* (`$raw`
  with `type` and `values`, listed in the gaps table); *Attached entities* (see below).
- **§4 Human layer.** Header line carries `type:` and `parent:`. Children numbered
  straight through slots. New rule: body headings sit one level below the component
  heading (fix 1 from the export summary). New subsection *Attached entities in the
  Markdown layer*: `## Comments`, `### C1.`, `#### C1.1.`, meta line `*comment: ...*`.
- **§5 Preview.** "Shows all content, not the public view." Rendering table gains `embed`,
  `$raw`, `Label → /url`. New subsections *Attached entities in the preview* (Comments (N),
  threaded, unpublished badged, email/hostname hidden) and *The tree's own page:
  `index.html`* (provenance, sitemap from aliases and parents, by-type, `_site/` contents,
  gaps table; `README.md` the same as Markdown).
- **§6 Validation.** Checks 8–12: duplicate alias (error), directory vs alias (warning,
  layout from the manifest), unresolved `parent` (warning), attached records (error on
  non-list, missing or duplicate `id`; warning on a `parent` naming no sibling), `$raw`
  shape (error). The 200-alt-texts evidence line. New subsection *Index drift:
  `toadshade status`* (added/removed/moved/retitled/re-parented/re-ordered/changed; exit 1
  on drift; writes nothing).
- **§7 Importers and exporters.** Exporters also write the manifest and `_site/`;
  importers may read `schema.json` first and `attached`; Wagtail-has-no-comments example.
- **§7a The tree (new).** Tree root definition; `toadshade.json` with a full example and
  key table and the list of gap kinds; `index.json` with example, the content-hash
  definition, sorted by alias; `_site/entities/<type>/<bundle>.json` with the record shape
  table (type, bundle, id, uuid, langcode, label, status, created/changed, owner reference,
  fields with type and values, references as target objects, `host` for unattached
  attached-types, `parent`/`order` for threaded types); the October sidecars as first
  instances that may remain as conveniences; `_site/schema.json` with an example modelled
  on sfdug's hand-built one.
- **§8 Prior art.** One sentence on Default Content and JSON:API as entity-record prior
  art; one on what 0.2 adds (self-description and accounting for gaps).
- **§9 Roadmap.** 0.1 items kept. New: implement 0.2 (list of what); one record shape or
  two; discover Drupal entity types from `key_value`; personal-data flag; `meta` subset;
  dates; `listing`; smaller items (`decorative`, `$url`, slug cap, `assets-index.json`).

`README.md`: the "No database. No manifest." paragraph replaced per decision (e); Status
updated to say SPEC is a 0.2 draft ahead of the code. `CHANGELOG.md`: an "Unreleased —
0.2 draft (SPEC only)" entry at the top.

## Alignment with `drupal/comments-attached`

I first wrote `attached` in the generic record shape from Luke's notes (decision k). The
coordinator then said the finished code's shape wins for 0.2, so §3 now shows the real
exported record: `id`, `uuid`, `bundle`, `subject`, `author` {`name`, `uid` as a path,
`mail`/`homepage`/`hostname` when present}, `created`, `changed`, `status`, `langcode`,
`thread`, `parent`, `order` (1-based among siblings), `field_name`, `fields` with text as
`{value, format, body_html}`. §4/§5/§6 match the code (`C1` numbering, `Comments (N)`,
warning not error for a missing parent, `--no-attached`, schema requires only `id`).

The consequence, stated in §3 under "Two shapes, for now" and in §9: attached comments and
`_site/entities/` records are now two shapes. Differences: `subject` vs `label`; `author`
object vs `owner` reference plus typed `fields`; `thread`/`field_name` top-level vs in
`fields`; no `type` key on a comment; text as a Markdown/format/HTML triple vs stored
columns under a field type. Nothing in the SPEC claims they are the same.

## Draft decisions I made (marked "(draft decision)" in the text)

1. `parent` is the parent page's **alias**, not a uuid or id (§3).
2. Body headings are **demoted** below the component heading rather than the outline
   renumbered (§4).
3. Preview **hides** commenter email/hostname while the JSON keeps them (§5).
4. The **tree root** is the folder the exports called `TOADSHADE/`; tools accept a tree
   root or a bare bundle directory (§7a).
5. `index.json` includes `parent` and `order` as copies, beyond the minimal list, so
   `index.html` can draw the sitemap (§7a).
6. Entity records carry a `label` in addition to the agreed keys (§7a).

Unmarked but chosen by me: `$raw` as the passthrough wrapper name; the content hash
covers `{slug}.json`, `{slug}.md` and `assets/` with relative paths, excluding the preview;
`index.json` sorted by alias; `toadshade status` exits 1 on drift and writes nothing;
`_site/entities/` file shape `{type, bundle, count, records}`; gap-kind words
(`field-type-passthrough`, `entity-type-skipped`, `not-exported`, `unresolved-asset`,
`sanitized`, `embed-raw`); a new §7a rather than renumbering §8/§9, because handoffs and
the README cite §7 and §9 by number.

## Open questions for Luke

1. **One record shape or two** (§9). Grow comments toward the record shape, pull records
   toward the flatter triple, or keep both with a mapping? This should be settled before a
   second attached type or the first `_site/entities/` writer.
2. **`type` required for 0.2 bundles** (§3). It breaks nothing (0.1 bundles stay valid) but
   every exporter must emit it. Agree, or make it optional with `page` as the default?
3. **Tree root vs content root** (§7a). Is "hand the tools `TOADSHADE/`" the right call, or
   should `toadshade.json` sit inside `content/`?
4. **Content hash scope**: include assets (slower, catches replaced images) or JSON only?
5. **§7a as a section number.** Fine as a patch; renumber at 0.2 final?
6. Not changed, noticed: `README.md` still links `docs/importers.md` and `docs/prior-art.md`
   (lines 136 and 240); the files are under `AMS/DOC/`. SPEC §7 and §8 now say `AMS/DOC/`.

## Current state and blockers

- `spec/0.2-draft`: `53b4c03` (SPEC, README, CHANGELOG) plus this handoff's commit. Not
  pushed; Luke merges.
- Expected merge touchpoints with `drupal/comments-attached`: `CHANGELOG.md` (that branch
  adds a bullet inside the 0.1.0 entry; mine adds a new section above it; should merge
  clean) and nothing else (that branch does not touch `SPEC.md` or the README paragraph).
- `schema/bundle.schema.json` is not updated for `type`, `parent`, `order`, `$raw`: code
  task, listed in the CHANGELOG entry and §9.
- No `AMS/DOC/entities.md` was created; the SPEC holds everything (about 1,160 lines).

## Files created or modified

- `SPEC.md` (edited in place, 0.1 → 0.2 draft)
- `README.md` (two paragraphs)
- `CHANGELOG.md` (new top entry)
- `AMS/HANDOFF/handoff-2026-11-07-spec-0.2-draft-claude.md` (this file)

## References

- `AMS/DOC/importers.md` ("Attached comments (added 2026-11-08)" on the comments branch)
- `AMS/DOC/destinations.md`
- `AMS/HANDOFF/handoff-2026-10-31-dreamspeak-export-claude.md` (the `embed` proposal)
- `~/Sites/AA-WEBMASTER/DOC/2026-11-07-toadshade-generic-entities-notes.md`
- `~/Sites/AA-WEBMASTER/DOC/2026-10-31-toadshade-export-summary.md` §3, §5, §6
- `~/Sites/AA-WEBMASTER/DOC/2026-11-01-format-samples-summary.md` §3
