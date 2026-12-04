import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from toadshade import Bundle, find_bundles, render_html, validate_bundle  # noqa: E402

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "trail-guide"


def test_example_loads():
    bundle = Bundle.load(EXAMPLE)
    assert bundle.slug == "trail-guide"
    assert bundle.data["alias"] == "/visit/trail-guide"


def test_walk_visits_nested_components_in_order():
    bundle = Bundle.load(EXAMPLE)
    numbers = [number for _c, number, _d in bundle.walk()]
    assert numbers[:3] == ["1", "2", "2.1"]
    assert "2.1.3" in numbers
    ids = [c["id"] for c, _n, _d in bundle.walk()]
    assert ids == sorted(set(ids), key=ids.index), "ids must be unique"
    assert "s2a3" in ids


def test_assets_are_discovered_and_exist():
    bundle = Bundle.load(EXAMPLE)
    found = [ref["$asset"] for _c, _p, ref in bundle.assets()]
    assert "assets/trailhead.jpg" in found
    for path in found:
        assert (EXAMPLE / path).exists()


def test_example_validates_without_errors():
    report = validate_bundle(Bundle.load(EXAMPLE))
    assert report.ok, report.errors


def test_markdown_ids_match_json_ids():
    bundle = Bundle.load(EXAMPLE)
    md_ids = set(bundle.markdown_ids())
    json_ids = {c["id"] for c, _n, _d in bundle.walk()}
    assert md_ids == json_ids


def test_render_numbers_children_across_slots():
    # Two slots on one component: the second slot's child is 1.3, not 1.1 again.
    html = render_html({
        "toadshade": "0.1", "slug": "x", "title": "X", "alias": "/x",
        "components": [{
            "id": "s1", "type": "page", "props": {},
            "slots": {
                "body": [{"id": "s2", "type": "text", "props": {"body": "a"}},
                         {"id": "s3", "type": "text", "props": {"body": "b"}}],
                "images": [{"id": "s4", "type": "image", "props": {}}],
            },
        }],
    })
    assert 'class="num">1.1</span>' in html and 'class="num">1.3</span>' in html
    assert html.count('class="num">1.1</span>') == 1


def test_find_bundles_on_a_single_bundle_dir():
    assert [b.slug for b in find_bundles(EXAMPLE)] == ["trail-guide"]


def test_find_bundles_walks_a_content_root(tmp_path):
    for slug, alias in [("home", "/"), ("about", "/about")]:
        d = tmp_path / "content" / slug
        d.mkdir(parents=True)
        (d / f"{slug}.json").write_text(json.dumps({
            "toadshade": "0.1", "slug": slug, "title": slug.title(),
            "alias": alias, "components": [],
        }))
    assert sorted(b.slug for b in find_bundles(tmp_path)) == ["about", "home"]


# -- validation failures ----------------------------------------------------


def _bundle(tmp_path, data, slug="page"):
    d = tmp_path / slug
    (d / "assets").mkdir(parents=True)
    (d / f"{slug}.json").write_text(json.dumps(data))
    return Bundle.load(d)


BASE = {"toadshade": "0.1", "slug": "page", "title": "Page", "alias": "/page",
        "components": []}


def test_duplicate_ids_are_an_error(tmp_path):
    data = dict(BASE, components=[
        {"id": "a", "type": "x"},
        {"id": "a", "type": "y"},
    ])
    report = validate_bundle(_bundle(tmp_path, data))
    assert any("duplicate id" in e for e in report.errors)


def test_missing_asset_is_an_error(tmp_path):
    data = dict(BASE, components=[
        {"id": "a", "type": "x",
         "props": {"img": {"$asset": "assets/nope.jpg", "alt": "x"}}},
    ])
    report = validate_bundle(_bundle(tmp_path, data))
    assert any("does not exist" in e for e in report.errors)


def test_asset_escaping_the_bundle_is_an_error(tmp_path):
    data = dict(BASE, components=[
        {"id": "a", "type": "x",
         "props": {"img": {"$asset": "../secrets.jpg", "alt": "x"}}},
    ])
    report = validate_bundle(_bundle(tmp_path, data))
    assert any("assets/" in e for e in report.errors)


def test_bad_alias_is_an_error(tmp_path):
    report = validate_bundle(_bundle(tmp_path, dict(BASE, alias="page")))
    assert any("must start with /" in e for e in report.errors)


def test_slug_mismatch_is_an_error(tmp_path):
    report = validate_bundle(_bundle(tmp_path, dict(BASE, slug="other")))
    assert any("directory" in e for e in report.errors)


