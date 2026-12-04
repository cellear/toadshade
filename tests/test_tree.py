"""The tree above the bundles (SPEC 0.2 §2, §3, §6, §7a): the type-first
layout, the `type`/`parent`/`order` keys, the manifest, the derived index,
`toadshade index` / `status`, the tree-level validator checks, and the
Drupal exporter's `_site/schema.json`."""

import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from toadshade import Bundle, find_bundles  # noqa: E402
from toadshade.cli import main as toadshade  # noqa: E402
from toadshade.importers.base import (  # noqa: E402
    AliasPlacement, BundleDraft, Exporter, TypePlacement, command_line, redact_url, type_slug,
)
from toadshade.importers.drupal import DrupalToToadshade, _BundleBuilder  # noqa: E402
from toadshade.importers.pelican import PelicanToToadshade  # noqa: E402
from toadshade.importers.wagtail import WagtailToToadshade  # noqa: E402
from toadshade.importers.wordpress import WordPressToToadshade  # noqa: E402
from toadshade.tree import build_index, content_hash, diff_index, locate, read_index  # noqa: E402
from toadshade.validate import validate_bundle, validate_tree  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "trail-guide"


@pytest.fixture
def connection():
    conn = sqlite3.connect(":memory:")
    conn.executescript((FIXTURES / "drupal10.sql").read_text(encoding="utf-8"))
    yield conn
    conn.close()


@pytest.fixture
def tree(tmp_path, connection):
    """A type-first Drupal export: the tree root."""
    root = tmp_path / "TOADSHADE"
    exporter = DrupalToToadshade(connection, root, files_dir=FIXTURES / "drupal-files")
    exporter.command = "drupal-to-toadshade TOADSHADE --db sqlite:///x.db"
    list(exporter.export(render=False))
    return root


def relative_paths(root) -> dict:
    content = root / "content"
    return {b.path.relative_to(content).as_posix(): b.data for b in find_bundles(content)}


# -- placement -----------------------------------------------------------------


def test_type_placement_files_by_type_then_last_alias_segment():
    place = TypePlacement()
    assert place.place("/meetings/badcamp-2026", type="meeting") == ("meeting", "badcamp-2026")
    assert place.place("/", type="page") == ("page", "home")
    assert place.place("/node/5", type="article") == ("article", "5")
    # Same tail in one type folder collides; in another it does not.
    assert place.place("/2025/report", type="post") == ("post", "report")
    assert place.place("/2026/report", type="post") == ("post", "report-2")
    assert place.place("/docs/report", type="page") == ("page", "report")
    # Falls back to the bundle name, then "page"; keeps underscores.
    assert place.place("/x", bundle="taxonomy_term-tags") == ("taxonomy_term-tags", "x")
    assert place.place("/y")[0] == "page"


def test_alias_placement_accepts_the_shared_call_shape():
    place = AliasPlacement(["/about/team"], {"person": "people"})
    assert place.place("/about", "node", "page", type="page") == ("about", "about")
    assert place.place("/jo", "node", "person", type="person") == ("people", "jo")


def test_type_slug_keeps_underscores_and_lowercases():
    assert type_slug("taxonomy_term-tags") == "taxonomy_term-tags"
    assert type_slug("Remote Video") == "remote-video"
    assert type_slug("") == "page"


def test_exporter_rejects_unknown_layout(tmp_path):
    with pytest.raises(ValueError):
        Exporter(None, tmp_path, layout="sideways")
    # The 0.1 keyword still works and now names the tree root.
    assert Exporter(None, content_root=tmp_path).content_root == tmp_path / "content"


# -- bundle keys ---------------------------------------------------------------


def test_bundle_json_carries_type_parent_order_in_spec_order():
    draft = BundleDraft(slug="x", title="X", alias="/a/x", type="page", parent="/a", order=2,
                        meta={"source": "t"})
    data = draft.to_json()
    assert list(data) == ["toadshade", "slug", "type", "title", "alias", "parent", "order", "meta", "components"]
    assert data["toadshade"] == "0.2" and data["parent"] == "/a" and data["order"] == 2
    bare = BundleDraft(slug="y", title="Y", alias="/y").to_json()
    assert bare["type"] == "page" and "parent" not in bare and "order" not in bare


