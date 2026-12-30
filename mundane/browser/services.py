"""Observe the same read-only service clients as chat. Never send their URLs or credentials to the page."""

import re

from ..tools.remote import RemoteTool


def check(client):
    # Fixed, bounded GETs using the same authentication and redirect rules
    # as the tools. Discard the response rather than returning account data.
    name = client.name
    if name == "bitbucket":
        data = client.fetch("rest/api/1.0/projects", {"limit": 1})
        if isinstance(data, dict) and isinstance(data.get("values"), list):
            return "reachable"  # Public projects can also be listed anonymously.
    else:
        route = {"jira": "rest/api/2/myself", "gitlab": "api/v4/user",
                 "confluence": "rest/api/user/current", "sonarqube": "api/authentication/validate"}[name]
        data = client.fetch(route)
        if isinstance(data, dict):
            if name == "sonarqube":
                if data.get("valid") is False:
                    return "denied"
                if data.get("valid") is True:
                    return "verified"
            elif name == "confluence" and data.get("type") == "anonymous":
                return "denied"
            elif any(data.get(key) for key in ("id", "username", "name", "key", "userKey", "accountId")):
                return "verified"
    return "unexpected"


class Connection:
    """Wrap only the transport so local argument errors never imply a network outage."""

    def __init__(self, client, publish):
        self.client = client
        self.name = client.name
        self.publish = publish

    def request(self, operation):
        try:
            status, value = operation()
        except (OSError, ValueError, RuntimeError) as error:
            code = re.search(r"returned HTTP (\d{3})", str(error))
            if code:
                status = "denied" if code[1] in ("401", "403") else "HTTP " + code[1]
            else:
                status = "failed"
            self.publish(self.name, status)
            raise
        self.publish(self.name, status)
        return value

    def fetch(self, *args, **kwargs):
        return self.request(lambda: ("success", self.client.fetch(*args, **kwargs)))

    def check(self):
        self.request(lambda: (check(self.client), None))


# Several tools can share a service. Publish one status for that group so tools.js can show
# the last check or real request beside the service name.
def register(chat, settings):
    clients = {}
    services = {name: dict(status="missing", tools=[]) for name in settings}
    for tool in chat.tools.values():
        if isinstance(tool, RemoteTool):
            name = tool.client.name
            if name not in clients:
                clients[name] = Connection(tool.client, chat.service_result)
            tool.client = clients[name]
            services.setdefault(name, dict(tools=[]))["status"] = "unchecked"
            services[name]["tools"].append(tool.name)
    return clients, services