def test_missing_alt_is_a_warning_not_an_error(tmp_path):
    d = tmp_path / "page"
    (d / "assets").mkdir(parents=True)
    (d / "assets" / "a.jpg").write_bytes(b"\xff\xd8\xff")
    data = dict(BASE, components=[
        {"id": "a", "type": "x", "props": {"img": {"$asset": "assets/a.jpg"}}},
    ])
    (d / "page.json").write_text(json.dumps(data))
    report = validate_bundle(Bundle.load(d))
    assert report.ok
    assert any("alt text" in w for w in report.warnings)


# -- rendering --------------------------------------------------------------


def test_render_is_self_contained_and_shows_content():
    html = render_html(Bundle.load(EXAMPLE).data)
    assert html.startswith("<!doctype html>")
    assert "Trail Guide" in html
    assert "Blue Loop" in html                    # nested two slots deep
    assert 'src="assets/trailhead.jpg"' in html   # relative, so file:// works
    assert "trail-checklist.txt" in html          # non-image asset as a link
    assert "<style>" in html
    assert "http://" not in html and "https://" not in html.split("<style>")[1]


def test_render_escapes_html_in_content(tmp_path):
    data = dict(BASE, components=[
        {"id": "a", "type": "x", "props": {"heading": "<script>alert(1)</script>"}},
    ])
    html = render_html(data)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_render_writes_the_file(tmp_path):
    import shutil
    from toadshade import render_bundle

    target = tmp_path / "trail-guide"
    shutil.copytree(EXAMPLE, target)
    out = render_bundle(target)
    assert out.name == "trail-guide.html"
    assert out.read_text().lstrip().startswith("<!doctype html>")


def test_schema_check_skips_on_old_jsonschema(monkeypatch, tmp_path):
    """A pre-4.0 jsonschema must skip the schema check, not crash or lie."""
    import types

    fake = types.ModuleType("jsonschema")
    fake.__version__ = "2.6.0"
    fake.Draft3Validator = object  # what an ancient install actually exposes
    monkeypatch.setitem(sys.modules, "jsonschema", fake)

    report = validate_bundle(_bundle(tmp_path, BASE))
    assert report.ok
    assert any("too old" in s for s in report.skipped)


def test_schema_check_skips_when_jsonschema_absent(monkeypatch, tmp_path):
    import builtins

    real_import = builtins.__import__

    def no_jsonschema(name, *args, **kwargs):
        if name == "jsonschema":
            raise ImportError("no jsonschema")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_jsonschema)
    report = validate_bundle(_bundle(tmp_path, BASE))
    assert report.ok
    assert any("pip install" in s for s in report.skipped)


def test_render_shows_scalar_lists_as_lists_not_json(tmp_path):
    data = dict(BASE, components=[
        {"id": "a", "type": "note-list", "props": {"items": ["one", "two"]}},
    ])
    html = render_html(data)
    assert "<li>one</li>" in html and "<li>two</li>" in html
    assert '["one", "two"]' not in html, "a reviewer should not have to read JSON"


def test_render_gives_checklists_checkboxes(tmp_path):
    data = dict(BASE, components=[
        {"id": "a", "type": "checklist", "props": {"items": ["water"]}},
    ])
    assert 'class="box"' in render_html(data)


def test_render_sanitizes_body_html():
    data = dict(BASE, components=[{"id": "a", "type": "text", "props": {
        "body": "fallback text", "format": "full_html",
        "body_html": (
            '<p class="x" onclick="bad()">Hi <a href="javascript:alert(1)">no</a> '
            '<a href="/ok" target="_blank">ok</a></p><script>bad()</script>'
            '<form><input name="e"><button>Go</button></form>'
            '<img src="https://tracker.example/x.png"><img src="assets/a.png" alt="A">'
        ),
    }}])
    body = render_html(data).split("<main>")[1]  # the page chrome has its own <input>
    assert "<p>Hi" in body and 'href="/ok"' in body and 'src="assets/a.png"' in body
    for gone in ("bad()", "javascript:", "<form", "<input", "tracker.example",
                 "onclick", "target=", "fallback text", "full_html"):
        assert gone not in body, gone


def test_render_hides_structure_behind_a_css_switch():
    html = render_html(Bundle.load(EXAMPLE).data)
    assert 'id="structure"' in html and '<label for="structure">' in html
    assert 'class="meta"' in html, "numbers, types and ids are still there to point at"
    assert "<script" not in html


