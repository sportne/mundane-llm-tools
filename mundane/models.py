"""List models and change the selected model ID within a running chat.

Providers may omit capability metadata. Leave missing values unknown and
keep them separate from the result of an explicit native probe. Listing
alone stays cheap because it never asks a model to generate a response.
"""

from copy import copy
from dataclasses import replace

from .client import ResponseCalls, doctor
from .diagnostics import redact
from .terminal import progress


def endpoint(client, role):
    if role == "primary":
        return client
    if role != "translator" or client.model.api != "chat":
        raise ValueError("Translation requires the Chat Completions API.")
    if client.translator_choice is None:
        # Without [translator], reuse the primary transport, credential scope,
        # diagnostics and budget. Only the role and model selection differ.
        translator = copy(client)
        translator.role = "translator"
        translator.model = client.startup_model
        client.translator_choice = translator
    return client.translator_choice


def valid_name(name):
    return isinstance(name, str) and bool(name.strip()) and name.isprintable()


def select_model(client, role, name, messages):
    """Change only a model ID, preserving clients, credentials and the shared budget."""
    target = endpoint(client, role)
    if name is None:
        name = target.startup_model.name
    elif not valid_name(name):
        raise ValueError("Enter a nonempty printable model ID.")
    elif "[redacted]" in name or redact(name, client.diagnostics.secrets) != name:
        raise ValueError("Choose a model ID without credentials.")
    selected = replace(target.model, name=name)
    if role == "translator" and client.translator:
        client.model = replace(client.model, translator=selected)
    elif selected.api == "responses" and selected.name != client.model.name:
        # Encrypted reasoning belongs only to the model that produced it.
        for index, message in enumerate(messages):
            calls = message.get("tool_calls")
            if isinstance(calls, ResponseCalls):
                clean = message.copy()
                clean["tool_calls"] = list(calls)
                messages[index] = clean
    target.model = selected


def model_state(client):
    translator = endpoint(client, "translator") if client.model.api == "chat" else None
    state = dict(model=client.model.name, defaultModel=client.startup_model.name,
                 translator=translator.model.name if translator else None,
                 defaultTranslator=translator.startup_model.name if translator else None,
                 canDelegate=translator is not None, translatorConfigured=client.startup_model.translator is not None,
                 delegated=client.translator is not None)
    result = {key: redact(value, client.diagnostics.secrets) for key, value in state.items()}
    result["primaryVision"] = client.vision_by_model.get(client.model.name)
    result["primaryContext"] = client.context_by_model.get(client.model.name)
    return result


def advertised_context(entry):
    # Only publish positive integers the browser can represent exactly.
    return next((entry[key] for key in ("context_length", "context_window", "max_model_len")
                 if type(entry.get(key)) is int and 0 < entry[key] < 2**53), None)


def advertised(entry):
    # The standard Models response guarantees no capability fields.
    context = advertised_context(entry)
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

    return str(context or "Unknown"), feature("tools", "tool_calling"), feature("thinking", "reasoning"), feature("vision")


def remember_catalog(client, entries):
    """Replace only this endpoint's hints after a successful, explicit listing."""
    client.vision_by_model = {entry["id"]: vision for entry in entries
                              if (vision := advertised(entry)[-1]) != "Unknown"}
    client.context_by_model = {entry["id"]: advertised_context(entry) for entry in entries}


def show_models(client, *, probe_all=False, output=print, wrap_ids=False):
    entries = client.list_models()
    remember_catalog(client, entries)
    if not entries:
        if probe_all:
            raise RuntimeError("No models available to probe.")
        output("No models returned by the endpoint.")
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
        if wrap_ids and len(name) > width:
            output(name)
            name = ""
        line = f"{name:<{width}}  {context:>8}  {tools:7}  {thinking:8}  {vision:7}  {probe}"
        output(line.rstrip())
    if failed:
        raise RuntimeError(f"{failed} of {len(entries)} native tool probes failed.")
