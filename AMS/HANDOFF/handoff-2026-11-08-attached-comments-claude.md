# Handoff: comments as `attached` entities (Drupal + Backdrop)

Branch `drupal/comments-attached`, worktree `~/Sites/GITHUB/toadshade-wt/comments`,
branched from `integrate/2026-11-01` at 6c5f5c4. Not pushed, not merged;
Luke merges. Date 2026-11-08 (briefed as 2026-11-07).

## Commits

| Hash | What |
|---|---|
| ec6df70 | Format: `attached` key in `BundleDraft`/`to_json`, Markdown "Comments" section, HTML discussion section, validator checks, schema |
| 367bb20 | `drupal-to-toadshade`: `comment` descriptor, `DrupalDatabase.comments_for()`, `_BundleBuilder.attached_comments()`, `attached=True` / `--no-attached`, fixture + 10 tests |
| e8734c5 | Comment outline numbers are `C1`, `C1.1` (they collided with component numbers) |
| 1075aee | `backdrop-to-toadshade`: same, via a `comments_for()` override that synthesizes the host columns |
| e76e954 | Docs: `AMS/DOC/importers.md` "Attached comments", CHANGELOG |
| (this) | Handoff |

Tests: 244 → **256**, all green (`.venv/bin/pytest -q`, 2.7 s).

## The shape, from the sfdug run (real data, test content)

```json
"attached": {
  "comment": [
    {
      "id": 1, "uuid": "…", "bundle": "comment",
      "subject": "Test comment 1 by agent, 2026-11-08",
      "author": {"name": "admin", "uid": "/user/1"},
      "created": "2026-11-08T15:40:01+00:00", "changed": "2026-11-08T15:40:01+00:00",
      "status": 1, "langcode": "en",
      "thread": "01/", "parent": null, "order": 1, "field_name": "comment",
      "fields": {
        "comment_body": {
          "value": "Test comment 1 by agent, 2026-11-08. *Fake* content for the Toadshade export check.",
          "format": "canvas_html_block",
          "body_html": "<p>Test comment 1 by agent, 2026-11-08. <em>Fake</em> content for the Toadshade export check.</p>"
        }
      }
    },
    {
      "id": 2, "subject": "Test reply 2 by agent, 2026-11-08",
      "author": {"name": "Agent Visitor", "mail": "agent-test@example.invalid", "hostname": "203.0.113.1"},
      "thread": "01.00/", "parent": 1, "order": 1, "status": 1, "…": "…"
    },
    {"id": 3, "thread": "02/", "parent": null, "order": 2, "status": 1, "…": "…"},
    {"id": 4, "thread": "03/", "parent": null, "order": 3, "status": 0, "…": "…"}
  ]
}
```

Decisions baked into the shape (the SPEC agent should align or push back):

