"""Build the synthetic Wagtail 7 fixture the wagtail-to-toadshade tests run on.

Writes, next to this script:

    wagtail7.sql      a SQLite dump shaped like Wagtail 7.1's SQL storage
    wagtail-media/    the MEDIA_ROOT those rows point at

Everything is invented. The table and column shapes (including the
`REFERENCES` clauses Django emits, which the exporter uses to spot image
columns) follow a real Wagtail 7.1 project on SQLite; the creek, the walks and
the ferns do not exist. Quirks on purpose: a page with a draft newer than its
live revision, an unpublished page, an image whose file is missing from disk,
Draftail's `data-block-key` attributes, a page link and an image embed in rich
text, a decorative image in a ListBlock gallery. Regenerate after editing:

    python3 tests/fixtures/make_wagtail7.py
"""

import json
import sqlite3
import struct
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent


def png(rgb, size=8) -> bytes:
    """A small solid-colour PNG, so image assets are real image files."""
    row = b"\x00" + bytes(rgb) * size

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * size))
            + chunk(b"IEND", b""))


SCHEMA = """
CREATE TABLE "django_content_type" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "app_label" varchar(100) NOT NULL, "model" varchar(100) NOT NULL);
CREATE TABLE "wagtailcore_locale" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "language_code" varchar(100) NOT NULL UNIQUE);
CREATE TABLE "wagtailcore_revision" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "created_at" datetime NOT NULL, "approved_go_live_at" datetime NULL, "user_id" integer NULL,
  "content" text NOT NULL CHECK ((JSON_VALID("content") OR "content" IS NULL)),
  "object_id" varchar(255) NOT NULL, "content_type_id" integer NOT NULL, "base_content_type_id" integer NOT NULL,
  "object_str" text NOT NULL);
CREATE TABLE "wagtailcore_page" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "path" varchar(255) NOT NULL UNIQUE, "depth" integer unsigned NOT NULL, "numchild" integer unsigned NOT NULL,
  "title" varchar(255) NOT NULL, "slug" varchar(255) NOT NULL, "live" bool NOT NULL,
  "has_unpublished_changes" bool NOT NULL, "url_path" text NOT NULL, "seo_title" varchar(255) NOT NULL,
  "show_in_menus" bool NOT NULL, "search_description" text NOT NULL, "go_live_at" datetime NULL,
  "expire_at" datetime NULL, "expired" bool NOT NULL,
  "content_type_id" integer NOT NULL REFERENCES "django_content_type" ("id") DEFERRABLE INITIALLY DEFERRED,
  "owner_id" integer NULL, "locked" bool NOT NULL, "latest_revision_created_at" datetime NULL,
  "first_published_at" datetime NULL,
  "live_revision_id" integer NULL REFERENCES "wagtailcore_revision" ("id") DEFERRABLE INITIALLY DEFERRED,
  "last_published_at" datetime NULL, "draft_title" varchar(255) NOT NULL, "locked_at" datetime NULL,
  "locked_by_id" integer NULL,
  "locale_id" integer NOT NULL REFERENCES "wagtailcore_locale" ("id") DEFERRABLE INITIALLY DEFERRED,
  "translation_key" char(32) NOT NULL,
  "alias_of_id" integer NULL REFERENCES "wagtailcore_page" ("id") DEFERRABLE INITIALLY DEFERRED,
  "latest_revision_id" integer NULL REFERENCES "wagtailcore_revision" ("id") DEFERRABLE INITIALLY DEFERRED);
CREATE TABLE "wagtailcore_site" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "hostname" varchar(255) NOT NULL, "port" integer NOT NULL, "is_default_site" bool NOT NULL,
  "root_page_id" integer NOT NULL REFERENCES "wagtailcore_page" ("id") DEFERRABLE INITIALLY DEFERRED,
  "site_name" varchar(255) NOT NULL);
CREATE TABLE "wagtailimages_image" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "title" varchar(255) NOT NULL, "file" varchar(100) NOT NULL, "width" integer NOT NULL, "height" integer NOT NULL,
  "created_at" datetime NOT NULL, "focal_point_x" integer unsigned NULL, "focal_point_y" integer unsigned NULL,
  "focal_point_width" integer unsigned NULL, "focal_point_height" integer unsigned NULL,
  "uploaded_by_user_id" integer NULL, "file_size" integer unsigned NULL, "collection_id" integer NOT NULL,
  "file_hash" varchar(40) NOT NULL, "description" varchar(255) NOT NULL);
CREATE TABLE "wagtailimages_rendition" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "filter_spec" varchar(255) NOT NULL, "file" varchar(100) NOT NULL, "width" integer NOT NULL,
  "height" integer NOT NULL, "focal_point_key" varchar(16) NOT NULL,
  "image_id" integer NOT NULL REFERENCES "wagtailimages_image" ("id") DEFERRABLE INITIALLY DEFERRED);
CREATE TABLE "wagtaildocs_document" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "title" varchar(255) NOT NULL, "file" varchar(100) NOT NULL, "created_at" datetime NOT NULL,
  "uploaded_by_user_id" integer NULL, "collection_id" integer NOT NULL, "file_size" integer unsigned NULL,
  "file_hash" varchar(40) NOT NULL);
CREATE TABLE "taggit_tag" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "name" varchar(100) NOT NULL UNIQUE, "slug" varchar(100) NOT NULL UNIQUE);
CREATE TABLE "taggit_taggeditem" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "object_id" integer NOT NULL, "content_type_id" integer NOT NULL REFERENCES "django_content_type" ("id"),
  "tag_id" integer NOT NULL REFERENCES "taggit_tag" ("id"));
CREATE TABLE "wagtailcore_collection" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "path" varchar(255) NOT NULL UNIQUE, "depth" integer unsigned NOT NULL, "numchild" integer unsigned NOT NULL,
  "name" varchar(255) NOT NULL);
CREATE TABLE "wagtailredirects_redirect" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "old_path" varchar(255) NOT NULL, "is_permanent" bool NOT NULL, "redirect_link" varchar(255) NOT NULL,
  "redirect_page_id" integer NULL REFERENCES "wagtailcore_page" ("id"), "site_id" integer NULL,
  "automatically_created" bool NOT NULL, "created_at" datetime NULL, "redirect_page_route_path" varchar(255) NOT NULL);
CREATE TABLE "auth_user" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT, "password" varchar(128) NOT NULL,
  "last_login" datetime NULL, "is_superuser" bool NOT NULL, "username" varchar(150) NOT NULL UNIQUE,
  "first_name" varchar(150) NOT NULL, "last_name" varchar(150) NOT NULL, "email" varchar(254) NOT NULL,
  "is_staff" bool NOT NULL, "is_active" bool NOT NULL, "date_joined" datetime NOT NULL);
CREATE TABLE "auth_group" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT, "name" varchar(150) NOT NULL UNIQUE);
CREATE TABLE "auth_user_groups" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "user_id" integer NOT NULL REFERENCES "auth_user" ("id"), "group_id" integer NOT NULL REFERENCES "auth_group" ("id"));
CREATE TABLE "auth_permission" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "content_type_id" integer NOT NULL REFERENCES "django_content_type" ("id"), "codename" varchar(100) NOT NULL,
  "name" varchar(255) NOT NULL);
CREATE TABLE "auth_group_permissions" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "group_id" integer NOT NULL REFERENCES "auth_group" ("id"), "permission_id" integer NOT NULL REFERENCES "auth_permission" ("id"));
CREATE TABLE "wagtailcore_grouppagepermission" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "group_id" integer NOT NULL REFERENCES "auth_group" ("id"), "page_id" integer NOT NULL REFERENCES "wagtailcore_page" ("id"),
  "permission_id" integer NULL REFERENCES "auth_permission" ("id"));
CREATE TABLE "wagtailcore_groupcollectionpermission" ("id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
  "collection_id" integer NOT NULL REFERENCES "wagtailcore_collection" ("id"),
  "group_id" integer NOT NULL REFERENCES "auth_group" ("id"), "permission_id" integer NOT NULL REFERENCES "auth_permission" ("id"));
CREATE TABLE "notes_homepage" ("page_ptr_id" integer NOT NULL PRIMARY KEY
  REFERENCES "wagtailcore_page" ("id") DEFERRABLE INITIALLY DEFERRED, "tagline" varchar(200) NOT NULL);
CREATE TABLE "notes_sectionpage" ("page_ptr_id" integer NOT NULL PRIMARY KEY
  REFERENCES "wagtailcore_page" ("id") DEFERRABLE INITIALLY DEFERRED, "blurb" varchar(200) NOT NULL);
CREATE TABLE "notes_articlepage" ("page_ptr_id" integer NOT NULL PRIMARY KEY
  REFERENCES "wagtailcore_page" ("id") DEFERRABLE INITIALLY DEFERRED,
  "date" date NOT NULL, "summary" text NOT NULL, "featured" bool NOT NULL, "cover_alt" varchar(250) NOT NULL,
  "body" text NOT NULL CHECK ((JSON_VALID("body") OR "body" IS NULL)),
  "cover_id" integer NULL REFERENCES "wagtailimages_image" ("id") DEFERRABLE INITIALLY DEFERRED);
CREATE TABLE "notes_plainpage" ("page_ptr_id" integer NOT NULL PRIMARY KEY
  REFERENCES "wagtailcore_page" ("id") DEFERRABLE INITIALLY DEFERRED, "cover_alt" varchar(250) NOT NULL,
  "body" text NOT NULL CHECK ((JSON_VALID("body") OR "body" IS NULL)),
  "cover_id" integer NULL REFERENCES "wagtailimages_image" ("id") DEFERRABLE INITIALLY DEFERRED);
"""

