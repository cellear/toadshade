"""Build the second synthetic WordPress export: classic content made of
shortcodes, the way a WPBakery (Visual Composer) site with a theme shortcode
pack writes it. Modelled on a real 2017 agency site whose pages are nothing
but `[vc_row]`s, base64 `[vc_raw_html]` blocks and `[ut_*]` elements.

Writes, next to this script:

    wordpress-shortcodes.wxr.xml   a WXR 1.2 export (agency.example.com)
    wordpress-uploads/2025/03/     three more small PNGs, shared with the
                                   first fixture's uploads directory

Regenerate after editing:

    python3 tests/fixtures/make_wordpress_shortcodes_wxr.py
"""

import base64
import sys
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from make_drupal10 import png  # noqa: E402
from make_wordpress_wxr import cdata, item as _item  # noqa: E402

SITE = "https://agency.example.com"
UPLOADS = f"{SITE}/wp-content/uploads"


def raw_html(markup: str) -> str:
    """What WPBakery stores inside [vc_raw_html]: base64(rawurlencode(html))."""
    return base64.b64encode(quote(markup, safe="").encode("utf-8")).decode("ascii")


def item(*args, **kwargs) -> str:
    # The shared helper hard-codes the first fixture's site in the guid.
    return _item(*args, **kwargs).replace("https://woods.example.com/?p=", f"{SITE}/?p=")


HERO = raw_html(
    '<div class="hero-img-wrap">\n<div class="lmno">\n<h2>WELCOME</h2>\n<h1>How Can We Help?</h1>\n'
    "<p>A strategic marketing firm applying tried and true principles.</p>\n</div>\n"
    f'  <img src="{UPLOADS}/2025/03/hero.png">\n</div>'
)
# Unpadded base64, as WPBakery writes it when the length is not a multiple of 4.
TEAM_CARD = raw_html(
    '<div class="team-member-img"><a href="meet-the-team/#bio-nancy-king">'
    '<img src="/wp-content/uploads/2025/03/team.png" /></a></div>\n'
    '<h2 class="team-member"><a href="meet-the-team/#bio-nancy-king">Nancy King</a></h2>\n'
    '<p class="team-member-txt">Principal</p>'
).rstrip("=")

FRONT_PAGE = (
    '[vc_row full_width="stretch_row_content_no_spaces" full_height="yes" '
    f'css=".vc_custom_1671053069049{{padding-top: 15px !important;background-image: url({UPLOADS}/2025/03/pier.png?id=55) '
    '!important;background-size: cover !important;}"][vc_column]'
    f"[vc_raw_html css=\"\"]{HERO}[/vc_raw_html][/vc_column][/vc_row]\n"
    '[vc_row full_width="stretch_row" el_class="services"][vc_column width="1/4"]'
    '[vc_single_image image="3843" img_size="120x120" alignment="center"]'
    '[vc_custom_heading text="Brand &amp; Strategy" font_container="tag:h2|font_size:3em|text_align:center|color:%23ffffff" '
    'google_fonts="font_family:Raleway%3A100%2C100italic" use_theme_fonts="yes"]'
    '[vc_column_text css=".vc_custom_1{padding-bottom: 20px !important;}"]We find the <strong>angle</strong>.\n\n'
    'Then we press it.[/vc_column_text][/vc_column]'
    '[vc_column width="3/4"][vc_raw_html el_class="team-member"]'
    f"{TEAM_CARD}[/vc_raw_html][/vc_column][/vc_row]"
)

SERVICES = (
    '[ut_title_divider margin_top="30"]What we do[/ut_title_divider]\n'
    "[ut_one_half]\n"
    '[ut_service_column icon="fa-plane" headline="Branding" color="#ffffff" background="#EB005D" width="third" last="false"]'
    "Names, marks and <em>voice</em>.[/ut_service_column]\n"
    "[/ut_one_half]\n"
    "[ut_one_half_last]\n"
    '[ut_count_up to="1270" icon="fa-users" color="#222222" width="fourth" last="true"]Clients served[/ut_count_up]\n'
    "[/ut_one_half_last]\n"
    '[ut_animated_image size="full" align="center" image="3791" effect="none"]\n'
    "Prices from [TBD] per hour, see [[vc_row]] for the markup we use.\n"
    '[contact-form-7 id="3715" title="Contact form 1"]'
)

ARTICLE = (
    "&nbsp;\n"
    '[caption id="attachment_4440" align="alignnone" width="1254"]'
    f'<img class="alignnone size-full wp-image-4440" src="{UPLOADS}/2025/03/ar-hero.png" alt="Augmented reality street view" '
    'width="1254" height="836" /> AR information about nearby businesses.[/caption]\n\n'
    "Much of the conversation today concerning augmented reality centers on the user.\n\n"
    "<strong>We're not quite there. Yet.</strong>"
)

