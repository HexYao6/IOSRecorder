#!/usr/bin/env python3
"""Validate an IOSRecorder export document against schemas/recording.schema.json.

Self-contained: supports the subset of JSON Schema draft-07 used by this project
(type, required, properties, additionalProperties, items, const, minimum, maximum,
minLength, oneOf, local $ref).
"""
import json
import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    ROOT = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
else:
    ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "schemas" / "recording.schema.json"


def _resolve(schema, root):
    seen = set()
    while "$ref" in schema:
        ref = schema["$ref"]
        if ref in seen:
            raise ValueError("circular $ref: " + ref)
        seen.add(ref)
        if not ref.startswith("#/"):
            raise ValueError("unsupported $ref: " + ref)
        node = root
        for part in ref[2:].split("/"):
            node = node[part]
        schema = node
    return schema


def _type_ok(value, expected):
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    return True


def validate(value, schema, root, path="$"):
    errors = []
    schema = _resolve(schema, root)

    if "oneOf" in schema:
        matches = 0
        for branch in schema["oneOf"]:
            if not validate(value, branch, root, path):
                matches += 1
        if matches != 1:
            errors.append(f"{path}: value matches {matches} of oneOf branches, expected exactly 1")
        return errors

    expected = schema.get("type")
    if expected and not _type_ok(value, expected):
        errors.append(f"{path}: expected {expected}, got {type(value).__name__}")
        return errors

    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}, got {value!r}")

    if isinstance(value, str) and "minLength" in schema and len(value) < schema["minLength"]:
        errors.append(f"{path}: string length {len(value)} < {schema['minLength']}")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: {value} > maximum {schema['maximum']}")

    if isinstance(value, dict):
        for req in schema.get("required", []):
            if req not in value:
                errors.append(f"{path}: missing required field '{req}'")
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in props:
                    errors.append(f"{path}: unexpected field '{key}'")
        for key, sub in props.items():
            if key in value:
                errors.extend(validate(value[key], sub, root, f"{path}.{key}"))

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: array length {len(value)} < minItems {schema['minItems']}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: array length {len(value)} > maxItems {schema['maxItems']}")
        item_schema = schema.get("items")
        if item_schema:
            for idx, item in enumerate(value):
                errors.extend(validate(item, item_schema, root, f"{path}[{idx}]"))

    return errors


def validate_document(document):
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return validate(document, schema, schema)


