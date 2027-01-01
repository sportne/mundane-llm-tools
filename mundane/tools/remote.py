"""Register configured service tools and send their authenticated requests.

Each service binds its credential to one HTTPS base URL. Tool modules build
relative routes and select useful response fields. This shared client
handles transport, size limits and redaction so individual tools never
need credentials in their argument schemas.
"""

import json
import os
import re
import sys
from urllib.parse import quote, urlencode
from urllib.request import Request

from ..client import EndpointError, send
from ..config import DEFAULT_CONNECT_TIMEOUT
from ..diagnostics import redact
from ..network import make_opener, validate_base_url
from . import Tool, page, tool_map


CHECK_ROUTES = {
    "gitlab": "api/v4/user",
    "bitbucket": "rest/api/1.0/projects",
    "jira": "rest/api/2/myself",
    "confluence": "rest/api/user/current",
    "sonarqube": "api/authentication/validate",
}
SERVICE_NAMES = tuple(CHECK_ROUTES)
IDENTITY_TEXT_FIELDS = {
    "gitlab": ("username",),
    "jira": ("key", "accountId"),
    "confluence": ("userKey", "username", "accountId"),
}


def segment(value):
    if (not value.strip() or not value.isprintable() or "\\" in value
            or any(part in ("", ".", "..") for part in value.split("/"))):
        raise ValueError("Expected a nonempty name without traversal.")
    return quote(value, safe="")


def positive(value):
    if value < 1:
        raise ValueError("Expected a positive number.")
    return value


def offset(value):
    if value < 0:
        raise ValueError("Expected a nonnegative offset.")
    return value


def show(data, start=1):
    return page(json.dumps(data, indent=2, ensure_ascii=False), start)


def selected(data, *keys):
    return {key: data[key] for key in keys if key in data}


class RemoteTool(Tool):
    def __init__(self, client):
        self.client = client

    def execute(self, access, args):
        try:
            return self.read(args)
        except (KeyError, TypeError, AttributeError, IndexError):
            raise ValueError(f"Unexpected {self.client.name} response.") from None


class Service:
    def __init__(self, name, url, token, diagnostics):
        if validate_base_url(url).scheme != "https":
            raise ValueError(f"{name} needs a credential-free HTTPS base URL.")
        if not re.fullmatch(r"[!-~]+", token):
            raise ValueError(f"Invalid {name} token.")
        self.name = name
        self.base = url.rstrip("/")
        self.diagnostics = diagnostics
        self.diagnostics.add_secret(token)
        self.opener = make_opener(response_timeout=30)
        self.headers = ({"PRIVATE-TOKEN": token} if name == "gitlab"
                        else {"Authorization": "Bearer " + token})

    def _request(self, route, params=None, *, body=None, raw=False):
        # Routes come from the tool, never a response link or user-supplied URL.
        url = self.base + "/" + route
        if params:
            url += "?" + urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        request = Request(url, data=data, headers=self.headers)
        if data:
            request.add_header("Content-Type", "application/json")
        return send(self.opener, request, DEFAULT_CONNECT_TIMEOUT, 2, self.diagnostics,
                    self.name, "service", raw=raw)

    def fetch(self, route, params=None, *, body=None, raw=False):
        result = self._request(route, params, body=body, raw=raw)
        if raw:
            if b"\x00" in result:
                raise ValueError("Unsupported binary content. Expected UTF-8 text.")
            try:
                result = result.decode("utf-8-sig")
            except UnicodeError:
                raise ValueError("Unsupported attachment or file format. Expected UTF-8 text.") from None
        return redact(result, self.diagnostics.secrets)


class MissingToken(ValueError):
    """Disable only this service when an optional token is absent."""


