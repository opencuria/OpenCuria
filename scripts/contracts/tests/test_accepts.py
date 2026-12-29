"""Tests for the check whether a receiver accepts what a sender may send."""

from collections.abc import Mapping, Sequence

import pytest

from contracts.accepts import Comparison, Side, as_schema

STRING, INTEGER, NULL = ({"type": kind} for kind in ("string", "integer", "null"))


def refusals(
    receiver: object,
    sender: object,
    *,
    definitions: Mapping[str, object] | None = None,
    senders_definitions: Mapping[str, object] | None = None,
):
    """Compare two schemas; the sides may define the same names differently."""
    ours = Side("ours", {"$defs": definitions or {}})
    theirs = Side("theirs", {"$defs": senders_definitions or definitions or {}})
    comparison = Comparison(receiver=ours, sender=theirs)
    return comparison.differences(receiver, sender, "it")


def obj(required: Sequence[str] = (), **properties: object) -> dict[str, object]:
    return {"type": "object", "properties": properties, "required": list(required)}


def enum(*values: object) -> dict[str, object]:
    return {"type": "string", "enum": list(values)}


# Receiver, sender: everything the sender may send is accepted.
ACCEPTED: dict[str, tuple[object, object]] = {
    "the same": (STRING, STRING),
    "anything": ({}, STRING),
    "true": (True, obj(a=STRING)),
    "an integer as a number": ({"type": "number"}, INTEGER),
    "one of several types": ({"type": ["string", "null"]}, STRING),
    "one of several schemas": ({"anyOf": [STRING, NULL]}, NULL),
    "several of more schemas": (
        {"anyOf": [STRING, NULL, INTEGER]},
        {"anyOf": [INTEGER, NULL]},
    ),
    "both spellings of a choice": (
        {"anyOf": [STRING, NULL]},
        {"type": ["null", "string"]},
    ),
    "fewer values": (enum("a", "b"), enum("a")),
    "values split over schemas": ({"anyOf": [enum("a"), enum("b")]}, enum("a", "b")),
    "a value of an open type": (STRING, enum("a")),
    "a constant of an enumeration": (enum("a", "b"), {"type": "string", "const": "a"}),
    "a key the receiver ignores": (obj(a=STRING), obj(a=STRING, b=STRING)),
    "a key the sender dropped": (obj(a=STRING, b=STRING), obj(a=STRING)),
    "a key that became certain": (obj(a=STRING), obj(["a"], a=STRING)),
    "narrower bounds": (
        {"type": "integer", "minimum": 0, "maximum": 10},
        {"type": "integer", "minimum": 1, "maximum": 10},
    ),
    "a shorter text": (
        {"type": "string", "maxLength": 10},
        {"type": "string", "maxLength": 9, "pattern": "^a"},
    ),
    "items": ({"type": "array", "items": STRING}, {"type": "array", "items": STRING}),
    "items of an open list": ({"type": "array"}, {"type": "array", "items": STRING}),
    "a map of accepted values": (
        {"type": "object", "additionalProperties": STRING},
        {"type": "object", "additionalProperties": enum("a")},
    ),
    "a declared key as part of a map": (
        {"type": "object", "additionalProperties": STRING},
        obj(a=STRING),
    ),
    "the same rule of its own": (
        {"type": "string", "pattern": "^a", "format": "uuid"},
        {"type": "string", "pattern": "^a", "format": "uuid"},
    ),
    "other words": (
        {**STRING, "title": "A", "description": "a", "default": "x"},
        {**STRING, "title": "B", "description": "b"},
    ),
}

