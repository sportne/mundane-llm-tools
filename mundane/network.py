"""Run one interruptible urllib transfer with separate setup and read timeouts.

A worker handles blocking I/O. The main thread can return on Ctrl+C and
shut down a connected socket even during a proxy tunnel or TLS handshake.
The transfer records when sending becomes possible so the token budget can
distinguish an unsent request from one the provider may have received.
"""

import http.client
import socket
import threading
from concurrent.futures import Future
from contextlib import suppress
from contextvars import copy_context
from dataclasses import dataclass
from urllib.parse import urlsplit
from urllib.request import HTTPHandler, HTTPRedirectHandler, HTTPSHandler, ProxyHandler, build_opener

from .interaction import Superseded, check_cancelled


def validate_base_url(url):
    """Validate an endpoint before appending routes. Callers enforce the scheme."""
    # urlsplit silently strips some control characters and validates the port
    # only when it is accessed. Never include a rejected URL in diagnostics.
    try:
        parts = urlsplit(url)
        if (parts.hostname and parts.username is None and parts.port != 0
                and not parts.netloc.endswith(":") and url.isprintable()
                and not any(c.isspace() or c in "\\?#" for c in url)):
            return parts
    except ValueError:
        pass
    raise ValueError("Use a valid base URL without credentials, query or fragment.")


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SetupError(Exception):
    """Connection setup failed before sending the application request."""


@dataclass
class Transfer:
    """One HTTP attempt. The main thread cancels, the worker publishes progress."""

    cancelled: bool = False
    cancel_socket: socket.socket | None = None
    may_have_sent: bool = False

    def open_socket(self, *args, **kwargs):
        sock = socket.create_connection(*args, **kwargs)
        try:
            # TLS takes ownership of the raw socket. Keep a separate handle
            # for shutdown throughout proxy setup, TLS and the response.
            self.cancel_socket = sock.dup()
            if self.cancelled:
                raise InterruptedError("Request cancelled.")
            return sock
        except BaseException:
            sock.close()
            raise

    def run(self, read, *args, poll=None):
        result = Future()

        def worker(result):
            try:
                check_cancelled()
                result.set_result(read(*args))
            except BaseException as error:
                result.set_exception(error)
            finally:
                # The future can hold this frame through an error traceback,
                # even if cancellation has already returned to the caller.
                del result
                if self.cancel_socket is not None:
                    self.cancel_socket.close()

        thread = threading.Thread(target=copy_context().run, args=(worker, result), daemon=True)
        try:
            check_cancelled()
            thread.start()
            while thread.is_alive():
                # An unbounded wait can defer Ctrl+C on Windows.
                thread.join(0.05)
                check_cancelled()
                if poll and not result.done():
                    poll()
            return result.result()
        except (KeyboardInterrupt, Superseded):
            self.cancelled = True
            if self.cancel_socket is not None:
                with suppress(OSError):
                    self.cancel_socket.shutdown(socket.SHUT_RDWR)
            raise
        finally:
            # Re-raising the worker error adds this frame to its traceback.
            del result


class TimedConnection:
    def __init__(self, *args, response_timeout, transfer, **kwargs):
        super().__init__(*args, **kwargs)
        self.response_timeout = response_timeout
        self.transfer = transfer
        self._create_connection = transfer.open_socket

    def connect(self):
        try:
            # HTTPSConnection also establishes the proxy tunnel and verifies TLS here.
            super().connect()
        except OSError as error:
            raise SetupError() from error
        self.sock.settimeout(self.response_timeout)
        # http.client can send headers as soon as connect returns.
        try:
            check_cancelled()
            if self.transfer.cancelled:
                raise InterruptedError("Request cancelled.")
        except BaseException:
            self.close()
            raise
        self.transfer.may_have_sent = True


class HTTPConnection(TimedConnection, http.client.HTTPConnection):
    pass


class HTTPSConnection(TimedConnection, http.client.HTTPSConnection):
    pass


def make_opener(response_timeout, *, local=False):
    class HTTP(HTTPHandler):
        def http_open(self, request):
            return self.do_open(HTTPConnection, request, response_timeout=response_timeout,
                                transfer=request.transfer)

    class HTTPS(HTTPSHandler):
        def https_open(self, request):
            return self.do_open(HTTPSConnection, request, response_timeout=response_timeout,
                                transfer=request.transfer)

    # Never send local model requests through a system proxy.
    return build_opener(HTTP(), HTTPS(), NoRedirects(), ProxyHandler({} if local else None))
