#!/usr/bin/env python3
"""An OpenAPI payload as a PlantUML class diagram, and its delta against the base.

The API tab's schema tree answers "what is in this field?", one level at a time. It cannot
answer "what is the shape of this payload?": on `GET /api/pets` the three new vet fields sit
two levels down a tree that has to be opened by hand. This module draws that shape, from the
two specs, for each request and response body: an arrow in from a small Response or Request
box, then one class per object schema, its plain fields as members, and every nested or
referenced object (array items too) as an association.

**No second differ.** The two sides are written as plain `.puml` text, and from there it is
the Data tab's machinery, `puml-diff/puml_diff.py`: same green, same struck red. What it
leaves behind is the Data tab's distance ladder (`wash=False`): no amber behind the impacted
classes and their neighbours, and a legend of two words, `added or removed`. A payload is a
handful of classes and the whole is always "the response", so there is no wall to find the
change in (Victor, 4 Dec 2026). A body with nothing to mark is drawn plain, which is what
the Data tab draws for an unchanged diagram, and so is a body the base did not have at all
(`puml-diff.sh` does the same for an added diagram: all green says "all of this changed",
and what happened is "this is new"). An operation the branch removed has no new side and is
drawn all struck.

The classes are read off the raw specs, not off the inlined one Swagger UI draws: a `$ref`
is what names a class, and one followed `$ref` is one class however many fields reach it.

**Many operations share a schema**, so a diagram is keyed by the hash of its text, and the
page carries each distinct one once. `allocate` caps them (changed bodies are served first),
and a body past the cap, or one PlantUML refused, simply has no diagram: the page does not
offer the switch there and the tree goes on working.

`plantuml` is optional, as it is on the Data tab: missing, `render_svgs` answers nothing and
the tab is what it was.

**Nothing the spec says is lost to the picture** (Victor, 11 Dec 2026: "so that I'm not missing
any detail of the Swagger"). A member line has room for a name, a star and a type; everything
else a field carries -- its description, example, enum, pattern, bounds, read-only -- is
gathered beside the diagram as `docs`, `{class: {field: tooltip text}}`, and the page hangs
each text on its line as the hover tip. A field the branch changed says what the base had
(`was …`); one it removed says so, and keeps the base's words.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "puml-diff"))
import puml_diff  # noqa: E402 - ships with the skill, beside this directory

REQUEST = "request"

ENUM_SHOWN = 8           # an inline enum's values, on the field's own line
TIP_ENUM = 40            # and in its tooltip, where there is room for the whole list
TIP_TEXT = 600           # a description longer than this is cut in the tooltip
MAX_REF_HOPS = 32        # a chain of `$ref`s longer than this is a loop
MAX_DIAGRAMS = 150       # distinct diagrams one page may carry; each one is a JVM's work
MAX_SVG_BYTES = 2_500_000  # and their weight, against a page of 3-4 MB
RENDER_TIMEOUT = 300     # seconds, for the one JVM that draws all of them

# Left to right, unlike the Data tab's: this picture sits inside a response row, where the
# width is there for the taking and every pixel of height pushes the next status down.
PREAMBLE = ("left to right direction", "hide empty members",
            "skinparam classAttributeIconSize 0")
_PLAIN_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# PlantUML draws its failures: both of these arrive as a valid .svg, exit code 0.
_RENDER_FAILED = ("Syntax Error", "Cannot find Graphviz", "Dot executable")
# Dead weight, and a `<!--` inside a <script> is a parser state nobody wants to be in.
_SVG_NOISE = re.compile(r'<!--.*?-->|<\?plantuml.*?\?>|\sdata-source-line="\d+"', re.S)


def _alias(name: str) -> str:
    return name if _PLAIN_NAME.match(name) else re.sub(r"\W", "_", name)


def _types(schema: dict) -> list:
    """The schema's types, without `null`: 3.1 spells nullable as `[string, 'null']`."""
    t = schema.get("type")
    return [x for x in (t if isinstance(t, list) else [t]) if x and x != "null"]