def test_drupal_tree_is_type_first_by_default(tree):
    placed = relative_paths(tree)
    assert set(placed) == {
        "page/home", "page/about", "page/team", "page/privacy-policy",
        "article/spring-bloom-report", "article/spring-bloom-report-2", "article/5",
        "taxonomy_term-tags/ferns", "taxonomy_term-tags/wildflowers", "taxonomy_term-tags/3",
        "user/1", "user/ranger-jo",
    }
    for path, data in placed.items():
        assert data["toadshade"] == "0.2"
        assert path.split("/")[0] == data["type"]
    assert placed["page/team"]["alias"] == "/about/team", "the alias stays the real URL"
    assert "parent" not in placed["page/team"], "Drupal nodes have no hierarchy"


def test_term_parent_is_an_alias_and_order_is_the_weight(tree):
    placed = relative_paths(tree)
    trillium = placed["taxonomy_term-tags/3"]
    assert trillium["parent"] == "/tags/wildflowers" and trillium["order"] == 3
    assert "parent" not in placed["taxonomy_term-tags/ferns"] and placed["taxonomy_term-tags/ferns"]["order"] == 1


def test_wordpress_types_parent_and_menu_order(tmp_path):
    root = tmp_path / "wp"
    list(WordPressToToadshade(FIXTURES / "wordpress.wxr.xml", root, uploads_dir=FIXTURES / "wordpress-uploads")
         .export(render=False))
    placed = relative_paths(root)
    assert {"page/about", "page/team", "page/privacy-policy", "post/spring-bloom-report", "post/fern-walk",
            "post/22", "trail/creek-loop"} == set(placed)
    assert placed["page/team"]["parent"] == "/about" and placed["page/team"]["order"] == 0
    assert "parent" not in placed["page/about"] and placed["page/about"]["order"] == 1
    assert "order" not in placed["post/fern-walk"], "posts have no meaningful menu_order"
    manifest = json.loads((root / "toadshade.json").read_text())
    kinds = {(g["kind"], g["what"]): g["count"] for g in manifest["gaps"]}
    assert kinds[("not-exported", "comment")] >= 1
    assert kinds[("entity-type-skipped", "nav_menu_item")] == 1


def test_wagtail_parent_and_sibling_order(tmp_path):
    conn = sqlite3.connect(":memory:")
    conn.executescript((FIXTURES / "wagtail7.sql").read_text(encoding="utf-8"))
    root = tmp_path / "wt"
    list(WagtailToToadshade(conn, root, media_dir=FIXTURES / "wagtail-media").export(render=False))
    by_alias = {b.data["alias"]: b.data for b in find_bundles(root / "content")}
    assert "parent" not in by_alias["/"] and by_alias["/"]["order"] == 1
    assert by_alias["/notes"]["parent"] == "/" and by_alias["/notes"]["order"] == 1
    assert by_alias["/notes/first-walk"]["parent"] == "/notes" and by_alias["/notes/first-walk"]["order"] == 1
    assert by_alias["/notes/second-walk"]["order"] == 2
    assert by_alias["/about"]["parent"] == "/" and by_alias["/about"]["order"] > by_alias["/notes"]["order"]
    assert by_alias["/notes/first-walk"]["type"] == "article"


def test_pelican_types_and_skipped_files_in_gaps(tmp_path):
    root = tmp_path / "pl"
    list(PelicanToToadshade(FIXTURES / "pelican-site", root, git=False).export(render=False))
    types = {b.data["type"] for b in find_bundles(root / "content")}
    assert types == {"article", "page"}
    assert {p.name for p in (root / "content").iterdir()} == {"article", "page"}
    manifest = json.loads((root / "toadshade.json").read_text())
    assert manifest["source"]["system"] == "pelican"
    assert any(g["kind"] == "not-exported" and g["what"] == "rst content files" for g in manifest["gaps"])


# -- the manifest ----------------------------------------------------------------


