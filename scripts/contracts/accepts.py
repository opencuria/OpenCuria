"""Tell what a receiver does not accept of what a sender may send.

The two sides of a connection run different releases during an update, each with its
own JSON Schema of the same message. What counts is the direction: a sender may promise
more than before and a receiver may demand less, never the other way round.

Objects are open unless ``additionalProperties`` is false: receivers ignore keys their
schema does not declare. Keywords this module does not know make a schema incomparable
unless both sides state them alike, so a new one never passes unseen.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import cast

Schema = dict[str, object]

_REF_PREFIX = "#/$defs/"
#: Say nothing about the values.
_ANNOTATIONS = frozenset({"title", "description", "default", "examples", "$comment"})
#: Compared one by one below.
_COMPARED = frozenset(
    {
        "type",
        "enum",
        "const",
        "properties",
        "required",
        "additionalProperties",
        "items",
    }
)
_LOWER_BOUNDS = ("minimum", "exclusiveMinimum", "minLength", "minItems")
_UPPER_BOUNDS = ("maximum", "exclusiveMaximum", "maxLength", "maxItems")


def as_schema(value: object) -> Schema:
    """Return *value* as a schema; ``true`` and a missing one allow everything."""
    if value is None or value is True:
        return {}
    if isinstance(value, dict):
        return cast("Schema", value)
    raise ValueError(f"not a schema this check knows: {value!r}")


def as_list(value: object) -> list[object]:
    """Return *value* as a list, empty without one."""
    return cast("list[object]", value) if isinstance(value, list) else []


def _spelled(value: object) -> str:
    """Spell a JSON value so that equal ones are equal (and 1 is not true)."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


@dataclass(frozen=True)
class Side:
    """The contract of one side, and how findings name that side."""

    name: str
    document: Schema

    def alternatives(self, node: object) -> list[Schema]:
        """Return the schemas of which a value matches one: each of one type or value."""
        schema = as_schema(node)
        if "$ref" in schema:
            name = str(schema["$ref"]).removeprefix(_REF_PREFIX)
            target = as_schema(self.document["$defs"]).get(name)
            if target is None:
                raise ValueError(f"{self.name} has no definition {schema['$ref']}")
            return self.alternatives(_merged(schema, "$ref", target))
        if "anyOf" in schema:
            options = [
                _merged(schema, "anyOf", option) for option in as_list(schema["anyOf"])
            ]
            return [each for option in options for each in self.alternatives(option)]
        if isinstance(schema.get("type"), list):
            return [{**schema, "type": kind} for kind in as_list(schema["type"])]
        if len(values := as_list(schema.get("enum"))) > 1:
            return [{**schema, "enum": [value]} for value in values]
        return [schema]


def _merged(schema: Schema, keyword: str, target: object) -> Schema:
    """Return *target* with the siblings *keyword* has in *schema*."""
    siblings = {
        key: value
        for key, value in schema.items()
        if key != keyword and key not in _ANNOTATIONS
    }
    inner = as_schema(target)
    if both := sorted(siblings.keys() & inner.keys()):
        raise ValueError(f"{keyword} and its siblings both state {', '.join(both)}")
    return {**inner, **siblings}


@dataclass(frozen=True)
class Comparison:
    """What *receiver* does not accept of what *sender* may send."""

    receiver: Side
    sender: Side
    #: Pairs that are being compared: schemas may contain themselves.
    _open: set[tuple[str, str]] = field(default_factory=set[tuple[str, str]])

    def differences(self, receiver: object, sender: object, where: str) -> list[str]:
        """Return a line per difference, none when everything is accepted."""
        pair = (_spelled(receiver), _spelled(sender))
        if pair in self._open:
            return []
        self._open.add(pair)
        try:
            accepted = self.receiver.alternatives(receiver)
            found: list[str] = []
            for sent in self.sender.alternatives(sender):
                found += self._closest(accepted, sent, where)
        except ValueError as exc:
            return [f"{where}: {exc}"]
        finally:
            self._open.discard(pair)
        return list(dict.fromkeys(found))

    def _closest(self, accepted: list[Schema], sent: Schema, where: str) -> list[str]:
        """Compare with the alternative of the receiver that fits best."""
        results: list[tuple[bool, list[str]]] = []
        for option in accepted:
            found = self._compare(option, sent, where)
            if not found:
                return []
            results.append((option.get("type") != sent.get("type"), found))
        return min(results, key=lambda result: (result[0], len(result[1])))[1]

    def _compare(self, accepted: Schema, sent: Schema, where: str) -> list[str]:
        wanted, given = accepted.get("type"), sent.get("type")
        if wanted not in (None, given) and (wanted, given) != ("number", "integer"):
            return [self._refusal(where, f"the type {given or 'any'}")]
        return [
            *self._values(accepted, sent, where),
            *self._limits(accepted, sent, where),
            *self._objects(accepted, sent, where),
            *self._items(accepted, sent, where),
        ]

    def _refusal(self, where: str, sent: str) -> str:
        return f"{where}: {self.receiver.name} refuses {sent} of {self.sender.name}"

    def _values(self, accepted: Schema, sent: Schema, where: str) -> list[str]:
        """Compare the one value of an enumeration or a constant."""
        wanted, given = _only_value(accepted), _only_value(sent)
        if wanted in (None, given):
            return []
        sent_values = f"the value {given}" if given else "values it does not list"
        return [self._refusal(where, sent_values)]

    def _limits(self, accepted: Schema, sent: Schema, where: str) -> list[str]:
        """Compare bounds, and every keyword without a rule of its own."""
        found: list[str] = []
        for keyword in sorted(accepted.keys() - _ANNOTATIONS - _COMPARED):
            wanted, given = accepted[keyword], sent.get(keyword)
            if isinstance(wanted, int | float) and isinstance(given, int | float):
                below = keyword in _LOWER_BOUNDS and given >= wanted
                above = keyword in _UPPER_BOUNDS and given <= wanted
                if below or above:
                    continue
            if _spelled(wanted) != _spelled(given):
                values = f"values beyond its {keyword} {_spelled(wanted)}"
                found.append(self._refusal(where, values))
        return found

    def _objects(self, accepted: Schema, sent: Schema, where: str) -> list[str]:
        declared = as_schema(accepted.get("properties"))
        given = as_schema(sent.get("properties"))
        certain = as_list(sent.get("required"))
        found = [
            f"{where}: {self.receiver.name} requires {name},"
            f" which {self.sender.name} may leave out"
            for name in as_list(accepted.get("required"))
            if name not in certain
        ]
        others = accepted.get("additionalProperties")
        for name, schema in given.items():
            inner = f"{where}.{name}"
            if name in declared:
                found += self.differences(declared[name], schema, inner)
            elif others is False:
                found.append(self._refusal(where, f"the key {name}"))
            else:
                found += self.differences(others, schema, inner)
        more = sent.get("additionalProperties")
        if isinstance(more, dict):
            if others is False:
                found.append(self._refusal(where, "keys it does not declare"))
            else:
                found += self.differences(others, cast("Schema", more), f"{where}.*")
        return found

    def _items(self, accepted: Schema, sent: Schema, where: str) -> list[str]:
        if "items" not in accepted:
            return []
        return self.differences(accepted["items"], sent.get("items"), f"{where}[]")


def _only_value(schema: Schema) -> str | None:
    """Return the value an alternative is limited to, None without one."""
    if "const" in schema:
        return _spelled(schema["const"])
    values = as_list(schema.get("enum"))
    return _spelled(values[0]) if values else None
