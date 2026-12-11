#!/usr/bin/env python3
"""The API tab's Diagram view: a payload as a class diagram, and its delta on the Data tab's
differ. Run directly under pytest; the rendering tests skip without PlantUML.

The delta itself belongs to `puml_diff.py` and is tested there. What is pinned here is what
is ours: which classes a schema makes, what the two sides are compared against, and how the
page's weight is kept down.
"""
from __future__ import annotations

import importlib.util
import re
import shutil
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import schema_puml as sp  # noqa: E402

GREEN, RED = "<color:#2E7D32>", "<color:#C62828>"


def spec(**schemas) -> dict:
    return {"components": {"schemas": schemas}}


def ref(name: str) -> dict:
    return {"$ref": f"#/components/schemas/{name}"}


def puml(schemas: dict, root: dict) -> str:
    return sp.schema_puml(spec(**schemas), root, "Response")


PET = {"type": "object", "required": ["id"], "properties": {
    "id": {"type": "integer", "format": "int32"},
    "birthDate": {"type": "string", "format": "date"},
    "name": {"type": "string"},
    "type": ref("PetType"),
    "visits": {"type": "array", "items": ref("Visit")},
}}
PET_TYPE = {"type": "object", "properties": {"name": {"type": "string"}}}
VISIT = {"type": "object", "properties": {"id": {"type": "integer"}}}
SCHEMAS = {"Pet": PET, "PetType": PET_TYPE, "Visit": VISIT}


# ── from a schema to classes ────────────────────────────────────────────────
def test_one_class_per_object_with_its_plain_fields_and_their_types():
    text = puml(SCHEMAS, {"type": "array", "items": ref("Pet")})
    pet = text.split("class Pet {")[1].split("}")[0].split("\n")
    assert [m.strip() for m in pet if m.strip()] == [
        "id* : int32", "birthDate : date", "name : string"]
    assert "class PetType {" in text and "class Visit {" in text


def test_a_nested_object_and_array_items_are_associations_not_fields():
    text = puml(SCHEMAS, ref("Pet"))
    assert 'Pet --> "0..1 type" PetType' in text
    assert 'Pet --> "~* visits" Visit' in text
    assert "visits :" not in text


def test_a_required_association_says_so():
    text = puml({"A": {"type": "object", "required": ["b"], "properties": {"b": ref("B")}},
                 "B": PET_TYPE}, ref("A"))
    assert 'A --> "1 b" B' in text


def test_a_schema_that_reaches_itself_is_one_class():
    node = {"type": "object", "properties": {"parent": ref("Node"), "kids": {
        "type": "array", "items": ref("Node")}}}
    text = puml({"Node": node}, ref("Node"))
    assert text.count("class Node {") == 1
    assert 'Node --> "0..1 parent" Node' in text and 'Node --> "~* kids" Node' in text


def test_all_of_folds_into_the_class_that_names_it():
    base = {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}}
    text = puml({"Base": base, "Cat": {"allOf": [ref("Base"), {
        "type": "object", "properties": {"lives": {"type": "integer"}}}]}}, ref("Cat"))
    assert "class Cat {" in text and "id* : string" in text and "lives : integer" in text
    assert "class Base" not in text


def test_a_lone_all_of_lends_its_name():
    text = puml({"Owner": {"type": "object", "properties": {"pet": {
        "allOf": [ref("Pet")], "description": "theirs"}}}, "Pet": PET_TYPE}, ref("Owner"))
    assert 'Owner --> "0..1 pet" Pet' in text


def test_one_of_reaches_every_variant():
    text = puml({"Box": {"type": "object", "properties": {"pay": {
        "oneOf": [ref("Card"), ref("Cash")]}}},
        "Card": PET_TYPE, "Cash": VISIT}, ref("Box"))
    assert 'Box --> "0..1 pay" Card' in text and 'Box --> "0..1 pay" Cash' in text


def test_an_inline_object_is_named_after_its_field():
    text = puml({"Pet": {"type": "object", "properties": {"chip": {
        "type": "object", "properties": {"code": {"type": "string"}}}}}}, ref("Pet"))
    assert 'class "Pet.chip" as Pet_chip {' in text
    assert 'Pet --> "0..1 chip" Pet_chip' in text