def test_manifest_has_the_spec_keys(tree):
    manifest = json.loads((tree / "toadshade.json").read_text())
    assert list(manifest) == ["toadshade", "exported", "source", "snapshot", "exporter", "command",
                              "layout", "flags", "site", "gaps"]
    assert manifest["toadshade"] == "0.2" and manifest["layout"] == "type"
    assert manifest["source"] == {"system": "drupal", "version": None, "name": "Toadshade Woods", "url": None}
    assert manifest["exporter"]["name"] == "drupal-to-toadshade" and manifest["exporter"]["version"]
    assert "commit" in manifest["exporter"]
    assert manifest["command"] == "drupal-to-toadshade TOADSHADE --db sqlite:///x.db"
    assert manifest["flags"]["entity_types"] == ["node", "taxonomy_term", "user"]
    assert manifest["flags"]["attached"] is True
    assert manifest["site"] == {"schema": "_site/schema.json", "entities": {}, "other": []}


def test_gaps_table_lists_skipped_types_and_unresolved_files(tree):
    gaps = json.loads((tree / "toadshade.json").read_text())["gaps"]
    for row in gaps:
        assert set(row) == {"kind", "what", "count", "where", "note"}
    by_key = {(g["kind"], g["what"]): g for g in gaps}
    assert by_key[("entity-type-skipped", "media")]["count"] == 2
    missing = by_key[("unresolved-asset", "file")]
    assert missing["count"] == 1 and missing["where"] == "content/article/*"


def test_command_line_is_recorded_with_passwords_removed():
    assert redact_url("mysql://db:secret@127.0.0.1:3306/db") == "mysql://db:***@127.0.0.1:3306/db"
    assert redact_url("mysql://db@127.0.0.1/db") == "mysql://db@127.0.0.1/db"
    assert redact_url("sqlite:///site.db") == "sqlite:///site.db"
    line = command_line("drupal-to-toadshade", ["out", "--db", "mysql://u:pw@h/d", "--sections", "a=b c"])
    assert line == "drupal-to-toadshade out --db 'mysql://u:***@h/d' --sections 'a=b c'"


def test_unknown_field_types_pass_through_raw(tree, connection):
    exporter = DrupalToToadshade(connection, tree / "again", files_dir=FIXTURES / "drupal-files")
    builder = _BundleBuilder(exporter)
    props, slots = {}, {}
    builder.field({"name": "field_location", "type": "geofield", "label": "Location", "cardinality": 1,
                   "values": [{"lat": 37.78, "lon": -122.41, "geo_type": "point"}]}, props, slots)
    assert props["field_location"] == {"$raw": {"type": "geofield",
                                                "values": [{"lat": 37.78, "lon": -122.41, "geo_type": "point"}]}}
    # A known type with extra columns keeps its rule.
    builder.field({"name": "field_when", "type": "daterange", "label": "When", "cardinality": 1,
                   "values": [{"value": "2026-01-01", "end_value": "2026-01-02"}]}, props, slots)
    assert props["field_when"] == {"value": "2026-01-01", "end_value": "2026-01-02"}
    assert exporter.gaps.rows() == [{"kind": "field-type-passthrough", "what": "geofield", "count": 1,
                                     "where": None, "note": "field_location written as $raw: no rule for this field type"}]
    assert "geofield" in exporter.raw_types


# -- the index ---------------------------------------------------------------------


def test_index_lists_every_bundle_sorted_by_alias(tree):
    index = json.loads((tree / "index.json").read_text())
    assert index["toadshade"] == "0.2" and index["generated"]
    aliases = [b["alias"] for b in index["bundles"]]
    assert aliases == sorted(aliases) and len(aliases) == 12
    entry = next(b for b in index["bundles"] if b["alias"] == "/taxonomy/term/3")
    assert entry == {"path": "content/taxonomy_term-tags/3", "slug": "3", "alias": "/taxonomy/term/3",
                     "title": "Trilliums", "type": "taxonomy_term-tags", "parent": "/tags/wildflowers",
                     "order": 3, "hash": entry["hash"]}
    assert entry["hash"].startswith("sha256:") and len(entry["hash"]) == 7 + 64
    home = next(b for b in index["bundles"] if b["alias"] == "/")
    assert "parent" not in home and "order" not in home


