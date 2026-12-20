"""Show the primary endpoint's model catalog for doctor and chat.

Providers may omit capability metadata. Leave missing values unknown and
keep them separate from the result of an explicit native probe. Listing
alone stays cheap because it never asks a model to generate a response.
"""

from .client import doctor
from .diagnostics import redact
from .terminal import progress


def advertised(entry):
    # The standard Models response guarantees no capability fields.
    context = next((str(entry[key]) for key in ("context_length", "context_window", "max_model_len")
                    if type(entry.get(key)) is int and entry[key] > 0), "Unknown")
    capabilities = entry.get("capabilities")

    def feature(*names):
        if isinstance(capabilities, dict):
            for name in names:
                value = capabilities.get(name)
                if type(value) is bool:
                    return "Yes" if value else "No"
        if isinstance(capabilities, list) and any(name in capabilities for name in names):
            return "Yes"
        return "Unknown"

    return context, feature("tools", "tool_calling"), feature("thinking", "reasoning"), feature("vision")


def show_models(client, *, probe_all=False, output=print):
    entries = client.list_models()
    if not entries:
        if probe_all:
            raise RuntimeError("No models available to probe.")
        output("No models returned by the primary endpoint.")
        return

    # Finish progress and error messages before printing one uninterrupted table.
    rows = [("Model", "Context", "Tools", "Thinking", "Vision", "Native probe" if probe_all else "")]
    failed = 0
    for entry in entries:
        name = redact(entry["id"], client.diagnostics.secrets)
        result = ""
        if probe_all:
            progress(f"Checking native tool calling for {name}...")
            try:
                doctor(client, model_name=entry["id"])
            except (OSError, RuntimeError, ValueError) as error:
                failed += 1
                progress(f"{name} failed. {error}")
                result = "FAIL"
            else:
                result = "PASS"
        rows.append((name, *advertised(entry), result))

    width = min(36, max(len(row[0]) for row in rows))
    for name, context, tools, thinking, vision, probe in rows:
        line = f"{name:<{width}}  {context:>8}  {tools:7}  {thinking:8}  {vision:7}  {probe}"
        output(line.rstrip())
    if failed:
        raise RuntimeError(f"{failed} of {len(entries)} native tool probes failed.")
