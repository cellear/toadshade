"""Build the synthetic Pelican site the pelican-to-toadshade tests run on.

Writes, next to this script, `pelican-site/`: a `pelicanconf.py` and a
`content/` tree with Markdown articles in two category folders, two pages,
images and a downloadable file. Everything is invented (Fern Hollow
Preserve). The content exercises what real Pelican sites do: a `Key: value`
header with continuation lines, `Cover`/`Cover_alt` (a theme's own keys), a
draft, a date taken from the filename, a slug generated from the title,
`Authors` split on semicolons, `{static}` / `{filename}` / `{category}` /
`{index}` link syntax, Markdown and HTML images, a missing image, and
reStructuredText and plain-text files that are not Markdown. Regenerate
after editing:

    python3 tests/fixtures/make_pelican_site.py
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from make_drupal10 import png  # noqa: E402

SITE = HERE / "pelican-site"

PELICANCONF = '''AUTHOR = "Ranger Jo"
SITENAME = "Fern Hollow Field Notes"
SITESUBTITLE = "What is growing, and where the boardwalk is closed."
SITEURL = ""

PATH = "content"
ARTICLE_PATHS = ["notes", "reports"]
PAGE_PATHS = ["pages"]
STATIC_PATHS = ["images", "files"]
USE_FOLDER_AS_CATEGORY = True

TIMEZONE = "America/Los_Angeles"
DEFAULT_LANG = "en"

import datetime
NOW_YEAR = datetime.date.today().year

ARTICLE_URL = "{category}/{slug}/"
ARTICLE_SAVE_AS = "{category}/{slug}/index.html"
CATEGORY_URL = "{slug}/"
CATEGORY_SAVE_AS = "{slug}/index.html"
PAGE_URL = "{slug}/"
PAGE_SAVE_AS = "{slug}/index.html"

TAG_SAVE_AS = ""
TAGS_SAVE_AS = ""
AUTHOR_SAVE_AS = ""
AUTHORS_SAVE_AS = ""

DEFAULT_PAGINATION = False
RELATIVE_URLS = True
'''

FILES = {
    "content/notes/spring-bloom.md": """Title: Spring Bloom Report
Date: 2026-03-14 09:00
Slug: spring-bloom
Summary: What is flowering this week,
    and where the boardwalk is closed.
Cover: images/creek.png
Cover_alt: Creek crossing at dawn
Tags: ferns, trilliums

The trilliums are up along the **Blue Loop**. See [the trail map](/visit/map/) for closures.

![Trailhead sign](images/trailhead.png)

## Along the creek

The boardwalk is open again; mind the gap near the bench.

<img src="{static}/images/boardwalk.png" alt="Boardwalk in spring">

Download the [printable checklist]({static}/files/checklist.txt) before you go, and read
the [annual report]({filename}/reports/annual-report.md) for the long view.
""",
    "content/notes/2026-04-02-creek-crossing.md": """Title: Creek crossing: closed
Status: draft
Modified: 2026-04-03

High water after the storm. The crossing is **closed** until further notice.
""",
    "content/notes/old-post.rst": """Old post
========

:date: 2019-05-01

Not Markdown, so not read.
""",
    "content/notes/README.txt": "Notes go here, one Markdown file each.\n",
    "content/reports/annual-report.md": """Title: Annual Report 2025
Date: 2026-01-15
Slug: annual-report
Authors: Ranger Jo; Ranger Sam
Featured: true
Summary: Twelve months of trail counts, repairs and volunteer hours.

Visitors: 41,200. Volunteer hours: 1,980.

![Missing chart](images/missing.png)

Back to [all notes]({category}notes) or [home]({index}).
""",
    "content/pages/about.md": """Title: About the preserve
Slug: about

Fern Hollow Preserve is invented, and so is everything on this page.
""",
    "content/pages/visit.md": """Title: Plan a visit
Slug: visit
Template: visit

Open dawn to dusk, year round, no entry fee.

There is no cell service past the first quarter mile.
""",
    "content/files/checklist.txt": "water\nmap\nlayers\n",
}

IMAGES = {
    "content/images/creek.png": (70, 120, 160),
    "content/images/trailhead.png": (44, 95, 45),
    "content/images/boardwalk.png": (120, 90, 60),
}


def main():
    (SITE / "content").mkdir(parents=True, exist_ok=True)
    (SITE / "pelicanconf.py").write_text(PELICANCONF, encoding="utf-8")
    for relative, text in FILES.items():
        path = SITE / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for relative, rgb in IMAGES.items():
        path = SITE / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(png(rgb))
    print(f"wrote {SITE}")


if __name__ == "__main__":
    main()