CT = {"page": 1, "homepage": 2, "sectionpage": 3, "articlepage": 4, "plainpage": 5, "image": 6}
T = "2026-03-14 09:00:00"

FIRST_WALK_BODY = [
    {"id": "b1", "type": "paragraph", "value":
        '<p data-block-key="a1b2c">The <strong>boardwalk</strong> starts at the lot. '
        'See <a linktype="page" id="5">about this site</a>, the '
        '<a linktype="document" id="1">trail guide</a> and '
        '<a href="https://example.org/creeks">the county map</a>.</p>'
        '<embed embedtype="image" id="2" format="left" alt="Ferns beside the water"/>'
        '<h2 data-block-key="d3e4f">Along the creek</h2><p data-block-key="g5h6i">Mud, then gravel.</p>'},
    {"id": "b2", "type": "code", "value": {"language": "bash", "code": "ls -la\r\necho done"}},
    {"id": "b3", "type": "quote", "value": {"text": "Walk slowly.", "attribution": "A ranger"}},
    {"id": "b4", "type": "image", "value": {"image": 2, "decorative": False, "alt_text": "Ferns, close up"}},
    {"id": "b5", "type": "html", "value": '<iframe src="https://example.org/embed"></iframe><p>Embedded map</p>'},
    {"id": "b6", "type": "gallery", "value": [
        {"type": "item", "id": "b6a", "value": {"image": 1, "decorative": True, "alt_text": ""}},
    ]},
    {"id": "b7", "type": "heading", "value": "Plain heading text"},
]
SECOND_WALK_LIVE = [{"id": "c1", "type": "paragraph", "value": "<p>Live body.</p>"}]
SECOND_WALK_DRAFT = [{"id": "c1", "type": "paragraph", "value": "<p>Draft body, not yet published.</p>"}]
ABOUT_BODY = [{"id": "d1", "type": "paragraph", "value": "<p>A site about one creek.</p>\n<p>Nothing more.</p>"}]


