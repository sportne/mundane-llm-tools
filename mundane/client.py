"""Send model requests and share bounded HTTP retries with service readers.

Client owns endpoint credentials and constructs model requests.
Each attempt gets a fresh transfer. Retrying here keeps completed tool calls
outside the retry loop. Doctor uses a synthetic integer argument to check
tool calling without exposing a real tool or sending workspace data.
"""

import http.client
import ipaddress
import json
import os
import random
import re
import socket
import ssl
import sys
import time
from copy import deepcopy
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.request import Request

from . import interaction
from .diagnostics import Diagnostics
from .delegated import STOP, instructions, translate
from .network import SetupError, Transfer, make_opener, validate_base_url
from .interaction import pause, waiting
from .images import reject_echo, wire_body
from .message_times import TimedMessage
from .streaming import Stream, UnsupportedStream, read_buffered, unsupported
from .tokens import (MeasuredPrefix, TokenBudget, cache_stats, context_parts, estimate,
                     input_count, limit_key, prefix_id, request_tokens)
from .tools import ARGUMENTS, Tool, message_text, unpack_call


def local_host(host):
    if host in ("localhost", "::1", "127.0.0.1"):
        return True
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return any(address in ipaddress.IPv4Network(block)
               for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


class ContextTooLarge(RuntimeError):
    # Capture the actual ceiling sent, including any shared rate limit.
    max_tokens: int | None = None


class ResponseCalls(list):
    """The agent retains this list when rebuilding the assistant message.

    Keep ordered replay items with their own batch, outside the JSON history
    used for summaries and saved sessions. Call IDs alone aren't unique.
    """
    def __init__(self):
        super().__init__()
        self.replay = []
        self.reasoning_tokens = 0


def function_item(call):
    call_id, name, arguments = unpack_call(call)
    return dict(type="function_call", call_id=call_id, name=name, arguments=arguments)


def responses_body(model, messages, tools, effort):
    items = []
    instructions = []
    for message in messages:
        role = message["role"]
        content = message.get("content")
        calls = message.get("tool_calls") or []
        if role == "system":
            instructions.append(content)
        elif role == "tool":
            items.append(dict(type="function_call_output", call_id=message["tool_call_id"],
                              output=content))
        elif isinstance(calls, ResponseCalls):
            items.extend(calls.replay)
        else:
            if content is not None:
                item = dict(type="message", role=role, content=content)
                if getattr(message, "images", ()):
                    item = TimedMessage(item, message.timestamp, images=message.images)
                items.append(item)
            items.extend(function_item(call) for call in calls)

    body = dict(model=model, input=items, stream=False, store=False)
    if instructions:
        body["instructions"] = "\n\n".join(instructions)
    if tools:
        # Responses may otherwise make optional parameters required, even in nested schemas.
        body["tools"] = [{"type": "function", "strict": False, **tool["function"]} for tool in tools]
    if effort is not None:
        body["reasoning"] = {"effort": effort}
        body["include"] = ["reasoning.encrypted_content"]
    return body


def responses_message(payload):
    if not isinstance(payload, dict) or payload.get("status") != "completed":
        raise RuntimeError("Responses API result incomplete or invalid. Expected status 'completed'.")
    if not isinstance(payload.get("output"), list):
        raise RuntimeError("Invalid Responses API output.")
    calls = ResponseCalls()
    texts = []
    answer = []
    for item in payload["output"]:
        if not isinstance(item, dict):
            raise RuntimeError("Invalid Responses API output item.")
        kind = item.get("type")
        if kind in ("function_call", "message") and item.get("status", "completed") != "completed":
            raise RuntimeError("Responses API returned an incomplete output item.")
        if kind == "reasoning":
            calls.replay.append(item)
            calls.reasoning_tokens += estimate([item], [])
        elif kind == "function_call":
            call = dict(type="function", id=item.get("call_id"),
                        function=dict(name=item.get("name"), arguments=item.get("arguments")))
            calls.replay.append(function_item(call))
            calls.append(call)
        elif kind in ("message", "output_text"):
            parts = item.get("content") if kind == "message" else [item]
            if (item.get("role", "assistant") != "assistant" or not isinstance(parts, list)
                    or not all(isinstance(p, dict) and p.get("type") == "output_text"
                               and isinstance(p.get("text"), str) for p in parts)):
                raise RuntimeError("Invalid Responses API message.")
            text = "".join(part["text"] for part in parts)
            texts.append(text)
            if item.get("phase") != "commentary":
                answer.append(text)
            replay = dict(type="message", role="assistant", content=text)
            if item.get("phase") is not None:
                replay["phase"] = item["phase"]
            calls.replay.append(replay)
    if not calls:
        texts = answer
    if not texts and not calls:
        raise RuntimeError("Model returned no answer or tool calls.")
    message = dict(role="assistant", content="".join(texts) if texts else None)
    if calls:
        message["tool_calls"] = calls
    return message


def chat_message(payload):
    try:
        choice = payload["choices"][0]
        message = choice["message"]
    except (TypeError, KeyError, IndexError):
        raise RuntimeError("Invalid Chat Completions response.") from None
    if not isinstance(message, dict) or message.get("role") != "assistant":
        raise RuntimeError("Expected an assistant message.")
    if choice.get("finish_reason") not in (None, "stop", "tool_calls"):
        raise RuntimeError("Model stopped before completing the response.")
    calls = message.get("tool_calls")
    if calls is not None and not isinstance(calls, list):
        raise RuntimeError("Invalid tool calls from model.")
    if choice.get("finish_reason") == "tool_calls" and not calls:
        raise RuntimeError("Model stopped for tool calls but returned none.")
    # Keep provider-specific fields such as hidden reasoning out of traces.
    return {key: message[key] for key in ("role", "content", "tool_calls") if key in message}


def trace_message(message):
    """Keep provider-specific tool metadata on the wire only."""
    if not message.get("tool_calls"):
        return message
    calls = []
    for call in message["tool_calls"]:
        try:
            call_id, name, arguments = unpack_call(call)
        except RuntimeError:
            calls.append({"error": "Malformed tool call"})
        else:
            calls.append(dict(id=call_id, type="function", function=dict(name=name, arguments=arguments)))
    return dict(message, tool_calls=calls)


class Client:
    def __init__(self, model, diagnostics=None, role="reasoning", budget=None, *, cooldowns=None):
        self.startup_model = model
        self.model = model
        self.role = role
        self.vision_by_model = {}
        self.context_by_model = {}
        self.measured_prefix = None
        self.budget = budget
        # Shared with this chat's children. Steering can retire the worker
        # waiting for a provider's retry deadline before that deadline passes.
        self.cooldowns = {} if cooldowns is None else cooldowns
        if budget is None and model.tokens_per_minute:
            self.budget = TokenBudget(model.tokens_per_minute)
        self.diagnostics = diagnostics or Diagnostics()
        url = model.base_url
        parts = validate_base_url(url)
        self.openai_endpoint = (parts.scheme == "https" and parts.hostname == "api.openai.com"
                                and parts.port in (None, 443))
        local = local_host(parts.hostname)
        if parts.scheme != "https" and not (parts.scheme == "http" and local and not model.api_key_env):
            raise ValueError("Use HTTPS or an unkeyed local HTTP endpoint without credentials.")
        self.chat_url = url.rstrip("/") + "/chat/completions"
        self.url = url.rstrip("/") + "/responses" if model.api == "responses" else self.chat_url
        self.opener = make_opener(model.timeout_seconds, local=local)
        self.headers = {"Content-Type": "application/json"}
        if model.api_key_env:
            key = os.environ.get(model.api_key_env, "")
            if not key:
                raise ValueError(f"Missing {role} model key. Check api_key_env and set the named environment variable.")
            if not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
                raise ValueError("Invalid model key.")
            self.headers["Authorization"] = "Bearer " + key
            self.diagnostics.add_secret(key)
        self.translator = None
        if model.translator:
            self.translator = Client(model.translator, self.diagnostics, "translator", self.budget,
                                     cooldowns=self.cooldowns)
        self.translator_choice = self.translator

    def list_models(self):
        request = Request(self.model.base_url.rstrip("/") + "/models", headers=self.headers)
        payload = send(self.opener, request, self.model.connect_timeout_seconds, self.model.retries,
                       self.diagnostics, "Models", self.role, activity="Listing models")
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise RuntimeError("Invalid Models response. Expected a data array.")
        models = {}
        for entry in payload["data"]:
            name = entry.get("id") if isinstance(entry, dict) else None
            if not isinstance(name, str) or not name.strip() or not name.isprintable():
                raise RuntimeError("Invalid model ID in Models response.")
            models.setdefault(name, entry)
        return list(models.values())

    def matching_prefix(self, messages, tools):
        prefix = self.measured_prefix
        if prefix and self.budget is None and prefix.matches(self.model, messages, tools):
            return prefix

    def history_tokens(self, messages, tools):
        raw = estimate(messages, tools)
        prefix = self.matching_prefix(messages, tools)
        return prefix.adjusted(raw) if prefix else raw

    def complete(self, messages, tools, *, stop=None, max_tokens=None, model_name=None, chat=False,
                 final_prefix=None):
        # Only doctor --probe-all overrides the name. Always probe via Chat Completions.
        if self.model.api == "responses" and model_name is None:
            if stop:
                raise ValueError("The Responses API does not support stop sequences.")
            body = responses_body(self.model.name, messages, tools, self.model.reasoning_effort)
        else:
            body = {"model": model_name or self.model.name, "messages": messages, "stream": False}
            if self.model.reasoning_effort is not None:
                body["reasoning_effort"] = self.model.reasoning_effort
            if tools:
                body["tools"] = tools
            if stop and body["model"] not in self.model.local_stop_models:
                body["stop"] = stop
        # Only tool-enabled native Responses rounds establish a measurement.
        measure = (chat and "input" in body and bool(tools) and self.budget is None
                   and not any(getattr(m, "images", ()) for m in messages))
        prefix = self.matching_prefix(messages, tools) if measure else None
        cap = self.model.max_output_tokens
        if cap:
            max_tokens = cap if max_tokens is None else min(cap, max_tokens)
        raw = request_tokens(body) if measure or max_tokens is not None or self.diagnostics.trace else None
        prompt = prefix.adjusted(raw, wire=True) if prefix else raw
        if final_prefix is not None and raw is not None:
            additions = responses_body(self.model.name, final_prefix.final_additions(messages), [],
                                       self.model.reasoning_effort)
            prompt = min(raw, final_prefix.reported + request_tokens(additions))
        if max_tokens is not None:
            remaining = self.model.context_window - prompt
            if remaining < 1:
                raise ContextTooLarge("No space for a response in the configured context window.")
            body[limit_key(body)] = min(remaining, max_tokens)
        details = dict(interaction.request_context.get() or {})
        if self.diagnostics.trace:
            details.update(local_input=raw, estimated_input=prompt, parts=context_parts(messages, tools))
        started = time.monotonic()
        try:
            message, usage = self._send(body, chat=chat)
            if stop and "stop" not in body and message.get("content"):
                # Some delegated primaries reject provider-side stop sequences.
                # Keep the full usage but never pass simulated results to translation.
                for marker in ([stop] if isinstance(stop, str) else stop):
                    message["content"] = message["content"].partition(marker)[0]
        except (RuntimeError, OSError, ValueError) as error:
            self.diagnostics.record("request_failed", body["model"],
                                    seconds=time.monotonic() - started, role=self.role, error=str(error), **details)
            raise
        reported = input_count(usage)
        if chat:
            self.measured_prefix = None
            if measure and reported and reported <= self.model.context_window:
                self.measured_prefix = MeasuredPrefix(self.model, len(messages), prefix_id(messages, tools),
                                                      estimate(messages, tools), raw, reported)
        total = usage.get("total_tokens") if isinstance(usage, dict) else None
        self.diagnostics.record("response", body["model"],
                                seconds=time.monotonic() - started, role=self.role, reported_input=reported,
                                message=trace_message(message) if self.diagnostics.trace else message,
                                cache=cache_stats([usage]), **details, **({"tokens": total} if type(total) is int else {}))
        return message

    def _send(self, body, *, chat=False):
        responses = "input" in body
        request = Request(self.url if responses else self.chat_url, headers=self.headers)
        activity = "Waiting for model"
        phase = (interaction.request_context.get() or {}).get("phase")
        if phase == "summary":
            activity = "Summarizing earlier exchanges"
        elif phase == "final":
            activity = "Preparing the final answer"
        elif self.role == "translator":
            activity = "Translating decision"
        elif self.diagnostics.round:
            activity += f" (round {self.diagnostics.round}/{self.model.max_rounds})"
        interactive = interaction.chat_controller() is not None
        steer = interactive and (chat or self.role == "translator")
        stream = None
        outgoing = body
        if (interactive and chat and self.model.stream and self.role != "translator" and not self.translator
                and not any(getattr(m, "images", ()) for m in body.get("input", body.get("messages")))):
            summaries = responses and self.model.display == "detailed" and self.openai_endpoint
            stream = Stream(responses, self.model.display, summaries, self.diagnostics.secrets)
            outgoing = dict(body, stream=True)
            if summaries:
                outgoing["reasoning"] = dict(body.get("reasoning", {}), summary="auto")
            if not responses:
                outgoing["stream_options"] = {"include_usage": True}

        # Use the selected model, including catalog probes and session switches.
        parameter = self.model.chat_token_parameters.get(body["model"], self.model.chat_token_parameter)
        if parameter == "auto":
            modern = self.openai_endpoint and re.match(r"(?:gpt-[56]|o[134])(?:[.-]|$)", body["model"])
            parameter = "max_completion_tokens" if modern else "max_tokens"

        def submit(data, retries, decoder):
            return send(self.opener, request, self.model.connect_timeout_seconds, retries,
                        self.diagnostics, body["model"], self.role, model_body=data,
                        budget=self.budget, context_window=self.model.context_window,
                        activity=activity, steer=steer, stream=decoder, cooldowns=self.cooldowns,
                        chat_token_parameter=parameter)

        try:
            payload = submit(outgoing, self.model.retries, stream)
        except UnsupportedStream:
            interaction.activity("Endpoint declined streaming. Retrying once without streaming.")
            payload = submit(body, 0, None)
        finally:
            if stream:
                interaction.preview("")
        reject_echo(body, payload)
        message = responses_message(payload) if responses else chat_message(payload)
        message["content"] = message_text(message.get("content"))
        # Joining split text parts can reconstruct a data URL absent in the raw JSON.
        reject_echo(body, message)
        if message.get("tool_calls"):
            # Check the entire batch before execution. Validate each envelope in order.
            if stream:
                # A successful buffered response to a streaming request needs
                # the same batch guarantees as a sequence of indexed deltas.
                for call in message["tool_calls"]:
                    unpack_call(call)
            try:
                json.dumps(message["tool_calls"], ensure_ascii=False).encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError("Invalid UTF-8 in tool calls.") from None
        return message, payload.get("usage")


def retry_delay(attempt, header="", *, rate_limited=False):
    base = 2 ** attempt
    delay = base + random.uniform(0, base * 0.25)
    if header.isascii() and header.isdecimal():
        return max(delay, float(header))
    if header:
        try:
            return max(delay, parsedate_to_datetime(header).timestamp() - time.time())
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    return 60 if rate_limited else delay


class EndpointError(RuntimeError):
    """Keep service setup guidance separate from tool results sent to a model."""

    def __init__(self, reason, hint, code):
        super().__init__(reason)
        self.hint = hint
        self.code = code


def http_hint(code):
    if 300 <= code < 400:
        return "Redirect blocked. Check the final API base_url and whether a sign-in page or proxy intervened."
    if code == 401:
        return "Check the credential, its expiration and the authentication method."
    if code == 403:
        return "Check account permissions, token scopes and access policies."
    if code == 404:
        return "Check base_url, including any deployment subpath, and access to the requested resource."
    if code == 407:
        return "Check proxy authentication."
    if code == 429:
        return "Check rate limits and try again later."
    if code >= 500:
        return "Check the server and any gateway or proxy."
    return ""


def certificate_hint(error):
    # The verification message can contain server-supplied text. Never echo it.
    detail = (getattr(error, "verify_message", None) or "").lower()
    if "mismatch" in detail or "not valid for" in detail:
        return "Check that the hostname in base_url matches the TLS certificate."
    if "expired" in detail or "not yet valid" in detail:
        return "Check certificate validity dates and the local clock."
    return "Check the TLS certificate chain and that Python trusts the issuing CA."


def failure_reason(source, error):
    """Return a safe message, setup suggestion and whether to retry."""
    setup = isinstance(error, SetupError)
    if setup:
        error = error.__cause__
    elif isinstance(error, URLError):
        error = error.reason
    if isinstance(error, ssl.SSLCertVerificationError):
        return f"{source} endpoint certificate verification failed", certificate_hint(error), False
    if isinstance(error, ssl.SSLError):
        return f"{source} TLS failure", "Check the HTTPS port and server TLS configuration.", True
    if isinstance(error, socket.gaierror):
        temporary = error.errno == socket.EAI_AGAIN
        reason = "temporary DNS failure" if temporary else "endpoint DNS lookup failed"
        return f"{source} {reason}", "Check the hostname, DNS and VPN connection.", temporary
    if isinstance(error, ConnectionRefusedError):
        return f"{source} connection refused", "Check the hostname, port and whether the service is running.", True
    if setup:
        if isinstance(error, TimeoutError):
            return f"{source} connection timed out", "Check network access, VPN and firewall settings.", True
        return f"{source} connection setup failed", "Check the host, port and proxy settings.", True
    if isinstance(error, TimeoutError):
        return f"{source} response timed out", "Check the server load and network connection.", True
    if isinstance(error, http.client.IncompleteRead):
        return f"{source} incomplete response", "Check the connection and proxy.", True
    if isinstance(error, json.JSONDecodeError) and error.doc[:256].lstrip().lower().startswith(("<!doctype html", "<html")):
        return f"{source} returned HTML instead of JSON", "Check base_url, SSO sign-in pages and proxies.", True
    if isinstance(error, (json.JSONDecodeError, UnicodeError)):
        return f"{source} invalid JSON response", "Check the API base_url for a web UI or sign-in page.", True
    if isinstance(error, ConnectionResetError):
        return f"{source} connection reset during request", "Check the connection and proxy.", True
    return f"{source} request interrupted", "Check network and server availability.", True


RETRYABLE = (408, 429, 500, 502, 503, 504)


def read_response(opener, request, connect_timeout, is_completion, label, stream, remember_delay):
    try:
        with opener.open(request, timeout=connect_timeout) as response:
            if stream:
                return stream.read(response)
            if is_completion:
                return read_buffered(response)
            data = response.read(4_000_001)
            if len(data) > 4_000_000:
                raise RuntimeError(f"{label} response exceeds 4 MB.")
            if getattr(response, "length", 0):
                raise http.client.IncompleteRead(data)
            return data
    except HTTPError as error:
        with error:
            if error.code in RETRYABLE:
                remember_delay(error)
            if is_completion and error.code == 413:
                raise ContextTooLarge("Model rejected the context size.") from None
            if is_completion and error.code in (400, 422):
                try:
                    detail = error.read(8192).lower()
                except (OSError, http.client.HTTPException):
                    detail = b""  # Retain the status if the body was dropped.
                if any(term in detail for term in (
                    b"context_length_exceeded", b"context length", b"context window",
                    b"too many tokens", b"prompt is too long", b"input too long"
                )):
                    raise ContextTooLarge("Model rejected the context size.") from None
                if stream and unsupported(detail):
                    raise UnsupportedStream from None
        raise


# A browser launch can run two readers. Serialize only deadline updates,
# never the wait itself. Stopping a worker must leave its deadline intact.
_cooldown_lock = Lock()


def wait_for_cooldown(deadlines, url, model, waited_until):
    while True:
        with _cooldown_lock:
            now = max(waited_until, time.monotonic())
            for key in list(deadlines):
                if deadlines[key] <= now:
                    del deadlines[key]
            deadline = max(deadlines.get((url, model), 0), deadlines.get((url, None), 0))
        if not deadline:
            return
        remaining = deadline - now
        if remaining > 3600:
            raise RuntimeError("Retry-After exceeds one hour. Try again later.")
        with waiting(f"Waiting {remaining:.2f}s for the model endpoint's retry delay", keep=True):
            pause(remaining)
        # Another reader may have extended the deadline during the wait.
        waited_until = deadline


def send(opener, template, connect_timeout, retries, diagnostics, label, role, *,
         raw=False, model_body=None, budget=None, context_window=None, activity=None,
         steer=False, stream=None, cooldowns=None, chat_token_parameter="max_tokens"):
    """Bound retries to the failed HTTP request. Never expose response error bodies."""
    # Only completion requests need per-attempt token budgeting.
    is_completion = model_body is not None
    source = "Model" if is_completion else label

    def poll():
        interaction.check_steer()
        if stream:
            stream.publish()

    def remember_delay(error):
        # The owner can be stopped before it receives the worker's error.
        # Record a required wait as soon as the response headers arrive.
        nonlocal delay, deadline
        after = (error.headers or {}).get("Retry-After", "").strip()
        quota = role != "service" and error.code == 429
        if not (after or quota):
            return
        delay = retry_delay(attempt, after, rate_limited=quota)
        deadline = time.monotonic() + delay
        if cooldowns is not None:
            # Quotas follow a model. Outages apply to the entire endpoint.
            key = (template.full_url, label if quota else None)
            with _cooldown_lock:
                cooldowns[key] = max(cooldowns.get(key, 0), deadline)

    waited_until = 0
    for attempt in range(retries + 1):
        if cooldowns is not None:
            wait_for_cooldown(cooldowns, template.full_url, label, waited_until)
        if steer:
            interaction.check_steer()
        code = delay = deadline = None
        # urllib rewrites requests in place when connecting via a proxy.
        request = deepcopy(template)
        request.transfer = Transfer()
        outgoing = model_body
        if is_completion and budget:
            outgoing = budget.prepare(model_body, diagnostics, role, context_window)
        # The shared rate limiter can introduce a cap even on an uncapped request.
        # Translate only the final per-attempt copy, leaving the retry template intact.
        if is_completion and chat_token_parameter == "max_completion_tokens" and "max_tokens" in outgoing:
            outgoing = outgoing.copy()
            outgoing["max_completion_tokens"] = outgoing.pop("max_tokens")
        try:
            if is_completion:
                logged = outgoing
                if "input" in outgoing and diagnostics.trace:
                    # Preserve the order of items without persisting replay data.
                    logged = dict(outgoing, input=[{"type": "reasoning"} if item["type"] == "reasoning" else item
                                                   for item in outgoing["input"]])
                elif diagnostics.trace:
                    logged = dict(outgoing, messages=[trace_message(m) for m in outgoing["messages"]])
                diagnostics.record("request", label, role=role, body=logged)
                request.data = json.dumps(wire_body(outgoing)).encode()
            with waiting(activity or f"Waiting for {label}"):
                # Another reader may have hit a limit during encoding or progress reporting.
                if cooldowns is not None:
                    wait_for_cooldown(cooldowns, template.full_url, label, waited_until)
                if steer:
                    interaction.check_steer()
                data = request.transfer.run(read_response, opener, request, connect_timeout,
                                            is_completion, label, stream, remember_delay, poll=poll if steer else None)
            payload = data if raw or stream else json.loads(data)
            if is_completion and budget:
                budget.settle(payload)
            return payload
        except (KeyboardInterrupt, interaction.Superseded):
            if is_completion and budget and not request.transfer.may_have_sent:
                budget.cancel_unsent()
            raise
        except ContextTooLarge as error:
            if is_completion:
                error.max_tokens = outgoing.get(limit_key(outgoing))
            raise
        except HTTPError as error:
            code = error.code
            reason = f"{source} endpoint returned HTTP {code}"
            retry = code in RETRYABLE
            hint = http_hint(code)
            if stream and code in (400, 422):
                hint = "If this endpoint does not support streaming, set stream = false."
        except (SetupError, OSError, http.client.HTTPException, json.JSONDecodeError, UnicodeError) as error:
            # http.client reports a rejected HTTPS CONNECT as an OSError. Its
            # reason phrase is proxy-supplied and must never reach diagnostics.
            if isinstance(error, SetupError) and str(error.__cause__).startswith("Tunnel connection failed: 407 "):
                code = 407
                reason, hint, retry = f"{source} proxy returned HTTP 407", http_hint(code), False
            else:
                reason, hint, retry = failure_reason(source, error)
        if not retry or attempt == retries:
            if retry:
                reason += f" after {attempt + 1} attempt(s)."
            if role == "service":
                raise EndpointError(reason, hint, code) from None
            if hint:
                reason = reason.rstrip(".") + ". " + hint
            raise RuntimeError(reason) from None
        if delay is None:
            delay = retry_delay(attempt)
        if delay > 3600:
            reason += ". Retry-After exceeds one hour. Try again later."
            if role == "service":
                raise EndpointError(reason, "", code)
            raise RuntimeError(reason)
        diagnostics.record("retry", label, role=role, reason=reason, delay=delay)
        with waiting(f"{reason}. Retrying in {delay:.2f}s ({attempt + 1}/{retries})", keep=True):
            # A fresh question must still observe Retry-After and HTTP 429.
            if steer and deadline is None:
                while delay > 0.1:
                    interaction.check_steer()
                    pause(0.1)
                    delay -= 0.1
            pause(delay)
        if deadline is not None:
            waited_until = deadline


@dataclass
class ProbeArgs:
    number: int


class Probe(Tool):
    name = "probe"
    description = "Echo a diagnostic number."
    input_model = ProbeArgs


def doctor(client, *, model_name=None):
    """Check the configured workflow or probe one discovered model directly."""
    delegated = client.translator and model_name is None
    if model_name is None:
        mode = "translated" if delegated else "native"
        print(f"Checking model and {mode} tool calling...", file=sys.stderr, flush=True)
    probe = Probe()
    schemas = [probe.schema()]
    messages = [{"role": "user", "content": "Call probe once with number 42."}]
    if delegated:
        messages.insert(0, {"role": "system", "content": instructions(schemas)})
        response = client.complete(messages, [], stop=STOP)
        decision, calls = translate(client.translator, response, schemas)
        if decision != "calls":
            raise RuntimeError("Delegated probe failed to produce the requested tool call.")
    else:
        calls = client.complete(messages, schemas, model_name=model_name).get("tool_calls")
    try:
        call, = calls
        _, name, raw = unpack_call(call)
        args = probe.validate(ARGUMENTS.decode(raw))
        if name == probe.name and args.number == 42:
            if delegated:
                return "Reasoning and translator models reachable. Delegated tool calling passed."
            return "Model reachable. Native tool calling passed."
    except (ValueError, TypeError, RuntimeError):
        pass
    if delegated:
        raise RuntimeError("Delegated probe expected one probe call with number 42.")
    raise RuntimeError("Model reachable, but native tool calling failed the probe.")
