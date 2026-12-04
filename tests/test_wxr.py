"""`toadshade-to-wxr` against the synthetic tree in `tests/fixtures/default-content-tree/`
(built by `make_default_content_tree.py`), mapped by `tests/fixtures/wxr-mapping.json`."""

import hashlib
import json
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from toadshade.destinations.wxr import (  # noqa: E402
    ATTACHMENT_IDS,
    POST_IDS,
    TERM_IDS,
    ToadshadeToWxr,
    WxrMapping,
    _TopLevelSplitter,
    main,
    wp_dates,
)
from toadshade.importers.wordpress import WordPressToToadshade  # noqa: E402

TREE = Path(__file__).resolve().parent / "fixtures" / "default-content-tree"
SITE = Path(__file__).resolve().parent / "fixtures" / "default-content-site"
MAPPING = Path(__file__).resolve().parent / "fixtures" / "wxr-mapping.json"
BASE = "https://example.test"
WP = "{http://wordpress.org/export/1.2/}"
CONTENT = "{http://purl.org/rss/1.0/modules/content/}"


def convert(tmp_path, tree=TREE, site=SITE, **options):
    out = tmp_path / "out"
    tool = ToadshadeToWxr(tree, out / "site.wxr", mapping=WxrMapping.load(MAPPING), site_dir=site,
                          base_url=BASE, uploads_dir=out / "uploads", **options)
    report = tool.run()
    return tool, report


def parse(tool):
    return ET.parse(tool.out_file).getroot()


def items(root, post_type=None):
    found = [item for item in root.iter("item")]
    if post_type:
        found = [i for i in found if i.findtext(f"{WP}post_type") == post_type]
    return found


def item_by_alias(root, alias):
    for item in root.iter("item"):
        if alias in {m.findtext(f"{WP}meta_value") for m in item.findall(f"{WP}postmeta") if m.findtext(f"{WP}meta_key") == "_toadshade_alias"}:
            return item
    raise KeyError(alias)


def meta(item):
    out = {}
    for m in item.findall(f"{WP}postmeta"):
        out.setdefault(m.findtext(f"{WP}meta_key"), []).append(m.findtext(f"{WP}meta_value"))
    return out


def content(item):
    return item.findtext(f"{CONTENT}encoded") or ""


def kinds(report, alias):
    return [kind for kind, _ in report.losses[alias]]


# -- the file as a whole ------------------------------------------------------


def test_wxr_is_well_formed_with_channel_authors_and_terms(tmp_path):
    tool, report = convert(tmp_path)
    root = parse(tool)
    channel = root.find("channel")
    assert channel.findtext(f"{WP}wxr_version") == "1.2"
    assert channel.findtext(f"{WP}base_site_url") == BASE and channel.findtext("link") == BASE
    assert channel.findtext("title") == "Band", "the channel is named after the front page"
    authors = channel.findall(f"{WP}author")
    assert [a.findtext(f"{WP}author_login") for a in authors] == ["ann"]
    assert authors[0].findtext(f"{WP}author_email") == "", "no email unless --author-email-domain"
    terms = {(t.findtext(f"{WP}term_taxonomy"), t.findtext(f"{WP}term_slug")): t for t in channel.findall(f"{WP}term")}
    assert set(terms) == {("person", "ann"), ("person", "bob"), ("nav_menu", "main"), ("nav_menu", "footer")}
    assert terms[("person", "ann")].findtext(f"{WP}term_id") == str(TERM_IDS)
    assert "credentials-absent" in kinds(report, "/accounts/ann")


