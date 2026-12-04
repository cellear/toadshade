"""Build `tests/fixtures/paragraphs-tree/`, a small tree from a fielded CMS.

Run it from the repo root to regenerate the fixture:

    python tests/fixtures/make_paragraphs_tree.py

The tree stands in for a CommonSpot export (see
`AMS/DOC/exporter-contract-fielded-cms.md`): pages built from fielded
elements, written as components whose props are the element's fields. It is
laid out type-first (SPEC 0.2) with `_site/schema.json` beside `content/`, so
`toadshade-to-default-content --generate-config` can build the Drupal config
for it. It exercises: a page wrapper with its own fields and two slots, a
nested `columns` element, an inline image in prose, a `$raw` field, a
Markdown-only text, an unmapped prop, an unmapped slot, an unmapped element
type, a page with no wrapper component, the front page, and the same image in
two bundles.
"""

from __future__ import annotations

import json
import shutil
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "paragraphs-tree"


def png(rgb: tuple) -> bytes:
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


CAMPUS = png((20, 120, 60))
SEAL = png((200, 160, 20))


def bundle(directory: str, data: dict, assets: dict) -> None:
    target = ROOT / "content" / directory
    target.mkdir(parents=True, exist_ok=True)
    slug = target.name
    data = {"toadshade": "0.2", "slug": slug, **data}
    (target / f"{slug}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (target / f"{slug}.md").write_text(f"# {data['title']}\n\n*type: `{data['type']}` · alias: `{data['alias']}`*\n", encoding="utf-8")
    for rel, blob in assets.items():
        path = target / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(blob)


def main() -> None:
    if ROOT.exists():
        shutil.rmtree(ROOT)

    bundle("cs_page/about", {
        "type": "cs_page",
        "title": "About us",
        "alias": "/about",
        "components": [{
            "id": "s1", "type": "cs_page", "label": "Page",
            "props": {"title": "About us", "subtitle": "Who we are"},
            "slots": {
                "main": [
                    {
                        "id": "s2", "type": "text", "label": "Intro",
                        "props": {
                            "body": "Welcome to the ![Campus](assets/campus.png) campus. See [contact](/contact).",
                            "body_html": "<p>Welcome to the <img src=\"/files/campus.png\" alt=\"Campus\"> campus. See <a href=\"/contact\">contact</a>.</p>\r\n",
                            "format": "html",
                        },
                        "slots": {"images": [{"id": "s3", "type": "image", "props": {"image": {"$asset": "assets/campus.png", "alt": "Campus"}}}]},
                    },
                    {
                        "id": "s4", "type": "commonspot-faq", "label": "FAQ",
                        "props": {"question": "Where are we?", "answer": "On the **hill**.", "answer_html": "<p>On the <strong>hill</strong>.</p>"},
                    },
                    {
                        "id": "s5", "type": "columns", "label": "Two columns",
                        "props": {},
                        "slots": {
                            "left": [{"id": "s6", "type": "text", "props": {"body_html": "<p>Left column.</p>"}}],
                            "right": [{"id": "s7", "type": "image", "props": {"image": {"$asset": "assets/seal.png", "alt": "Seal", "title": "The seal"}, "caption": "Our seal", "width": 1, "height": 1}}],
                        },
                    },
                ],
                "aside": [
                    {"id": "s8", "type": "commonspot-callout", "label": "Callout", "props": {"heading": "Visit", "body_html": "<p>Come by.</p>", "cta": "Directions → /contact"}},
                ],
            },
        }],
        "meta": {"source": "commonspot:page/101", "generator": "make_paragraphs_tree.py", "status": 1, "created": "2024-05-01T12:00:00+00:00"},
    }, {"assets/campus.png": CAMPUS, "assets/seal.png": SEAL})

    bundle("cs_page/contact", {
        "type": "cs_page",
        "title": "Contact",
        "alias": "/contact",
        "components": [{
            "id": "s1", "type": "cs_page", "label": "Page",
            "props": {"title": "Contact", "subtitle": "Find us"},
            "slots": {
                "main": [
                    {
                        "id": "s2", "type": "commonspot-map", "label": "Map",
                        "props": {
                            "location": {"$raw": {"type": "geofield", "values": [{"lat": 37.78, "lon": -122.41, "geo_type": "point"}]}},
                            "zoom": 12,
                            "label_text": "Main campus",
                        },
                    },
                    {"id": "s3", "type": "text", "props": {"body": "Call us at **555-0100**."}},
                    {
                        "id": "s4", "type": "commonspot-faq",
                        "props": {"question": "Parking?", "answer": "Yes."},
                        "slots": {"notes": [{"id": "s5", "type": "text", "props": {"body_html": "<p>Lot B, after six.</p>"}}]},
                    },
                ],
            },
        }],
        "meta": {"source": "commonspot:page/102", "status": 1, "created": "2024-05-02T12:00:00+00:00"},
    }, {})

    bundle("cs_page/home", {
        "type": "cs_page",
        "title": "Home",
        "alias": "/",
        "components": [{
            "id": "s1", "type": "cs_page", "label": "Page",
            "props": {"title": "Home"},
            "slots": {
                "main": [
                    {"id": "s2", "type": "image", "props": {"image": {"$asset": "assets/campus.png", "alt": "Campus, wide"}, "width": 1, "height": 1}},
                    {"id": "s3", "type": "text", "props": {"body_html": "<p>Hello.</p>", "format": "html"}},
                ],
            },
        }],
        "meta": {"source": "commonspot:page/100", "status": 1},
    }, {"assets/campus.png": CAMPUS})

    # A news item: no page wrapper, the component list is the content.
    bundle("cs_news/launch", {
        "type": "cs_news",
        "title": "We launched",
        "alias": "/news/launch",
        "components": [
            {"id": "s1", "type": "text", "props": {"body_html": "<p>We launched the new site.</p>", "format": "html"}},
            {"id": "s2", "type": "commonspot-faq", "props": {"question": "When?", "answer_html": "<p>Today.</p>"}},
        ],
        "meta": {"source": "commonspot:page/201", "status": 1, "created": "2024-06-01T09:00:00+00:00"},
    }, {})

    site = ROOT / "_site"
    site.mkdir(parents=True, exist_ok=True)
    schema = {
        "toadshade": "0.2",
        "generated": "2026-12-03T00:00:00+00:00",
        "source": "commonspot (synthetic, make_paragraphs_tree.py)",
        "types": [
            {
                "type": "cs_page", "entity_type": "node", "bundle": "cs_page", "label": "Page",
                "description": "A CommonSpot page: its own fields plus elements in two regions.", "pages": True,
                "fields": {
                    "subtitle": {"type": "string", "label": "Subtitle", "cardinality": 1, "required": False, "populated": 2},
                    "main": {"type": "paragraphs", "label": "Main content", "cardinality": -1, "required": False, "target_bundles": ["text", "commonspot-faq", "columns", "image", "commonspot-map"], "populated": 3},
                    "aside": {"type": "paragraphs", "label": "Sidebar", "cardinality": -1, "required": False, "target_bundles": ["text", "image"], "populated": 1},
                },
            },
            {
                "type": "cs_news", "entity_type": "node", "bundle": "cs_news", "label": "News item", "pages": True,
                "fields": {
                    "published_on": {"type": "datetime", "label": "Published on", "cardinality": 1, "required": False, "populated": 0},
                },
            },
            {
                "type": "text", "entity_type": "paragraph", "bundle": "text", "label": "Text", "pages": False,
                "fields": {"body": {"type": "text_long", "label": "Body", "cardinality": 1, "required": False, "populated": 5}},
            },
            {
                "type": "commonspot-faq", "entity_type": "paragraph", "bundle": "faq", "label": "FAQ", "pages": False,
                "fields": {
                    "question": {"type": "string", "label": "Question", "cardinality": 1, "required": True, "populated": 3},
                    "answer": {"type": "text_long", "label": "Answer", "cardinality": 1, "required": False, "populated": 3},
                },
            },
            {
                "type": "columns", "entity_type": "paragraph", "bundle": "columns", "label": "Columns", "pages": False,
                "fields": {
                    "left": {"type": "paragraphs", "label": "Left", "cardinality": -1, "target_bundles": ["text", "image"], "populated": 1},
                    "right": {"type": "paragraphs", "label": "Right", "cardinality": -1, "target_bundles": ["text", "image"], "populated": 1},
                },
            },
            {
                "type": "image", "entity_type": "paragraph", "bundle": "picture", "label": "Picture", "pages": False,
                "fields": {
                    "image": {"type": "image", "label": "Image", "cardinality": 1, "required": True, "populated": 2},
                    "caption": {"type": "string", "label": "Caption", "cardinality": 1, "required": False, "populated": 1},
                },
            },
            {
                "type": "commonspot-map", "entity_type": "paragraph", "bundle": "map", "label": "Map", "pages": False,
                "fields": {
                    "location": {"type": "geofield", "label": "Location", "cardinality": 1, "required": False, "populated": 1, "toadshade": "$raw"},
                    "zoom": {"type": "integer", "label": "Zoom", "cardinality": 1, "required": False, "populated": 1},
                },
            },
        ],
    }
    (site / "schema.json").write_text(json.dumps(schema, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
    print(ROOT)
