"""Keep image bytes private to the current question's primary model requests."""

import base64
import json


MAX_IMAGES = 4
MAX_BYTES = 6 * 1024 * 1024
# Base64 expands three bytes to four characters. Allow per-file padding and MIME prefixes.
MAX_ENCODED = MAX_BYTES * 4 // 3 + MAX_IMAGES * 32


class ImageTooLarge(ValueError):
    pass


def media_type(data):
    # Check the container signature without decompressing untrusted pixels.
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    raise ValueError("Expected a PNG, JPEG or WebP image.")


def data_url(data):
    return "data:" + media_type(data) + ";base64," + base64.b64encode(data).decode("ascii")


def validate(images):
    if not isinstance(images, list) or len(images) > MAX_IMAGES:
        raise ValueError("Attach at most four images.")
    total = 0
    for url in images:
        if not isinstance(url, str) or not url.startswith("data:image/"):
            raise ValueError("Expected an image data URL.")
        raw = base64.b64decode(url.partition(",")[2], validate=True)
        total += len(raw)
        if total > MAX_BYTES:
            raise ImageTooLarge("Images must total at most 6 MiB.")
        # Require a matching MIME type and canonical base64, without extra parameters.
        if data_url(raw) != url:
            raise ValueError("Invalid image data URL.")


def attach(access, name, pending):
    if access.worker_identity:
        raise ValueError("File attachments are unavailable in worker chat.")
    try:
        path = access.check_read(name)
        if not path.is_file():
            raise ValueError
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
    except (ValueError, OSError, RuntimeError):
        raise ValueError("Use /attach PATH with a readable workspace-relative path. "
                         "Use forward slashes and leave spaces unquoted.") from None
    if len(raw) > MAX_BYTES:
        raise ImageTooLarge("Images must total at most 6 MiB.")
    url = data_url(raw)
    validate([*pending, url])
    pending.append(url)


def marker(images):
    return count_marker(len(images))


def count_marker(count):
    if not count:
        return ""
    noun = "image" if count == 1 else "images"
    return f"\n\n[{count} {noun} attached, omitted from saved chat]"


def wire_body(body):
    """Expand ephemeral sidecars only in the outbound copy after budgeting and tracing."""
    responses = "input" in body
    key = "input" if responses else "messages"
    copied = None
    for i, message in enumerate(body[key]):
        images = getattr(message, "images", ())
        if message.get("role") == "user" and message.get("name") == "steer":
            # Only saved context needs the distinction between a new question
            # and another user message within the same turn.
            if copied is None:
                copied = body[key].copy()
            copied[i] = dict(role="user", content=message["content"])
        elif images and message["role"] == "user":
            if copied is None:
                copied = body[key].copy()
            text = message["content"].removesuffix(marker(images))
            if responses:
                parts = [dict(type="input_text", text=text)]
                parts.extend(dict(type="input_image", image_url=url) for url in images)
            else:
                parts = [dict(type="text", text=text)]
                parts.extend(dict(type="image_url", image_url=dict(url=url)) for url in images)
            copied[i] = dict(message, content=parts)
    return body if copied is None else {**body, key: copied}


def reject_echo(body, payload):
    """A provider returning the attachment itself must not copy it into logs or tools."""
    for message in body.get("input", body.get("messages", [])):
        images = getattr(message, "images", ())
        if images:
            text = json.dumps(payload)
            if any(url.partition(",")[2] in text for url in images):
                raise RuntimeError("The provider echoed an image. Its response was discarded.")