# Receiver, sender, what the finding says.
REFUSED: dict[str, tuple[object, object, str]] = {
    "another type": (STRING, INTEGER, "it: ours refuses the type integer of theirs"),
    "a number as an integer": (INTEGER, {"type": "number"}, "the type number"),
    "null": (STRING, {"anyOf": [STRING, NULL]}, "the type null"),
    "any type": (STRING, {}, "the type any"),
    "a new value": (enum("a"), enum("a", "b"), 'ours refuses the value "b" of theirs'),
    "a true for a one": ({"const": 1}, {"const": True}, "the value true"),
    "any text for values": (enum("a"), STRING, "values it does not list"),
    "a missing key": (
        obj(["a"], a=STRING),
        obj(a=STRING),
        "it: ours requires a, which theirs may leave out",
    ),
    "a key it forbids": (
        {**obj(a=STRING), "additionalProperties": False},
        obj(b=STRING),
        "ours refuses the key b of theirs",
    ),
    "a map it forbids": (
        {**obj(), "additionalProperties": False},
        {"type": "object", "additionalProperties": STRING},
        "keys it does not declare",
    ),
    "a map of other values": (
        {"type": "object", "additionalProperties": STRING},
        {"type": "object", "additionalProperties": INTEGER},
        "it.*: ours refuses the type integer",
    ),
    "a nested type": (
        obj(a=obj(b=STRING)),
        obj(a=obj(b=NULL)),
        "it.a.b: ours refuses the type null",
    ),
    "items of another type": (
        {"type": "array", "items": STRING},
        {"type": "array", "items": NULL},
        "it[]: ours refuses the type null",
    ),
    "items of any type": (
        {"type": "array", "items": STRING},
        {"type": "array"},
        "it[]: ours refuses the type any",
    ),
    "a lower bound": (
        {"type": "integer", "minimum": 1},
        {"type": "integer", "minimum": 0},
        "values beyond its minimum 1",
    ),
    "no bound": (
        {"type": "string", "maxLength": 10},
        STRING,
        "values beyond its maxLength 10",
    ),
    "a longer text": (
        {"type": "string", "maxLength": 10},
        {"type": "string", "maxLength": 11},
        "values beyond its maxLength 10",
    ),
    "another pattern": (
        {"type": "string", "pattern": "^a"},
        {"type": "string", "pattern": "^b"},
        'values beyond its pattern "^a"',
    ),
    "a keyword nobody knows": (
        {"type": "string", "unheard": {"of": 1}},
        STRING,
        "values beyond its unheard",
    ),
    "a choice that excludes the others": (
        {"oneOf": [STRING, INTEGER]},
        STRING,
        "values beyond its oneOf",
    ),
}


@pytest.mark.parametrize("name", ACCEPTED)
def test_what_the_sender_sends_is_accepted(name: str):
    assert refusals(*ACCEPTED[name]) == []


@pytest.mark.parametrize("name", REFUSED)
def test_what_the_receiver_refuses_is_named(name: str):
    receiver, sender, finding = REFUSED[name]

    found = refusals(receiver, sender)

    assert len(found) == 1
    assert finding in found[0]


def test_every_difference_is_reported():
    receiver = obj(["a", "b"], a=STRING, b=enum("x"))
    sender = obj(["b"], a=INTEGER, b=enum("x", "y", "z"))

    assert refusals(receiver, sender) == [
        "it: ours requires a, which theirs may leave out",
        "it.a: ours refuses the type integer of theirs",
        'it.b: ours refuses the value "y" of theirs',
        'it.b: ours refuses the value "z" of theirs',
    ]


def test_the_alternative_that_fits_best_explains_the_refusal():
    receiver = {"anyOf": [NULL, obj(["a"], a=STRING), obj(["b", "c"])]}

    assert refusals(receiver, obj(a=STRING)) == [
        "it: ours requires a, which theirs may leave out"
    ]


def test_references_are_looked_up_on_their_own_side():
    link = {"$ref": "#/$defs/Thing", "description": "a thing"}
    before = {"Thing": obj(["a"], a=STRING)}
    after = {"Thing": obj(["a"], a=NULL)}

    assert refusals(link, link, definitions=before) == []
    assert refusals(link, link, definitions=before, senders_definitions=after) == [
        "it.a: ours refuses the type null of theirs"
    ]


def test_a_schema_that_contains_itself_is_compared_once():
    link = {"$ref": "#/$defs/Tree"}
    leaves = {"type": "array", "items": link}
    before = {"Tree": obj(leaf=STRING, trees=leaves)}
    after = {"Tree": obj(leaf=INTEGER, trees=leaves)}

    assert refusals(link, link, definitions=before) == []
    assert refusals(link, link, definitions=before, senders_definitions=after) == [
        "it.leaf: ours refuses the type integer of theirs"
    ]


def test_the_siblings_of_a_choice_belong_to_every_alternative():
    receiver = {"anyOf": [STRING, NULL], "maxLength": 3}

    assert refusals(receiver, {"type": "string", "maxLength": 3}) == []
    assert len(refusals(receiver, {"type": "string", "maxLength": 4})) == 1


@pytest.mark.parametrize(
    ("receiver", "finding"),
    [
        ({"$ref": "#/$defs/Gone"}, "it: ours has no definition #/$defs/Gone"),
        (
            {"anyOf": [STRING], "type": "string"},
            "anyOf and its siblings both state type",
        ),
        (False, "not a schema this check knows: False"),
    ],
)
def test_what_cannot_be_compared_is_a_finding(receiver: object, finding: str):
    found = refusals(receiver, STRING)

    assert len(found) == 1
    assert finding in found[0]


def test_only_schemas_are_schemas():
    assert as_schema(None) == {}
    with pytest.raises(ValueError, match="not a schema"):
        as_schema(["a"])
