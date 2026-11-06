"""`toadshade-to-default-content` against the synthetic tree in
`tests/fixtures/default-content-tree/` (built by `make_default_content_tree.py`)."""

import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

yaml = pytest.importorskip("yaml")

from toadshade.destinations import ContentIndex, entity_kind  # noqa: E402
from toadshade.destinations.default_content import (  # noqa: E402
    ToadshadeToDefaultContent,
    main,
    markdown_to_html,
    shift_date,
)
from toadshade.destinations.mapping import Mapping  # noqa: E402

TREE = Path(__file__).resolve().parent / "fixtures" / "default-content-tree"
SITE = Path(__file__).resolve().parent / "fixtures" / "default-content-site"
MAPPING = Path(__file__).resolve().parent / "fixtures" / "default-content-mapping.json"


def convert(tmp_path, **options):
    tool = ToadshadeToDefaultContent(TREE, tmp_path / "out", recipe="test-content", **options)
    report = tool.run()
    return tool, report


def load_all(out_dir: Path) -> dict:
    """{entity_type: {uuid: data}} for everything written."""
    found = {}
    for path in sorted((out_dir / "content").rglob("*.yml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        found.setdefault(path.parent.name, {})[path.stem] = data
        assert data["_meta"]["uuid"] == path.stem, "file is named after its uuid"
    return found


def by_alias(tool, alias):
    return tool.index.by_alias[alias]


# -- what gets written ------------------------------------------------------


def test_fixture_is_a_valid_tree():
    index = ContentIndex.load(TREE)
    aliases = sorted(index.by_alias)
    assert aliases == ["/", "/accounts/ann", "/gigs/first-gig", "/gigs/secret-gig", "/people/ann", "/people/bob",
                       "/posts/collide", "/posts/hello", "/posts/markdown-only"]
    assert entity_kind(index.by_alias["/gigs/first-gig"]) == "taxonomy_term"
    assert entity_kind(index.by_alias["/accounts/ann"]) == "user"
    assert entity_kind(index.by_alias["/"]) == "node"


def test_writes_one_yaml_per_entity_grouped_by_type(tmp_path):
    tool, report = convert(tmp_path)
    found = load_all(tool.out_dir)
    assert len(found["node"]) == 4            # hello, markdown-only, collide, home
    assert len(found["taxonomy_term"]) == 4   # first-gig, secret-gig, ann, bob
    assert "user" not in found                # skipped by default
    assert len(found["file"]) == 6            # flyer, photo-1, other, notes.txt, impostor flyer, tape.mp3
    assert (tool.out_dir / "recipe.yml").exists()
    recipe = yaml.safe_load((tool.out_dir / "recipe.yml").read_text())
    assert recipe["name"] == "test-content" and recipe["type"] == "Content"
    assert "8 record(s) written" in report.summary() or sum(len(v) for v in report.written.values()) == 8


def test_node_has_the_shape_drupal_exports(tmp_path):
    tool, _report = convert(tmp_path)
    found = load_all(tool.out_dir)
    node = found["node"][tool.uuid_for(by_alias(tool, "/posts/hello"))]
    meta, default = node["_meta"], node["default"]
    assert list(meta) == ["version", "entity_type", "uuid", "bundle", "default_langcode", "depends"]
    assert meta["version"] == "1.0" and isinstance(meta["version"], str)
    assert meta["entity_type"] == "node" and meta["bundle"] == "article" and meta["default_langcode"] == "en"
    assert default["title"] == [{"value": "Hello"}]
    assert default["status"] == [{"value": True}]
    assert default["uid"] == [{"target_id": 1}]
    assert default["promote"] == [{"value": True}] and default["sticky"] == [{"value": False}]
    assert default["created"] == [{"value": 1624239134}]
    assert default["path"] == [{"alias": "/posts/hello", "langcode": "en"}]
    body = default["body"][0]
    assert set(body) == {"value", "format", "summary"} and body["format"] == "full_html"
    # The first image goes to the image field, by uuid, with its image properties.
    cover = default["field_image"][0]
    assert set(cover) == {"entity", "alt", "title", "width", "height"}
    assert cover["alt"] == "Flyer again" and cover["title"] == "Same flyer, other bundle"
    assert found["file"][cover["entity"]]["default"]["filename"] == [{"value": "flyer.png"}]
    # Every referenced entity is a dependency, so the importer can order them.
    for entity_uuid in [cover["entity"]] + [ref["entity"] for ref in default["field_tags"]]:
        assert entity_uuid in meta["depends"]
    assert meta["depends"][cover["entity"]] == "file"


def test_term_references_become_the_tags_field_and_others_become_links(tmp_path):
    tool, report = convert(tmp_path)
    found = load_all(tool.out_dir)
    hello = found["node"][tool.uuid_for(by_alias(tool, "/posts/hello"))]
    tags = {ref["entity"] for ref in hello["default"]["field_tags"]}
    assert tags == {tool.uuid_for(by_alias(tool, "/people/ann")), tool.uuid_for(by_alias(tool, "/gigs/first-gig"))}
    body = hello["default"]["body"][0]["value"]
    assert '<a href="/posts/markdown-only">Markdown Only</a>' in body, "a node reference is a link with the target's title"
    assert '<a href="/photos">/photos</a>' in body, "an alias with no bundle is a bare link"
    losses = report.losses["/posts/hello"]
    kinds = {kind for kind, _ in losses}
    assert "reference-link-only" in kinds and "reference-unresolved" in kinds
    assert sum("`/photos`" in detail for _, detail in losses) == 1, "a prop and a body link to the same alias are one finding"


def test_term_has_the_shape_drupal_exports_and_keeps_everything_in_the_description(tmp_path):
    tool, report = convert(tmp_path)
    found = load_all(tool.out_dir)
    term = found["taxonomy_term"][tool.uuid_for(by_alias(tool, "/gigs/first-gig"))]
    meta, default = term["_meta"], term["default"]
    assert meta["bundle"] == "tags"
    assert list(default) == ["status", "name", "description", "weight", "parent", "path"]
    assert default["name"] == [{"value": "First Gig"}]
    assert default["weight"] == [{"value": 3}] and default["parent"] == [{"target_id": 0}]
    description = default["description"][0]
    assert description["format"] == "full_html"
    html = description["value"]
    assert "<dt>Venue</dt><dd>The Hall</dd>" in html
    assert '<time datetime="1986-12-19T08:00:00">' in html
    assert '<a href="/people/ann">Ann</a>' in html and '<a href="/people/bob">Bob</a>' in html
    assert "<dt>Hide</dt><dd>No</dd>" in html
    assert '<figure><img src="/sites/default/files/toadshade/flyer.png" alt="Flyer for the first gig"></figure>' in html
    assert '<iframe src="https://archive.org/embed/first-gig"' in html, "embeds keep their markup"
    assert "\r" not in html
    kinds = {kind for kind, _ in report.losses["/gigs/first-gig"]}
    assert {"fields-flattened", "image-inlined", "embed-raw", "bundle-collapsed", "reference-link-only", "asset-unreferenced"} <= kinds


# -- files -------------------------------------------------------------------


def test_files_are_deduplicated_by_content_and_named_safely(tmp_path):
    tool, _report = convert(tmp_path)
    found = load_all(tool.out_dir)
    files = {data["default"]["filename"][0]["value"]: data for data in found["file"].values()}
    # The same flyer in gigs/first-gig and posts/hello is one entity.
    assert "flyer.png" in files
    flyer_entities = [d for d in found["file"].values() if d["default"]["uri"][0]["value"].endswith("/flyer.png")]
    assert len(flyer_entities) == 1
    # A different file with the same name gets a hash prefix instead of a collision.
    impostor = [name for name in files if name.endswith("-flyer.png")]
    assert len(impostor) == 1 and len(impostor[0].split("-")[0]) == 8
    for name, data in files.items():
        uri = data["default"]["uri"][0]["value"]
        assert uri == f"public://toadshade/{name}", "filename == basename(uri), which is where the importer looks"
        on_disk = tool.out_dir / "content" / "file" / name
        assert on_disk.exists(), "the bytes sit next to the YAML under that name"
        assert data["default"]["filesize"] == [{"value": on_disk.stat().st_size}]
        assert data["_meta"]["uuid"] == tool.files.by_hash[hashlib.sha256(on_disk.read_bytes()).hexdigest()].uuid
    assert files["notes.txt"]["default"]["filemime"] == [{"value": "text/plain"}]
    assert files["flyer.png"]["default"]["filemime"] == [{"value": "image/png"}]
    assert set(files["flyer.png"]["default"]) == {"uid", "filename", "uri", "filemime", "filesize", "status"}


def test_inline_images_are_repointed_and_not_duplicated(tmp_path):
    tool, _report = convert(tmp_path)
    found = load_all(tool.out_dir)
    body = found["node"][tool.uuid_for(by_alias(tool, "/posts/hello"))]["default"]["body"][0]["value"]
    assert 'src="/sites/default/files/toadshade/photo-1.png"' in body
    assert "/files/inline-images" not in body
    assert body.count("photo-1.png") == 1, "the inline image is not emitted again as a figure"
    assert '<figure><img src="/sites/default/files/toadshade/other.png" alt="Another"></figure>' in body
    assert '<a href="/sites/default/files/toadshade/notes.txt">notes.txt</a>' in body


# -- users, home, markdown ----------------------------------------------------


def test_users_are_skipped_unless_asked_and_then_own_their_nodes(tmp_path):
    tool, report = convert(tmp_path)
    assert ("user-skipped", "user bundles are not converted unless --users entities") in report.losses["/accounts/ann"]
    assert any(kind == "author-dropped" for kind, _ in report.losses["/posts/hello"])

    tool, report = convert(tmp_path / "with-users", users="entities")
    found = load_all(tool.out_dir)
    user_uuid = tool.uuid_for(by_alias(tool, "/accounts/ann"))
    user = found["user"][user_uuid]
    assert "bundle" not in user["_meta"]
    assert user["default"]["name"] == [{"value": "ann"}]
    assert user["default"]["timezone"] == [{"value": "America/Los_Angeles"}]
    assert "pass" not in user["default"] and "mail" not in user["default"] and "roles" not in user["default"]
    hello = found["node"][tool.uuid_for(by_alias(tool, "/posts/hello"))]
    assert hello["default"]["uid"] == [{"entity": user_uuid}]
    assert hello["_meta"]["depends"][user_uuid] == "user"
    kinds = {kind for kind, _ in report.losses["/accounts/ann"]}
    assert {"roles-dropped", "credentials-absent"} <= kinds


def test_front_page_gets_no_alias_and_placeholders_for_menus_and_views(tmp_path):
    tool, report = convert(tmp_path)
    found = load_all(tool.out_dir)
    home = found["node"][tool.uuid_for(by_alias(tool, "/"))]
    assert "path" not in home["default"]
    body = home["default"]["body"][0]["value"]
    assert "<p><em>[menu: menu=main-menu (see _site/menus.json)]</em></p>" in body
    assert "[view: view=members, display=block_1" in body
    assert "<h3>New album</h3>" in body and "<p>Out now.</p>" in body
    assert '<figure><img src="/sites/default/files/toadshade/other.png" alt="Splash art"></figure>' not in body, "the first image is the cover"
    assert home["default"]["field_image"][0]["alt"] == "Splash art"
    assert "<dt>Slogan</dt><dd>Loud</dd>" in body
    kinds = [kind for kind, _ in report.losses["/"]]
    assert kinds.count("placeholder") == 2 and "alias-dropped" in kinds


def test_markdown_body_is_rendered_when_there_is_no_html(tmp_path):
    tool, report = convert(tmp_path)
    found = load_all(tool.out_dir)
    node = found["node"][tool.uuid_for(by_alias(tool, "/posts/markdown-only"))]
    body = node["default"]["body"][0]["value"]
    assert body.startswith("<p>First <strong>bold</strong> paragraph with a <a href=\"/posts/hello\">link</a>.</p>")
    assert "<ul><li>one</li><li>two</li></ul>" in body and body.endswith("<p>Last paragraph.</p>")
    assert node["default"]["status"] == [{"value": False}], "meta.status 0 stays unpublished"
    assert ("markdown-rendered", "no `body_html`; the Markdown `body` was rendered by the built-in minimal converter") in report.losses["/posts/markdown-only"]


def test_markdown_converter_covers_the_shapes_exporters_write():
    html = markdown_to_html("# Title\n\n> quoted\n\n1. a\n2. b\n\n<p>raw</p>\n\n![alt](assets/x.png) and `code`")
    assert html.split("\n") == [
        "<h1>Title</h1>",
        "<blockquote><p>quoted</p></blockquote>",
        "<ol><li>a</li><li>b</li></ol>",
        "<p>raw</p>",
        '<p><img src="assets/x.png" alt="alt"> and <code>code</code></p>',
    ]


# -- identity, selection, CLI ---------------------------------------------------


def test_uuids_are_deterministic_across_runs(tmp_path):
    first, _ = convert(tmp_path / "a")
    second, _ = convert(tmp_path / "b")
    assert sorted(first.entities) == sorted(second.entities)
    assert {p.name for p in (first.out_dir / "content").rglob("*")} == {p.name for p in (second.out_dir / "content").rglob("*")}


def test_only_converts_the_named_bundles_but_still_resolves_links(tmp_path):
    tool, report = convert(tmp_path, only=["gigs/first-gig"])
    found = load_all(tool.out_dir)
    assert set(found) == {"taxonomy_term", "file"} and len(found["taxonomy_term"]) == 1
    html = next(iter(found["taxonomy_term"].values()))["default"]["description"][0]["value"]
    assert '<a href="/people/ann">Ann</a>' in html, "the whole tree is read, so the link gets its label"
    assert any(kind == "reference-link-only" and "not in this conversion" in detail for kind, detail in report.losses["/gigs/first-gig"])
    assert not any(kind == "link-not-converted" for kind, _ in report.losses["/gigs/first-gig"]), "the same alias is not reported twice"
    with pytest.raises(FileNotFoundError):
        convert(tmp_path / "x", only=["/nowhere"])


def test_yaml_round_trips_the_body(tmp_path):
    tool, _ = convert(tmp_path)
    for entity_uuid, (entity_type, data) in tool.entities.items():
        on_disk = yaml.safe_load((tool.out_dir / "content" / entity_type / f"{entity_uuid}.yml").read_text(encoding="utf-8"))
        assert on_disk == data


def test_cli(tmp_path, capsys):
    out = tmp_path / "cli"
    code = main([str(TREE), str(out), "--only", "/posts/hello", "--users", "entities",
                 "--report", str(out / "REPORT.md"), "--recipe", "cli-test", "--text-format", "basic_html"])
    assert code == 0
    captured = capsys.readouterr()
    assert "/posts/hello" in captured.out and "record(s) written" in captured.err
    report = (out / "REPORT.md").read_text(encoding="utf-8")
    assert report.startswith("# toadshade-to-default-content: mapping report")
    assert "| `fields-flattened` |" in report
    node = next((out / "content" / "node").glob("*.yml"))
    assert yaml.safe_load(node.read_text())["default"]["body"][0]["format"] == "basic_html"
    assert main([str(tmp_path / "empty"), str(out)]) == 1


# -- with a mapping file (a destination modelled on the source) -----------------


def convert_mapped(tmp_path, **options):
    options.setdefault("mapping", Mapping.load(MAPPING))
    options.setdefault("site_dir", SITE)
    options.setdefault("front_alias", "/home-splash")
    options.setdefault("recipe_requires", ["test-model"])
    tool = ToadshadeToDefaultContent(TREE, tmp_path / "mapped", recipe="test-content", **options)
    report = tool.run()
    return tool, report


def test_mapping_file_loads_and_an_empty_mapping_is_the_generic_path(tmp_path):
    mapping = Mapping.load(MAPPING)
    assert mapping.bundle_spec("taxonomy_term-gig").vocabulary == "gig"
    assert mapping.bundle_spec("node-post", "post").type == "post"
    assert mapping.bundle_spec("node-nothing", "nothing") is None
    assert mapping.field_spec("field_date").timezone == "America/Los_Angeles", "the mapping's zone applies to dates"
    assert mapping.format_for("filtered_html", "full_html") == "basic_html"
    assert mapping.format_for("unknown", "full_html") == "basic_html", "`*` is the fallback"
    assert Mapping().format_for("anything", "full_html") == "full_html"
    assert Mapping().is_empty()
    with pytest.raises(ValueError):
        Mapping.from_dict({"fields": {"field_x": {"type": "blob"}}})
    # Without a mapping nothing changes: same entities as the generic run.
    plain, _ = convert(tmp_path / "plain")
    empty, _ = convert(tmp_path / "empty", mapping=Mapping())
    assert plain.entities == empty.entities


def test_mapped_term_gets_typed_fields_in_its_own_vocabulary(tmp_path):
    tool, report = convert_mapped(tmp_path)
    found = load_all(tool.out_dir)
    term = found["taxonomy_term"][tool.uuid_for(by_alias(tool, "/gigs/first-gig"))]
    meta, default = term["_meta"], term["default"]
    assert meta["bundle"] == "gig"
    assert default["field_venue"] == [{"value": "The Hall"}]
    assert default["field_date"] == [{"value": "1986-12-19"}], "08:00 UTC is still the 19th in Los Angeles"
    assert default["field_hide"] == [{"value": False}]
    assert default["status"] == [{"value": True}]
    ann, bob = (tool.uuid_for(by_alias(tool, f"/people/{n}")) for n in ("ann", "bob"))
    assert default["field_people"] == [{"entity": ann}, {"entity": bob}]
    assert meta["depends"][ann] == "taxonomy_term" and meta["depends"][bob] == "taxonomy_term"
    image = default["field_image"][0]
    assert set(image) == {"entity", "alt", "title", "width", "height"} and image["alt"] == "Flyer for the first gig"
    assert found["file"][image["entity"]]["default"]["filename"] == [{"value": "flyer.png"}]
    iframe = default["field_iframe"][0]
    assert iframe["format"] == "iframable" and iframe["value"].startswith("<p><iframe src=")
    assert "description" not in default, "nothing was left for the body"
    kinds = {kind for kind, _ in report.losses["/gigs/first-gig"]}
    assert not ({"fields-flattened", "image-inlined", "embed-raw", "bundle-collapsed"} & kinds)
    assert "asset-unreferenced" in kinds, "the unused asset is still reported"


def test_mapped_node_multi_value_images_files_links_and_dates(tmp_path):
    tool, report = convert_mapped(tmp_path)
    found = load_all(tool.out_dir)
    hello = found["node"][tool.uuid_for(by_alias(tool, "/posts/hello"))]
    default = hello["default"]
    assert hello["_meta"]["bundle"] == "post"
    assert [i["alt"] for i in default["field_photo"]] == ["Flyer again", "Another"], "a multi-value image field keeps order"
    assert default["field_photo"][0]["title"] == "Same flyer, other bundle"
    notes = default["field_notes"][0]
    assert notes["display"] is True and found["file"][notes["entity"]]["default"]["filemime"] == [{"value": "text/plain"}]
    assert default["field_url"] == [{"uri": "https://example.com/", "title": "", "options": {}}]
    assert default["field_people"] == [{"entity": tool.uuid_for(by_alias(tool, "/people/ann"))}]
    assert default["field_gig"] == [{"entity": tool.uuid_for(by_alias(tool, "/gigs/first-gig"))}]
    assert "field_tags" not in default and "field_image" not in default, "the generic fields are not used on a mapped bundle"
    body = default["body"][0]
    assert body["format"] == "basic_html", "filtered_html maps to basic_html"
    assert 'src="/sites/default/files/toadshade/photo-1.png"' in body["value"]
    # Props the mapping does not name still take the generic path, and say so.
    assert "<dt>Related</dt>" in body["value"] and "<dt>Listing</dt>" in body["value"]
    kinds = {kind for kind, _ in report.losses["/posts/hello"]}
    assert "fields-flattened" in kinds and "reference-link-only" in kinds and "reference-unresolved" in kinds
    # Dates: a plain date stays, a naive time is read as UTC and shifted.
    assert shift_date("1987-07-04", "America/Los_Angeles") == "1987-07-04"
    assert shift_date("1986-12-19T08:00:00", "America/Los_Angeles") == "1986-12-19"
    assert shift_date("1986-12-19T03:00:00", "America/Los_Angeles") == "1986-12-18"
    assert shift_date("1986-12-19T03:00:00", None) == "1986-12-19"
    assert shift_date("yesterday", None) is None


def test_hidden_term_is_unpublished_and_its_file_and_text_children_are_typed(tmp_path):
    tool, report = convert_mapped(tmp_path)
    found = load_all(tool.out_dir)
    secret = found["taxonomy_term"][tool.uuid_for(by_alias(tool, "/gigs/secret-gig"))]
    default = secret["default"]
    assert default["field_hide"] == [{"value": True}]
    assert default["status"] == [{"value": False}], "the hide flag also unpublishes"
    audio = default["field_audio"][0]
    assert found["file"][audio["entity"]]["default"]["filename"] == [{"value": "tape.mp3"}]
    assert found["file"][audio["entity"]]["default"]["filemime"] == [{"value": "audio/mpeg"}]
    assert default["field_iframe"][0]["format"] == "iframable", "a text child in a text field maps too; the `iframe` format is mapped"
    assert default["field_recording"] == [{"uri": "https://youtu.be/abc123", "title": "", "options": {}}], "an exporter's {input, video_id} dict is a link"
    assert default["field_date"] == [{"value": "1987-07-04"}]
    assert ("hidden-unpublished", "`field_hide` is set; the entity is written unpublished as well") in report.losses["/gigs/secret-gig"]


def test_unmapped_bundles_collapse_and_keep_the_generic_body(tmp_path):
    tool, report = convert_mapped(tmp_path)
    found = load_all(tool.out_dir)
    # /posts/collide has no spec of its own? It is node-post, so mapped. markdown-only too.
    # The generic path is exercised by a mapping whose post spec says collapse.
    mapping = Mapping.load(MAPPING)
    mapping.bundles["node-post"].collapse = True
    mapping.bundles["node-post"].type = "page"
    tool2, report2 = convert_mapped(tmp_path / "collapsed", mapping=mapping)
    found2 = load_all(tool2.out_dir)
    collide = found2["node"][tool2.uuid_for(by_alias(tool2, "/posts/collide"))]
    assert collide["_meta"]["bundle"] == "page"
    assert collide["default"]["field_image"][0]["alt"] == "Not the same flyer", "collapse keeps the generic cover and body"
    hello = found2["node"][tool2.uuid_for(by_alias(tool2, "/posts/hello"))]
    assert "field_photo" not in hello["default"] and "<dt>People</dt>" in hello["default"]["body"][0]["value"]
    assert any(kind == "bundle-collapsed" and "by the mapping" in detail for kind, detail in report2.losses["/posts/hello"])
    # Terms with no spec still land in the --vocabulary.
    assert found["taxonomy_term"][tool.uuid_for(by_alias(tool, "/people/ann"))]["_meta"]["bundle"] == "person"


def test_landing_page_gets_hero_body_front_alias_and_recipe_action(tmp_path):
    tool, report = convert_mapped(tmp_path)
    found = load_all(tool.out_dir)
    home = found["node"][tool.uuid_for(by_alias(tool, "/"))]
    default = home["default"]
    assert home["_meta"]["bundle"] == "landing"
    assert default["path"] == [{"alias": "/home-splash", "langcode": "en"}]
    assert default["field_hero"][0]["alt"] == "Splash art"
    body = default["body"][0]
    assert body["format"] == "full_html"
    assert "<h3>New album</h3>" in body["value"] and "<p>Out now.</p>" in body["value"]
    assert "[menu:" not in body["value"] and "[view:" not in body["value"], "menus and views are placed by config"
    assert "Slogan" not in body["value"], "ignored props leave no trace in the body"
    kinds = [kind for kind, _ in report.losses["/"]]
    assert kinds.count("placed-by-config") == 2 and "alias-front" in kinds and "prop-ignored" in kinds
    assert "placeholder" not in kinds and "alias-dropped" not in kinds
    recipe = yaml.safe_load((tool.out_dir / "recipe.yml").read_text())
    assert recipe["recipes"] == ["test-model"]
    assert recipe["config"]["actions"]["system.site"]["simpleConfigUpdate"]["page.front"] == "/home-splash"


def test_menu_links_come_from_menus_json(tmp_path):
    tool, report = convert_mapped(tmp_path)
    found = load_all(tool.out_dir)
    links = found["menu_link_content"]
    assert len(links) == 6, "main-menu (5, one nested) and footer (1); user-menu is not mapped"
    by_title = {d["default"]["title"][0]["value"]: d for d in links.values()}
    home = by_title["Home"]["default"]
    assert home["menu_name"] == [{"value": "main"}] and home["link"] == [{"uri": "internal:/", "title": "", "options": {}}]
    assert home["weight"] == [{"value": -50}] and home["enabled"] == [{"value": True}]
    hello = by_title["Hello"]
    assert hello["default"]["link"][0]["uri"] == "internal:/posts/hello", "an alias, not node/10"
    hello_uuid = hello["_meta"]["uuid"]
    assert hello["_meta"]["depends"] == {tool.uuid_for(by_alias(tool, "/posts/hello")): "node"}
    drafts = by_title["Drafts"]
    assert drafts["default"]["enabled"] == [{"value": False}], "hidden → disabled"
    assert drafts["default"]["parent"] == [{"value": f"menu_link_content:{hello_uuid}"}]
    assert drafts["_meta"]["depends"][hello_uuid] == "menu_link_content"
    assert by_title["Photos"]["default"]["link"][0]["uri"] == "internal:/photos"
    label = by_title["Label"]["default"]
    assert label["link"][0]["uri"] == "https://example.com/label" and label["external"] == [{"value": True}]
    assert by_title["About the band"]["default"]["menu_name"] == [{"value": "footer"}]
    for data in links.values():
        assert data["_meta"]["bundle"] == "menu_link_content"
        assert list(data["default"])[:4] == ["enabled", "title", "menu_name", "link"]
    # Deterministic: the same link gets the same uuid on a second run.
    again, _ = convert_mapped(tmp_path / "again")
    assert set(load_all(again.out_dir)["menu_link_content"]) == set(links)
    # No --site-dir: the menus are skipped and the report says so.
    _, report3 = convert_mapped(tmp_path / "nosite", site_dir=None)
    assert any(kind == "menus-skipped" for kind, _ in report3.losses["(tree)"])


def test_existing_users_and_roles_are_mapped(tmp_path):
    tool, report = convert_mapped(tmp_path, users="entities")
    found = load_all(tool.out_dir)
    assert "user" not in found, "/accounts/ann maps to an existing uid, so no user entity is written"
    hello = found["node"][tool.uuid_for(by_alias(tool, "/posts/hello"))]
    assert hello["default"]["uid"] == [{"target_id": 7}]
    assert "user" not in hello["_meta"].get("depends", {}).values()
    assert any(kind == "user-existing" for kind, _ in report.losses["/accounts/ann"])
    assert not any(kind == "author-dropped" for kind, _ in report.losses["/posts/hello"])
    # Without the uid mapping, the account is written with its mapped role.
    mapping = Mapping.load(MAPPING)
    mapping.users = {}
    tool2, report2 = convert_mapped(tmp_path / "roles", users="entities", mapping=mapping)
    found2 = load_all(tool2.out_dir)
    ann = found2["user"][tool2.uuid_for(by_alias(tool2, "/accounts/ann"))]
    assert ann["default"]["roles"] == [{"target_id": "content_editor"}]
    assert "pass" not in ann["default"] and "mail" not in ann["default"]
    assert not any(kind == "roles-dropped" for kind, _ in report2.losses["/accounts/ann"])


def test_cli_mapping_flags(tmp_path, capsys):
    out = tmp_path / "cli"
    code = main([str(TREE), str(out), "--mapping", str(MAPPING), "--site-dir", str(SITE),
                 "--front-alias", "/home-splash", "--recipe", "cli-content", "--recipe-requires", "cli-model",
                 "--recipe-requires", "core/recipes/tags_taxonomy", "--users", "entities",
                 "--report", str(out / "REPORT.md"), "-q"])
    assert code == 0
    captured = capsys.readouterr()
    assert "record(s) written" in captured.err and "placed-by-config" in captured.err
    recipe = yaml.safe_load((out / "recipe.yml").read_text())
    assert recipe["recipes"] == ["cli-model", "core/recipes/tags_taxonomy"]
    assert recipe["config"]["actions"]["system.site"]["simpleConfigUpdate"]["page.front"] == "/home-splash"
    assert (out / "content" / "menu_link_content").is_dir()
    report = (out / "REPORT.md").read_text(encoding="utf-8")
    assert "Mapping file" in report and "| `placed-by-config` |" in report
    assert main([str(TREE), str(out), "--mapping", str(tmp_path / "missing.json")]) == 2