def test_render_formats_dates_and_ranges():
    data = dict(BASE, components=[{"id": "a", "type": "x", "props": {
        "when": {"value": "2026-02-20T02:00:00+00:00", "end_value": "2026-02-20T03:00:00+00:00"},
        "posted": "2026-03-14",
    }}])
    html = render_html(data)
    assert "Feb 20, 2026, 2:00 AM – 3:00 AM UTC" in html
    assert "Mar 14, 2026" in html


def test_markdown_layer_escapes_alt_and_links_documents():
    from toadshade.importers import BundleDraft, markdown_for

    draft = BundleDraft(slug="p", title="P", alias="/p", components=[{
        "id": "a", "type": "x", "props": {
            "photo": {"$asset": "assets/a.jpg", "alt": 'Title card for "Agile" & more'},
            "file": {"$asset": "assets/list.txt", "title": "What to bring"},
        },
    }])
    text = markdown_for(draft)
    assert '<img src="assets/a.jpg" alt="Title card for &quot;Agile&quot; &amp; more" width="180">' in text
    assert "**file:** [What to bring](assets/list.txt)" in text
    assert "<img src=\"assets/list.txt\"" not in text, "no <img> for a text file"


def test_render_does_not_repeat_the_page_title():
    data = dict(BASE, components=[{"id": "a", "type": "x", "props": {"title": "Page"}, "slots": {
        "photo": [{"id": "b", "type": "media", "props": {"title": "Page"}}],
    }}])
    assert render_html(data).count(">Page</h") == 1, "not at the top, not in a slot"


# -- attached entities ------------------------------------------------------


def _comments_bundle(tmp_path, comments):
    return _bundle(tmp_path, {
        "toadshade": "0.1", "slug": "page", "title": "Page", "alias": "/page",
        "components": [{"id": "s1", "type": "text", "props": {"body": "Hello"}}],
        "attached": {"comment": comments},
    })


def test_attached_comments_validate_and_a_missing_parent_warns(tmp_path):
    good = _comments_bundle(tmp_path, [
        {"id": 1, "subject": "A", "parent": None, "order": 1,
         "fields": {"comment_body": {"value": "a", "format": None, "body_html": "<p>a</p>"}}},
        {"id": 2, "subject": "B", "parent": 1, "order": 1, "fields": {}},
    ])
    report = validate_bundle(good)
    assert report.ok, report.errors
    assert not [w for w in report.warnings if "parent" in w]

    orphan = _comments_bundle(tmp_path / "orphan", [
        {"id": 1, "parent": None, "order": 1},
        {"id": 2, "parent": 99, "order": 1},
    ])
    report = validate_bundle(orphan)
    assert report.ok
    assert any("attached.comment 2: parent 99 is not among its siblings" in w for w in report.warnings)

    duplicate = _comments_bundle(tmp_path / "dup", [{"id": 1}, {"id": 1}])
    assert any("duplicate id 1" in e for e in validate_bundle(duplicate).errors)

    not_a_list = _bundle(tmp_path / "list", {
        "toadshade": "0.1", "slug": "page", "title": "Page", "alias": "/page",
        "components": [], "attached": {"comment": {"id": 1}},
    })
    assert any("must be a list" in e for e in validate_bundle(not_a_list).errors)


def test_render_threads_attached_comments(tmp_path):
    html = render_html({
        "slug": "page", "title": "Page", "alias": "/page", "components": [],
        "attached": {"comment": [
            # Listed out of thread order on purpose: named fields decide.
            {"id": 3, "subject": "Second", "parent": None, "order": 2, "status": 1,
             "author": {"name": "Bea"}, "created": "2026-03-14T10:00:00+00:00",
             "fields": {"comment_body": {"value": "two", "format": None, "body_html": "<p>two</p>"}}},
            {"id": 2, "subject": "Reply", "parent": 1, "order": 1, "status": 0,
             "author": {"name": "Cal"}, "fields": {"comment_body": {"value": "r <b>x</b>", "format": None,
                                                                     "body_html": "<p>r <script>bad()</script><b>x</b></p>"}}},
            {"id": 1, "subject": "First", "parent": None, "order": 1, "status": 1,
             "author": {"name": "Ann"}, "fields": {"comment_body": {"value": "one\n\ntwo", "format": None, "body_html": ""}}},
        ]},
    })
    section = html[html.index('<section class="comments">'):]
    assert section.index('id="comment-1"') < section.index('id="comment-2"') < section.index('id="comment-3"')
    assert '<span class="num">C1.1</span>' in section
    assert "<p>one</p><p>two</p>" in section, "a body with no body_html falls back to paragraphs"
    assert "bad()" not in section and "<b>x</b>" in section
    assert 'class="comment unpublished" id="comment-2"' in section
    assert "Mar 14, 2026" in section