def _nullable(schema: dict) -> bool:
    t = schema.get("type")
    return bool(schema.get("nullable")) or (isinstance(t, list) and "null" in t)


def _primitive(schema: dict) -> str:
    """The most specific word: `date` rather than `string`, `int64` rather than `integer`."""
    types = _types(schema)
    word = schema.get("format") if isinstance(schema.get("format"), str) else None
    word = word or (" | ".join(types) if types else "any")
    values = schema.get("enum")
    if isinstance(values, list) and values:
        shown = ", ".join(str(v) for v in values[:ENUM_SHOWN])
        more = len(values) - ENUM_SHOWN
        word = f"{word} {{{shown}{f', +{more}' if more > 0 else ''}}}"
    return word + ("?" if _nullable(schema) else "")


class Model:
    """The classes one payload reaches, in the order the payload reaches them."""

    def __init__(self, spec: dict):
        self.spec = spec
        self.classes: dict = {}   # name -> {"kind": "class"|"enum", "members": [...]}
        self.links: list = []     # (from class, to class, end label)
        self.docs: dict = {}      # alias -> {"": the class's facts, field: its facts}

    def follow(self, node) -> tuple:
        """`node` with every `$ref` in front of it followed, and the name the last one gave."""
        name = None
        for _ in range(MAX_REF_HOPS):
            ref = node.get("$ref") if isinstance(node, dict) else None
            if not isinstance(ref, str):
                break
            name = ref.rsplit("/", 1)[-1]
            node = self._at(ref)
            if node is None:         # an external ref: the name is all there is to say
                return {}, name
        return (node if isinstance(node, dict) else {}), name

    def _at(self, ref: str):
        if not ref.startswith("#/"):
            return None
        node = self.spec
        for part in ref[2:].split("/"):
            part = part.replace("~1", "/").replace("~0", "~")
            node = node.get(part) if isinstance(node, dict) else None
        return node

    def flat(self, schema, depth: int = 0) -> tuple:
        """`schema` with its `allOf` folded in, and its name.

        `allOf: [{$ref: X}]` beside a description is how a generator says "an X, nullable",
        so a lone part with no properties of its own lends its name; two parts make a new
        shape, named for its owner, which is the only name it has."""
        s, name = self.follow(schema)
        parts = s.get("allOf")
        if not isinstance(parts, list) or depth > MAX_REF_HOPS:
            return s, name
        merged = {k: v for k, v in s.items() if k not in ("allOf", "properties", "required")}
        props, required = {}, []
        for part in parts:
            sub, sub_name = self.flat(part, depth + 1)
            if len(parts) == 1 and not s.get("properties"):
                name = name or sub_name
            props.update(sub.get("properties") or {})
            required += sub.get("required") or []
            for key in ("type", "format", "enum", "items", "additionalProperties",
                        "oneOf", "anyOf"):
                if key in sub:
                    merged.setdefault(key, sub[key])
        props.update(s.get("properties") or {})
        required += s.get("required") or []
        return {**merged, "properties": props, "required": required}, name

    def reach(self, schema, hint: str) -> tuple:
        """What a schema is, as a field sees it: `(type word, classes it lands on, many?)`."""
        s, name = self.flat(schema)
        variants = s.get("oneOf") or s.get("anyOf")
        if isinstance(variants, list) and variants:
            found = [self.reach(v, f"{hint}{i + 1}") for i, v in enumerate(variants)]
            words = list(dict.fromkeys(f[0] for f in found))
            classes = list(dict.fromkeys(c for f in found for c in f[1]))
            return " | ".join(words), classes, any(f[2] for f in found)
        types = _types(s)
        if "array" in types or "items" in s:
            word, classes, _ = self.reach(s.get("items") or {}, hint)
            return f"{word}[]", classes, True
        if s.get("properties") or (name and "object" in types):
            return self._class(name or s.get("title") or hint, s)
        extra = s.get("additionalProperties")
        if isinstance(extra, dict) and extra:
            word, classes, _ = self.reach(extra, hint)
            return f"map[{word}]", classes, True
        if name and isinstance(s.get("enum"), list) and s["enum"]:
            if name not in self.classes:
                self.classes[name] = {"kind": "enum", "members": [str(v) for v in s["enum"]]}
                self._doc_class(name, s)
            return name, [name], False
        if name and not s:           # an external ref: nothing to open, still a type
            return name, [], False
        if "object" in types:
            return "object", [], False
        return _primitive(s), [], False

    def _class(self, name: str, s: dict) -> tuple:
        if name not in self.classes:     # registered first: a schema may reach itself
            members: list = []
            self.classes[name] = {"kind": "class", "members": members}
            self._doc_class(name, s)
            required = s.get("required") or []
            for prop, sub in (s.get("properties") or {}).items():
                word, classes, many = self.reach(sub, f"{name}.{prop}")
                must = prop in required
                self.docs[_alias(name)][prop] = {"required": must, **self.facts(sub)}
                if not classes:
                    members.append(f"{prop}{'*' if must else ''} : {word}")
                for target in classes:
                    # The multiplicity sits in the end label, as on the Data tab's diagram:
                    # the differ reads a changed one as a changed association.
                    end = "~*" if many else "1" if must else "0..1"
                    self.links.append((name, target, f"{end} {prop}"))
        return name, [name], False

    def _doc_class(self, name: str, s: dict):
        about = s.get("description") or s.get("title")
        self.docs[_alias(name)] = {"": {"description": _cut(about)} if about else {}}

    def facts(self, raw) -> dict:
        """What the spec says about one field, beyond its name and type: `{label: words}`.

        The field's own keywords win over its target's: in 3.1 a `description` beside a
        `$ref` is the field's, and the referenced schema's is the class's."""
        own = raw if isinstance(raw, dict) else {}
        s, _ = self.flat(raw)
        s = {**s, **{k: v for k, v in own.items() if k != "$ref"}}
        out = _facts(s)
        items, _ = self.flat(s.get("items")) if isinstance(s.get("items"), dict) else ({}, None)
        for label, words in _facts(items, inner=True).items():
            out.setdefault(f"each {label}", words)
        return out

    def puml(self) -> str:
        lines = ["@startuml", *PREAMBLE, ""]
        for name, c in self.classes.items():
            alias = _alias(name)
            head = name if alias == name else f'"{name}" as {alias}'
            lines += [f"{c['kind']} {head} {{", *(f"  {m}" for m in c["members"]), "}"]
        lines.append("")
        lines += [f'{_alias(a)} --> "{end}" {_alias(b)}' for a, b, end in self.links]
        return "\n".join([*lines, "", "@enduml"]) + "\n"