def test_item_counts_by_post_type_and_deterministic_ids(tmp_path):
    tool, _ = convert(tmp_path)
    root = parse(tool)
    counts = {}
    for item in items(root):
        counts[item.findtext(f"{WP}post_type")] = counts.get(item.findtext(f"{WP}post_type"), 0) + 1
    assert counts == {"gig": 2, "post": 3, "page": 1, "attachment": 6, "nav_menu_item": 5}
    ids = {item.findtext(f"{WP}post_id"): item.findtext(f"{WP}post_name") for item in items(root) if item.findtext(f"{WP}post_type") in ("gig", "post", "page")}
    assert ids[str(POST_IDS)] == "home", "aliases sort `/` first, so the front page is post 1001"
    assert ids[str(POST_IDS + 1)] == "first-gig"
    assert min(int(i.findtext(f"{WP}post_id")) for i in items(root, "attachment")) == ATTACHMENT_IDS
    again, _ = convert(tmp_path / "again")
    assert {i.findtext(f"{WP}post_id"): i.findtext(f"{WP}post_name") for i in items(parse(again))} == \
        {i.findtext(f"{WP}post_id"): i.findtext(f"{WP}post_name") for i in items(root)}


def test_draft_status_and_hidden_meta(tmp_path):
    tool, report = convert(tmp_path)
    root = parse(tool)
    draft = item_by_alias(root, "/posts/markdown-only")
    assert draft.findtext(f"{WP}status") == "draft", "meta.status 0 is a draft"
    assert draft.findtext(f"{WP}post_date") == "0000-00-00 00:00:00"
    assert "markdown-rendered" in kinds(report, "/posts/markdown-only") and "author-dropped" in kinds(report, "/posts/markdown-only")
    assert "<!-- wp:list -->" in content(draft) and "<strong>bold</strong>" in content(draft)
    secret = item_by_alias(root, "/gigs/secret-gig")
    assert secret.findtext(f"{WP}status") == "publish", "a hidden gig stays published"
    assert meta(secret)["hidden"] == ["1"]
    assert meta(item_by_alias(root, "/gigs/first-gig"))["hidden"] == ["0"]


# -- one gig term as a post ---------------------------------------------------


def test_gig_term_gets_thumbnail_dates_categories_meta_and_html_block(tmp_path):
    tool, report = convert(tmp_path)
    root = parse(tool)
    gig = item_by_alias(root, "/gigs/first-gig")
    assert gig.findtext(f"{WP}post_type") == "gig" and gig.findtext(f"{WP}post_name") == "first-gig"
    assert gig.findtext("link") == f"{BASE}/gig/first-gig/"
    assert gig.findtext(f"{WP}post_date") == "1986-12-19 00:00:00", "08:00 UTC is midnight in Los Angeles"
    assert gig.findtext(f"{WP}post_date_gmt") == "1986-12-19 08:00:00"
    assert gig.findtext("pubDate") == "Fri, 19 Dec 1986 08:00:00 +0000"
    assert gig.findtext("{http://purl.org/dc/elements/1.1/}creator") == "ann", "the only author stands in for a term with no owner"
    cats = [(c.get("domain"), c.get("nicename"), c.text) for c in gig.findall("category")]
    assert cats == [("person", "ann", "Ann"), ("person", "bob", "Bob")]
    m = meta(gig)
    assert m["venue"] == ["The Hall"] and m["gig_date"] == ["1986-12-19"]
    flyer = item_by_alias_attachment(root, "flyer.png")
    assert m["_thumbnail_id"] == [flyer.findtext(f"{WP}post_id")]
    assert flyer.findtext(f"{WP}post_parent") == gig.findtext(f"{WP}post_id"), "the attachment hangs off the first post that used it"
    assert meta(flyer)["_wp_attachment_image_alt"] == ["Flyer for the first gig"]
    body = content(gig)
    assert body.startswith("<!-- wp:html -->") and '<iframe src="https://archive.org/embed/first-gig"' in body
    assert m["player_html"][0].startswith("<p><iframe")
    assert json.loads(m["_toadshade_meta"][0])["source"] == "test:taxonomy_term/1"
    assert "asset-unreferenced" in kinds(report, "/gigs/first-gig"), "unused.png is still reported"
    assert not ({"fields-flattened", "slot-unmapped", "html-kept-raw"} & set(kinds(report, "/gigs/first-gig")))