def self_test():
    """Verify the validator accepts valid documents and rejects malformed ones."""
    valid = {
        "session_id": "session-001",
        "screen": {"points_width": 375, "points_height": 812, "pixels_width": 1125, "pixels_height": 2436, "scale": 3},
        "target_screen": {"id": "iphone-xr", "label": "iPhone XR", "pixels_width": 828, "pixels_height": 1792,
                          "points_width": 414, "points_height": 896, "scale": 2, "source": "preset"},
        "actions": [
            {"type": "click", "timestamp": 1000, "x": 0.5, "y": 0.5, "duration": 0.11, "bundle_id": "com.example.app",
             "process_id": 123, "event_id": "evt-123-1", "touch_id": "touch-123-1", "x_px": 414.0, "y_px": 896.0},
            {"type": "swipe", "timestamp": 2000, "start": {"x": 0.2, "y": 0.5},
             "end": {"x": 0.8, "y": 0.5}, "duration": 0.5, "bundle_id": "com.example.app",
             "process_id": 123, "event_id": "evt-123-2",
             "path": [{"x": 0.2, "y": 0.5}, {"x": 0.35, "y": 0.51}, {"x": 0.5, "y": 0.5}, {"x": 0.8, "y": 0.5}],
             "path_t": [0.0, 0.12, 0.25, 0.5],
             "start_px": {"x": 165.6, "y": 896.0}, "end_px": {"x": 662.4, "y": 896.0},
             "path_px": [{"x": 165.6, "y": 896.0}, {"x": 289.8, "y": 913.9}, {"x": 414.0, "y": 896.0}, {"x": 662.4, "y": 896.0}]},
            {"type": "long_press", "timestamp": 3000, "x": 0.5, "y": 0.5,
             "duration": 1.2, "bundle_id": "com.example.app", "event_id": "evt-123-3"},
            {"type": "pause", "timestamp": 3001.2, "duration": 5.0, "bundle_id": "com.example.app",
             "event_id": "pause-evt-123-3", "after_event_id": "evt-123-3"},
        ],
    }
    assert not validate_document(valid), validate_document(valid)
    assert not validate_document({"session_id": "session-001", "actions": []})

    invalid_cases = [
        {"actions": []},
        {"session_id": "s", "actions": [{"type": "click", "timestamp": 1, "x": 1.5, "y": 0.5, "bundle_id": "a"}]},
        {"session_id": "s", "actions": [{"type": "tap", "timestamp": 1, "x": 0.5, "y": 0.5, "bundle_id": "a"}]},
        {"session_id": "s", "actions": [{"type": "click", "timestamp": 1, "x": 0.5, "y": 0.5}]},
        {"session_id": "s", "actions": [{"type": "click", "timestamp": 1, "x": 0.5, "y": 0.5, "bundle_id": "a", "process_id": 0}]},
        {"session_id": "", "actions": []},
        {"session_id": "s", "actions": [{"type": "swipe", "timestamp": 1, "start": {"x": 0.2, "y": 0.5}, "end": {"x": 0.8, "y": 0.5},
                                          "duration": 0.4, "bundle_id": "a", "path": [{"x": 0.2, "y": 0.5}]}]},
        {"session_id": "s", "actions": [{"type": "swipe", "timestamp": 1, "start": {"x": 0.2, "y": 0.5}, "end": {"x": 0.8, "y": 0.5},
                                          "duration": 0.4, "bundle_id": "a", "path": [{"x": 0.2, "y": 0.5}, {"x": 1.2, "y": 0.5}]}]},
        {"session_id": "s", "actions": [{"type": "swipe", "timestamp": 1, "start": {"x": 0.2, "y": 0.5}, "end": {"x": 0.8, "y": 0.5},
                                          "duration": 0.4, "bundle_id": "a", "path": "0.2,0.5;0.8,0.5"}]},
        {"session_id": "s", "actions": [{"type": "pause", "timestamp": 1, "bundle_id": "a"}]},
        {"session_id": "s", "actions": [{"type": "pause", "timestamp": 1, "duration": -0.5, "bundle_id": "a"}]},
        {"session_id": "s", "actions": [{"type": "pause", "timestamp": 1, "duration": 5, "bundle_id": "a", "x": 0.5}]},
        {"session_id": "s", "actions": [{"type": "click", "timestamp": 1, "x": 0.5, "y": 0.5, "bundle_id": "a", "x_px": -1}]},
        {"session_id": "s", "actions": [{"type": "click", "timestamp": 1, "x": 0.5, "y": 0.5, "bundle_id": "a", "x_px": "414"}]},
        {"session_id": "s", "screen": {"points_width": 375, "points_height": 812, "pixels_width": 1125, "pixels_height": 2436}, "actions": []},
        {"session_id": "s", "target_screen": {"id": "iphone-x", "pixels_width": 1125, "pixels_height": 2436}, "actions": []},
        {"session_id": "s", "actions": [{"type": "click", "timestamp": 1, "x": 0.5, "y": 0.5, "bundle_id": "a", "duration": -0.1}]},
        {"session_id": "s", "actions": [{"type": "swipe", "timestamp": 1, "start": {"x": 0.2, "y": 0.5}, "end": {"x": 0.8, "y": 0.5},
                                          "duration": 0.5, "bundle_id": "a", "path": [{"x": 0.2, "y": 0.5}, {"x": 0.8, "y": 0.5}],
                                          "path_t": [0.0, -0.1]}]},
        {"session_id": "s", "actions": [{"type": "swipe", "timestamp": 1, "start": {"x": 0.2, "y": 0.5}, "end": {"x": 0.8, "y": 0.5},
                                          "duration": 0.5, "bundle_id": "a", "path": [{"x": 0.2, "y": 0.5}, {"x": 0.8, "y": 0.5}],
                                          "path_t": "0.0,0.5"}]},
    ]
    for case in invalid_cases:
        assert validate_document(case), "expected invalid: " + json.dumps(case)
    print("SELF_TEST_OK")
    return 0


def main():
    if len(sys.argv) == 2 and sys.argv[1] == "--self-test":
        return self_test()
    if len(sys.argv) != 2:
        print("usage: validate_json.py <recording.json>")
        return 2
    path = Path(sys.argv[1])
    if not path.exists():
        print("file not found: " + str(path))
        return 2
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print("INVALID: not valid JSON: " + str(exc))
        return 1
    errors = validate_document(document)
    if errors:
        print("INVALID")
        for err in errors:
            print(" - " + err)
        return 1
    print("VALID: " + str(path))
    return 0


if __name__ == "__main__":
    sys.exit(main())
