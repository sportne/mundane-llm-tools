"""Tools declare a dataclass for exactly the arguments the model may supply."""

from dataclasses import MISSING, fields


def text_file(path):
    if not path.is_file() or path.stat().st_size > 4_000_000:
        raise ValueError("Expected a regular text file up to 4 MB.")
    content = path.read_bytes().decode("utf-8")
    if "\0" in content:
        raise ValueError("Binary file.")
    return content


class Tool:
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