def test_content_hash_covers_json_md_and_assets_but_not_the_preview(tmp_path):
    bundle = tmp_path / "x"
    (bundle / "assets").mkdir(parents=True)
    (bundle / "x.json").write_text("{}")
    (bundle / "x.md").write_text("# X")
    (bundle / "assets" / "a.png").write_bytes(b"1")
    before = content_hash(bundle)
    (bundle / "x.html").write_text("<p>preview</p>")
    assert content_hash(bundle) == before, "the preview is generated"
    (bundle / "assets" / "a.png").write_bytes(b"2")
    assert content_hash(bundle) != before, "a replaced image changes the hash"
    (bundle / "assets" / "a.png").write_bytes(b"1")
    (bundle / "x.md").write_text("# X!")
    assert content_hash(bundle) != before


def test_diff_index_reports_every_drift_kind():
    old = {"bundles": [
        {"path": "content/page/a", "alias": "/a", "title": "A", "type": "page", "hash": "1"},
        {"path": "content/page/b", "alias": "/b", "title": "B", "type": "page", "parent": "/a", "order": 1, "hash": "2"},
        {"path": "content/page/gone", "alias": "/gone", "title": "G", "type": "page", "hash": "3"},
    ]}
    new = {"bundles": [
        {"path": "content/article/a", "alias": "/a", "title": "A!", "type": "page", "hash": "9"},
        {"path": "content/page/b", "alias": "/b", "title": "B", "type": "page", "parent": "/c", "order": 2, "hash": "2"},
        {"path": "content/page/new", "alias": "/new", "title": "N", "type": "page", "hash": "4"},
    ]}
    assert [(k, a) for k, a, _ in diff_index(old, new)] == [
        ("added", "/new"), ("removed", "/gone"), ("moved", "/a"), ("retitled", "/a"),
        ("re-parented", "/b"), ("re-ordered", "/b"), ("changed", "/a"),
    ]
    assert diff_index(new, new) == []


def test_status_and_index_commands(tree, capsys):
    assert toadshade(["status", str(tree)]) == 0
    assert "matches the tree" in capsys.readouterr().err

    (tree / "content/page/about/about.md").write_text("# About\n\nedited\n")
    (tree / "content/page/team").rename(tree / "content/article/team")
    assert toadshade(["status", str(tree)]) == 1
    out = capsys.readouterr()
    assert "changed      /about" in out.out and "moved        /about/team" in out.out
    assert "2 change(s)" in out.err

    assert toadshade(["index", str(tree)]) == 0
    assert toadshade(["status", str(tree)]) == 0
    assert read_index(tree)["bundles"] != [] and build_index(tree)["bundles"] == read_index(tree)["bundles"]


def test_status_without_an_index_says_so(tmp_path, capsys):
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "x.json").write_text(json.dumps({"toadshade": "0.2", "slug": "x", "type": "page",
                                                       "title": "X", "alias": "/x", "components": []}))
    assert toadshade(["status", str(tmp_path)]) == 1
    assert "no index.json" in capsys.readouterr().err
    assert toadshade(["index", str(tmp_path)]) == 0
    assert (tmp_path / "index.json").exists(), "a bare directory of bundles gets its index at the top"
    assert toadshade(["status", str(tmp_path)]) == 0


def test_render_refreshes_the_index_in_a_tree(tree):
    (tree / "content/page/about/about.md").write_text("# About\n\nedited\n")
    assert toadshade(["status", str(tree)]) == 1
    assert toadshade(["render", str(tree)]) == 0
    assert toadshade(["status", str(tree)]) == 0
    assert (tree / "content/page/about/about.html").exists()


def test_locate_tells_a_tree_from_a_bare_root_and_a_bundle(tree):
    assert locate(tree).root == tree and locate(tree).content == tree / "content"
    bare = locate(tree / "content")
    assert bare.root is None and bare.content == tree / "content"
    one = locate(tree / "content/page/about")
    assert one.bundle == tree / "content/page/about"
    assert len(locate(tree).bundles()) == 12 and len(one.bundles()) == 1


# -- the validator, across the tree ---------------------------------------------


def test_validate_accepts_a_tree_root_a_content_dir_and_one_bundle(tree, capsys):
    for target in (tree, tree / "content", tree / "content/page/about", EXAMPLE):
        assert toadshade(["validate", str(target)]) == 0, target
    assert "1 bundle(s): 0 error(s), 0 warning(s)" in capsys.readouterr().err