def item_by_alias_attachment(root, name):
    for item in items(root, "attachment"):
        if any(v.endswith("/" + name) for k, v in ((m.findtext(f"{WP}meta_key"), m.findtext(f"{WP}meta_value")) for m in item.findall(f"{WP}postmeta")) if k == "_wp_attached_file"):
            return item
    raise KeyError(name)


def test_hidden_gig_gets_audio_block_link_meta_and_html_from_a_text_child(tmp_path):
    tool, _ = convert(tmp_path)
    root = parse(tool)
    secret = item_by_alias(root, "/gigs/secret-gig")
    tape = item_by_alias_attachment(root, "tape.mp3")
    m = meta(secret)
    assert m["mp3_id"] == [tape.findtext(f"{WP}post_id")]
    assert m["recording_url"] == ["https://youtu.be/abc123"], "an exporter's {input, video_id} dict is a link"
    body = content(secret)
    assert f'<!-- wp:audio {{"id":{tape.findtext(f"{WP}post_id")}}} -->' in body
    assert "<!-- wp:html -->" in body and "archive.org/embed/secret" in body
    assert secret.findtext(f"{WP}post_date") == "1987-07-04 00:00:00", "a bare date is midnight local"
    assert "_thumbnail_id" not in m


# -- a node with images, inline image and references -----------------------------


def test_post_gets_gallery_inline_image_rewrite_post_ref_and_details(tmp_path):
    tool, report = convert(tmp_path)
    root = parse(tool)
    hello = item_by_alias(root, "/posts/hello")
    assert hello.findtext("link") == f"{BASE}/hello/"
    flyer = item_by_alias_attachment(root, "flyer.png")
    other = item_by_alias_attachment(root, "other.png")
    photo = item_by_alias_attachment(root, "photo-1.png")
    body = content(hello)
    assert '<!-- wp:gallery {"linkTo":"none"} -->' in body
    assert f'"id":{flyer.findtext(f"{WP}post_id")}' in body and f'"id":{other.findtext(f"{WP}post_id")}' in body
    assert "/files/inline-images/" not in body, "the inline image is repointed"
    assert f'src="{BASE}/wp-content/uploads/toadshade/photo-1.png"' in body
    assert f'wp-image-{photo.findtext(f"{WP}post_id")}' in body
    m = meta(hello)
    assert m["_thumbnail_id"] == [flyer.findtext(f"{WP}post_id")], "the first gallery image is the featured image"
    assert m["gig_id"] == [item_by_alias(root, "/gigs/first-gig").findtext(f"{WP}post_id")]
    assert m["external_url"] == ["https://example.com/"]
    assert m["notes_id"] == [item_by_alias_attachment(root, "notes.txt").findtext(f"{WP}post_id")]
    assert [(c.get("domain"), c.get("nicename")) for c in hello.findall("category")] == [("person", "ann")]
    assert '<dl class="toadshade-fields">' in body and "Related" in body and "Listing" in body, "unmapped props survive as details"
    assert "fields-flattened" in kinds(report, "/posts/hello") and "file-linked" in kinds(report, "/posts/hello")
    assert hello.findtext("{http://purl.org/dc/elements/1.1/}creator") == "ann"
    assert hello.findtext(f"{WP}post_date_gmt") == "2021-06-21 01:32:14" and hello.findtext(f"{WP}post_date") == "2021-06-20 18:32:14"


