"""Tools declare a dataclass for exactly the arguments the model may supply."""

import json
from dataclasses import MISSING, fields


def unpack_call(call):
    """Validate the tool call envelope before decoding tool-specific arguments."""
    try:
        fn = call["function"]
        name = fn["name"]
        args = fn["arguments"]
        call_id = call["id"]
        if (call["type"] == "function" and isinstance(name, str) and name
                and isinstance(args, str) and isinstance(call_id, str) and call_id):
            return call_id, name, args
    except (KeyError, TypeError):
        pass
    raise RuntimeError("Malformed tool call from model.")


def reject_duplicates(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("Duplicate tool argument.")
    return values


ARGUMENTS = json.JSONDecoder(object_pairs_hook=reject_duplicates)


def page(text, start, *, numbered=False, limit=12000):
    return page_lines(text.splitlines(), start, numbered=numbered, limit=limit)


def page_lines(source, start, *, numbered=False, limit=12000):
    if start < 1:
        raise ValueError("start must be a positive line number.")
    lines = []
    size = 0
    for n, line in enumerate(source, 1):
        if n < start:
            continue
        if lines and size + len(line) + 24 > limit:
            lines.append(f"[More available: repeat with start={n}]")
            break
        if len(line) > limit:
            line = line[:limit] + " [long line truncated]"
        lines.append(f"{n}: {line}" if numbered else line)
        size += len(lines[-1]) + 1
    return "\n".join(lines) or "(no lines)"


def text_file(path):
    if not path.is_file() or path.stat().st_size > 4_000_000:
        raise ValueError("Expected a regular text file up to 4 MB.")
    content = path.read_bytes().decode("utf-8")
    if "\0" in content:
        raise ValueError("Binary file.")
    return content


class Tool:
    # Chat filters write tools by policy. Their implementations must also use
    # write_target and apply_change to check the path and confirm each proposal.
    writes = False

    def schema(self):
        properties = {}
        required = []
        for field in fields(self.input_model):
            properties[field.name] = {"type": {str: "string", int: "integer", bool: "boolean"}[field.type]}
            if field.default == MISSING:
                required.append(field.name)
        return {"type": "function", "function": {
            "name": self.name, "description": self.description,
            "parameters": {"type": "object", "properties": properties,
                           "required": required, "additionalProperties": False}}}

    def validate(self, values):
        if not isinstance(values, dict):
            raise ValueError("Expected an argument object.")
        known = {f.name: f for f in fields(self.input_model)}
        if values.keys() - known.keys():
            raise ValueError("Unknown tool argument.")
        for name, field in known.items():
            if name in values:
                if type(values[name]) is not field.type:
                    raise ValueError(f"Invalid type for {name}.")
            elif field.default == MISSING:
                raise ValueError(f"Missing argument {name}.")
        return self.input_model(**values)
