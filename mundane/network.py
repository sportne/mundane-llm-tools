"""Standard urllib handlers with a shorter timeout for connection setup."""

import http.client
from urllib.request import HTTPHandler, HTTPRedirectHandler, HTTPSHandler, ProxyHandler, build_opener


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SetupError(Exception):
    """Connection setup failed before sending the application request."""


class TimedConnection:
    def __init__(self, *args, response_timeout, **kwargs):
        super().__init__(*args, **kwargs)
        self.response_timeout = response_timeout

    def connect(self):
        try:
            # HTTPSConnection also establishes the proxy tunnel and verifies TLS here.
            super().connect()
        except OSError as error:
            raise SetupError() from error
        self.sock.settimeout(self.response_timeout)


class HTTPConnection(TimedConnection, http.client.HTTPConnection):
    pass


class HTTPSConnection(TimedConnection, http.client.HTTPSConnection):
    pass


def make_opener(response_timeout, *, local=False):
    class HTTP(HTTPHandler):
        def http_open(self, req):
            return self.do_open(HTTPConnection, req, response_timeout=response_timeout)

    class HTTPS(HTTPSHandler):
        def https_open(self, req):
            return self.do_open(HTTPSConnection, req, response_timeout=response_timeout)

    # Never send local model requests through a system proxy.
    return build_opener(HTTP(), HTTPS(), NoRedirects(), ProxyHandler({} if local else None))