EMPTY = Model({}).puml()


def _cut(text) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= TIP_TEXT else text[:TIP_TEXT - 1] + "…"


def _value(v) -> str:
    """A spec value as a reader would type it: a string bare, anything else as JSON."""
    if isinstance(v, str):
        return v
    if hasattr(v, "isoformat"):      # YAML reads `2013-01-01` as a date, not a string
        return v.isoformat()
    try:
        return json.dumps(v, default=str, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(v)


def _bounds(low, high, low_open=False, high_open=False) -> str | None:
    """`1..30`, `≥ 1`, `< 100`: one phrase for a pair of limits, either of which may be missing."""
    if low is None and high is None:
        return None
    if low is not None and high is not None and not low_open and not high_open:
        return f"{_value(low)}..{_value(high)}"
    parts = []
    if low is not None:
        parts.append(f"{'>' if low_open else '≥'} {_value(low)}")
    if high is not None:
        parts.append(f"{'<' if high_open else '≤'} {_value(high)}")
    return ", ".join(parts)


def _facts(s: dict, inner: bool = False) -> dict:
    """Every keyword of a schema that the member line cannot carry, in the order a reader
    asks for them: what it means, what it looks like, what it may be, what it must be."""
    if not isinstance(s, dict) or not s:
        return {}
    out: dict = {}
    if not inner and (s.get("description") or s.get("title")):
        out["description"] = _cut(s.get("description") or s.get("title"))
    examples = s.get("examples")
    if "example" in s:
        out["example"] = _value(s["example"])
    elif isinstance(examples, list) and examples:
        out["example"] = _value(examples[0])
    elif isinstance(examples, dict) and examples:   # OpenAPI's named Example Objects
        first = next(iter(examples.values()))
        out["example"] = _value(first.get("value") if isinstance(first, dict) else first)
    if "default" in s:
        out["default"] = _value(s["default"])
    if "const" in s:
        out["const"] = _value(s["const"])
    values = s.get("enum")
    if isinstance(values, list) and values:
        shown = ", ".join(_value(v) for v in values[:TIP_ENUM])
        more = len(values) - TIP_ENUM
        out["one of"] = shown + (f", +{more} more" if more > 0 else "")
    if isinstance(s.get("pattern"), str):
        out["pattern"] = s["pattern"]
    if not inner and isinstance(s.get("format"), str) and s["format"] not in (
            "int32", "int64", "date", "date-time", "float", "double"):
        out["format"] = s["format"]       # the ones the type word does not already say
    length = _bounds(s.get("minLength"), s.get("maxLength"))
    if length:
        out["length"] = length
    low, high = s.get("minimum"), s.get("maximum")
    low_open = s.get("exclusiveMinimum") is True
    high_open = s.get("exclusiveMaximum") is True
    if isinstance(s.get("exclusiveMinimum"), (int, float)) and s["exclusiveMinimum"] is not True:
        low, low_open = s["exclusiveMinimum"], True       # 3.1: the bound itself
    if isinstance(s.get("exclusiveMaximum"), (int, float)) and s["exclusiveMaximum"] is not True:
        high, high_open = s["exclusiveMaximum"], True
    value = _bounds(low, high, low_open, high_open)
    if value:
        out["value"] = value
    if "multipleOf" in s:
        out["multiple of"] = _value(s["multipleOf"])
    count = _bounds(s.get("minItems"), s.get("maxItems"))
    if count:
        out["items"] = count
    if s.get("uniqueItems"):
        out["unique items"] = "yes"
    keys = _bounds(s.get("minProperties"), s.get("maxProperties"))
    if keys:
        out["keys"] = keys
    if inner:
        return out
    if s.get("readOnly"):
        out["read-only"] = "only in responses"
    if s.get("writeOnly"):
        out["write-only"] = "only in requests"
    if _nullable(s):
        out["nullable"] = "may be null"
    if s.get("deprecated"):
        out["deprecated"] = "yes"
    docs = s.get("externalDocs")
    if isinstance(docs, dict) and docs.get("url"):
        out["docs"] = str(docs["url"])
    return out


def _tip(name: str, now: dict | None, was: dict | None) -> str:
    """One field's tooltip: its name and whether it must be sent, then each fact on a line.

    `now` is the branch's side, `was` the base's; a fact that differs says what it was, and
    a field the branch no longer has is told from the base's side."""
    side = now if now is not None else was or {}
    head = name
    if "required" in side:
        head += " — required" if side["required"] else " — optional"
    lines = [head]
    if now is None:
        lines.append("removed by this branch")
    if was is not None and now is not None and was.get("required") != now.get("required") \
            and "required" in was:
        lines.append(f"was {'required' if was['required'] else 'optional'}")
    labels = list(dict.fromkeys([*side, *((was or {}) if now is not None else {})]))
    for label in labels:
        if label == "required":
            continue
        value = side.get(label)
        old = (was or {}).get(label) if now is not None else None
        if label == "description" and value:
            lines.append(value)
            if old is not None and old != value:
                lines.append(f"(was: {old})")
            continue
        if value is None:
            lines.append(f"{label}: none (was: {old})")
        elif old is not None and old != value:
            lines.append(f"{label}: {value} (was: {old})")
        elif value == "yes" or label in ("read-only", "write-only", "nullable"):
            lines.append(label if value == "yes" else f"{label}: {value}")
        else:
            lines.append(f"{label}: {value}")
    return "\n".join(lines)


def tips(old: dict | None, new: dict | None) -> dict:
    """The two sides' `docs` as the page's tooltips: `{class: {field or "": text}}`.

    A class keyed `""` is the class's own description; a field with nothing to say still
    says required or optional, which is what its star means."""
    old, new = old or {}, new or {}
    out: dict = {}
    for cls in dict.fromkeys([*new, *old]):
        mine: dict = {}
        before, after = old.get(cls), new.get(cls)
        for field in dict.fromkeys([*(after or {}), *(before or {})]):
            now = after.get(field) if after is not None else None
            was = before.get(field) if before is not None else None
            if field == "":
                about = (now or was or {}).get("description")
                if about:
                    mine[""] = f"{cls}\n{about}"
                continue
            if now is None and after is not None and was is not None:
                mine[field] = _tip(field, None, was)
            elif now is not None:
                mine[field] = _tip(field, now, was if before is not None else None)
            else:                     # a class only the base has: drawn struck, told whole
                mine[field] = _tip(field, None, was)
        if mine:
            out[cls] = mine
    return out


def _model(spec: dict, schema, root: str):
    """The classes one payload reaches, with its root box, or None for a bare value."""
    model = Model(spec)
    _, classes, many = model.reach(schema, root)
    if not model.classes:
        return None
    if root not in model.classes:
        model.classes = {root: {"kind": "class", "members": []}, **model.classes}
        model.links[:0] = [(root, target, "~*" if many else "1") for target in classes]
    return model


def schema_puml(spec: dict, schema, root: str) -> str | None:
    """One payload as PlantUML, or None when it holds no object at all (a bare string).

    A small `root` box (Response, Request) points at where the payload starts, with the
    arrow's end saying one or many. It is what makes a change of the payload's own shape
    visible: a list that became a page object is that arrow, red to the old class and green
    to the new one, and no class in between has a field to mark it. An inline payload is
    already named `root`, so it needs no box."""
    model = _model(spec, schema, root)
    return model.puml() if model else None


def delta(old: str | None, new: str | None, absent: bool = False) -> tuple:
    """`(puml, changed)`: the delta of two sides, or `new` plain when there is nothing to mark.

    `absent` says the base had no such body at all, not merely no class in it."""
    if absent or old == new:
        return new, False
    before, after = puml_diff.parse(old or EMPTY), puml_diff.parse(new or EMPTY)
    if not puml_diff._impacted(before, after):
        return new, False
    return puml_diff.diff(before, after, wash=False), True


def bodies(spec: dict, op: dict) -> dict:
    """Every body of one operation: `{"request application/json": (schema, root), …}`.

    The key is what the page can read off a block: `request`, or the `data-code` of the
    response row, and the value of the media type select."""
    model = Model(spec)
    out: dict = {}

    def add(slot: str, holder, root: str):
        body, _ = model.follow(holder)
        content = body.get("content")
        if not isinstance(content, dict):
            return
        for media, entry in content.items():
            if isinstance(entry, dict) and isinstance(entry.get("schema"), dict):
                out[f"{slot} {media}"] = (entry["schema"], root)

    if op.get("requestBody"):
        add(REQUEST, op["requestBody"], "Request")
    responses = op.get("responses")
    for status, response in (responses.items() if isinstance(responses, dict) else ()):
        add(str(status), response, "Response")
    return out


def _old_body(old: dict, key: str):
    """The base's side of a body. A swapped media type (`*/*` to `application/problem+json`)
    is still the same response, so the same slot under another media type will do."""
    if key in old:
        return old[key]
    slot = key.split(" ", 1)[0]
    return next((v for k, v in old.items() if k.split(" ", 1)[0] == slot), None)


def plan(old_spec: dict, new_spec: dict, old_ops: dict, new_ops: dict,
         docs: dict | None = None) -> tuple:
    """What every body of the rendered spec would draw.

    `(diagrams, per_op, changed)`: `{id: puml}`, each distinct text once;
    `{"GET /x": {"200 */*": id}}`; and the ids that show a change. `docs`, when given, is
    filled with `{id: tips}`, each picture's field tooltips. Two bodies of one shape but
    other words are two ids: a tooltip must not tell one operation's field in another's."""
    diagrams: dict = {}
    per_op: dict = {}
    changed: set = set()
    for key in sorted(set(old_ops) | set(new_ops)):
        was = bodies(old_spec, old_ops[key]) if key in old_ops else {}
        gone = key not in new_ops      # a removed operation is drawn off its old side
        now = was if gone else bodies(new_spec, new_ops[key])
        for slot, (schema, root) in now.items():
            before = _old_body(was, slot)
            old_model = _model(old_spec, before[0], before[1]) if before else None
            new_model = None if gone else _model(new_spec, schema, root)
            old_text = old_model.puml() if old_model else None
            new_text = new_model.puml() if new_model else None
            text, moved = delta(old_text, new_text, absent=before is None)
            if not text:
                continue
            # A removed operation is all the base's, told as removed; otherwise the branch's
            # words, with what the base said where it said something else.
            told = tips(old_model.docs if old_model else None,
                        {} if gone else new_model.docs if new_model else None)
            words = json.dumps(told, sort_keys=True, ensure_ascii=False) if told else ""
            ident = hashlib.sha1((text + words).encode()).hexdigest()[:10]  # noqa: S324
            diagrams[ident] = text
            if docs is not None and told:
                docs[ident] = told
            per_op.setdefault(key, {})[slot] = ident
            if moved:
                changed.add(ident)
    return diagrams, per_op, changed


def _queue(diagrams: dict, changed: set) -> list:
    """The order the budget is spent in: what moved first, a reviewer's reason to be here."""
    return sorted(diagrams, key=lambda ident: ident not in changed)


def allocate(diagrams: dict, per_op: dict, changed: set,
             render=None, limit: int = MAX_DIAGRAMS, budget: int = MAX_SVG_BYTES) -> tuple:
    """`(svgs, per_op)`: the drawn pictures, and only the bodies that have one."""
    render = render or render_svgs
    wanted = _queue(diagrams, changed)[:limit]
    drawn = render({ident: diagrams[ident] for ident in wanted})
    svgs: dict = {}
    spent = 0
    for ident in wanted:
        svg = drawn.get(ident)
        if svg and spent + len(svg) <= budget:
            svgs[ident] = svg
            spent += len(svg)
    kept = {}
    for op, slots in per_op.items():
        mine = {slot: ident for slot, ident in slots.items() if ident in svgs}
        if mine:
            kept[op] = mine
    return svgs, kept


def render_svgs(pumls: dict) -> dict:
    """`{id: puml}` to `{id: themed inline svg}`, in one JVM. Whatever failed is left out.

    Nothing here is allowed to fail a build: a diagram is a second view of a tree that is
    already on the page."""
    exe = shutil.which("plantuml")
    if not exe or not pumls:
        return {}
    try:
        # Beside this file, except in the copy of the script that travels alone.
        sys.path.insert(0, str(HERE))
        from hrbuild.shared.svg import inline_svg
    except ImportError:
        return {}
    with tempfile.TemporaryDirectory(prefix="schema-puml-") as tmp:
        folder = Path(tmp)
        sources = []
        for ident, text in pumls.items():
            source = folder / f"{ident}.puml"
            source.write_text(text, encoding="utf-8")
            sources.append(str(source))
        try:
            subprocess.run([exe, "-tsvg", "-nometadata", "-charset", "UTF-8", *sources],
                           capture_output=True, timeout=RENDER_TIMEOUT, check=False)
        except (OSError, subprocess.SubprocessError) as e:
            print(f"[schema-puml] plantuml failed: {e}", file=sys.stderr)
            return {}
        out = {}
        for ident in pumls:
            path = folder / f"{ident}.svg"
            if not path.is_file():
                continue
            raw = path.read_text(encoding="utf-8")
            if any(word in raw for word in _RENDER_FAILED):
                continue
            out[ident] = _SVG_NOISE.sub("", inline_svg(path, folder))
    return out