- **`fields.<text field>` is `{value, format, body_html}` where `value` is
  Markdown** (what a component's `body` holds) and `body_html` is the HTML
  after the text format's filters. Luke's brief named the three keys; the
  Markdown/HTML split is my reading. Renaming `value` → `body` would make it
  identical to the text component's props.
- `author.uid` is the account's URL (the same convention as `meta.uid`), not
  a number. `mail`, `homepage`, `hostname` kept per Luke's decision; absent
  keys are omitted, never null.
- `order` counts siblings per (`field_name`, `parent`). `thread` is Drupal's
  vancode verbatim (Backdrop's too). The list is also written in thread
  order, but nothing reads array position.
- Keys with `None` values are dropped except `parent` (always present) and
  `order`. Backdrop comments therefore have no `uuid` key at all.
- Other comment base columns that are not identity/bookkeeping would land
  in `fields` verbatim (none exist in core; a contrib column would).
- Only `attached.comment` is rendered. Any other `attached.<type>` passes
  validation (`id` required per item) and is ignored by the Markdown and
  HTML layers.

## Files and functions

- `src/toadshade/importers/base.py`: `BundleDraft.attached`, `to_json()`,
  `markdown_for()` → `markdown_for_comments()`, plus `comment_tree()` and
  `comment_body()` (shared with the renderer).
- `src/toadshade/render.py`: `render_comments()`, `render_comment()`, CSS
  for `.comments/.thread/.comment`, footer count.
- `src/toadshade/validate.py`: `_check_attached()`.
- `schema/bundle.schema.json`: `attached`, `$defs.attachedEntity`.
- `src/toadshade/importers/drupal.py`: `ENTITY_TYPES["comment"]` (`path`
  None, so `--entity-types comment` is still refused), `DrupalDatabase.
  comments_for()` (one query, cached by host, sorted by `thread.rstrip("/")`),
  `_BundleBuilder.COMMENT_COLUMNS / attached_comments() / attached_comment()
  / attached_fields() / flatten()`, `DrupalToToadshade(attached=True)`,
  `fetch()` attaches, `to_bundle()` converts and counts
  (`exporter.attached_count`), `drupal_markdown()` passes `attached`,
  `main()` `--no-attached` and the summary line.
- `src/toadshade/importers/backdrop.py`: `ENTITY_TYPES["comment"]`,
  `BackdropDatabase.comments_for()`, `main()` flag + summary.
- Fixtures: `tests/fixtures/make_drupal10.py` (+ `drupal10.sql`),
  `make_backdrop1.py` (+ `backdrop1.sql`, two new config JSON files).
- Tests: `tests/test_drupal.py` (8 new), `tests/test_bundle.py` (2),
  `tests/test_backdrop.py` (2).

## sfdug local changes (project `sfdug-df-simplified`, `~/Sites/SFDUG/sfdug_df_simplified`)

All in the local DDEV copy only; nothing in `wm_sfdug/`, nothing remote.

1. `ddev snapshot --name before-comments-20261108` — taken **before** anything.
2. `ddev drush en comment -y` (Comment was disabled).
3. Via `drush php:eval`: `FieldStorageConfig` `node.comment` (type `comment`,
   `comment_type: comment`) and `FieldConfig` `node.session.comment`
   ("Comments", default open). No form/view display entries were added.
4. Via `drush php:eval`: `CommentType` `comment` ("Default comments", target
   node; Drupal CMS only had `crm_contact`) and its `comment_body` field
   (`comment.manager->addBodyField`).
5. Four comments on **nid 88** ("SFDUG - Mar 10 - Tighten up your Drupal
   code using PHPStan"), format `canvas_html_block`: cid 1 (admin), cid 2
   (anonymous "Agent Visitor", reply to 1), cid 3 (admin), cid 4 (anonymous
   "Agent Unpublished", status 0). All subjects/bodies say "Test … by agent,
   2026-11-08".

**Undo, one step:** `cd ~/Sites/SFDUG/sfdug_df_simplified && ddev snapshot restore before-comments-20261108`.
Piecemeal alternative: delete the four comments
(`drush php:eval '\Drupal::entityTypeManager()->getStorage("comment")->delete(\Drupal\comment\Entity\Comment::loadMultiple([1,2,3,4]));'`),
delete `field.field.node.session.comment`, `field.storage.node.comment`,
`field.field.comment.comment.comment_body`, `field.storage.comment.comment_body`,
`comment.type.comment` (`drush cdel …`), then `drush pm:uninstall comment`.
Note `wm_sfdug/config/sync` is untouched; a `drush cex` in that copy would
now show these as new config — don't export from it.

Result: `drupal-to-toadshade sfdug-sample --db mysql://db:db@127.0.0.1:55048/db
--files-dir …/web/sites/default/files --sections session=meetings,person=people
--entity-types node --bundles session --stop-after 2` → 2 bundles, **4 attached
comments** on `meetings/sfdug-mar-10-tighten-your-drupal-code-using-phpstan/`,
`toadshade validate` 0 errors 0 warnings, preview opened and reads as a
discussion under the meeting. Output at
`/private/tmp/claude-501/-Users-lukemccormick-Sites-AA-WEBMASTER/edd5beab-5895-4aaa-80be-8f8a4d077ff6/scratchpad/comments/sfdug-sample/`.
`meta.comment` is absent on nid 88 because existing nodes get no
`node__comment` row when a field is added (expected: "no row, no entry").
The MySQL port was 55048 this session; it changes on restart.

## Backdrop

Cheap, so done. `BackdropDatabase.comments_for()` reads `comment` joined to
`node` for the type, sets `comment_type = comment_node_{type}`,
`entity_type = "node"`, `entity_id = nid`, `field_name = "comment"`,
`uuid = None`, and hands rows to the shared `record()`; `comment_body` comes
from `field_data_comment_body` through the existing Backdrop
`field_definitions()`. Dreamspeak (`wm-dreamspeak.com`, port 55031 this
session, config `files/config_2/active`): 86 bundles, **14 comments on 3
nodes** — node 49 (photos, 1 published by luke), node 68 (post, 1 published,
anonymous), node 69 (post, 12 unpublished "test" spam). 0 errors; the 153
warnings are the site's pre-existing missing alt text. Output at
`…/scratchpad/comments/dreamspeak-sample/`. Nothing in the dreamspeak repo
was touched.

## Open questions

- `value` vs `body` for the text triple (above). Also whether `attached`
  records should carry an explicit `type: "comment"` per item, or whether the
  key is enough (the brief said key; I followed it).
- PII: `mail`/`hostname` kept per Luke; the WordPress and Wagtail exporters
  will need the same rule when they grow comments. Still Luke's format-level
  call (see the PII memory note).
- `--entity-types comment` is still refused (comments are never pages). If
  the generic entity-discovery refactor lands, `comments_for()` becomes one
  case of "child entities by host".
- A comment with an entity-reference, paragraph or image field: handled by
  `attached_fields()` → `flatten()` (asset refs are copied into `assets/`),
  but only the text path has a fixture. Worth a case when a real site has one.
- `toadshade-to-*` destinations (default-content, WXR, Wagtail) ignore
  `attached` today. WXR has a natural home (`wp:comment`); Wagtail has no core
  comments and should report them as unplaced.
- The Markdown comment meta line (`*comment: \`1\` · by … *`) is a new
  convention not in SPEC §4; the SPEC agent should write it down or change it.
