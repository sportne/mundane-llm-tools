"""Interruptible urllib transfers with a separate connection timeout."""

import http.client
import socket
import threading
from concurrent.futures import Future
from contextlib import suppress
from urllib.request import HTTPHandler, HTTPRedirectHandler, HTTPSHandler, ProxyHandler, build_opener


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SetupError(Exception):
    """Connection setup failed before sending the application request."""


def interruptible(request, read):
    """Run only the blocking I/O for one attempt away from the main thread."""
    result = Future()
    request.cancelled = False
    request.active_socket = None

    def transfer():
        try:
            result.set_result(read())
        except BaseException as error:
            result.set_exception(error)

    worker = threading.Thread(target=transfer, daemon=True)
    try:
        worker.start()
        while worker.is_alive():
            # An unbounded wait can defer Ctrl+C on Windows.
            worker.join(0.05)
        return result.result()
    except KeyboardInterrupt:
        request.cancelled = True
        if request.active_socket is not None:
            with suppress(OSError):
                request.active_socket.shutdown(socket.SHUT_RDWR)
        raise


class TimedConnection:
    def __init__(self, *args, response_timeout, transfer, **kwargs):
        super().__init__(*args, **kwargs)
        self.response_timeout = response_timeout
        self.transfer = transfer

    def connect(self):
        try:
            # HTTPSConnection also establishes the proxy tunnel and verifies TLS here.
            super().connect()
        except OSError as error:
            raise SetupError() from error
        # Cancellation can precede completion of DNS, TCP or TLS setup.
        self.transfer.active_socket = self.sock
        if getattr(self.transfer, "cancelled", False):
            self.close()
            raise InterruptedError("Request cancelled.")
        self.sock.settimeout(self.response_timeout)


class HTTPConnection(TimedConnection, http.client.HTTPConnection):
    pass


class HTTPSConnection(TimedConnection, http.client.HTTPSConnection):
    pass


def make_opener(response_timeout, *, local=False):
    class HTTP(HTTPHandler):
        def http_open(self, req):
            return self.do_open(HTTPConnection, req, response_timeout=response_timeout, transfer=req)

    class HTTPS(HTTPSHandler):
        def https_open(self, req):
            return self.do_open(HTTPSConnection, req, response_timeout=response_timeout, transfer=req)

    # Never send local model requests through a system proxy.
    return build_opener(HTTP(), HTTPS(), NoRedirects(), ProxyHandler({} if local else None))