def test_same_name_different_bytes_and_same_bytes_different_bundles(tmp_path):
    tool, _ = convert(tmp_path)
    root = parse(tool)
    names = sorted(meta(a)["_wp_attached_file"][0] for a in items(root, "attachment"))
    assert len(names) == 6 and "toadshade/flyer.png" in names
    impostor = [n for n in names if n.endswith("-flyer.png")]
    assert len(impostor) == 1, "collide's flyer.png has other bytes, so it gets a hash prefix"
    assert names.count("toadshade/other.png") == 1, "home and hello share one other.png"
    uploads = tool.uploads_dir / "toadshade"
    assert sorted(p.name for p in uploads.iterdir()) == sorted(Path(n).name for n in names)
    flyer = item_by_alias_attachment(root, "flyer.png")
    assert flyer.findtext(f"{WP}attachment_url") == f"{BASE}/wp-content/uploads/toadshade/flyer.png"
    assert flyer.findtext(f"{WP}status") == "inherit" and flyer.findtext("guid") == flyer.findtext(f"{WP}attachment_url")
    written = json.loads((tool.out_file.parent / "attachments.json").read_text())["attachments"]
    row = next(r for r in written if r["file"] == "toadshade/flyer.png")
    assert row["sha256"] == hashlib.sha256((TREE / "gigs/first-gig/assets/flyer.png").read_bytes()).hexdigest()
    assert row["id"] == int(flyer.findtext(f"{WP}post_id")) and row["mime"] == "image/png"


# -- the front page ------------------------------------------------------------


def test_front_page_is_a_page_with_hero_thumbnail_heading_and_front_page_txt(tmp_path):
    tool, report = convert(tmp_path)
    root = parse(tool)
    home = item_by_alias(root, "/")
    assert home.findtext(f"{WP}post_type") == "page" and home.findtext(f"{WP}post_name") == "home"
    assert home.findtext("link") == BASE + "/"
    assert meta(home)["_thumbnail_id"] == [item_by_alias_attachment(root, "other.png").findtext(f"{WP}post_id")]
    body = content(home)
    assert body.startswith('<!-- wp:heading -->\n<h2 class="wp-block-heading">New album</h2>')
    assert "<!-- wp:paragraph -->\n<p>Out now.</p>" in body
    assert "menu" not in body and "view" not in body
    assert (tool.out_file.parent / "front-page.txt").read_text().strip() == home.findtext(f"{WP}post_id")
    k = kinds(report, "/")
    assert k.count("placed-by-theme") == 2 and "prop-ignored" in k and "date-missing" in k


# -- menus and redirects ---------------------------------------------------------


def test_menus_become_nav_menu_items(tmp_path):
    tool, report = convert(tmp_path)
    root = parse(tool)
    menu_items = items(root, "nav_menu_item")
    by_title = {i.findtext("title"): i for i in menu_items}
    assert sorted(by_title) == ["About the band", "Hello", "Home", "Label", "Photos"], "the hidden child `Drafts` is left out"
    home = by_title["Home"]
    assert [(c.get("domain"), c.get("nicename")) for c in home.findall("category")] == [("nav_menu", "main")]
    assert meta(home)["_menu_item_type"] == ["custom"] and meta(home)["_menu_item_url"] == [BASE + "/"]
    assert home.findtext(f"{WP}menu_order") == "1" and by_title["Hello"].findtext(f"{WP}menu_order") == "2"
    hello = meta(by_title["Hello"])
    assert hello["_menu_item_type"] == ["post_type"] and hello["_menu_item_object"] == ["post"]
    assert hello["_menu_item_object_id"] == [item_by_alias(root, "/posts/hello").findtext(f"{WP}post_id")]
    assert meta(by_title["Photos"])["_menu_item_url"] == [BASE + "/photos/"], "a Views path becomes a custom link"
    assert meta(by_title["Label"])["_menu_item_url"] == ["https://example.com/label"]
    assert [c.get("nicename") for c in by_title["About the band"].findall("category")] == ["footer"]
    assert kinds(report, "(tree)") == ["menu-link-flattened"], "Hello's hidden child Drafts: children are not written"
    _, report2 = convert(tmp_path / "nosite", site=None)
    assert "menus-skipped" in kinds(report2, "(tree)")