def insert(db, table, **row):
    columns = ", ".join(f'"{k}"' for k in row)
    marks = ", ".join("?" for _ in row)
    db.execute(f'INSERT INTO "{table}" ({columns}) VALUES ({marks})', list(row.values()))


def page(db, pk, path, depth, title, slug, url_path, model, live=1, changes=0, menus=0,
         live_rev=None, latest_rev=None, numchild=0, first=T, last=T):
    insert(db, "wagtailcore_page", id=pk, path=path, depth=depth, numchild=numchild, title=title, slug=slug,
           live=live, has_unpublished_changes=changes, url_path=url_path, seo_title="", show_in_menus=menus,
           search_description="", go_live_at=None, expire_at=None, expired=0, content_type_id=CT[model],
           owner_id=None, locked=0, latest_revision_created_at=last, first_published_at=first if live else None,
           live_revision_id=live_rev, last_published_at=last if live else None, draft_title=title,
           locked_at=None, locked_by_id=None, locale_id=1, translation_key=f"{pk:032x}", alias_of_id=None,
           latest_revision_id=latest_rev)


def revision(db, pk, page_id, model, created, **content):
    base = {"pk": page_id, "title": content.get("title", ""), "live": True, "has_unpublished_changes": False,
            "path": "", "depth": 0, "numchild": 0, "url_path": "", "content_type": CT[model]}
    base.update(content)
    insert(db, "wagtailcore_revision", id=pk, created_at=created, approved_go_live_at=None, user_id=None,
           content=json.dumps(base), object_id=str(page_id), content_type_id=CT[model],
           base_content_type_id=CT["page"], object_str=base["title"])


