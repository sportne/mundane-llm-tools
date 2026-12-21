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
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request

from ..client import send
from ..config import DEFAULT_CONNECT_TIMEOUT
from ..diagnostics import redact
from ..network import make_opener
from . import Tool, page, tool_map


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
        parts = urlsplit(url)
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                or parts.query or parts.fragment or "\\" in url or any(c.isspace() for c in url)):
            raise ValueError(f"{name} needs a credential-free HTTPS base URL.")
        if not re.fullmatch(r"[!-~]+", token):
            raise ValueError(f"Invalid {name} token.")
        self.name = name
        self.base = url.rstrip("/")
        self.diagnostics = diagnostics
        self.diagnostics.secrets.append(token)
        self.opener = make_opener(response_timeout=30)
        self.headers = ({"PRIVATE-TOKEN": token} if name == "gitlab"
                        else {"Authorization": "Bearer " + token})

    def fetch(self, route, params=None, *, body=None, raw=False):
        # Routes come from the tool, never a response link or user-supplied URL.
        url = self.base + "/" + route
        if params:
            url += "?" + urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        request = Request(url, data=data, headers=self.headers)
        if data:
            request.add_header("Content-Type", "application/json")
        result = send(self.opener, request, DEFAULT_CONNECT_TIMEOUT, 2, self.diagnostics,
                      self.name, "service", raw=raw)
        if raw:
            if b"\x00" in result:
                raise ValueError("Unsupported binary content. Expected UTF-8 text.")
            try:
                return redact(result.decode("utf-8-sig"), self.diagnostics.secrets)
            except UnicodeError:
                raise ValueError("Unsupported attachment or file format. Expected UTF-8 text.") from None
        return redact(result, self.diagnostics.secrets)


def service_tools(settings, diagnostics):
    from . import bitbucket, confluence, gitlab, jira, sonarqube

    modules = {"gitlab": gitlab, "bitbucket": bitbucket, "jira": jira,
               "confluence": confluence, "sonarqube": sonarqube}
    if not isinstance(settings, dict) or settings.keys() - modules.keys():
        raise ValueError("Invalid [services] configuration.")
    tools = []
    for name, module in modules.items():
        if name not in settings:
            continue
        config = settings[name]
        if not isinstance(config, dict) or config.keys() - {"base_url", "token_env"}:
            raise ValueError(f"Use base_url and token_env for {name}.")
        key = config.get("token_env", "")
        if not isinstance(key, str) or (key and not re.fullmatch(r"[A-Za-z_]\w*", key)):
            raise ValueError(f"Invalid {name} token_env.")
        token = os.environ.get(key) if key else None
        if not token:
            print(f"Warning: {name} disabled. Missing {key or 'token_env'}.", file=sys.stderr)
            continue
        url = config.get("base_url")
        if not isinstance(url, str):
            raise ValueError(f"Missing {name} base_url.")
        client = Service(name, url, token, diagnostics)
        for tool in module.TOOLS:
            tools.append(tool(client))
    return tool_map(tools)
