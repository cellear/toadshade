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
)

TREE = Path(__file__).resolve().parent / "fixtures" / "default-content-tree"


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
    assert aliases == ["/", "/accounts/ann", "/gigs/first-gig", "/people/ann", "/people/bob",
                       "/posts/collide", "/posts/hello", "/posts/markdown-only"]
    assert entity_kind(index.by_alias["/gigs/first-gig"]) == "taxonomy_term"
    assert entity_kind(index.by_alias["/accounts/ann"]) == "user"
    assert entity_kind(index.by_alias["/"]) == "node"


def test_writes_one_yaml_per_entity_grouped_by_type(tmp_path):
    tool, report = convert(tmp_path)
    found = load_all(tool.out_dir)
    assert len(found["node"]) == 4            # hello, markdown-only, collide, home
    assert len(found["taxonomy_term"]) == 3   # first-gig, ann, bob
    assert "user" not in found                # skipped by default
    assert len(found["file"]) == 5            # flyer, photo-1, other, notes.txt, impostor flyer
    assert (tool.out_dir / "recipe.yml").exists()
    recipe = yaml.safe_load((tool.out_dir / "recipe.yml").read_text())
    assert recipe["name"] == "test-content" and recipe["type"] == "Content"
    assert "7 record(s) written" in report.summary() or sum(len(v) for v in report.written.values()) == 7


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
