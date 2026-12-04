"""Tests for the shortcode half of wordpress-to-toadshade: WPBakery rows,
base64 raw HTML, theme shortcode packs, `[caption]`, the Shortcode block,
and the `--front-page` and `--ids` options.

Runs against `fixtures/wordpress-shortcodes.wxr.xml` (see
`fixtures/make_wordpress_shortcodes_wxr.py`) and the shared
`fixtures/wordpress-uploads/`. No WordPress, no network.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from toadshade import Bundle, find_bundles, validate_bundle  # noqa: E402
from toadshade.importers.wordpress import (  # noqa: E402
    WordPressToToadshade,
    decode_raw_html,
    font_container,
    main,
    parse_shortcode_attrs,
    parse_shortcodes,
    shortcode_type,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
WXR = FIXTURES / "wordpress-shortcodes.wxr.xml"
UPLOADS = FIXTURES / "wordpress-uploads"


@pytest.fixture
def root(tmp_path):
    """The content root of a URL-layout export; see test_drupal.py."""
    tree = tmp_path / "tree"
    list(WordPressToToadshade(WXR, tree, uploads_dir=UPLOADS, front_page=3712, layout="url").export())
    return tree / "content"


def bundle(root, relative) -> dict:
    return Bundle.load(root / relative).data


def walk(component):
    yield component
    for children in (component.get("slots") or {}).values():
        for child in children:
            yield from walk(child)


# -- grammar ----------------------------------------------------------------


def test_parse_shortcode_attrs_all_forms():
    named, positional = parse_shortcode_attrs(
        """image="3843" width='1/4' last=true "quoted positional" bare css=".vc_custom_1{padding: 0 !important;}" """)
    assert named == {"image": "3843", "width": "1/4", "last": "true",
                     "css": ".vc_custom_1{padding: 0 !important;}"}
    assert positional == ["quoted positional", "bare"]


def test_parse_shortcodes_nesting_text_and_self_closing():
    nodes = parse_shortcodes('<p>Intro</p>[vc_row el_class="x"][vc_column width="1/2"]Hello [ut_button link="#"]Go[/ut_button] there'
                             '[/vc_column][vc_single_image image="3843"][/vc_row]Outro')
    assert [n["name"] for n in nodes] == [None, "vc_row", None]
    assert nodes[0]["text"] == "<p>Intro</p>" and nodes[2]["text"] == "Outro"
    row = nodes[1]
    assert row["attrs"] == {"el_class": "x"} and not row["self_closing"]
    assert [n["name"] for n in row["content"]] == ["vc_column", "vc_single_image"]
    column = row["content"][0]
    assert column["inner"] == 'Hello [ut_button link="#"]Go[/ut_button] there'
    assert [n["name"] for n in column["content"]] == [None, "ut_button", None]
    assert column["content"][1]["inner"] == "Go"
    image = row["content"][1]
    assert image["self_closing"] and image["attrs"] == {"image": "3843"}


def test_unknown_brackets_stay_text_unless_closed_or_void():
    nodes = parse_shortcodes("Prices from [TBD] per hour. [custom]x[/custom] and [thing /] done.")
    assert [n["name"] for n in nodes] == [None, "custom", None, "thing", None]
    assert nodes[0]["text"] == "Prices from [TBD] per hour. "
    assert nodes[1]["inner"] == "x" and nodes[3]["self_closing"]


def test_escaped_shortcodes_lose_one_bracket_layer():
    nodes = parse_shortcodes("Use [[vc_row]] and [[ut_button link='#']Go[/ut_button]] in the editor.")
    assert [n["name"] for n in nodes] == [None]
    assert nodes[0]["text"] == "Use [vc_row] and [ut_button link='#']Go[/ut_button] in the editor."


def test_unclosed_known_opener_is_self_closing_and_stray_closer_is_text():
    nodes = parse_shortcodes('[ut_animated_image image="3791"]\ntext[/vc_row]')
    assert nodes[0]["name"] == "ut_animated_image" and nodes[0]["self_closing"]
    assert nodes[1]["text"] == "\ntext[/vc_row]"
    assert parse_shortcodes("") == [{"name": None, "text": ""}]
    assert parse_shortcodes("<p>no shortcodes</p>") == [{"name": None, "text": "<p>no shortcodes</p>"}]


def test_decode_raw_html_with_and_without_padding():
    assert decode_raw_html("JTNDcCUzRWhpJTNDJTJGcCUzRQ==") == "<p>hi</p>"
    assert decode_raw_html("JTNDcCUzRWhpJTNDJTJGcCUzRQ") == "<p>hi</p>"
    assert decode_raw_html(" JTNDcCUzRWhp\nJTNDJTJGcCUzRQ ") == "<p>hi</p>"
    assert decode_raw_html("") == ""
    assert decode_raw_html("not base64!!") is None


def test_helpers():
    assert shortcode_type("vc_row") == "shortcode-vc_row"
    assert font_container("tag:h2|font_size:3em|text_align:center|color:%23ffffff") == {
        "tag": "h2", "font_size": "3em", "text_align": "center", "color": "#ffffff"}


# -- the export -------------------------------------------------------------


def test_every_bundle_is_valid_and_only_alt_warnings(root):
    bundles = list(find_bundles(root))
    assert len(bundles) == 4
    for b in bundles:
        report = validate_bundle(b)
        assert report.ok, (b.path, report.errors)
        for warning in report.warnings:
            assert "alt" in str(warning).lower(), (b.path, warning)


def test_front_page_option_files_the_page_at_home(root):
    data = bundle(root, "home")
    assert data["alias"] == "/" and data["title"] == "Front Page"
    assert data["meta"]["link"] == "https://agency.example.com/front-page/", "the permalink is still recorded"


def test_wpbakery_rows_become_nested_shortcode_components(root):
    components = bundle(root, "home")["components"]
    assert [c["type"] for c in components] == ["page", "shortcode-vc_row", "shortcode-vc_row"]
    hero_row = components[1]
    assert hero_row["props"]["full_width"] == "stretch_row_content_no_spaces"
    assert hero_row["props"]["background_image"] == {"$asset": "assets/pier.png", "alt": ""}
    assert "background-image" in hero_row["props"]["css"], "the css string is kept too"
    [column] = hero_row["slots"]["content"]
    assert column["type"] == "shortcode-vc_column"
    [raw] = column["slots"]["content"]
    assert raw["type"] == "text" and raw["label"] == "Raw HTML (vc_raw_html)"
    assert raw["props"]["body"].startswith("## WELCOME\n\n# How Can We Help?")
    assert raw["props"]["body_html"].startswith('<div class="hero-img-wrap">')
    assert raw["slots"]["images"][0]["props"]["image"]["$asset"] == "assets/hero.png"
    assert (root / "home/assets/hero.png").exists() and (root / "home/assets/pier.png").exists()


def test_single_image_heading_and_column_text(root):
    second_row = bundle(root, "home")["components"][2]
    left, right = second_row["slots"]["content"]
    assert left["props"]["width"] == "1/4"
    image, heading, text = left["slots"]["content"]
    assert image["type"] == "shortcode-vc_single_image"
    assert image["props"]["image"] == {"$asset": "assets/seo-icon.png", "alt": "Magnifying glass icon"}
    assert image["props"]["img_size"] == "120x120"
    assert heading["type"] == "shortcode-vc_custom_heading"
    assert heading["props"]["heading"] == "Brand & Strategy" and heading["props"]["level"] == 2
    assert "text" not in heading["props"]
    assert text["type"] == "shortcode-vc_column_text"
    assert text["props"]["body"] == "We find the **angle**.\n\nThen we press it."
    assert text["props"]["body_html"] == "<p>We find the <strong>angle</strong>.</p>\n<p>Then we press it.</p>"
    [card] = right["slots"]["content"]
    assert card["type"] == "text" and card["props"]["el_class"] == "team-member"
    assert "Nancy King" in card["props"]["body"], "unpadded base64 decodes"
    assert card["slots"]["images"][0]["props"]["image"]["$asset"] == "assets/team.png", \
        "a root-relative /wp-content/uploads URL inside raw HTML is copied in"
    assert "(assets/team.png)" in card["props"]["body"]


def test_theme_shortcodes_text_runs_and_literal_brackets(root):
    components = bundle(root, "services")["components"]
    types = [c["type"] for c in components]
    assert types == ["page", "shortcode-ut_title_divider", "shortcode-ut_one_half", "shortcode-ut_one_half_last",
                     "shortcode-ut_animated_image", "text", "shortcode-contact-form-7"]
    divider = components[1]
    assert divider["props"] == {"margin_top": "30", "body": "What we do", "body_html": "What we do"}
    [service] = components[2]["slots"]["content"]
    assert service["type"] == "shortcode-ut_service_column"
    assert service["props"]["icon"] == "fa-plane", "an icon-font name is not an image"
    assert service["props"]["headline"] == "Branding"
    assert service["props"]["body"] == "Names, marks and *voice*."
    [count] = components[3]["slots"]["content"]
    assert count["props"]["to"] == "1270" and count["props"]["body"] == "Clients served"
    animated = components[4]
    assert animated["props"]["image"] == {"$asset": "assets/team.png", "alt": "team"}, \
        "an unclosed opener is self-closing; its attachment id resolves; alt falls back to the title"
    text = components[5]
    assert text["props"]["body"] == "Prices from [TBD] per hour, see [vc_row] for the markup we use."
    assert components[6]["props"] == {"id": "3715", "title": "Contact form 1"}


def test_classic_caption_keeps_image_and_caption(root):
    components = bundle(root, "2018/11/30/marketing-primer")["components"]
    assert [c["type"] for c in components] == ["post", "shortcode-caption", "text"]
    caption = components[1]
    assert caption["props"]["image"] == {"$asset": "assets/ar-hero.png", "alt": "Augmented reality street view"}
    assert caption["props"]["id"] == "attachment_4440" and caption["props"]["width"] == "1254"
    assert caption["props"]["body"] == "![Augmented reality street view](assets/ar-hero.png) AR information about nearby businesses."
    assert caption["slots"]["images"][0]["props"]["image"]["$asset"] == "assets/ar-hero.png"
    assert components[2]["props"]["body"].startswith("Much of the conversation")


def test_shortcode_block_is_classic_content(root):
    components = bundle(root, "sample-page")["components"]
    assert [c["type"] for c in components] == ["page", "wp-paragraph", "shortcode-vc_single_image"]
    assert components[2]["props"]["image"]["$asset"] == "assets/seo-icon.png"


def test_component_ids_unique_and_markdown_joins(root):
    for b in find_bundles(root):
        ids = [c["id"] for top in b.data["components"] for c in walk(top)]
        assert len(ids) == len(set(ids))
        markdown = b.md_path.read_text()
        for component_id in ids:
            assert f"`{component_id}`" in markdown


def test_without_uploads_dir_attributes_are_left_alone(tmp_path):
    root = tmp_path / "tree" / "content"
    list(WordPressToToadshade(WXR, tmp_path / "tree", layout="url").export(render=False))
    hero_row = bundle(root, "front-page")["components"][1]
    assert hero_row["props"]["background_image_url"] == "https://agency.example.com/wp-content/uploads/2025/03/pier.png"
    image = bundle(root, "sample-page")["components"][2]
    assert image["props"]["image"] == "3843"
    for b in find_bundles(root):
        assert validate_bundle(b).ok


def test_ids_option_selects_items(tmp_path):
    root = tmp_path / "content"
    written = list(WordPressToToadshade(WXR, root, ids=[53, 4439]).export(render=False))
    assert len(written) == 2
    assert {b.data["meta"]["post_id"] for b in find_bundles(root)} == {53, 4439}


def test_skip_postmeta_prefixes(tmp_path):
    kept = tmp_path / "kept"
    list(WordPressToToadshade(WXR, kept, ids=[3712], layout="url").export(render=False))
    assert bundle(kept, "content/front-page")["meta"]["postmeta"] == {"ut_page_type": "page"}, \
        "underscore keys are always internal; a theme's keys are kept by default"
    skipped = tmp_path / "skipped"
    list(WordPressToToadshade(WXR, skipped, ids=[3712], skip_postmeta=["ut_"], layout="url").export(render=False))
    assert "postmeta" not in bundle(skipped, "content/front-page")["meta"]


def test_cli_front_page_and_ids(tmp_path):
    root = tmp_path / "tree" / "content"
    assert main([str(tmp_path / "tree"), str(WXR), "--uploads-dir", str(UPLOADS), "--front-page", "3712",
                 "--ids", "3712,53", "--skip-postmeta", "ut_,slide_template", "--layout", "url",
                 "--no-render"]) == 0
    assert "postmeta" not in bundle(root, "home")["meta"]
    assert (root / "home/home.json").exists() and (root / "services/services.json").exists()
    assert len(list(find_bundles(root))) == 2
