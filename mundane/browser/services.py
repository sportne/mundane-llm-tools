"""Observe the same read-only service clients as chat. Never send their URLs or credentials to the page."""

from ..tools.remote import RemoteTool, check_service, service_failure


class Connection:
    """Wrap only the transport so local argument errors never imply a network outage."""

    def __init__(self, client, publish):
        self.client = client
        self.name = client.name
        self.publish = publish

    def fetch(self, *args, **kwargs):
        try:
            value = self.client.fetch(*args, **kwargs)
        except (OSError, ValueError, RuntimeError) as error:
            self.publish(self.name, *service_failure(self.name, error))
            raise
        self.publish(self.name, "success", "")
        return value

    def check(self):
        status, hint = check_service(self.client)
        self.publish(self.name, status, hint)
        return status in ("verified", "reachable")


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
