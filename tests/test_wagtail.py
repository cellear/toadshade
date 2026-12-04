"""Tests for the wagtail-to-toadshade exporter.

Everything here runs against `fixtures/wagtail7.sql`, a synthetic SQLite
database shaped like a Wagtail 7.1 project's storage, and
`fixtures/wagtail-media/` (see `fixtures/make_wagtail7.py`). No Django, no
Wagtail, no network.
"""

import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from toadshade import Bundle, find_bundles, validate_bundle  # noqa: E402
from toadshade.importers.wagtail import (  # noqa: E402
    WagtailDatabase,
    WagtailToToadshade,
    default_type,
    expand_rich_text,
    main,
    write_site_sidecars,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SQL = FIXTURES / "wagtail7.sql"
MEDIA = FIXTURES / "wagtail-media"


@pytest.fixture
def connection():
    conn = sqlite3.connect(":memory:")
    conn.executescript(SQL.read_text(encoding="utf-8"))
    yield conn
    conn.close()


@pytest.fixture
def root(tmp_path, connection):
    """The content root of a URL-layout export; see test_drupal.py."""
    tree = tmp_path / "tree"
    list(WagtailToToadshade(connection, tree, media_dir=MEDIA, layout="url").export())
    return tree / "content"


def bundle(root, relative) -> dict:
    return Bundle.load(root / relative).data


def by_type(data, ctype):
    return [c for c in data["components"] if c["type"] == ctype]


# -- the fetch layer --------------------------------------------------------


def test_site_root_is_stripped_from_aliases(connection):
    db = WagtailDatabase(connection)
    assert db.site()["url_path"] == "/home/"
    assert db.alias_for("/home/") == "/"
    assert db.alias_for("/home/notes/first-walk/") == "/notes/first-walk"


def test_live_pages_only_by_default(connection):
    db = WagtailDatabase(connection)
    slugs = [p["slug"] for p in db.pages()]
    assert slugs == ["home", "notes", "first-walk", "second-walk", "about"]
    assert "not-yet" in [p["slug"] for p in db.pages(include_unpublished=True)]


def test_foreign_keys_identify_image_columns(connection):
    db = WagtailDatabase(connection)
    assert db.foreign_keys("notes_articlepage")["cover_id"] == "wagtailimages_image"
    page = next(p for p in db.pages() if p["slug"] == "first-walk")
    assert page["kinds"] == {"date": "scalar", "summary": "scalar", "featured": "scalar",
                             "cover_alt": "scalar", "body": "stream", "cover": "image"}
    assert page["fields"]["featured"] is True
    assert page["fields"]["cover"]["focal_point"] == {"x": 2, "y": 2, "width": 4, "height": 4}
    assert page["fields"]["cover"]["tags"] == ["creek"]
    assert page["fields"]["cover"]["renditions"] == ["fill-200x200", "width-800"]


def test_draft_newer_than_live_is_diffed(connection):
    db = WagtailDatabase(connection)
    pages = {p["slug"]: p for p in db.pages()}
    assert pages["first-walk"]["draft"] is None
    draft = pages["second-walk"]["draft"]
    assert draft["summary"] == "Draft summary."
    assert draft["featured"] is True
    assert draft["body"][0]["value"] == "<p>Draft body, not yet published.</p>"
    assert "latest_revision" not in draft and "has_unpublished_changes" not in draft
    assert pages["second-walk"]["revisions"] == 2


def test_timestamps_become_iso_with_offset(connection):
    page = next(p for p in WagtailDatabase(connection).pages() if p["slug"] == "first-walk")
    assert page["first_published_at"] == "2026-03-14T09:00:00+00:00"
    assert page["fields"]["date"] == "2026-03-14"


# -- rich text --------------------------------------------------------------


def test_expand_rich_text():
    out = expand_rich_text(
        '<p data-block-key="x1">Go <a linktype="page" id="5">here</a> or '
        '<a linktype="document" id="1">read</a>.</p><embed embedtype="image" id="2" alt="Ferns"/>'
        '<embed embedtype="media" url="https://example.org/v"/>',
        page_url=lambda i: "/about", image=lambda i, alt, fmt: f'<img src="assets/f.png" alt="{alt}">',
        document=lambda i: "assets/guide.txt")
    assert "data-block-key" not in out
    assert '<a href="/about">here</a>' in out
    assert '<a href="assets/guide.txt">read</a>' in out
    assert '<img src="assets/f.png" alt="Ferns">' in out
    assert '<a href="https://example.org/v">' in out


# -- bundles ----------------------------------------------------------------


def test_placement_follows_the_url_tree(root):
    paths = sorted(str(b.path.relative_to(root)) for b in find_bundles(root))
    assert paths == ["about", "home", "notes/first-walk", "notes/notes", "notes/second-walk"]
    assert bundle(root, "home")["alias"] == "/"
    assert bundle(root, "notes/notes")["alias"] == "/notes"
    assert bundle(root, "notes/first-walk")["alias"] == "/notes/first-walk"


def test_every_bundle_validates(root):
    reports = [validate_bundle(b) for b in find_bundles(root)]
    assert all(r.ok for r in reports), [r.errors for r in reports]
    warnings = [w for r in reports for w in r.warnings]
    # The decorative gallery image has an empty alt on purpose; nothing else warns.
    assert warnings == ["s9.image: image 'assets/boardwalk.png' has no alt text"]


def test_entry_component_carries_the_pages_own_fields(root):
    data = bundle(root, "notes/first-walk")
    entry = data["components"][0]
    assert entry["type"] == "article"
    assert entry["props"]["title"] == "First walk"
    assert entry["props"]["date"] == "2026-03-14"
    assert entry["props"]["featured"] is True
    assert entry["props"]["summary"] == "The first of many walks."
    assert entry["props"]["cover"] == {"$asset": "assets/boardwalk.png", "alt": "Boardwalk over the creek at dawn"}
    assert "cover_alt" not in entry["props"]
    assert (root / "notes/first-walk/assets/boardwalk.png").is_file()
    home = bundle(root, "home")["components"][0]
    assert home["type"] == "home" and home["props"]["tagline"] == "Notes from a small creek"


def test_blocks_become_components_in_order(root):
    data = bundle(root, "notes/first-walk")
    assert [c["type"] for c in data["components"]] == [
        "article", "paragraph", "code", "quote", "image", "html", "gallery", "heading"]
    assert data["meta"]["stream_fields"] == {"body": ["s2", "s4", "s5", "s6", "s7", "s8", "s10"]}
    assert data["meta"]["blocks"]["s2"] == "b1" and data["meta"]["blocks"]["s10"] == "b7"
    assert data["meta"]["block_kinds"] == {"paragraph": "rich-text", "code": "struct", "quote": "struct",
                                           "image": "struct", "html": "rich-text", "gallery": "stream",
                                           "item": "struct", "heading": "text"}


def test_rich_text_block(root):
    data = bundle(root, "notes/first-walk")
    paragraph = by_type(data, "paragraph")[0]
    props = paragraph["props"]
    assert props["format"] == "wagtail-richtext"
    assert "data-block-key" not in props["body_html"]
    assert '<a href="/about">about this site</a>' in props["body_html"]
    assert '<a href="assets/trail-guide.txt">trail guide</a>' in props["body_html"]
    assert '<img src="assets/ferns.png" alt="Ferns beside the water">' in props["body_html"]
    assert "**boardwalk**" in props["body"] and "[about this site](/about)" in props["body"]
    assert "## Along the creek" in props["body"]
    assert "![Ferns beside the water](assets/ferns.png)" in props["body"]
    assert paragraph["slots"]["images"][0]["props"]["image"] == {"$asset": "assets/ferns.png",
                                                                 "alt": "Ferns beside the water"}
    assert (root / "notes/first-walk/assets/trail-guide.txt").read_bytes() == b"Trail guide.\n"


def test_code_block_keeps_whitespace_and_renders_preformatted(root):
    code = by_type(bundle(root, "notes/first-walk"), "code")[0]
    assert code["props"]["body"] == "ls -la\necho done"      # the struct's `code` key, as the body
    assert code["props"]["format"] == "text/plain" and "code" not in code["props"]
    assert code["props"]["language"] == "bash"
    assert code["props"]["body_html"] == '<pre><code class="language-bash">ls -la\necho done</code></pre>'
    markdown = (root / "notes/first-walk/first-walk.md").read_text(encoding="utf-8")
    assert "```bash\nls -la\necho done\n```" in markdown
    assert "**code:**" not in markdown and "body_html" not in markdown
    html = (root / "notes/first-walk/first-walk.html").read_text(encoding="utf-8")
    assert "<pre><code>ls -la\necho done</code></pre>" in html
    assert html.count("echo done") == 1  # shown once, not again in the details list


def test_quote_image_html_and_plain_blocks(root):
    data = bundle(root, "notes/first-walk")
    assert by_type(data, "quote")[0]["props"] == {"text": "Walk slowly.", "attribution": "A ranger"}
    image = by_type(data, "image")[0]["props"]
    assert image["image"] == {"$asset": "assets/ferns.png", "alt": "Ferns, close up"}
    assert image["decorative"] is False and "alt_text" not in image
    html_block = by_type(data, "html")[0]["props"]
    assert "<iframe" in html_block["body_html"] and html_block["body"] == "Embedded map"
    assert by_type(data, "heading")[0]["props"] == {"body": "Plain heading text"}


def test_list_block_becomes_a_slot(root):
    gallery = by_type(bundle(root, "notes/first-walk"), "gallery")[0]
    assert gallery["props"] == {}
    item = gallery["slots"]["items"][0]
    assert item["type"] == "item"
    assert item["props"]["image"] == {"$asset": "assets/boardwalk.png", "alt": ""}  # decorative
    assert item["props"]["decorative"] is True


def test_asset_metadata_in_meta(root):
    meta = bundle(root, "notes/first-walk")["meta"]
    boardwalk = meta["assets"]["assets/boardwalk.png"]
    assert boardwalk["focal_point"] == {"x": 2, "y": 2, "width": 4, "height": 4}
    assert boardwalk["tags"] == ["creek"] and boardwalk["renditions"] == ["fill-200x200", "width-800"]
    assert boardwalk["file_hash"] == "0" * 40 and boardwalk["description"] == "Boardwalk over the creek"
    assert meta["assets"]["assets/ferns.png"]["title"] == "ferns"
    assert meta["source"] == "wagtail:page:4" and meta["model"] == "notes.articlepage"
    assert meta["site"] == "creek.example:80" and meta["revisions"] == 1
    assert "draft" not in meta and "has_unpublished_changes" not in meta


def test_missing_file_becomes_a_url_not_a_dangling_asset(root):
    about = bundle(root, "about")
    entry = about["components"][0]
    assert entry["type"] == "plain"
    assert "cover" not in entry["props"]
    assert entry["props"]["cover_url"] == "/media/original_images/missing.png"
    assert entry["props"]["cover_alt"] == "A photo whose file is gone"
    assert not (root / "about/assets").exists()


def test_alt_falls_back_to_the_images_description(root):
    data = bundle(root, "notes/second-walk")
    assert data["components"][0]["props"]["cover"]["alt"] == "ferns"  # no description: title
    assert data["meta"]["notes"] == ["cover: alt text taken from the image's title"]


def test_draft_and_live_state_in_meta(root):
    meta = bundle(root, "notes/second-walk")["meta"]
    assert meta["has_unpublished_changes"] is True
    assert meta["draft"]["summary"] == "Draft summary."
    assert meta["draft"]["body"][0]["type"] == "paragraph"
    assert meta["revisions"] == 2
    # The bundle itself carries the live content.
    assert bundle(root, "notes/second-walk")["components"][0]["props"]["summary"] == "Live summary."
    assert bundle(root, "notes/second-walk")["components"][1]["props"]["body"] == "Live body."


def test_menus_and_section_fields(root):
    notes = bundle(root, "notes/notes")
    assert notes["components"][0]["type"] == "section"
    assert notes["components"][0]["props"]["blurb"] == "What happened at the creek."
    assert notes["meta"]["show_in_menus"] is True
    assert "show_in_menus" not in bundle(root, "home")["meta"]


def test_markdown_layer_lists_every_component(root):
    b = Bundle.load(root / "notes/first-walk")
    assert set(b.markdown_ids()) == {c["id"] for c, _n, _d in b.walk()}
    text = b.md_path.read_text(encoding="utf-8")
    assert "## 1. First walk" in text and "## 3. Code" in text and "### 7.1. Item" in text


def test_options(tmp_path, connection):
    content = tmp_path / "content"
    exporter = WagtailToToadshade(connection, content, media_dir=MEDIA, models=["articlepage"],
                                  types={"articlepage": "note"}, include_unpublished=True, stop_after=2)
    written = list(exporter.export(render=False))
    assert len(written) == 2
    data = bundle(content, "content/note/first-walk")   # type-first: the --types name is the folder
    assert data["components"][0]["type"] == "note" and data["type"] == "note"


def test_default_type():
    assert default_type("postpage") == "post"
    assert default_type("sectionindexpage") == "sectionindex"
    assert default_type("page") == "page"
    assert default_type("HomePage".lower()) == "home"


def test_cli_reads_a_sqlite_url(tmp_path, connection, capsys):
    database = tmp_path / "site.sqlite3"
    disk = sqlite3.connect(database)
    disk.executescript("\n".join(connection.iterdump()))
    disk.close()
    root = tmp_path / "tree" / "content"
    assert main([str(tmp_path / "tree"), "--db", f"sqlite:///{database}", "--media-dir", str(MEDIA),
                 "--types", "sectionpage=section-index,plainpage=standard-page", "--layout", "url",
                 "--no-render"]) == 0
    assert "5 bundle(s)" in capsys.readouterr().err
    assert bundle(root, "notes/notes")["components"][0]["type"] == "section-index"
    assert not (root / "home/home.html").exists()
    with pytest.raises(SystemExit):
        main([str(root), "--db", "mysql://nope/db"])
    with pytest.raises(SystemExit):
        main([str(root), "--db", f"sqlite:///{database}", "--media-dir", str(tmp_path / "nowhere")])


def test_fixture_is_current():
    """The checked-in dump matches what make_wagtail7.py would write today."""
    sys.path.insert(0, str(FIXTURES))
    import make_wagtail7  # noqa: PLC0415

    db = sqlite3.connect(":memory:")
    make_wagtail7.build(db)
    db.commit()
    assert "\n".join(db.iterdump()) + "\n" == SQL.read_text(encoding="utf-8")
    json.loads(json.dumps(make_wagtail7.FIRST_WALK_BODY))  # the body is valid JSON


# -- site-wide sidecars -----------------------------------------------------


@pytest.fixture
def site_dir(tmp_path, connection):
    content = tmp_path / "content"
    exporter = WagtailToToadshade(connection, content, media_dir=MEDIA)
    list(exporter.export(render=False))
    written = write_site_sidecars(exporter.database, tmp_path / "_site", MEDIA, exporter.used_images)
    return tmp_path / "_site", written


def sidecar(site_dir, name):
    return json.loads((site_dir / name).read_text(encoding="utf-8"))


def test_sidecar_site_menus_redirects(site_dir):
    root, written = site_dir
    site = sidecar(root, "site.json")
    assert site["sites"][0]["hostname"] == "creek.example" and site["sites"][0]["root_page_alias"] == "/"
    assert site["locales"][0]["language_code"] == "en" and site["collections"][0]["name"] == "Root"
    menus = sidecar(root, "menus.json")["menus"]["main"]
    assert [m["alias"] for m in menus] == ["/notes", "/about"]
    redirects = sidecar(root, "redirects.json")["redirects"]
    assert redirects[0] == {"old_path": "/old-walk", "is_permanent": True, "to_url": None,
                            "to_page": "/notes/first-walk", "site_id": None}
    assert redirects[1]["to_url"] == "https://example.org/map"
    assert written["redirects.json"] == 2 and written["menus.json"] == 2


def test_sidecar_users_and_groups_without_password(site_dir):
    root, _ = site_dir
    users = sidecar(root, "users.json")["users"]
    assert users == [{"id": 1, "username": "ranger", "email": "ranger@creek.example", "first_name": "Jo",
                      "last_name": "Ranger", "is_staff": True, "is_superuser": True, "is_active": True,
                      "date_joined": "2026-03-14T09:00:00+00:00", "last_login": "2026-03-14T09:00:00+00:00",
                      "groups": ["Editors"]}]
    assert "password" not in json.dumps(users)
    group = sidecar(root, "groups.json")["groups"][0]
    assert group["name"] == "Editors"
    assert group["page_permissions"] == [{"permission": "add_page", "page": "<tree root>"}]
    assert group["collection_permissions"] == [{"permission": "add_image", "collection_id": 1}]
    assert group["model_permissions"] == ["add_image"]


def test_sidecar_image_library_and_orphans(site_dir):
    root, written = site_dir
    data = sidecar(root, "images.json")
    by_id = {i["id"]: i for i in data["images"]}
    assert by_id[1]["in_bundles"] and by_id[2]["in_bundles"] and by_id[3]["in_bundles"]
    assert by_id[4]["in_bundles"] is False and by_id[4]["copied_to"] == "images/spare.png"
    assert (root / "images/spare.png").is_file() and not (root / "images/boardwalk.png").exists()
    assert data["unreferenced_copied"] == 1
    assert data["files_on_disk_not_in_database"] == ["images/stale-rendition.width-10.png"]
    tags = sidecar(root, "taxonomy/image-tags.json")["tags"]
    assert tags == [{"id": 1, "name": "creek", "slug": "creek", "images": [1]}]
    assert written["images.json"] == 4


def test_sidecar_revisions(site_dir):
    root, written = site_dir
    files = sorted(p.name for p in (root / "revisions").glob("*.json"))
    assert files == ["2-home.json", "4-first-walk.json", "6-second-walk.json", "7-not-yet.json"]
    history = sidecar(root, "revisions/6-second-walk.json")
    assert history["alias"] == "/notes/second-walk"
    assert [(r["id"], r["is_live"], r["is_latest"]) for r in history["revisions"]] == [(2, True, False), (3, False, True)]
    assert history["revisions"][1]["content"]["body"][0]["type"] == "paragraph"  # StreamField parsed
    assert written["revisions/"] == 5


def test_cli_writes_sidecars(tmp_path, connection, capsys):
    database = tmp_path / "site.sqlite3"
    disk = sqlite3.connect(database)
    disk.executescript("\n".join(connection.iterdump()))
    disk.close()
    assert main([str(tmp_path / "tree"), "--db", f"sqlite:///{database}", "--media-dir", str(MEDIA),
                 "--site-dir", str(tmp_path / "_site"), "--no-render"]) == 0
    assert (tmp_path / "_site/site.json").exists() and (tmp_path / "_site/images/spare.png").exists()
    assert "revisions/" in capsys.readouterr().err

    # Without a DIR the sidecars go into the tree's own _site/ and the
    # manifest lists them.
    assert main([str(tmp_path / "tree2"), "--db", f"sqlite:///{database}", "--media-dir", str(MEDIA),
                 "--site-dir", "--no-render"]) == 0
    assert (tmp_path / "tree2/_site/site.json").exists()
    manifest = json.loads((tmp_path / "tree2/toadshade.json").read_text())
    assert "_site/site.json" in manifest["site"]["other"]