def service_client(name, config, diagnostics):
    if name not in SERVICE_NAMES:
        raise ValueError("Unknown service.")
    if not isinstance(config, dict) or config.keys() - {"base_url", "token_env"}:
        raise ValueError(f"Use base_url and token_env for {name}.")
    key = config.get("token_env", "")
    if not isinstance(key, str) or (key and not re.fullmatch(r"[A-Za-z_]\w*", key)):
        raise ValueError(f"Invalid {name} token_env.")
    token = os.environ.get(key) if key else None
    if not token:
        raise MissingToken(f"Set services.{name}.token_env to the name of a populated environment variable.")
    url = config.get("base_url")
    if not isinstance(url, str):
        raise ValueError(f"Missing {name} base_url.")
    return Service(name, url, token, diagnostics)


def auth_hint(name):
    header = "the PRIVATE-TOKEN header" if name == "gitlab" else "Bearer authentication"
    return f"Mundane uses {header}. Check token_env and whether the server accepts this method."


def service_failure(name, error):
    """Only classify bounded, application-generated errors for presentation."""
    if not isinstance(error, EndpointError):
        return "failed", "Check the service configuration and response format."
    status = "failed" if error.code is None else f"HTTP {error.code}"
    hint = error.hint
    if error.code in (401, 403):
        status = "denied"
        hint += " " + auth_hint(name)
    return status, (str(error).rstrip(".") + ". " + hint).strip()


def error_response(data):
    """Some gateways and APIs return a failure envelope with HTTP 200."""
    if data.get("success") is False or any(data.get(k) for k in ("error", "errors", "errorMessages")):
        return True
    for key in ("status", "statusCode"):
        status = data.get(key)
        if isinstance(status, (int, float, str)):
            status = str(status).strip().lower()
            if (re.match(r"[345][0-9]{2}\b", status)
                    or status in ("error", "failed", "failure", "denied", "unauthorized", "forbidden")):
                return True
    return False


def has_identity(name, data):
    if name == "gitlab" and type(data.get("id")) is int and data["id"] > 0:
        return True
    for key in IDENTITY_TEXT_FIELDS[name]:
        value = data.get(key)
        if isinstance(value, str) and value.isprintable() and value.strip():
            return True
    return False


def check_service(client):
    """Probe a fixed read-only route without returning account data."""
    name = client.name
    # Redaction can remove a field like "error" if it matches a short key.
    # Inspect the original response here and expose only a fixed status and hint.
    params = {"limit": 1} if name == "bitbucket" else None
    try:
        data = client._request(CHECK_ROUTES[name], params)
    except (OSError, ValueError, RuntimeError) as error:
        return service_failure(name, error)
    if isinstance(data, dict) and not error_response(data):
        if name == "bitbucket":
            if isinstance(data.get("values"), list):
                return "reachable", "Public projects may be listed anonymously. Token validity is unconfirmed."
        elif name == "sonarqube":
            if data.get("valid") is False:
                return "denied", "Token validation failed. " + auth_hint(name)
            if data.get("valid") is True:
                return "verified", ""
        elif name == "confluence" and str(data.get("type")).strip().lower() == "anonymous":
            return "denied", "The service reported an anonymous user. " + auth_hint(name)
        elif has_identity(name, data):
            return "verified", ""
    return "unexpected", "Unexpected API response. Check base_url, API compatibility and sign-in requirements."


def service_modules():
    from . import bitbucket, confluence, gitlab, jira, sonarqube

    return {"gitlab": gitlab, "bitbucket": bitbucket, "jira": jira,
               "confluence": confluence, "sonarqube": sonarqube}


def service_tools(settings, diagnostics):
    modules = service_modules()
    if not isinstance(settings, dict) or settings.keys() - modules.keys():
        raise ValueError("Invalid [services] configuration.")
    tools = []
    for name, module in modules.items():
        if name not in settings:
            continue
        try:
            client = service_client(name, settings[name], diagnostics)
        except MissingToken as error:
            print(f"Warning: {name} disabled. {error}", file=sys.stderr)
            continue
        for tool in module.TOOLS:
            tools.append(tool(client))
    return tool_map(tools)