SHORTCODE_BLOCK = (
    "<!-- wp:paragraph -->\n<p>Our icon:</p>\n<!-- /wp:paragraph -->\n\n"
    '<!-- wp:shortcode -->\n[vc_single_image image="3843"]\n<!-- /wp:shortcode -->'
)


def wxr() -> str:
    head = f"""<?xml version="1.0" encoding="UTF-8" ?>
<!-- generator="WordPress/7.1" created="2026-10-31 18:00" -->
<rss version="2.0"
\txmlns:excerpt="http://wordpress.org/export/1.2/excerpt/"
\txmlns:content="http://purl.org/rss/1.0/modules/content/"
\txmlns:wfw="http://wellformedweb.org/CommentAPI/"
\txmlns:dc="http://purl.org/dc/elements/1.1/"
\txmlns:wp="http://wordpress.org/export/1.2/"
>
<channel>
\t<title>Agency</title>
\t<link>{SITE}</link>
\t<description></description>
\t<language>en-US</language>
\t<wp:wxr_version>1.2</wp:wxr_version>
\t<wp:base_site_url>{SITE}</wp:base_site_url>
\t<wp:base_blog_url>{SITE}</wp:base_blog_url>
\t<wp:author><wp:author_id>2</wp:author_id><wp:author_login>{cdata('ranger-jo')}</wp:author_login><wp:author_email>{cdata('jo@example.org')}</wp:author_email><wp:author_display_name>{cdata('Ranger Jo')}</wp:author_display_name></wp:author>
\t<wp:category><wp:term_id>1</wp:term_id><wp:category_nicename>{cdata('uncategorized')}</wp:category_nicename><wp:category_parent>{cdata('')}</wp:category_parent><wp:cat_name>{cdata('Uncategorized')}</wp:cat_name></wp:category>
\t<generator>https://wordpress.org/?v=7.1</generator>
"""
    items = [
        item(3843, "seo-icon", f"{SITE}/seo-icon/", "attachment", status="inherit", name="seo-icon",
             attachment_url=f"{UPLOADS}/2025/03/seo-icon.png",
             postmeta=[("_wp_attached_file", "2025/03/seo-icon.png"),
                       ("_wp_attachment_image_alt", "Magnifying glass icon")]),
        item(3791, "team", f"{SITE}/team-photo/", "attachment", status="inherit", name="team-photo",
             attachment_url=f"{UPLOADS}/2025/03/team.png",
             postmeta=[("_wp_attached_file", "2025/03/team.png")]),
        item(4440, "ar-hero", f"{SITE}/ar-hero/", "attachment", status="inherit", name="ar-hero",
             attachment_url=f"{UPLOADS}/2025/03/ar-hero.png",
             postmeta=[("_wp_attached_file", "2025/03/ar-hero.png"),
                       ("_wp_attachment_image_alt", "Augmented reality street view")]),
        item(55, "pier", f"{SITE}/pier/", "attachment", status="inherit", name="pier",
             attachment_url=f"{UPLOADS}/2025/03/pier.png",
             postmeta=[("_wp_attached_file", "2025/03/pier.png")]),
        item(3712, "Front Page", f"{SITE}/front-page/", "page", name="front-page", content=FRONT_PAGE,
             postmeta=[("_wpb_vc_editor_type", "classic"), ("ut_page_type", "page")]),
        item(53, "Services", f"{SITE}/services/", "page", name="services", content=SERVICES),
        item(4439, "Marketing Primer", f"{SITE}/2018/11/30/marketing-primer/", "post",
             name="marketing-primer", content=ARTICLE, date="2018-11-30 10:00:00",
             terms=[("category", "uncategorized", "Uncategorized")]),
        item(4809, "Sample Page", f"{SITE}/sample-page/", "page", name="sample-page", content=SHORTCODE_BLOCK),
    ]
    return head + "".join(items) + "</channel>\n</rss>\n"


def main():
    (HERE / "wordpress-shortcodes.wxr.xml").write_text(wxr(), encoding="utf-8")
    uploads = HERE / "wordpress-uploads"
    for relative, rgb in [("2025/03/seo-icon.png", (235, 0, 93)), ("2025/03/team.png", (34, 34, 34)),
                          ("2025/03/ar-hero.png", (52, 152, 219)), ("2025/03/pier.png", (241, 241, 241)),
                          ("2025/03/hero.png", (200, 180, 120))]:
        path = uploads / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(png(rgb))
    print(f"wrote {HERE / 'wordpress-shortcodes.wxr.xml'} and {uploads}/2025/03")


if __name__ == "__main__":
    main()