def test_a_named_enum_is_a_class_of_values_and_an_inline_one_rides_on_its_field():
    text = puml({"Pet": {"type": "object", "properties": {
        "kind": ref("Kind"),
        "mood": {"type": "string", "enum": ["CALM", "WILD"]}}},
        "Kind": {"type": "string", "enum": ["CAT", "DOG"]}}, ref("Pet"))
    assert "enum Kind {\n  CAT\n  DOG\n}" in text
    assert "mood : string {CALM, WILD}" in text


def test_a_map_nullable_and_an_array_of_scalars_keep_one_word_each():
    text = puml({"Pet": {"type": "object", "properties": {
        "tags": {"type": "array", "items": {"type": "string"}},
        "nick": {"type": ["string", "null"]},
        "scores": {"type": "object", "additionalProperties": {"type": "integer"}},
        "extra": {"type": "object"}}}}, ref("Pet"))
    assert "tags : string[]" in text and "nick : string?" in text
    assert "scores : map[integer]" in text and "extra : object" in text


def test_a_name_plantuml_would_split_gets_an_alias():
    text = puml({"com.acme.Pet": PET_TYPE}, ref("com.acme.Pet"))
    assert 'class "com.acme.Pet" as com_acme_Pet {' in text


@pytest.mark.parametrize("root", [{"type": "string"},
                                  {"type": "array", "items": {"type": "integer"}}, {}])
def test_a_body_with_no_object_has_no_diagram(root):
    assert puml({}, root) is None


# ── the delta ───────────────────────────────────────────────────────────────
def sides(before: dict, after: dict, root=None):
    root = root or ref("Pet")
    return puml(before, root), puml(after, root)


def test_an_arrow_enters_the_payload_saying_one_or_many():
    one = puml(SCHEMAS, ref("Pet"))
    assert 'class Response {' in one and 'Response --> "1" Pet' in one
    assert 'Response --> "~*" Pet' in puml(SCHEMAS, {"type": "array", "items": ref("Pet")})


def test_an_inline_payload_is_the_entry_itself():
    text = puml({}, {"type": "object", "properties": {"id": {"type": "integer"}}})
    assert text.count("class Response {") == 1 and "Response -->" not in text


def test_a_list_that_became_a_page_object_shows_on_the_arrow():
    page = {"type": "object", "properties": {"content": {"type": "array", "items": ref("Pet")}}}
    schemas = {**SCHEMAS, "PetPage": page}
    old = puml(schemas, {"type": "array", "items": ref("Pet")})
    text, changed = sp.delta(old, puml(schemas, ref("PetPage")))
    assert changed
    assert re.search(r'Response -\[#2E7D32[^\]]*\]-> "1" PetPage', text), text
    assert re.search(r'Response -\[#C62828[^\]]*\]-> "~\*" Pet : ', text), text


def test_a_new_field_is_green_and_the_rest_of_the_class_is_not():
    after = {**SCHEMAS, "Visit": {"type": "object", "properties": {
        "id": {"type": "integer"}, "vetId": {"type": "integer"}}}}
    text, changed = sp.delta(*sides(SCHEMAS, after))
    assert changed
    assert f"{GREEN}vetId : integer</color>" in text
    assert f"{GREEN}id : integer" not in text and RED not in text.split("hide")[1]


def test_a_delta_has_no_distance_wash_and_a_legend_of_two_words():
    """Victor, 4 Dec 2026: on a payload, only added or removed; every box the same plain
    background, on request bodies as on responses. The Data tab keeps its ladder."""
    after = {**SCHEMAS, "Visit": {"type": "object", "properties": {
        "id": {"type": "integer"}, "vetId": {"type": "integer"}}}}
    for root in ("Response", "Request"):
        old, new = (sp.schema_puml(spec(**s), ref("Pet"), root) for s in (SCHEMAS, after))
        text, changed = sp.delta(old, new)
        assert changed
        caption = next(ln for ln in text.splitlines() if ln.startswith("caption "))
        assert caption == ("caption <color:#2E7D32>added</color> or "
                           "<color:#C62828><s>removed</s></color>")
        assert "back:" not in text and "<back" not in text
        for word in ("impacted", "neighbours", *sp.puml_diff.RIPPLE):
            assert word not in text, word
        # The same two sides through the differ as the Data tab calls it: washed and keyed.
        graded = sp.puml_diff.diff(sp.puml_diff.parse(old), sp.puml_diff.parse(new))
        assert "class Visit #back:F2CF8E {" in graded and "class Pet #back:F4DCB4 {" in graded
        assert "impacted" in graded and "neighbours" in graded


