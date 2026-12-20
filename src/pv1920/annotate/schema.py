"""Offline validation of the JSON Schema vocabulary used by annotation tasks.

No optional dependency is assumed. Unsupported assertion keywords fail at task
loading rather than allowing an output through without validating them.
"""

import json
import math
import re

from .cache import dumps

SUPPORTED = {
    "$schema",
    "$id",
    "$defs",
    "definitions",
    "$ref",
    "title",
    "description",
    "default",
    "examples",
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "enum",
    "const",
    "anyOf",
    "oneOf",
    "allOf",
    "not",
    "minItems",
    "maxItems",
    "uniqueItems",
    "minLength",
    "maxLength",
    "pattern",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "minProperties",
    "maxProperties",
}


def _resolve(root: dict, ref: str):
    if not ref.startswith("#/"):
        raise ValueError("Only local JSON Schema references are supported")
    node = root
    for part in ref[2:].split("/"):
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


def check_schema(schema: dict) -> None:
    def walk(node):
        if isinstance(node, bool):
            return
        if not isinstance(node, dict):
            raise ValueError("Invalid JSON Schema node")
        if unknown := node.keys() - SUPPORTED:
            raise ValueError(f"Unsupported JSON Schema keywords: {sorted(unknown)}")
        if "$ref" in node:
            _resolve(schema, node["$ref"])
        for key in ("properties", "$defs", "definitions"):
            for child in node.get(key, {}).values():
                walk(child)
        for key in ("items", "additionalProperties", "not"):
            if key in node:
                walk(node[key])
        for key in ("anyOf", "oneOf", "allOf"):
            for child in node.get(key, []):
                walk(child)
        if "pattern" in node:
            re.compile(node["pattern"])

    walk(schema)


def schema_errors(value, schema: dict) -> list[str]:
    def visit(value, node, path, depth=0):
        if depth > 100:
            return [f"{path}: schema nesting exceeds 100"]
        if isinstance(node, bool):
            return [] if node else [f"{path}: forbidden value"]
        errors = []
        if "$ref" in node:
            errors.extend(visit(value, _resolve(schema, node["$ref"]), path, depth + 1))
        types = node.get("type", [])
        types = [types] if isinstance(types, str) else types
        checks = {
            "object": isinstance(value, dict),
            "array": isinstance(value, list),
            "string": isinstance(value, str),
            "integer": type(value) is int,
            "number": type(value) in (int, float),
            "boolean": type(value) is bool,
            "null": value is None,
        }
        if types and not any(checks.get(t, False) for t in types):
            return [f"{path}: expected {types}"]
        if "enum" in node and dumps(value) not in [dumps(v) for v in node["enum"]]:
            errors.append(f"{path}: outside enum")
        if "const" in node and dumps(value) != dumps(node["const"]):
            errors.append(f"{path}: differs from const")
        for keyword in ("anyOf", "oneOf", "allOf"):
            if keyword in node:
                valid = sum(not visit(value, child, path, depth + 1) for child in node[keyword])
                if not {"anyOf": valid > 0, "oneOf": valid == 1, "allOf": valid == len(node[keyword])}[
                    keyword
                ]:
                    errors.append(f"{path}: fails {keyword}")
        if "not" in node and not visit(value, node["not"], path, depth + 1):
            errors.append(f"{path}: fails not")
        if isinstance(value, dict):
            for key in node.get("required", []):
                if key not in value:
                    errors.append(f"{path}: missing {key}")
            for key, item in value.items():
                child = node.get("properties", {}).get(key, node.get("additionalProperties", True))
                errors.extend(visit(item, child, f"{path}.{key}", depth + 1))
            for keyword, bad in (
                ("minProperties", len(value) < node.get("minProperties", 0)),
                ("maxProperties", len(value) > node.get("maxProperties", float("inf"))),
            ):
                if bad:
                    errors.append(f"{path}: fails {keyword}")
        if isinstance(value, list):
            for i, item in enumerate(value):
                errors.extend(visit(item, node.get("items", True), f"{path}[{i}]", depth + 1))
            if len(value) < node.get("minItems", 0) or len(value) > node.get("maxItems", float("inf")):
                errors.append(f"{path}: array length out of range")
            if node.get("uniqueItems") and len({dumps(v) for v in value}) != len(value):
                errors.append(f"{path}: duplicate items")
        if isinstance(value, str):
            if len(value) < node.get("minLength", 0) or len(value) > node.get("maxLength", float("inf")):
                errors.append(f"{path}: string length out of range")
            if "pattern" in node and not re.search(node["pattern"], value):
                errors.append(f"{path}: pattern mismatch")
        if type(value) in (int, float):
            if not math.isfinite(value):
                errors.append(f"{path}: non-finite number")
            for key, bad in (
                ("minimum", value < node.get("minimum", -float("inf"))),
                ("maximum", value > node.get("maximum", float("inf"))),
                ("exclusiveMinimum", value <= node.get("exclusiveMinimum", -float("inf"))),
                ("exclusiveMaximum", value >= node.get("exclusiveMaximum", float("inf"))),
            ):
                if bad:
                    errors.append(f"{path}: fails {key}")
        return errors

    return visit(value, schema, "$")


def parse_json(raw: str):
    def invalid(constant):
        raise ValueError(f"Invalid JSON number: {constant}")

    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(f"Invalid JSON number: {value}")
        return number

    return json.loads(raw, parse_constant=invalid, parse_float=finite_float, object_pairs_hook=unique_pairs)