def build(db):
    db.executescript(SCHEMA)
    for model, pk in CT.items():
        insert(db, "django_content_type", id=pk, app_label="wagtailimages" if model == "image"
               else "wagtailcore" if model == "page" else "notes", model=model)
    insert(db, "wagtailcore_locale", id=1, language_code="en")

    # Images: 1 has a focal point, a tag and renditions; 2 is plain; 3's file is missing on disk.
    for pk, title, file, desc, focal, size in [
        (1, "Boardwalk at dawn", "original_images/boardwalk.png", "Boardwalk over the creek", (2, 2, 4, 4), 1021),
        (2, "ferns", "original_images/ferns.png", "", (None,) * 4, None),
        (3, "Lost photo", "original_images/missing.png", "A photo whose file is gone", (None,) * 4, None),
        (4, "Spare photo", "original_images/spare.png", "Uploaded, never placed on a page", (None,) * 4, 1021),
    ]:
        insert(db, "wagtailimages_image", id=pk, title=title, file=file, width=8, height=8, created_at=T,
               focal_point_x=focal[0], focal_point_y=focal[1], focal_point_width=focal[2],
               focal_point_height=focal[3], uploaded_by_user_id=None, file_size=size, collection_id=1,
               file_hash="0" * 40 if size else "", description=desc)
    for pk, spec in [(1, "width-800"), (2, "fill-200x200")]:
        insert(db, "wagtailimages_rendition", id=pk, filter_spec=spec, file=f"images/boardwalk.{spec}.png",
               width=8, height=8, focal_point_key="", image_id=1)
    insert(db, "taggit_tag", id=1, name="creek", slug="creek")
    insert(db, "taggit_taggeditem", id=1, object_id=1, content_type_id=CT["image"], tag_id=1)
    insert(db, "wagtailcore_collection", id=1, path="0001", depth=1, numchild=0, name="Root")
    insert(db, "auth_user", id=1, password="pbkdf2_sha256$not-a-real-hash", last_login=T, is_superuser=1,
           username="ranger", first_name="Jo", last_name="Ranger", email="ranger@creek.example", is_staff=1,
           is_active=1, date_joined=T)
    insert(db, "auth_group", id=1, name="Editors")
    insert(db, "auth_user_groups", id=1, user_id=1, group_id=1)
    insert(db, "auth_permission", id=1, content_type_id=CT["page"], codename="add_page", name="Can add page")
    insert(db, "auth_permission", id=2, content_type_id=CT["image"], codename="add_image", name="Can add image")
    insert(db, "auth_group_permissions", id=1, group_id=1, permission_id=2)
    insert(db, "wagtailcore_grouppagepermission", id=1, group_id=1, page_id=1, permission_id=1)
    insert(db, "wagtailcore_groupcollectionpermission", id=1, collection_id=1, group_id=1, permission_id=2)
    insert(db, "wagtaildocs_document", id=1, title="Trail guide", file="documents/trail-guide.txt",
           created_at=T, uploaded_by_user_id=None, collection_id=1, file_size=12, file_hash="")

    # The tree: root > home > (notes > first-walk, second-walk, not-yet), about.
    page(db, 1, "0001", 1, "Root", "root", "/", "page", numchild=1)
    page(db, 2, "00010001", 2, "Creek Field Notes", "home", "/home/", "homepage", live_rev=5, latest_rev=5, numchild=2)
    page(db, 3, "000100010001", 3, "Notes", "notes", "/home/notes/", "sectionpage", menus=1, numchild=3)
    page(db, 4, "0001000100010001", 4, "First walk", "first-walk", "/home/notes/first-walk/", "articlepage",
         live_rev=1, latest_rev=1)
    page(db, 5, "000100010002", 3, "About", "about", "/home/about/", "plainpage", menus=1)
    page(db, 6, "0001000100010002", 4, "Second walk", "second-walk", "/home/notes/second-walk/", "articlepage",
         changes=1, live_rev=2, latest_rev=3, last="2026-03-15 09:00:00")
    page(db, 7, "0001000100010003", 4, "Not yet", "not-yet", "/home/notes/not-yet/", "articlepage",
         live=0, changes=1, latest_rev=4)
    insert(db, "wagtailredirects_redirect", id=1, old_path="/old-walk", is_permanent=1, redirect_link="",
           redirect_page_id=4, site_id=None, automatically_created=0, created_at=T, redirect_page_route_path="")
    insert(db, "wagtailredirects_redirect", id=2, old_path="/map", is_permanent=0, redirect_link="https://example.org/map",
           redirect_page_id=None, site_id=None, automatically_created=0, created_at=T, redirect_page_route_path="")
    insert(db, "wagtailcore_site", id=1, hostname="creek.example", port=80, is_default_site=1,
           root_page_id=2, site_name="Creek Field Notes")

    insert(db, "notes_homepage", page_ptr_id=2, tagline="Notes from a small creek")
    insert(db, "notes_sectionpage", page_ptr_id=3, blurb="What happened at the creek.")
    insert(db, "notes_articlepage", page_ptr_id=4, date="2026-03-14", summary="The first of many walks.",
           featured=1, cover_alt="Boardwalk over the creek at dawn", body=json.dumps(FIRST_WALK_BODY), cover_id=1)
    insert(db, "notes_articlepage", page_ptr_id=6, date="2026-03-15", summary="Live summary.", featured=0,
           cover_alt="", body=json.dumps(SECOND_WALK_LIVE), cover_id=2)
    insert(db, "notes_articlepage", page_ptr_id=7, date="2026-03-16", summary="Unpublished.", featured=0,
           cover_alt="", body="[]", cover_id=None)
    insert(db, "notes_plainpage", page_ptr_id=5, cover_alt="", body=json.dumps(ABOUT_BODY), cover_id=3)

    revision(db, 1, 4, "articlepage", T, title="First walk", summary="The first of many walks.",
             body=json.dumps(FIRST_WALK_BODY))
    revision(db, 2, 6, "articlepage", T, title="Second walk", summary="Live summary.",
             body=json.dumps(SECOND_WALK_LIVE), featured=False)
    revision(db, 3, 6, "articlepage", "2026-03-15 09:00:00", title="Second walk", summary="Draft summary.",
             body=json.dumps(SECOND_WALK_DRAFT), featured=True, has_unpublished_changes=True)
    revision(db, 4, 7, "articlepage", T, title="Not yet", summary="Unpublished.", body="[]")
    revision(db, 5, 2, "homepage", T, title="Creek Field Notes", tagline="Notes from a small creek")


def main():
    db = sqlite3.connect(":memory:")
    build(db)
    db.commit()
    (HERE / "wagtail7.sql").write_text("\n".join(db.iterdump()) + "\n", encoding="utf-8")

    media = HERE / "wagtail-media"
    for relative, blob in [
        ("original_images/boardwalk.png", png((139, 110, 78))),
        ("original_images/ferns.png", png((44, 95, 45))),
        ("original_images/spare.png", png((200, 170, 60))),
        ("images/stale-rendition.width-10.png", png((1, 1, 1))),
        ("documents/trail-guide.txt", b"Trail guide.\n"),
    ]:
        path = media / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(blob)
    print(f"wrote {HERE / 'wagtail7.sql'} and {media}")


if __name__ == "__main__":
    main()