def test_a_removed_field_is_red_and_struck():
    after = {**SCHEMAS, "Visit": {"type": "object", "properties": {}}}
    text, changed = sp.delta(*sides(SCHEMAS, after))
    assert changed and f"{RED}<s>id : integer</s></color>" in text


def test_a_new_class_and_its_association_are_green():
    after = {**SCHEMAS, "Pet": {**PET, "properties": {**PET["properties"], "vet": ref("Vet")}},
             "Vet": PET_TYPE}
    text, _ = sp.delta(*sides(SCHEMAS, after))
    assert "class Vet #line:2E7D32;text:2E7D32 {" in text
    assert re.search(r'Pet -\[#2E7D32,thickness=2\]-> "0\.\.1 vet" Vet', text), text


def test_an_unchanged_body_is_drawn_plain():
    text, changed = sp.delta(*sides(SCHEMAS, SCHEMAS))
    assert not changed and "#" not in text and "caption" not in text


def test_a_body_the_base_never_had_is_drawn_plain():
    text, changed = sp.delta(None, puml(SCHEMAS, ref("Pet")), absent=True)
    assert not changed and "#" not in text


def test_a_removed_body_is_all_struck_and_keeps_the_preamble():
    text, changed = sp.delta(puml(SCHEMAS, ref("Pet")), None)
    assert changed and "skinparam classAttributeIconSize 0" in text
    assert text.count("<s>") >= 4


def test_a_field_named_like_a_directive_stays_in_its_class():
    problem = {"type": "object", "properties": {"title": {"type": "string"},
                                                "header": {"type": "string"}}}
    after = {"Problem": {"type": "object", "properties": {
        **problem["properties"], "detail": {"type": "string"}}}}
    text, _ = sp.delta(*sides({"Problem": problem}, after, ref("Problem")))
    body = text.split("class Problem")[1]
    assert "title : string" in body and "header : string" in body


# ── planning a page ─────────────────────────────────────────────────────────
def op(status_schema: dict, media: str = "application/json", request=None) -> dict:
    out = {"responses": {"200": {"content": {media: {"schema": status_schema}}}}}
    if request:
        out["requestBody"] = {"content": {media: {"schema": request}}}
    return out


def test_identical_diagrams_are_one_picture():
    s = spec(**SCHEMAS)
    ops = {"GET /a": op(ref("Pet")), "GET /b": op(ref("Pet")),
           "POST /a": op(ref("Pet"), request=ref("Pet"))}
    diagrams, per_op, changed = sp.plan(s, s, ops, ops)
    assert len(diagrams) == 2 and not changed, "the same Pet, as a response and as a request"
    assert set(per_op["POST /a"]) == {"request application/json", "200 application/json"}
    assert per_op["GET /a"] == per_op["GET /b"]


def test_a_body_reached_through_a_ref_is_found():
    s = {**spec(**SCHEMAS), "components": {"schemas": SCHEMAS, "responses": {
        "Ok": {"content": {"*/*": {"schema": ref("Pet")}}}}}}
    ops = {"GET /a": {"responses": {200: {"$ref": "#/components/responses/Ok"}}}}
    _, per_op, _ = sp.plan(s, s, ops, ops)
    assert list(per_op["GET /a"]) == ["200 */*"]


def test_a_swapped_media_type_is_compared_with_what_it_replaced():
    old = spec(**SCHEMAS)
    new = spec(**{**SCHEMAS, "Visit": PET_TYPE})
    diagrams, per_op, changed = sp.plan(
        old, new, {"GET /a": op(ref("Pet"), "*/*")},
        {"GET /a": op(ref("Pet"), "application/problem+json")})
    only = per_op["GET /a"]["200 application/problem+json"]
    assert only in changed and GREEN in diagrams[only]


