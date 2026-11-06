"""Build `tests/fixtures/default-content-tree/`, a small synthetic content tree.

Run it from the repo root to regenerate the fixture:

    python tests/fixtures/make_default_content_tree.py

The tree exercises what `toadshade-to-default-content` has to handle: a
fielded term with an image and an embedded player, tag-like terms, a node
whose body has an inline image, a node with only Markdown prose, a user, a
composed front page, two different files with the same name, the same file in
two bundles, and an asset nobody refers to. The images are 1x1 PNGs made here,
so the fixture carries no real photos.
"""

from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "default-content-tree"


def png(rgb: tuple) -> bytes:
    """A 1x1 PNG of one colour; different colours give different bytes."""

    def chunk(kind: bytes, payload: bytes) -> bytes:
        body = kind + payload
        return struct.pack(">I", len(payload)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    raw = b"\x00" + bytes(rgb)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


FLYER = png((200, 30, 30))
PHOTO = png((30, 200, 30))
OTHER = png((30, 30, 200))
IMPOSTOR = png((0, 0, 0))  # a different file that is also called flyer.png


def bundle(directory: str, data: dict, assets: dict, markdown: str = "") -> None:
    target = ROOT / directory
    target.mkdir(parents=True, exist_ok=True)
    slug = target.name
    data = {"toadshade": "0.1", "slug": slug, **data}
    (target / f"{slug}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (target / f"{slug}.md").write_text(markdown or f"# {data['title']}\n\n*alias: `{data['alias']}`*\n", encoding="utf-8")
    for rel, blob in assets.items():
        path = target / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(blob)


def main() -> None:
    import shutil

    if ROOT.exists():
        shutil.rmtree(ROOT)

    bundle("gigs/first-gig", {
        "title": "First Gig",
        "alias": "/gigs/first-gig",
        "components": [{
            "id": "s1", "type": "taxonomy_term-gig",
            "props": {
                "title": "First Gig",
                "field_venue": "The Hall",
                "field_date": "1986-12-19T08:00:00",
                "field_people": ["/people/ann", "/people/bob"],
                "field_hide": False,
            },
            "slots": {
                "field_image": [{
                    "id": "s2", "type": "image", "label": "Flyer",
                    "props": {"image": {"$asset": "assets/flyer.png", "alt": "Flyer for the first gig"}, "width": 1, "height": 1},
                }],
                "field_iframe": [{
                    "id": "s3", "type": "embed", "label": "Player",
                    "props": {
                        "url": "https://archive.org/embed/first-gig",
                        "provider": "archive.org",
                        "body_html": "<p><iframe src=\"https://archive.org/embed/first-gig\" width=\"100%\"></iframe></p>\r\n",
                        "format": "iframable",
                    },
                }],
            },
        }],
        "meta": {"source": "test:taxonomy_term/1", "entity_type": "taxonomy_term", "bundle": "gig", "id": 1, "weight": 3, "langcode": "und"},
    }, {"assets/flyer.png": FLYER, "assets/unused.png": OTHER})

    # A hidden gig: with a mapping that says field_hide unpublishes, this term is
    # written with status false. Its mp3 is a `file` child for a file field.
    bundle("gigs/secret-gig", {
        "title": "Secret Gig",
        "alias": "/gigs/secret-gig",
        "components": [{
            "id": "s1", "type": "taxonomy_term-gig",
            "props": {
                "title": "Secret Gig",
                "field_venue": "Someone's basement",
                "field_date": "1987-07-04",
                "field_hide": True,
                "field_recording": [{"input": "https://youtu.be/abc123", "video_id": "abc123"}],
            },
            "slots": {
                "field_audio": [{"id": "s2", "type": "file", "label": "MP3", "props": {"file": {"$asset": "assets/tape.mp3"}}}],
                "field_iframe": [{"id": "s3", "type": "text", "props": {"body_html": "<p><iframe src=\"https://archive.org/embed/secret\"></iframe></p>", "format": "iframe"}}],
            },
        }],
        "meta": {"source": "test:taxonomy_term/2", "entity_type": "taxonomy_term", "bundle": "gig", "id": 2, "weight": 0, "langcode": "und"},
    }, {"assets/tape.mp3": b"ID3fake-mp3-bytes"})

    for name, label in (("ann", "Ann"), ("bob", "Bob")):
        bundle(f"people/{name}", {
            "title": label,
            "alias": f"/people/{name}",
            "components": [{"id": "s1", "type": "taxonomy_term-person", "props": {"title": label}}],
            "meta": {"source": f"test:taxonomy_term/{name}", "entity_type": "taxonomy_term", "bundle": "person", "weight": 0},
        }, {})

    bundle("posts/hello", {
        "title": "Hello",
        "alias": "/posts/hello",
        "components": [{
            "id": "s1", "type": "node-post",
            "props": {
                "title": "Hello",
                "field_people": ["/people/ann"],
                "field_gig": "/gigs/first-gig",
                "field_related": "/posts/markdown-only",
                "field_url": "https://example.com/",
                "field_listing": "/photos",
            },
            "slots": {
                "body": [{
                    "id": "s2", "type": "text", "label": "Body",
                    "props": {
                        "body": "Hello from the ![](assets/photo-1.png) band.",
                        "body_html": "<p>Hello from the <img alt=\"\" data-file-id=\"7\" src=\"/files/inline-images/photo_1.png\" /> band. See <a href=\"/people/ann\">Ann</a> and <a href=\"/photos\">photos</a>.</p>\r\n",
                        "format": "filtered_html",
                    },
                    "slots": {"images": [{"id": "s3", "type": "image", "props": {"image": {"$asset": "assets/photo-1.png", "alt": ""}}}]},
                }],
                "field_photo": [
                    {"id": "s4", "type": "image", "label": "Photo", "props": {"image": {"$asset": "assets/flyer.png", "alt": "Flyer again", "title": "Same flyer, other bundle"}, "width": 1, "height": 1}},
                    {"id": "s5", "type": "image", "label": "Photo", "props": {"image": {"$asset": "assets/other.png", "alt": "Another"}, "width": 1, "height": 1}},
                ],
                "field_notes": [{"id": "s6", "type": "file", "label": "Notes", "props": {"file": {"$asset": "assets/notes.txt"}}}],
            },
        }],
        "meta": {
            "source": "test:node/10", "entity_type": "node", "bundle": "post", "id": 10,
            "status": 1, "created": "2021-06-21T01:32:14+00:00", "changed": "2021-06-22T00:00:00+00:00",
            "uid": "/accounts/ann", "promote": 1, "sticky": 0, "comment": 1, "revision_id": 10,
        },
    }, {"assets/flyer.png": FLYER, "assets/photo-1.png": PHOTO, "assets/other.png": OTHER, "assets/notes.txt": b"set list\n"})

    bundle("posts/markdown-only", {
        "title": "Markdown Only",
        "alias": "/posts/markdown-only",
        "components": [{
            "id": "s1", "type": "node-post", "props": {"title": "Markdown Only"},
            "slots": {"body": [{
                "id": "s2", "type": "text",
                "props": {"body": "First **bold** paragraph with a [link](/posts/hello).\n\n- one\n- two\n\nLast paragraph."},
            }]},
        }],
        "meta": {"source": "test:node/11", "entity_type": "node", "bundle": "post", "id": 11, "status": 0, "uid": "/accounts/nobody"},
    }, {})

    bundle("posts/collide", {
        "title": "Collide",
        "alias": "/posts/collide",
        "components": [{
            "id": "s1", "type": "node-post", "props": {"title": "Collide"},
            "slots": {"field_photo": [{"id": "s2", "type": "image", "props": {"image": {"$asset": "assets/flyer.png", "alt": "Not the same flyer"}}}]},
        }],
        "meta": {"source": "test:node/12", "entity_type": "node", "bundle": "post", "id": 12, "status": 1},
    }, {"assets/flyer.png": IMPOSTOR})

    bundle("accounts/ann", {
        "title": "ann",
        "alias": "/accounts/ann",
        "components": [{"id": "s1", "type": "user-user", "props": {"title": "ann", "roles": ["editor"]}}],
        "meta": {"source": "test:user/2", "entity_type": "user", "bundle": "user", "id": 2, "status": 1, "created": "2021-06-18T00:52:50+00:00", "timezone": "America/Los_Angeles"},
    }, {})

    bundle("home", {
        "title": "Band",
        "alias": "/",
        "components": [{
            "id": "s1", "type": "layout-splash", "label": "Splash", "props": {"title": "Band", "slogan": "Loud"},
            "slots": {
                "top": [
                    {"id": "s2", "type": "hero", "props": {"image": {"$asset": "assets/other.png", "alt": "Splash art"}}},
                    {"id": "s3", "type": "menu", "props": {"menu": "main-menu", "see": "_site/menus.json"}},
                ],
                "content": [
                    {"id": "s4", "type": "text", "props": {"heading": "New album", "body": "Out now.", "body_html": "<p>Out now.</p>", "format": "full_html"}},
                    {"id": "s5", "type": "view", "props": {"view": "members", "display": "block_1", "see": "_site/views.json"}},
                ],
            },
        }],
        "meta": {"source": "test:layout/splash", "composed": True},
    }, {"assets/other.png": OTHER})


def write_site() -> None:
    """`_site/menus.json`, as a Backdrop export's sidecar writes it, in a
    sibling folder so `find_bundles` never mistakes it for content."""
    site = ROOT.parent / "default-content-site"
    site.mkdir(parents=True, exist_ok=True)
    menus = {
        "_generator": "make_default_content_tree.py",
        "menus": [
            {"name": "main-menu", "title": "Primary navigation", "links": [
                {"mlid": 1, "title": "Home", "path": "<front>", "target": {"path": "<front>", "alias": "/", "bundle": "home"}, "weight": -50, "hidden": False, "expanded": False, "provided_by": "editor", "children": []},
                {"mlid": 2, "title": "Hello", "path": "node/10", "target": {"path": "node/10", "alias": "/posts/hello", "bundle": "posts/hello"}, "weight": -49, "hidden": False, "expanded": False, "provided_by": "editor", "children": [
                    {"mlid": 3, "title": "Drafts", "path": "node/11", "target": {"path": "node/11", "alias": "/posts/markdown-only", "bundle": "posts/markdown-only"}, "weight": 0, "hidden": True, "expanded": False, "provided_by": "editor", "children": []},
                ]},
                {"mlid": 4, "title": "Photos", "path": "photos", "target": {"path": "photos", "alias": "/photos", "bundle": None}, "weight": -48, "hidden": False, "expanded": False, "provided_by": "system", "children": []},
                {"mlid": 5, "title": "Label", "path": "https://example.com/label", "target": {"path": "https://example.com/label", "alias": None, "bundle": None, "external": True}, "weight": 0, "hidden": False, "expanded": False, "provided_by": "editor", "children": []},
            ]},
            {"name": "menu-footer-menu", "title": "Footer", "links": [
                {"mlid": 6, "title": "About the band", "path": "node/10", "target": {"path": "node/10", "alias": "/posts/hello", "bundle": "posts/hello"}, "weight": 0, "hidden": False, "expanded": False, "provided_by": "editor", "children": []},
            ]},
            {"name": "user-menu", "title": "Accounts", "links": [
                {"mlid": 7, "title": "Log in", "path": "user/login", "target": {"path": "user/login", "alias": "/user/login", "bundle": None}, "weight": 0, "hidden": False, "expanded": False, "provided_by": "system", "children": []},
            ]},
        ],
    }
    (site / "menus.json").write_text(json.dumps(menus, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
    write_site()
    print(ROOT)