def test_redirects_json_lists_moved_aliases(tmp_path):
    tool, _ = convert(tmp_path)
    rows = {r["from"]: r for r in json.loads((tool.out_file.parent / "redirects.json").read_text())["redirects"]}
    assert rows["/gigs/first-gig"]["to"] == "/gig/first-gig/" and rows["/gigs/first-gig"]["why"] == "alias moved"
    assert rows["/posts/hello"]["to"] == "/hello/"
    assert "/" not in rows and "/people/ann" not in rows, "the front page and terms whose path did not move need no redirect"
    assert set(rows) == {"/gigs/first-gig", "/gigs/secret-gig", "/posts/hello", "/posts/collide", "/posts/markdown-only"}


# -- the gig merge -----------------------------------------------------------------


def gig_node(alias, title, extra_props=None, body="Extra words from the node.", image="flyer.png"):
    return {
        "toadshade": "0.1", "slug": alias.rsplit("/", 1)[-1], "title": title, "alias": alias,
        "components": [{
            "id": "s1", "type": "node-gig",
            "props": {"title": title, "field_venue": "Node venue", "field_date": "1986-12-19T08:00:00", **(extra_props or {})},
            "slots": {
                "field_image": [{"id": "s2", "type": "image", "props": {"image": {"$asset": f"assets/{image}", "alt": ""}}}],
                "body": [{"id": "s3", "type": "text", "props": {"body": body, "body_html": f"<p>{body}</p>", "format": "filtered_html"}}],
                "field_iframe": [{"id": "s4", "type": "embed", "props": {"url": "https://archive.org/embed/first-gig", "provider": "archive.org",
                                                                          "body_html": "<p><iframe src=\"https://archive.org/embed/first-gig\" width=\"100%\"></iframe></p>", "format": "iframable"}}],
            },
        }],
        "meta": {"source": "test:node/70", "entity_type": "node", "bundle": "gig", "id": 70, "status": 0, "created": "2022-02-02T06:57:45+00:00", "uid": "/accounts/ann"},
    }