def test_a_removed_operation_is_drawn_struck_and_an_added_one_plain():
    s = spec(**SCHEMAS)
    diagrams, per_op, changed = sp.plan(
        s, s, {"GET /gone": op(ref("Pet"))}, {"GET /new": op(ref("Pet"))})
    gone, new = per_op["GET /gone"]["200 application/json"], per_op["GET /new"]["200 application/json"]
    assert gone in changed and "<s>" in diagrams[gone]
    assert new not in changed and "<s>" not in diagrams[new]


def test_changed_bodies_are_served_first_when_the_cap_bites():
    diagrams = {"a": "plain", "b": "moved"}
    per_op = {"GET /a": {"200 */*": "a"}, "GET /b": {"200 */*": "b"}}
    svgs, kept = sp.allocate(diagrams, per_op, {"b"}, render=lambda d: dict(d), limit=1)
    assert set(svgs) == {"b"} and set(kept) == {"GET /b"}


def test_the_byte_budget_drops_what_does_not_fit():
    diagrams = {"a": "x", "b": "y"}
    per_op = {"GET /a": {"200 */*": "a", "404 */*": "b"}}
    svgs, kept = sp.allocate(diagrams, per_op, set(), render=lambda d: {k: "z" * 60 for k in d},
                             budget=100)
    assert len(svgs) == 1 and len(kept["GET /a"]) == 1


def test_no_plantuml_means_no_diagrams_and_no_failure(monkeypatch):
    monkeypatch.setattr(sp.shutil, "which", lambda _: None)
    assert sp.render_svgs({"a": sp.EMPTY}) == {}
    assert sp.allocate({"a": sp.EMPTY}, {"GET /a": {"200 */*": "a"}}, set()) == ({}, {})


def test_a_plantuml_that_dies_is_no_failure(monkeypatch):
    monkeypatch.setattr(sp.shutil, "which", lambda _: "/bin/plantuml")

    def boom(*_a, **_k):
        raise OSError("no such file")
    monkeypatch.setattr(sp.subprocess, "run", boom)
    assert sp.render_svgs({"a": sp.EMPTY}) == {}


plantuml = pytest.mark.skipif(not shutil.which("plantuml"), reason="plantuml not installed")


@plantuml
def test_a_delta_renders_themed_and_without_its_comments():
    text, _ = sp.delta(*sides(SCHEMAS, {**SCHEMAS, "Visit": PET_TYPE}))
    svg = sp.render_svgs({"a": text})["a"]
    assert "var(--dgm-diff-add)" in svg and "--dgm-ripple" not in svg
    words = re.sub(r"<[^>]+>", " ", svg.split("</defs>")[-1]).split()
    assert words[-3:] == ["added", "or", "removed"], words[-6:]
    assert "<!--" not in svg and "<?plantuml" not in svg and "</script" not in svg.lower()


@plantuml
def test_what_plantuml_cannot_parse_is_left_out():
    assert sp.render_svgs({"bad": "@startuml\nclass {{{\n@enduml\n"}) == {}


# ── the page ────────────────────────────────────────────────────────────────
def _ovd():
    spec_ = importlib.util.spec_from_file_location("ovd_schema", HERE / "openapi-visual-diff.py")
    module = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(module)
    return module


def test_a_copy_opened_alone_carries_the_page_palette():
    """Embedded, the variables inherit from core.css; alone, the template has to have them."""
    template = _ovd().TEMPLATE
    core = (HERE / "hrbuild" / "assets" / "css" / "core.css").read_text(encoding="utf-8")
    light, dark = core.split("@media (prefers-color-scheme: dark)", 1)

    def values(text):
        return dict(re.findall(r"(--dgm-[a-z0-9-]+):\s*(#[0-9a-f]+)", text))

    block = template.split("The diagrams' colours")[1].split("body { margin: 0")[0]
    mine_light, mine_dark = block.split("@media (prefers-color-scheme: dark)", 1)
    for name, value in values(mine_light).items():
        assert values(light)[name] == value, name
    for name, value in values(mine_dark).items():
        assert values(dark)[name] == value, name
    # What a class diagram of ours is themed to: PlantUML's box, the differ's palette.
    assert {"--dgm-bg", "--dgm-box", "--dgm-line", "--dgm-fg", "--dgm-icon", "--dgm-diff-add",
            "--dgm-diff-del"} <= set(values(mine_light))


