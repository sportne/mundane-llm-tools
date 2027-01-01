"""Define the common contract between a model call and a Python tool.

By default, a single dataclass supplies the schema and runtime checks.
Batch edits and Port submissions override both methods for nested
arguments. Shared readers and paging helpers keep long
results within a predictable size and tell the model how to continue.
"""

import json
from dataclasses import MISSING, dataclass, fields


def tool_map(definitions):
    """Build one command's allowlist without silently replacing a tool."""
    tools = {}
    for tool in definitions:
        if tool.name in tools:
            raise ValueError(f"Duplicate tool name: {tool.name}")
        tools[tool.name] = tool
    return tools


def tool_schemas(tools):
    return [tool.schema() for tool in tools.values()]


def primary_schemas(model, tools):
    # The delegated primary already has the definitions in its prompt.
    return [] if model.translator else tool_schemas(tools)


def message_text(content):
    """Normalize text parts before a model response can trigger tools or enter history."""
    if content is None:
        return None
    if isinstance(content, list) and all(
        isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
        for part in content
    ):
        content = "".join(part["text"] for part in content)
    if not isinstance(content, str):
        raise ValueError("Unsupported message content.")
    # JSON escapes can represent lone surrogates that cannot enter a UTF-8 prompt.
    try:
        content.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Invalid UTF-8 in message content.") from None
    return content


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


def tool_error(error):
    """Keep filesystem paths and reasons for denied access out of tool replies."""
    if isinstance(error, PermissionError):
        return "Directory access denied. Check permissions or select a narrower path."
    if isinstance(error, OSError) and (error.filename or error.filename2):
        return "File operation failed. Check the path and permissions."
    return str(error)


def source_lines(text):
    """Count LF boundaries like Git, hiding the CR of ordinary CRLF lines."""
    if not text:
        return []
    return text.replace("\r\n", "\n").removesuffix("\n").split("\n")


PAGE_LIMIT = 12_000
MAX_FILE_BYTES = 4_000_000


def page(text, start, *, numbered=False, limit=PAGE_LIMIT, escape_cr=False):
    """Only copy lines on this page, even when Git returns millions of matches."""
    def rows():
        pos = 0
        for _ in range(1, start):
            pos = text.find("\n", pos) + 1
            if not pos:
                return
        while pos < len(text):
            end = text.find("\n", pos)
            if end < 0:
                end = len(text)
            stop = end
            if not escape_cr and end < len(text) and end > pos and text[end - 1] == "\r":
                stop -= 1
            # One extra character lets the formatter detect an oversized line.
            line = text[pos:min(stop, pos + limit + 1)]
            if escape_cr:
                line = line.replace("\\", "\\\\").replace("\r", "\\r")
            yield line
            pos = end + 1

    return page_lines(rows(), start, numbered=numbered, limit=limit, first=start)


def page_lines(source, start, *, numbered=False, limit=PAGE_LIMIT, first=1):
    if start < 1:
        raise ValueError("start must be a positive line number.")
    lines = []
    size = 0
    for n, line in enumerate(source, first):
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
    if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("Expected a regular text file up to 4 MB.")
    content = path.read_bytes().decode("utf-8")
    if "\0" in content:
        raise ValueError("Binary file.")
    return content


class Tool:
    """Use concrete str, int or bool fields to describe model-supplied data.

    The caller supplies the trusted execution context separately. Mark
    write tools so chat can filter them, then use write_target and
    apply_change to enforce path and approval checks during execution.
    """

    writes = False
    project_command = False
    chat_command = False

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


@dataclass
class NoArguments:
    pass


class ProjectCommand(Tool):
    """The model chooses a name. The workflow supplies everything else."""

    project_command = True
    input_model = NoArguments

    def __init__(self, name, description, callback):
        self.name = name
        self.description = description
        self.callback = callback

    def execute(self, context, args):
        return self.callback(self.name)