def test_validate_tree_is_clean_for_an_export(tree):
    result = validate_tree(tree)
    assert result.ok and result.layout == "type"
    assert result.error_count == 0 and result.warning_count == 0 and len(result.reports) == 12


def test_duplicate_alias_is_an_error(tree, capsys):
    data = Bundle.load(tree / "content/page/about")
    data.data["alias"] = "/about/team"
    data.save()
    result = validate_tree(tree)
    assert not result.ok
    assert result.errors == ["alias '/about/team' is used by 2 bundles: content/page/about, content/page/team"]
    assert toadshade(["validate", str(tree)]) == 1
    assert "[FAIL] tree" in capsys.readouterr().out


def test_directory_disagreeing_with_alias_warns_under_the_manifests_layout(tree):
    (tree / "content/page/team").rename(tree / "content/article/team")
    result = validate_tree(tree)
    assert result.ok and result.warning_count == 1
    [warning] = [w for r in result.reports for w in r.warnings]
    assert warning.startswith("directory 'article/team' does not match the type-first layout: expected 'page/team'")
    # The same tree declared as URL layout: every bundle is now in the wrong place.
    manifest = json.loads((tree / "toadshade.json").read_text())
    manifest["layout"] = "url"
    (tree / "toadshade.json").write_text(json.dumps(manifest))
    result = validate_tree(tree)
    # 11, not 12: `content/user/1` holds alias `/user/1`, which both layouts want there.
    assert result.layout == "url" and result.warning_count == 11


def test_url_layout_check_allows_parent_moves_and_sections(tmp_path, connection):
    root = tmp_path / "url"
    list(DrupalToToadshade(connection, root, files_dir=FIXTURES / "drupal-files", layout="url",
                           sections={"page": "pages"}).export(render=False))
    manifest = json.loads((root / "toadshade.json").read_text())
    assert manifest["layout"] == "url" and manifest["flags"]["sections"] == {"page": "pages"}
    result = validate_tree(root)
    assert result.warning_count == 0, [w for r in result.reports for w in r.warnings]
    assert (root / "content/about/about").is_dir() and (root / "content/pages/privacy-policy").is_dir()


def test_no_manifest_tries_both_layouts(tmp_path):
    def write(path, alias, page_type="page"):
        path.mkdir(parents=True)
        (path / f"{path.name}.json").write_text(json.dumps({
            "toadshade": "0.2", "slug": path.name, "type": page_type, "title": "T", "alias": alias,
            "components": []}))
    write(tmp_path / "page" / "about", "/about")          # fits type-first
    write(tmp_path / "visit" / "trail", "/visit/trail")   # fits URL
    write(tmp_path / "odd" / "where", "/elsewhere/x")     # fits neither
    result = validate_tree(tmp_path)
    warnings = [w for r in result.reports for w in r.warnings if w.startswith("directory")]
    assert len(warnings) == 1 and "matches neither layout" in warnings[0]
    assert result.layout is None


def test_unresolved_parent_warns(tree):
    bundle = Bundle.load(tree / "content/page/team")
    bundle.data["parent"] = "/nowhere"
    bundle.save()
    result = validate_tree(tree)
    assert result.ok
    assert [w for r in result.reports for w in r.warnings] == ["parent '/nowhere' names no bundle in the tree"]
    bundle.data["parent"] = "/about"
    bundle.save()
    assert validate_tree(tree).warning_count == 0


def test_raw_shape_is_checked(tmp_path):
    bundle = tmp_path / "r"
    bundle.mkdir()
    data = {"toadshade": "0.2", "slug": "r", "type": "page", "title": "R", "alias": "/r", "components": [
        {"id": "s1", "type": "node-x", "props": {
            "good": {"$raw": {"type": "geofield", "values": [{"lat": 1}]}},
            "no_type": {"$raw": {"values": []}},
            "no_values": {"$raw": {"type": "x"}},
            "nested": [{"$raw": "nope"}],
        }},
    ]}
    (bundle / "r.json").write_text(json.dumps(data))
    report = validate_bundle(Bundle.load(bundle))
    structural = [e for e in report.errors if not e.startswith("schema:")]
    assert sorted(structural) == sorted([
        "s1.no_type: $raw has no type string",
        "s1.no_values: $raw has no values list",
        "s1.nested[0]: $raw must be an object",
    ])