def test_no_diagrams_leaves_the_payload_without_a_switch(monkeypatch):
    ovd = _ovd()
    monkeypatch.setattr(sp.shutil, "which", lambda _: None)
    entries = {"GET /a": {"state": "untouched", "changes": [], "ghosts": []}}
    s = spec(**SCHEMAS)
    s["paths"] = {"/a": {"get": op(ref("Pet"))}}
    assert ovd.attach_diagrams(s, s, entries) == {}
    assert "diagrams" not in entries["GET /a"]
    assert '"diagrams": null' in ovd.render({"paths": {}}, entries, [], {}, "a", "b", {})


# ── what a member line cannot carry: the field's tooltip ────────────────────
DOCUMENTED = {"type": "object", "description": "A pet owner.", "required": ["phone"],
              "properties": {
                  "phone": {"type": "string", "description": "Where to call.", "example": "0721",
                            "pattern": "^[0-9]*$", "minLength": 1, "maxLength": 20},
                  "id": {"type": "integer", "readOnly": True, "minimum": 0},
                  "kind": {"type": "string", "enum": [f"k{i}" for i in range(12)]},
                  "pets": {"type": "array", "items": ref("Pet"), "maxItems": 5,
                           "description": "Their pets."},
              }}


def tips_of(old: dict | None, new: dict | None) -> dict:
    model = lambda s: sp._model(spec(**s, **SCHEMAS), ref("Owner"), "Response")  # noqa: E731
    return sp.tips(model(old).docs if old else None, model(new).docs if new else None)


def test_every_keyword_the_line_cannot_show_is_in_the_fields_tooltip():
    told = tips_of(None, {"Owner": DOCUMENTED})["Owner"]
    assert told[""] == "Owner\nA pet owner."
    assert told["phone"].split("\n") == [
        "phone — required", "Where to call.", "example: 0721", "pattern: ^[0-9]*$",
        "length: 1..20"]
    assert "read-only: only in responses" in told["id"] and "value: ≥ 0" in told["id"]
    assert told["id"].startswith("id — optional")
    assert "one of: k0, k1" in told["kind"] and "k11" in told["kind"], "the whole enum, not 8"
    assert told["pets"].split("\n") == ["pets — optional", "Their pets.", "items: ≤ 5"], \
        "an association's label is a field too"


def test_a_changed_field_says_what_the_base_had_and_a_removed_one_says_it_is_gone():
    before = {**DOCUMENTED, "properties": {**DOCUMENTED["properties"],
                                           "fax": {"type": "string", "description": "Old."}}}
    before["properties"]["phone"] = {**DOCUMENTED["properties"]["phone"], "maxLength": 30}
    told = tips_of({"Owner": before}, {"Owner": DOCUMENTED})["Owner"]
    assert "length: 1..20 (was: 1..30)" in told["phone"]
    assert told["fax"].split("\n")[:3] == ["fax — optional", "removed by this branch", "Old."]


def test_a_date_example_reads_as_typed_and_not_as_json():
    told = tips_of(None, {"Owner": {"type": "object", "properties": {
        "born": {"type": "string", "format": "date", "example": __import__("datetime").date(2013, 1, 1)}}}})
    assert told["Owner"]["born"].endswith("example: 2013-01-01")


def test_the_plan_hands_each_picture_its_tooltips_and_words_split_a_shared_shape():
    a = spec(**{**SCHEMAS, "Owner": DOCUMENTED})
    b = spec(**{**SCHEMAS, "Owner": {**DOCUMENTED, "description": "Someone else."}})
    docs: dict = {}
    _, per_op, _ = sp.plan(a, a, {"GET /a": op(ref("Owner"))}, {"GET /a": op(ref("Owner"))}, docs)
    ident = per_op["GET /a"]["200 application/json"]
    assert docs[ident]["Owner"]["phone"].startswith("phone — required")
    _, other, _ = sp.plan(b, b, {"GET /a": op(ref("Owner"))}, {"GET /a": op(ref("Owner"))})
    assert other["GET /a"]["200 application/json"] != ident
