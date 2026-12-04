"""Tests for the pelican-to-toadshade exporter.

Everything here runs against `fixtures/pelican-site/`, a synthetic Pelican
project (see `fixtures/make_pelican_site.py`). No Pelican, no network.
"""

import datetime as dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from toadshade import Bundle, find_bundles, validate_bundle  # noqa: E402
from toadshade.importers.pelican import (  # noqa: E402
    PelicanSite,
    PelicanToToadshade,
    alias_from_url,
    git_info,
    main,
    parse_date,
    pelican_slugify,
    placement_path,
    process_metadata,
    read_settings,
    split_header,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SITE = FIXTURES / "pelican-site"

try:
    import markdown  # noqa: F401

    HAVE_MARKDOWN = True
except ImportError:
    HAVE_MARKDOWN = False


@pytest.fixture
def root(tmp_path):
    """The content root of a URL-layout export; see test_drupal.py."""
    tree = tmp_path / "tree"
    list(PelicanToToadshade(SITE, tree, git=False, layout="url").export())
    return tree / "content"


def bundle(root, relative) -> dict:
    return Bundle.load(root / relative).data


def body_of(data: dict) -> dict:
    return data["components"][0]["slots"]["body"][0]


# -- settings and the header grammar ------------------------------------------


def test_read_settings_starts_from_pelicans_defaults():
    defaults = read_settings(None)
    assert defaults["ARTICLE_URL"] == "{slug}.html" and defaults["PATH"] == "content"
    site = read_settings(SITE / "pelicanconf.py")
    assert site["SITENAME"] == "Fern Hollow Field Notes"
    assert site["ARTICLE_URL"] == "{category}/{slug}/"
    assert site["TAG_SAVE_AS"] == "" and site["AUTHOR"] == "Ranger Jo"
    assert "pages" in site["ARTICLE_EXCLUDES"], "page folders are excluded from articles"
    assert {"notes", "reports"} <= set(site["PAGE_EXCLUDES"])


def test_split_header_follows_python_markdown():
    meta, body = split_header("Title: A\nSummary: one\n    two\nTags: x\nTags: y\n\n# Body\n\ntext")
    assert meta == {"title": ["A"], "summary": ["one", "two"], "tags": ["x", "y"]}
    assert body == "# Body\n\ntext"
    meta, body = split_header("---\nTitle: Fenced\n---\nBody")
    assert meta == {"title": ["Fenced"]} and body == "Body"
    assert split_header("# No header\n\ntext") == ({}, "# No header\n\ntext")
    meta, body = split_header("Title: Tight\nNot a header line")
    assert meta == {"title": ["Tight"]} and body == "Not a header line"


def test_process_metadata_types():
    out = process_metadata(
        {"title": ["A"], "tags": ["ferns, trilliums"], "authors": ["Jo; Sam"], "author": [""],
         "summary": ["one", "two"], "custom": ["x", "y"], "date": ["2026-01-01", "2027-01-01"]},
        read_settings(None),
    )
    assert out["tags"] == ["ferns", "trilliums"] and out["authors"] == ["Jo", "Sam"]
    assert "author" not in out, "an empty author is discarded, as Pelican does"
    assert out["summary"] == "one\ntwo", "formatted fields join their lines"
    assert out["custom"] == ["x", "y"], "a repeated free key becomes a list"
    assert out["date"] == "2026-01-01", "Pelican keeps the first date and warns"


def test_pelican_slugify_matches_pelican():
    settings = read_settings(None)
    assert pelican_slugify("Creek crossing: closed", settings) == "creek-crossing-closed"
    assert pelican_slugify("Café  du Monde!", settings) == "cafe-du-monde"
    assert pelican_slugify("snake_case stays", settings) == "snake_case-stays"


def test_parse_date_formats_and_timezone():
    moment = parse_date("2026-03-14 09:00", "America/Los_Angeles")
    assert moment == dt.datetime(2026, 3, 14, 9, 0, tzinfo=moment.tzinfo)
    assert moment.isoformat() == "2026-03-14T09:00:00-07:00"
    assert parse_date("2026-04-02", "UTC").isoformat() == "2026-04-02T00:00:00+00:00"
    assert parse_date("March 14, 2026", None) == dt.datetime(2026, 3, 14)
    assert parse_date("yesterday", "UTC") is None


def test_alias_and_placement_helpers():
    assert alias_from_url("notes/spring-bloom/") == "/notes/spring-bloom"
    assert alias_from_url("notes/spring-bloom/index.html") == "/notes/spring-bloom"
    assert alias_from_url("") == "/" and alias_from_url("foo.html") == "/foo.html"
    assert placement_path("/foo.html") == "/foo" and placement_path("/story.html") == "/story"
    assert placement_path("/notes/x") == "/notes/x"


# -- the fetch layer ------------------------------------------------------------


def test_records_are_plain_dicts_in_pelicans_terms():
    site = PelicanSite(SITE)
    records = {r["source"]: r for r in site.records()}
    assert set(records) == {"notes/spring-bloom.md", "notes/2026-04-02-creek-crossing.md",
                            "reports/annual-report.md", "pages/about.md", "pages/visit.md"}
    assert site.skipped == ["notes/old-post.rst"], "rst is reported, txt is ignored"

    bloom = records["notes/spring-bloom.md"]
    assert bloom["kind"] == "article" and bloom["url"] == "notes/spring-bloom/"
    assert bloom["category"] == {"name": "notes", "slug": "notes", "url": "notes/"}
    assert [t["name"] for t in bloom["tags"]] == ["ferns", "trilliums"]
    assert bloom["tags"][0]["url"] is None, "TAG_SAVE_AS is empty: tags have no pages"
    assert bloom["authors"][0]["name"] == "Ranger Jo", "the AUTHOR setting is the default author"
    assert bloom["metadata"]["summary"] == "What is flowering this week,\nand where the boardwalk is closed."
    assert bloom["body"].startswith("The trilliums are up")

    creek = records["notes/2026-04-02-creek-crossing.md"]
    assert creek["metadata"]["date"].isoformat() == "2026-04-02T00:00:00-07:00", "date from the filename"
    assert creek["metadata"]["slug"] == "creek-crossing-closed", "slug from the title"
    assert creek["metadata"]["status"] == "draft"
    assert creek["url"] == "drafts/creek-crossing-closed.html", "drafts use DRAFT_URL"

    report = records["reports/annual-report.md"]
    assert [a["name"] for a in report["authors"]] == ["Ranger Jo", "Ranger Sam"]
    assert report["category"]["name"] == "reports"

    about = records["pages/about.md"]
    assert about["kind"] == "page" and about["url"] == "about/" and about["category"] is None


# -- the export -------------------------------------------------------------


def test_every_bundle_is_valid(root):
    bundles = list(find_bundles(root))
    assert len(bundles) == 5
    for b in bundles:
        report = validate_bundle(b)
        assert report.ok, (b.path, report.errors)
        assert not report.warnings, (b.path, report.warnings)
        assert b.md_path.exists() and b.html_path.exists()


def test_tree_follows_pelican_urls(root):
    placed = {b.path.relative_to(root).as_posix(): b.data["alias"] for b in find_bundles(root)}
    assert placed == {
        "notes/spring-bloom": "/notes/spring-bloom",
        "drafts/creek-crossing-closed": "/drafts/creek-crossing-closed.html",  # .html kept in the alias
        "reports/annual-report": "/reports/annual-report",
        "about": "/about",
        "visit": "/visit",
    }


def test_sections_file_flat_pages(tmp_path):
    root = tmp_path / "tree" / "content"
    list(PelicanToToadshade(SITE, tmp_path / "tree", sections={"page": "pages"}, git=False,
                            layout="url").export(render=False))
    assert (root / "pages/about/about.json").exists()
    assert bundle(root, "pages/about")["alias"] == "/about"


def test_entry_component_carries_the_front_matter(root):
    data = bundle(root, "notes/spring-bloom")
    assert data["title"] == "Spring Bloom Report"
    entry = data["components"][0]
    assert entry["type"] == "article"
    props = entry["props"]
    assert props["title"] == "Spring Bloom Report"
    assert props["summary"] == "What is flowering this week,\nand where the boardwalk is closed."
    assert props["date"] == "2026-03-14T09:00:00-07:00"
    assert props["category"] == "notes → /notes"
    assert props["tags"] == ["ferns", "trilliums"], "no tag pages, so labels only"
    assert props["authors"] == ["Ranger Jo"]
    assert props["cover"] == {"$asset": "assets/creek.png", "alt": "Creek crossing at dawn"}
    assert (root / "notes/spring-bloom/assets/creek.png").read_bytes().startswith(b"\x89PNG")
    assert "cover_alt" not in props and "slug" not in props and "status" not in props

    report = bundle(root, "reports/annual-report")["components"][0]["props"]
    assert report["authors"] == ["Ranger Jo", "Ranger Sam"]
    assert report["featured"] == "true", "a theme's own key survives as a prop"


def test_body_is_a_text_child_with_markdown_repointed(root):
    text = body_of(bundle(root, "notes/spring-bloom"))
    assert text["type"] == "text" and text["label"] == "Body"
    body = text["props"]["body"]
    assert "![Trailhead sign](assets/trailhead.png)" in body
    assert '<img src="assets/boardwalk.png" alt="Boardwalk in spring">' in body
    assert "[printable checklist](assets/checklist.txt)" in body
    assert "[annual report](/reports/annual-report)" in body, "{filename} became the other page's alias"
    assert "[the trail map](/visit/map/)" in body, "ordinary links are left alone"
    assert "{static}" not in body and "{filename}" not in body
    assert "**Blue Loop**" in body, "the body stays the Markdown that was written"

    images = text["slots"]["images"]
    assert [i["props"]["image"] for i in images] == [
        {"$asset": "assets/trailhead.png", "alt": "Trailhead sign"},
        {"$asset": "assets/boardwalk.png", "alt": "Boardwalk in spring"},
    ]
    assert text["slots"]["attachments"][0]["props"]["file"] == {
        "$asset": "assets/checklist.txt", "title": "printable checklist",
    }
    assert sorted(p.name for p in (root / "notes/spring-bloom/assets").iterdir()) == [
        "boardwalk.png", "checklist.txt", "creek.png", "trailhead.png",
    ]


@pytest.mark.skipif(not HAVE_MARKDOWN, reason="the markdown package is not installed")
def test_body_html_is_rendered_when_markdown_is_installed(root):
    props = body_of(bundle(root, "notes/spring-bloom"))["props"]
    assert props["format"] == "markdown"
    assert "<strong>Blue Loop</strong>" in props["body_html"]
    assert '<img alt="Trailhead sign" src="assets/trailhead.png"' in props["body_html"]
    assert "<h2>Along the creek</h2>" in props["body_html"]


def test_tokens_and_missing_files_do_not_dangle(root):
    data = bundle(root, "reports/annual-report")
    body = body_of(data)["props"]["body"]
    assert "[all notes](/notes)" in body, "{category} became the category URL"
    assert "[home](/)" in body, "{index} is the front page"
    assert "![Missing chart](images/missing.png)" in body, "a missing image is left as written"
    assert "slots" not in body_of(data), "nothing copied, so no images slot"
    assert not (root / "reports/annual-report/assets").exists()


def test_meta_has_provenance_and_pelican_bookkeeping(root):
    meta = bundle(root, "notes/spring-bloom")["meta"]
    assert meta["source"] == "pelican:content/notes/spring-bloom.md"
    assert meta["generator"].startswith("pelican-to-toadshade ")
    assert meta["site"] == "Fern Hollow Field Notes"
    assert meta["kind"] == "article" and meta["status"] == "published"
    assert meta["url"] == "notes/spring-bloom/" and meta["slug"] == "spring-bloom"
    assert meta["category"] == "notes" and meta["lang"] == "en"
    assert "git" not in meta, "git=False"

    creek = bundle(root, "drafts/creek-crossing-closed")["meta"]
    assert creek["status"] == "draft"
    assert creek["date"] == "2026-04-02T00:00:00-07:00"
    assert creek["modified"] == "2026-04-03T00:00:00-07:00"
    assert bundle(root, "visit")["meta"]["template"] == "visit"
    assert "category" not in bundle(root, "about")["meta"], "pages have no category"


def test_git_info_outside_a_repo_is_none(tmp_path):
    (tmp_path / "x.md").write_text("Title: x\n\nbody\n")
    assert git_info(tmp_path / "x.md") is None


def test_markdown_layer_reads_as_prose(root):
    markdown_text = (root / "notes/spring-bloom/spring-bloom.md").read_text()
    assert "# Spring Bloom Report" in markdown_text
    assert "*alias: `/notes/spring-bloom`*" in markdown_text
    assert "The trilliums are up along the **Blue Loop**" in markdown_text
    assert "<p>" not in markdown_text and "body_html" not in markdown_text
    assert "**file:** [printable checklist](assets/checklist.txt)" in markdown_text, \
        "a document asset is a link, not a broken <img>"
    assert '<img src="assets/creek.png" alt="Creek crossing at dawn" width="180">' in markdown_text


def test_a_site_without_pelicanconf_uses_pelicans_defaults(tmp_path):
    site = tmp_path / "site"
    (site / "content").mkdir(parents=True)
    (site / "content" / "hello.md").write_text("Title: Hello World\nDate: 2026-05-01\n\nHi.\n")
    root = tmp_path / "out"
    list(PelicanToToadshade(site, root, git=False, layout="url").export(render=False))
    data = bundle(root, "content/hello-world")
    assert data["alias"] == "/hello-world.html", "ARTICLE_URL default is {slug}.html"
    assert data["components"][0]["props"]["category"] == "misc → /category/misc.html"


def test_kinds_and_stop_after(tmp_path):
    pages = PelicanToToadshade(SITE, tmp_path / "a", kinds=["page"], git=False)
    assert len(list(pages.export(render=False))) == 2
    limited = PelicanToToadshade(SITE, tmp_path / "b", stop_after=3, git=False)
    assert len(list(limited.export(render=False))) == 3


def test_component_ids_are_unique_per_bundle(root):
    for b in find_bundles(root):
        ids = [c.get("id") for c, _n, _d in b.walk()]
        assert len(ids) == len(set(ids)) and all(ids)


def test_cli(tmp_path, capsys):
    root = tmp_path / "tree" / "content"
    assert main([str(tmp_path / "tree"), str(SITE), "--kinds", "article", "--layout", "url",
                 "--no-render", "--no-git"]) == 0
    assert len(list(find_bundles(root))) == 3
    assert (root / "notes/spring-bloom/spring-bloom.json").exists()
    assert "skipped (not Markdown): notes/old-post.rst" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main([str(root), str(tmp_path / "nowhere")])
    with pytest.raises(SystemExit):
        main([str(root), str(SITE), "--settings", "missing.py"])