def test_type_is_required_for_0_2_bundles_but_not_0_1(tmp_path):
    def report_for(data):
        path = tmp_path / data["slug"]
        path.mkdir()
        (path / f"{data['slug']}.json").write_text(json.dumps(data))
        return validate_bundle(Bundle.load(path))

    old = report_for({"toadshade": "0.1", "slug": "a", "title": "A", "alias": "/a", "components": []})
    assert not [e for e in old.errors if "type" in e]
    new = report_for({"toadshade": "0.2", "slug": "b", "title": "B", "alias": "/b", "components": []})
    assert "type is missing (required for 0.2 bundles)" in new.errors
    assert any(e.startswith("schema:") and "type" in e for e in new.errors), "the schema says so too"
    bad = report_for({"toadshade": "0.2", "slug": "c", "type": "page", "title": "C", "alias": "/c",
                      "parent": "no-slash", "order": "first", "components": []})
    assert "parent 'no-slash' must be a root-relative alias" in bad.errors
    assert "order 'first' must be an integer" in bad.errors


def test_example_bundle_is_still_valid_0_1():
    report = validate_bundle(Bundle.load(EXAMPLE))
    assert report.ok and Bundle.load(EXAMPLE).data["toadshade"] == "0.1"


def test_new_scaffolds_a_0_2_bundle(tmp_path):
    assert toadshade(["new", str(tmp_path), "pricing"]) == 0
    data = Bundle.load(tmp_path / "pricing").data
    assert data["toadshade"] == "0.2" and data["type"] == "page"
    assert validate_bundle(Bundle.load(tmp_path / "pricing")).ok


# -- _site/schema.json (Drupal) ----------------------------------------------------


def test_drupal_schema_json_describes_every_type_seen(tree):
    schema = json.loads((tree / "_site/schema.json").read_text())
    assert schema["toadshade"] == "0.2" and schema["generated"]
    assert schema["source"] == "drupal Toadshade Woods"
    types = {t["type"]: t for t in schema["types"]}
    assert set(types) == {"article", "page", "taxonomy_term-tags", "user", "media-image", "media-remote_video",
                          "paragraph-card", "paragraph-card_group", "paragraph-text_block", "comment"}
    article = types["article"]
    assert article["entity_type"] == "node" and article["bundle"] == "article" and article["pages"] is True
    assert article["label"] == "Article"
    assert article["fields"]["field_tags"] == {
        "type": "entity_reference", "label": "Tags", "cardinality": -1, "required": False,
        "target_type": "taxonomy_term", "populated": 1,
    }
    assert article["fields"]["body"]["populated"] == 3 and types["page"]["fields"]["body"]["populated"] == 4
    assert list(article["fields"])[:3] == ["field_subtitle", "body", "field_image"], "form-display order"
    assert types["paragraph-card"]["pages"] is False and types["media-image"]["pages"] is False
    comment = types["comment"]
    assert comment["pages"] is False and comment["attached_to"] == ["article"]
    assert comment["label"] == "Default comments" and comment["fields"]["comment_body"]["populated"] == 4
    assert types["user"]["count"] == 3 and "attached_to" not in article


def test_schema_marks_raw_field_types(tmp_path, connection):
    root = tmp_path / "raw"
    exporter = DrupalToToadshade(connection, root, files_dir=FIXTURES / "drupal-files", entity_types=["node"])
    exporter.raw_types.add("link")   # pretend links had no rule
    list(exporter.export(render=False))
    schema = json.loads((root / "_site/schema.json").read_text())
    article = next(t for t in schema["types"] if t["type"] == "article")
    assert article["fields"]["field_link"]["toadshade"] == "$raw"
    manifest = json.loads((root / "toadshade.json").read_text())
    skipped = {g["what"]: g["count"] for g in manifest["gaps"] if g["kind"] == "entity-type-skipped"}
    assert skipped == {"taxonomy_term": 3, "user": 3, "media": 2}
