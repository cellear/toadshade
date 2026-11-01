AUTHOR = "Ranger Jo"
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
