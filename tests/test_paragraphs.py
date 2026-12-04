"""`toadshade-to-default-content` writing Paragraphs, against
`tests/fixtures/paragraphs-tree/` (built by `make_paragraphs_tree.py`), the
hand mapping `paragraphs-mapping.json`, and the real `drush dcer` export in
`default-content-paragraphs-export/` (Drupal 11.4.14, Paragraphs 1.23)."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

yaml = pytest.importorskip("yaml")

from toadshade.destinations.default_content import (  # noqa: E402
    ToadshadeToDefaultContent,
    infer_field_type,
    main,
)
from toadshade.destinations.drupal_config import (  # noqa: E402
    field_name,
    find_schema,
    generate,
    load_schema,
    machine_name,
)
from toadshade.destinations.mapping import Mapping  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
TREE = FIXTURES / "paragraphs-tree"
CONTENT = TREE / "content"
MAPPING = FIXTURES / "paragraphs-mapping.json"
EXPORT = FIXTURES / "default-content-paragraphs-export"


def convert(tmp_path, mapping=None, **options):
    mapping = Mapping.load(MAPPING) if mapping is None else mapping
    tool = ToadshadeToDefaultContent(CONTENT, tmp_path / "out", recipe="paragraphs-test", mapping=mapping, text_format="basic_html", **options)
    report = tool.run()
    return tool, report


def load_all(out_dir: Path) -> dict:
    found = {}
    for path in sorted((out_dir / "content").rglob("*.yml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        found.setdefault(path.parent.name, {})[path.stem] = data
    return found


def node_for(tool, found, alias):
    return found["node"][tool.uuid_for(tool.index.by_alias[alias])]


def bundles_of(items):
    return [i["entity"]["_meta"]["bundle"] for i in items]


def kinds(report, alias):
    return [kind for kind, _ in report.losses[alias]]


# -- mapping ------------------------------------------------------------------


def test_mapping_parses_the_paragraphs_section():
    mapping = Mapping.load(MAPPING)
    assert set(mapping.paragraphs) == {"text", "commonspot-faq", "columns", "image", "commonspot-map"}
    faq = mapping.paragraph_spec("commonspot-faq")
    assert faq.bundle == "faq" and faq.props == {"question": "field_question", "answer": "field_answer"} and faq.slots == {}
    assert mapping.paragraph_spec("columns").slots == {"left": "field_left", "right": "field_right"}
    assert mapping.paragraph_spec("commonspot-callout") is None
    assert mapping.field_spec("field_main").type == "paragraphs"
    assert mapping.components_field == "field_components"
    page = mapping.bundle_spec("cs_page", "cs_page", bundle_type="cs_page")
    assert page.components_field == "field_main" and page.props == {"subtitle": "field_subtitle"}
    assert mapping.components_field_for(page) == "field_main"
    assert mapping.components_field_for(mapping.bundle_spec("cs_news")) == "field_components", "falls back to the global one"
    assert mapping.paragraph_spec("text").text_field(mapping) == "field_body"
    assert not mapping.is_empty()


def test_mapping_without_paragraphs_is_unchanged_and_bad_specs_are_refused():
    assert Mapping().components_field_for(None) is None
    plain = Mapping.from_dict({"components_field": "field_components"})
    assert plain.components_field_for(None) is None, "a components field alone does not switch paragraphs on"
    assert Mapping.from_dict({"paragraphs": {}}).is_empty()
    with pytest.raises(ValueError, match="needs a `bundle`"):
        Mapping.from_dict({"paragraphs": {"text": {"props": {"body": "field_body"}}}})
    with pytest.raises(ValueError, match="must map names to field names"):
        Mapping.from_dict({"paragraphs": {"text": {"bundle": "text", "props": {"body": None}}}})
    with pytest.raises(ValueError):
        Mapping.from_dict({"fields": {"field_x": {"type": "paragraph"}}})
    inferred = Mapping.from_dict({"paragraphs": {"text": {"bundle": "text", "props": {"body": "field_body"}}}})
    assert inferred.paragraph_spec("text").text_field(inferred) == "field_body", "a `body` prop is text even untyped"


def test_bundle_spec_prefers_the_bundle_type_then_the_top_component():
    mapping = Mapping.from_dict({"bundles": {"cs_news": {"type": "news"}, "text": {"type": "wrong"}, "post": {"type": "post"}}})
    assert mapping.bundle_spec("text", "x", bundle_type="cs_news").type == "news"
    assert mapping.bundle_spec("text", "x").type == "wrong"
    assert mapping.bundle_spec("node-post", "post").type == "post"


def test_untyped_paragraph_fields_are_inferred_from_the_value():
    assert infer_field_type("image", {"$asset": "assets/x.png"}) == "image"
    assert infer_field_type("file", {"$asset": "assets/x.pdf"}) == "file"
    assert infer_field_type("body", "plain words") == "text"
    assert infer_field_type("answer_html", "<p>x</p>") == "text"
    assert infer_field_type("answer", "<p>x</p>") == "text"
    assert infer_field_type("location", {"$raw": {"type": "geofield", "values": []}}) == "text"
    assert infer_field_type("flag", True) == "boolean"
    assert infer_field_type("zoom", 12) == "integer"
    assert infer_field_type("price", 1.5) == "decimal"
    assert infer_field_type("tags", ["a", "b"]) == "string"
    assert infer_field_type("question", "Why?") == "string"


# -- the nested shape, against what Drupal exports -------------------------------


def exported_probe():
    node = yaml.safe_load(next((EXPORT / "node").glob("*.yml")).read_text(encoding="utf-8"))
    return node


def test_paragraph_items_have_the_shape_dcer_exports(tmp_path):
    exported = exported_probe()
    tool, _ = convert(tmp_path)
    found = load_all(tool.out_dir)
    about = node_for(tool, found, "/about")

    real_item = exported["default"]["field_components"][0]
    ours_item = about["default"]["field_main"][0]
    assert list(real_item) == ["entity"] == list(ours_item), "an item is {entity: {...}}, nothing else: no target_id, no target_revision_id"
    real_meta, ours_meta = real_item["entity"]["_meta"], ours_item["entity"]["_meta"]
    assert list(real_meta) == ["version", "entity_type", "uuid", "bundle", "default_langcode"] == list(ours_meta)
    assert ours_meta["version"] == "1.0" and ours_meta["entity_type"] == "paragraph" and ours_meta["default_langcode"] == "en"
    assert "depends" not in ours_meta, "dependencies are declared on the host node, as dcer does"
    assert set(ours_item["entity"]["default"]) <= set(real_item["entity"]["default"]) | {"field_body"}
    assert ours_item["entity"]["default"]["status"] == [{"value": True}] == real_item["entity"]["default"]["status"]
    text_real = real_item["entity"]["default"]["field_text"][0]
    text_ours = ours_item["entity"]["default"]["field_body"][0]
    assert set(text_real) == {"value", "format"} == set(text_ours)

    # Nesting: the real columns paragraph holds paragraphs in field_left/field_right; so does ours.
    real_columns = next(i["entity"] for i in exported["default"]["field_components"] if i["entity"]["_meta"]["bundle"] == "columns")
    ours_columns = next(i["entity"] for i in about["default"]["field_main"] if i["entity"]["_meta"]["bundle"] == "columns")
    assert list(real_columns["default"]["field_left"][0]) == ["entity"] == list(ours_columns["default"]["field_left"][0])
    real_picture = real_columns["default"]["field_right"][0]["entity"]["default"]["field_picture"][0]
    ours_picture = ours_columns["default"]["field_right"][0]["entity"]["default"]["field_image"][0]
    assert set(real_picture) == {"entity", "alt", "title", "width", "height"} == set(ours_picture)
    assert ours_picture["entity"] in about["_meta"]["depends"] and about["_meta"]["depends"][ours_picture["entity"]] == "file"
    assert set(exported["_meta"]["depends"].values()) == {"file"}, "the real export too: the file is the node's dependency"


def test_fixture_export_came_from_drupal():
    exported = exported_probe()
    assert exported["_meta"]["bundle"] == "fielded_page"
    assert bundles_of(exported["default"]["field_components"]) == ["text", "faq", "columns"]
    files = list((EXPORT / "file").glob("*.yml"))
    assert len(files) == 1 and (EXPORT / "file" / "probe.png").exists()


# -- the writer ------------------------------------------------------------------


def test_page_wrapper_routes_props_and_slots_into_fields_and_paragraphs(tmp_path):
    tool, report = convert(tmp_path)
    found = load_all(tool.out_dir)
    about = node_for(tool, found, "/about")
    default = about["default"]
    assert about["_meta"]["bundle"] == "cs_page"
    assert default["field_subtitle"] == [{"value": "Who we are"}], "a prop renamed by the bundle spec's `props`"
    assert "body" not in default, "nothing was left for the body"
    assert "subtitle" not in default
    assert bundles_of(default["field_main"]) == ["text", "faq", "columns"]
    assert bundles_of(default["field_aside"]) == ["text"]
    text = default["field_main"][0]["entity"]["default"]["field_body"][0]
    assert text["format"] == "basic_html", "the `html` source format maps through `formats`"
    assert 'src="/sites/default/files/toadshade/campus.png"' in text["value"], "the inline image is repointed at the file entity"
    assert "\r" not in text["value"]
    faq = default["field_main"][1]["entity"]["default"]
    assert faq["field_question"] == [{"value": "Where are we?"}]
    assert faq["field_answer"] == [{"value": "<p>On the <strong>hill</strong>.</p>", "format": "basic_html"}], "the `answer_html` companion wins over the Markdown `answer`"
    columns = default["field_main"][2]["entity"]["default"]
    assert bundles_of(columns["field_left"]) == ["text"] and bundles_of(columns["field_right"]) == ["picture"]
    picture = columns["field_right"][0]["entity"]["default"]
    assert picture["field_image"][0]["alt"] == "Seal" and picture["field_image"][0]["title"] == "The seal"
    assert picture["field_caption"] == [{"value": "Our seal"}]
    assert found["file"][picture["field_image"][0]["entity"]]["default"]["filename"] == [{"value": "seal.png"}]
    assert len(about["_meta"]["depends"]) == 2 and set(about["_meta"]["depends"].values()) == {"file"}
    assert "fields-flattened" not in kinds(report, "/about") and "bundle-collapsed" not in kinds(report, "/about")
    assert any("6 paragraph(s)" in what and "2 file(s)" in what for what in report.written["/about"])


def test_unmapped_component_type_is_flattened_into_a_text_paragraph(tmp_path):
    tool, report = convert(tmp_path)
    found = load_all(tool.out_dir)
    about = node_for(tool, found, "/about")
    callout = about["default"]["field_aside"][0]["entity"]
    assert callout["_meta"]["bundle"] == "text"
    body = callout["default"]["field_body"][0]["value"]
    assert body.startswith("<h3>Visit</h3>") and "<p>Come by.</p>" in body
    assert '<dd><a href="/contact">Directions</a></dd>' in body, "its other props are a <dl>, as the generic path writes them"
    losses = report.losses["/about"]
    assert ("paragraph-unmapped", "`commonspot-callout` has no paragraph mapping; flattened into a `text` paragraph (`field_body`)") in losses
    assert "reference-link-only" in kinds(report, "/about")


def test_unmapped_component_type_falls_back_to_the_body_when_no_text_paragraph_is_mapped(tmp_path):
    mapping = Mapping.load(MAPPING)
    del mapping.paragraphs["text"]
    tool, report = convert(tmp_path, mapping=mapping)
    found = load_all(tool.out_dir)
    about = node_for(tool, found, "/about")
    assert "field_aside" not in about["default"]
    body = about["default"]["body"][0]
    assert "<h3>Visit</h3>" in body["value"] and "<p>Come by.</p>" in body["value"]
    assert "<p>Welcome to the" in body["value"], "the now-unmapped text components go to the body too"
    assert bundles_of(about["default"]["field_main"]) == ["faq", "columns"]
    assert sum(k == "paragraph-unmapped" for k in kinds(report, "/about")) == 3  # text, text in columns, callout
    assert any("flattened into the body" in detail for kind, detail in report.losses["/about"] if kind == "paragraph-unmapped")


def test_raw_props_dropped_props_hoisted_slots_and_markdown(tmp_path):
    tool, report = convert(tmp_path)
    found = load_all(tool.out_dir)
    contact = node_for(tool, found, "/contact")
    main_items = contact["default"]["field_main"]
    assert bundles_of(main_items) == ["map", "text", "faq", "text"], "the FAQ's unmapped `notes` slot follows it as a sibling"
    map_ = main_items[0]["entity"]["default"]
    location = map_["field_location"][0]
    assert location["format"] == "basic_html" and location["value"].startswith("<pre>{")
    assert "&quot;type&quot;: &quot;geofield&quot;" in location["value"] and "37.78" in location["value"]
    assert map_["field_zoom"] == [{"value": 12}]
    assert "label_text" not in json.dumps(map_)
    assert main_items[1]["entity"]["default"]["field_body"] == [{"value": "<p>Call us at <strong>555-0100</strong>.</p>", "format": "basic_html"}]
    assert main_items[3]["entity"]["default"]["field_body"][0]["value"] == "<p>Lot B, after six.</p>"
    losses = report.losses["/contact"]
    assert ("raw-as-json", "`commonspot-map.location` is a `$raw` geofield value; written to `field_location` as JSON") in losses
    assert ("paragraph-prop-dropped", "`commonspot-map.label_text` has no field on paragraph type `map`; dropped (Main campus)") in losses
    assert ("paragraph-slot-hoisted", "`commonspot-faq.notes` has no paragraphs field on `faq`; its 1 component(s) follow the paragraph as siblings") in losses
    assert [k for k in kinds(report, "/contact") if k == "markdown-rendered"] == ["markdown-rendered", "markdown-rendered"]
    assert set(kinds(report, "/contact")) == {"raw-as-json", "paragraph-prop-dropped", "paragraph-slot-hoisted", "markdown-rendered"}


def test_bundle_without_a_wrapper_puts_its_components_in_the_components_field(tmp_path):
    tool, report = convert(tmp_path)
    found = load_all(tool.out_dir)
    launch = node_for(tool, found, "/news/launch")
    assert launch["_meta"]["bundle"] == "cs_news", "the bundle's top-level `type` names the node type, not the first component"
    assert bundles_of(launch["default"]["field_components"]) == ["text", "faq"]
    assert launch["default"]["field_components"][1]["entity"]["default"]["field_answer"][0]["value"] == "<p>Today.</p>"
    assert "body" not in launch["default"]
    assert report.losses.get("/news/launch", []) == []
    home = node_for(tool, found, "/")
    assert bundles_of(home["default"]["field_main"]) == ["picture", "text"]
    assert home["default"]["field_main"][0]["entity"]["default"]["field_image"][0]["alt"] == "Campus, wide"
    assert "path" not in home["default"] and kinds(report, "/") == ["alias-dropped"]
    # The same bytes in two bundles are one file entity, depended on by both nodes.
    campus = home["default"]["field_main"][0]["entity"]["default"]["field_image"][0]["entity"]
    about = node_for(tool, found, "/about")
    assert campus in about["_meta"]["depends"]
    assert len(found["file"]) == 2


def test_paragraph_uuids_are_deterministic_and_distinct(tmp_path):
    first, _ = convert(tmp_path / "a")
    second, _ = convert(tmp_path / "b")
    assert first.entities == second.entities

    def walk(items, seen):
        for it in items:
            record = it["entity"]
            assert record["_meta"]["uuid"] not in seen
            seen.add(record["_meta"]["uuid"])
            for value in record["default"].values():
                if isinstance(value, list) and value and isinstance(value[0], dict) and "entity" in value[0] and isinstance(value[0]["entity"], dict):
                    walk(value, seen)

    seen: set = set()
    for _type, data in first.entities.values():
        for name, value in data["default"].items():
            if name.startswith("field_") and value and isinstance(value[0], dict) and isinstance(value[0].get("entity"), dict):
                walk(value, seen)
    assert len(seen) == 14


def test_without_a_mapping_the_tree_is_flattened_as_before(tmp_path):
    tool, report = convert(tmp_path, mapping=Mapping())
    found = load_all(tool.out_dir)
    about = node_for(tool, found, "/about")
    assert about["_meta"]["bundle"] == "article"
    assert "field_main" not in about["default"] and "<p>Welcome to the" in about["default"]["body"][0]["value"]
    assert not any(k.startswith("paragraph-") for k in kinds(report, "/about"))
    assert "fields-flattened" in kinds(report, "/about")


# -- config from the schema -------------------------------------------------------


def test_schema_is_found_beside_the_content_root():
    assert find_schema(CONTENT) == TREE / "_site" / "schema.json"
    assert find_schema(CONTENT, site_dir=TREE / "_site") == TREE / "_site" / "schema.json"
    assert find_schema(FIXTURES / "default-content-tree") is None
    assert machine_name("CommonSpot-FAQ Element!") == "commonspot_faq_element"
    assert machine_name("2nd") == "f_2nd"
    assert field_name("Question") == "field_question" and field_name("field_zoom") == "field_zoom"
    assert field_name("body") == "body" and field_name("body", "paragraph") == "field_body"
    assert len(field_name("a_very_long_field_name_from_the_source_system_x")) <= 32


def test_generated_config_describes_the_model():
    generated = generate(load_schema(TREE / "_site" / "schema.json"), text_format="basic_html")
    names = set(generated.config)
    assert {"node.type.cs_page", "node.type.cs_news", "paragraphs.paragraphs_type.text", "paragraphs.paragraphs_type.faq",
            "paragraphs.paragraphs_type.columns", "paragraphs.paragraphs_type.picture", "paragraphs.paragraphs_type.map"} <= names
    assert {"field.storage.node.field_main", "field.storage.node.field_aside", "field.storage.node.field_subtitle",
            "field.storage.node.field_components", "field.storage.node.field_published_on",
            "field.storage.paragraph.field_body", "field.storage.paragraph.field_left", "field.storage.paragraph.field_image",
            "field.storage.paragraph.field_location"} <= names
    assert "field.field.paragraph.faq.field_question" in names and "field.field.node.cs_news.field_components" in names
    assert "core.entity_form_display.node.cs_page.default" in names and "core.entity_view_display.paragraph.text.default" in names
    assert len(generated.config) == 49

    news = generated.config["node.type.cs_news"]
    assert news["type"] == "cs_news" and news["name"] == "News item" and news["description"] is None and news["help"] is None
    assert generated.config["node.type.cs_page"]["description"].startswith("A CommonSpot page")
    faq = generated.config["paragraphs.paragraphs_type.faq"]
    assert faq["id"] == "faq" and faq["label"] == "FAQ" and faq["behavior_plugins"] == {}

    main = generated.config["field.storage.node.field_main"]
    assert main["type"] == "entity_reference_revisions" and main["settings"] == {"target_type": "paragraph"} and main["cardinality"] == -1
    assert main["module"] == "entity_reference_revisions" and main["dependencies"] == {"module": ["entity_reference_revisions", "node"]}
    main_field = generated.config["field.field.node.cs_page.field_main"]
    handler = main_field["settings"]["handler_settings"]
    assert handler["target_bundles"] == {"text": "text", "faq": "faq", "columns": "columns", "picture": "picture", "map": "map"}, "component types resolve to paragraph bundles"
    assert "paragraphs.paragraphs_type.faq" in main_field["dependencies"]["config"]
    assert main_field["required"] is False

    question = generated.config["field.field.paragraph.faq.field_question"]
    assert question["field_type"] == "string" and question["required"] is True and question["label"] == "Question"
    assert generated.config["field.storage.paragraph.field_question"]["module"] == "core"
    assert generated.config["field.storage.paragraph.field_question"]["dependencies"] == {"module": ["paragraphs"]}
    location = generated.config["field.field.paragraph.map.field_location"]
    assert location["field_type"] == "text_long" and "geofield" in location["description"]
    assert generated.config["field.storage.paragraph.field_image"]["settings"]["target_type"] == "file"
    assert generated.config["field.storage.node.field_published_on"]["settings"] == {"datetime_type": "date"}

    form = generated.config["core.entity_form_display.node.cs_page.default"]
    assert form["content"]["field_main"]["type"] == "paragraphs" and form["content"]["title"]["type"] == "string_textfield"
    assert "paragraphs" in form["dependencies"]["module"]
    view = generated.config["core.entity_view_display.paragraph.text.default"]
    assert view["content"]["field_body"] == {"type": "text_default", "label": "hidden", "weight": 0, "region": "content", "settings": {}, "third_party_settings": {}}

    assert generated.install == ["datetime", "entity_reference_revisions", "field", "file", "image", "node", "paragraphs", "path", "text"]
    assert ("config-raw-field", "`commonspot-map.location` is a `$raw` passthrough; created as `text_long`, values are written as JSON") in generated.losses
    assert any("`cs_news` has no components field" in note for note in generated.notes)


def test_generated_mapping_matches_the_hand_written_one():
    generated = generate(load_schema(TREE / "_site" / "schema.json"), text_format="basic_html").mapping
    expected = json.loads(MAPPING.read_text(encoding="utf-8"))
    expected.pop("_note")
    generated.pop("_note")
    # The hand mapping leaves out what the fixture never exercises.
    expected["bundles"]["cs_news"].update({"props": {"published_on": "field_published_on"}, "slots": {"field_components": "field_components"}, "components_field": "field_components"})
    expected["fields"]["field_published_on"] = {"type": "date"}
    expected["formats"] = {"*": "basic_html"}
    assert generated == expected
    assert Mapping.from_dict(generated).paragraph_spec("commonspot-map").props == {"location": "field_location", "zoom": "field_zoom"}


def test_generator_handles_unknown_types_name_clashes_and_other_entity_types():
    schema = {
        "toadshade": "0.2",
        "types": [
            {"type": "page", "pages": True, "label": "Page", "fields": {"Teaser": {"type": "html"}, "weight": {"type": "list", "allowed_values": {"a": "A", "b": "B"}}}},
            {"type": "quote", "component": True, "fields": {"text": {"type": "wysiwyg"}, "weight": {"type": "int"}, "author": {"type": "reference", "target_type": "node", "target_bundles": ["page"]}}},
            {"type": "stat", "entity_type": "paragraph", "fields": {"weight": {"type": "decimal"}, "mystery": {"type": "blob"}}},
            {"type": "comment", "entity_type": "comment", "pages": False, "attached_to": ["page"], "fields": {"comment_body": {"type": "text_long"}}},
        ],
    }
    generated = generate(schema, displays=False)
    names = set(generated.config)
    assert "paragraphs.paragraphs_type.quote" in names and "paragraphs.paragraphs_type.stat" in names
    assert not any("comment" in n for n in names)
    assert ("config-type-skipped", "`comment` (comment, pages False) is neither a page type nor an element type; no config written") in generated.losses
    assert generated.config["field.storage.node.field_teaser"]["type"] == "text_long"
    assert generated.config["field.storage.node.field_weight"]["type"] == "list_string"
    assert generated.config["field.storage.node.field_weight"]["settings"]["allowed_values"] == [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}]
    assert generated.config["field.storage.paragraph.field_weight"]["type"] == "integer", "first paragraph type with the name wins the storage"
    assert generated.config["field.storage.paragraph.field_stat_weight"]["type"] == "decimal", "a clash on the same entity type gets a longer name"
    assert any(kind == "config-field-renamed" and "`stat.weight`" in detail for kind, detail in generated.losses)
    assert generated.mapping["paragraphs"]["stat"]["props"]["weight"] == "field_stat_weight"
    assert generated.config["field.storage.paragraph.field_mystery"]["type"] == "text_long"
    assert any(kind == "config-raw-field" and "unknown type `blob`" in detail for kind, detail in generated.losses)
    author = generated.config["field.field.paragraph.quote.field_author"]
    assert author["settings"]["handler"] == "default:node" and author["settings"]["handler_settings"]["target_bundles"] == {"page": "page"}
    assert "node.type.page" in author["dependencies"]["config"]
    assert generated.mapping["fields"]["field_author"] == {"type": "entity_reference", "target": "node"}
    assert generated.mapping["fields"]["field_weight"] == {"type": "string"}, "the node's list_string got the global spec"
    assert generated.mapping["paragraphs"]["quote"]["fields"] == {"field_weight": {"type": "integer"}}, "the paragraph's differing type is a local override"
    assert "field.field.node.page.field_components" in names, "a page type with no paragraphs field gets one"
    assert generated.config["field.field.node.page.field_components"]["settings"]["handler_settings"]["target_bundles"] == {"quote": "quote", "stat": "stat"}
    assert not any(n.startswith("core.entity_") for n in names)
    assert "options" in generated.install and "datetime" not in generated.install
    with pytest.raises(ValueError):
        generate(load_schema(MAPPING))


def test_cli_generates_config_mapping_and_recipe(tmp_path, capsys):
    out = tmp_path / "cli"
    code = main([str(CONTENT), str(out), "--generate-config", "--write-mapping", str(out / "mapping.json"),
                 "--recipe", "cli-paragraphs", "--text-format", "basic_html", "--report", str(out / "REPORT.md"), "-q"])
    assert code == 0
    captured = capsys.readouterr()
    assert "config-raw-field: 1" in captured.err and "paragraph-unmapped: 1" in captured.err
    recipe = yaml.safe_load((out / "recipe.yml").read_text())
    assert recipe["install"] == ["datetime", "entity_reference_revisions", "field", "file", "image", "node", "paragraphs", "path", "text"]
    assert recipe["config"] == {"strict": False}
    assert len(list((out / "config").glob("*.yml"))) == 49
    node_type = yaml.safe_load((out / "config" / "node.type.cs_page.yml").read_text())
    assert node_type["type"] == "cs_page"
    mapping = json.loads((out / "mapping.json").read_text())
    assert mapping["paragraphs"]["commonspot-faq"]["bundle"] == "faq"
    nodes = [yaml.safe_load(p.read_text()) for p in (out / "content" / "node").glob("*.yml")]
    assert sorted(n["_meta"]["bundle"] for n in nodes) == ["cs_news", "cs_page", "cs_page", "cs_page"]
    about = next(n for n in nodes if n["default"]["title"] == [{"value": "About us"}])
    assert bundles_of(about["default"]["field_main"]) == ["text", "faq", "columns"], "the generated mapping drives the writer"
    report = (out / "REPORT.md").read_text(encoding="utf-8")
    assert "Config generated from the schema: 2 content type(s), 5 paragraph type(s)" in report
    assert "| `config-raw-field` |" in report and "| `paragraph-unmapped` |" in report

    # A hand mapping still wins over the generated one; --write-mapping alone writes no config.
    out2 = tmp_path / "cli2"
    assert main([str(CONTENT), str(out2), "--write-mapping", str(out2 / "m.json"), "--mapping", str(MAPPING), "-q"]) == 0
    assert (out2 / "m.json").exists() and not (out2 / "config").exists()
    assert "install" not in yaml.safe_load((out2 / "recipe.yml").read_text())

    # No schema anywhere: say so.
    assert main([str(FIXTURES / "default-content-tree"), str(tmp_path / "none"), "--generate-config"]) == 2
    captured = capsys.readouterr()
    assert "no _site/schema.json" in captured.err
    assert main([str(FIXTURES / "default-content-tree"), str(tmp_path / "explicit"), "--generate-config", "--schema", str(TREE / "_site" / "schema.json"), "--no-displays", "-q"]) == 0
    assert len(list((tmp_path / "explicit" / "config").glob("*.yml"))) == 35