def write_bundle(root: Path, directory: str, data: dict, assets: dict):
    target = root / directory
    target.mkdir(parents=True)
    (target / f"{target.name}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    (target / f"{target.name}.md").write_text(f"# {data['title']}\n", encoding="utf-8")
    for rel, blob in assets.items():
        (target / rel).parent.mkdir(parents=True, exist_ok=True)
        (target / rel).write_bytes(blob)


def test_duplicate_gig_nodes_merge_by_slug_and_by_redirect(tmp_path):
    tree = tmp_path / "tree"
    shutil.copytree(TREE, tree)
    flyer = (TREE / "gigs/first-gig/assets/flyer.png").read_bytes()
    write_bundle(tree, "gigs/first-gig-1", gig_node("/gigs/first-gig-1", "First Gig", {"field_people": ["/people/bob", "/people/ann"]}), {"assets/flyer.png": flyer})
    write_bundle(tree, "gigs/old-name", gig_node("/gigs/old-name", "Secret Gig", body="Words for the secret gig.", image="other.png"),
                 {"assets/other.png": (TREE / "home/assets/other.png").read_bytes()})
    write_bundle(tree, "gigs/loner", gig_node("/gigs/loner", "Loner", body="Nobody to merge into."), {"assets/flyer.png": flyer})
    site = tmp_path / "site"
    shutil.copytree(SITE, site)
    (site / "redirects.json").write_text(json.dumps({"redirects": [
        {"from": "/gigs/old-name", "to": "/gigs/secret-gig"},
        {"from": "/old-hello", "to": "/posts/hello"},
        {"from": "/nowhere", "to": "/posts/gone"},
    ]}), encoding="utf-8")
    tool, report = convert(tmp_path, tree=tree, site=site)
    root = parse(tool)
    gigs = items(root, "gig")
    assert sorted(g.findtext(f"{WP}post_name") for g in gigs) == ["first-gig", "loner", "secret-gig"], "two nodes merged, one stands alone"
    first = item_by_alias(root, "/gigs/first-gig")
    body = content(first)
    assert "Extra words from the node." in body
    assert body.count("archive.org/embed/first-gig") == 1, "the node's player is the term's player; written once"
    assert body.count("wp:image") == 0, "the node's flyer is already the featured image"
    assert [c.get("nicename") for c in first.findall("category")] == ["ann", "bob"], "members are the union"
    m = meta(first)
    assert m["venue"] == ["The Hall"], "the term's value wins over the node's"
    merged = json.loads(m["_toadshade_merged"][0])
    assert merged == [{"alias": "/gigs/first-gig-1", "source": "test:node/70", "status": 0, "matched_by": "slug"}]
    secret = item_by_alias(root, "/gigs/secret-gig")
    assert "Words for the secret gig." in content(secret)
    assert json.loads(meta(secret)["_toadshade_merged"][0])[0]["matched_by"] == "redirect"
    assert meta(secret)["_thumbnail_id"] == [item_by_alias_attachment(root, "other.png").findtext(f"{WP}post_id")], "a cover only if the term had none"
    assert first.findtext(f"{WP}status") == "publish", "an unpublished duplicate does not unpublish its term"
    assert kinds(report, "/gigs/first-gig-1") == ["gig-merged"] and kinds(report, "/gigs/old-name") == ["gig-merged"]
    rows = {r["from"]: r["to"] for r in json.loads((tool.out_file.parent / "redirects.json").read_text())["redirects"]}
    assert rows["/gigs/first-gig-1"] == "/gig/first-gig/" and rows["/gigs/old-name"] == "/gig/secret-gig/"
    assert rows["/old-hello"] == "/hello/", "the source site's redirect table follows the page to its new path"
    assert "/nowhere" not in rows and "redirect-skipped" in kinds(report, "(tree)")
    loner = item_by_alias(root, "/gigs/loner")
    assert loner.findtext(f"{WP}status") == "draft" and "wp:image" not in content(loner) and meta(loner)["venue"] == ["Node venue"]


# -- building blocks -----------------------------------------------------------------


def test_top_level_splitter_and_dates():
    spans = _TopLevelSplitter('<p>One</p>\n\n<ul>\n\t<li>a <img src="x.png"></li>\n</ul>\nloose text<h3 class="x">H</h3><img src="y.png"/>').split()
    assert [tag for tag, _ in spans] == ["p", "ul", "#text", "h3", "img"]
    assert _TopLevelSplitter("<p>open<div>never closed</p>").split() is None
    assert _TopLevelSplitter("<p>&nbsp;</p>\n&nbsp;\n<p>x</p>").split()[1][0] == "p", "entity-only text between elements is not a chunk"
    assert wp_dates("1986-12-19T08:00:00", "America/Los_Angeles") == ("1986-12-19 00:00:00", "1986-12-19 08:00:00")
    assert wp_dates("2021-06-21T01:32:14+00:00", "America/Los_Angeles") == ("2021-06-20 18:32:14", "2021-06-21 01:32:14")
    assert wp_dates("1987-07-04", "America/Los_Angeles") == ("1987-07-04 00:00:00", "1987-07-04 00:00:00")
    assert wp_dates("not a date", None) is None and wp_dates(None, None) is None


def test_mapping_loads_and_rejects_unknown_types():
    mapping = WxrMapping.load(MAPPING)
    assert mapping.bundle_spec("taxonomy_term-gig").post_type == "gig"
    assert mapping.bundle_spec("node-gig", "gig").merge_into == "taxonomy_term-gig"
    assert mapping.field_spec("field_date").post_date and mapping.field_spec("field_date").key == "gig_date"
    assert mapping.permalink("gig", "x") == "/gig/x/" and mapping.permalink("bio", "x") == "/bio/x/" and mapping.permalink("post", "x") == "/x/"
    assert mapping.term_permalink("person", "ann") == "/people/ann/" and mapping.term_permalink("tag", "t") == "/tag/t/"
    with pytest.raises(ValueError):
        WxrMapping.from_dict({"fields": {"field_x": {"type": "blob"}}})
    assert WxrMapping.from_dict({"fields": {"field_venue": {"type": "meta"}}}).field_spec("field_venue").key == "venue", "the key defaults to the name without field_"


# -- the command line ----------------------------------------------------------------


def test_cli(tmp_path, capsys):
    out = tmp_path / "cli" / "site.wxr"
    code = main([str(TREE), str(out), "--mapping", str(MAPPING), "--site-dir", str(SITE), "--base-url", BASE,
                 "--uploads-dir", str(tmp_path / "cli" / "uploads"), "--author-email-domain", "example.invalid",
                 "--site-title", "CLI", "--report", str(tmp_path / "cli" / "REPORT.md"), "--clean", "-q"])
    captured = capsys.readouterr()
    assert code == 0 and "record(s) written" in captured.err and captured.out == ""
    root = ET.parse(out).getroot()
    assert root.find("channel").findtext("title") == "CLI"
    assert root.find("channel").find(f"{WP}author").findtext(f"{WP}author_email") == "ann@example.invalid"
    report = (tmp_path / "cli" / "REPORT.md").read_text()
    assert report.startswith("# toadshade-to-wxr: mapping report") and "| `gig-merged`" not in report and "| `placed-by-theme` | 2 |" in report
    assert (tmp_path / "cli" / "uploads" / "toadshade" / "flyer.png").is_file()
    code = main([str(TREE), str(tmp_path / "only" / "s.wxr"), "--mapping", str(MAPPING), "--base-url", BASE, "--only", "/posts/hello"])
    assert code == 0 and "/posts/hello" in capsys.readouterr().out
    only = ET.parse(tmp_path / "only" / "s.wxr").getroot()
    assert [i.findtext(f"{WP}post_type") for i in only.iter("item") if i.findtext(f"{WP}post_type") != "attachment"] == ["post"]
    assert main([str(TREE), str(tmp_path / "bad.wxr"), "--mapping", str(tmp_path / "missing.json")]) == 2
    assert main([str(tmp_path / "empty"), str(tmp_path / "x.wxr")]) == 1


# -- round trip ------------------------------------------------------------------------


def test_round_trip_through_wordpress_to_toadshade(tmp_path):
    tool, _ = convert(tmp_path)
    back = tmp_path / "back"
    exporter = WordPressToToadshade(str(tool.out_file), str(back), uploads_dir=str(tool.uploads_dir), front_page=POST_IDS)
    written = list(exporter.export(render=False))
    assert len(written) == 6, "2 gigs, 3 posts and the front page; attachments and menu items are not pages"
    bundles = {}
    for path in written:
        data = json.loads((path / f"{path.name}.json").read_text(encoding="utf-8"))
        bundles[data["alias"]] = data
    assert set(bundles) == {"/", "/gig/first-gig", "/gig/secret-gig", "/hello", "/collide", "/markdown-only"}
    assert bundles["/gig/first-gig"]["title"] == "First Gig"
    first = bundles["/gig/first-gig"]["components"]
    assert first[0]["type"] == "gig" and first[0]["props"]["featured_image"]["$asset"] == "assets/flyer.png"
    assert first[0]["props"]["person"] == ["Ann", "Bob"]
    assert [c["type"] for c in first[1:]] == ["wp-html"]
    hello = bundles["/hello"]["components"]
    types = [c["type"] for c in hello]
    assert "wp-gallery" in types and "wp-paragraph" in types and "wp-html" in types
    gallery = next(c for c in hello if c["type"] == "wp-gallery")
    images = gallery["slots"]["inner_blocks"]
    assert [c["type"] for c in images] == ["wp-image", "wp-image"] and images[0]["props"]["image"]["$asset"].startswith("assets/")
    assert (back / "content/post/hello/assets/flyer.png").read_bytes() == (TREE / "gigs/first-gig/assets/flyer.png").read_bytes()
    assert bundles["/"]["components"][0]["type"] == "page" and bundles["/markdown-only"]["meta"]["status"] == "draft"
