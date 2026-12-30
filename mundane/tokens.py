"""Estimate model input size and account for one rolling minute of usage.

The context meter and compaction use a local estimate. When throttling is
enabled, primary and translator requests share one ledger across turns.
Charge each HTTP attempt separately because a provider may have processed
a request even if the connection dropped before the reply arrived.
"""

import json
import time
from collections import deque

from .interaction import pause, waiting


# Shared by the context estimate and the byte budget for summary batches.
BYTES_PER_TOKEN = 3
# Provider image costs vary by model and resolution. Never count base64 as text.
TOKENS_PER_IMAGE = 1024


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def stop_tokens(stop):
    return len(encoded(stop).encode()) // BYTES_PER_TOKEN if stop else 0


def estimate(messages, tools, *, stop=None):
    # Approximate code-heavy text at three UTF-8 bytes per token.
    prompt = len(encoded([messages, tools]).encode()) // BYTES_PER_TOKEN + 6 * len(messages)
    # Internal tool batches keep reasoning outside JSON. Wire items already include it.
    prompt += sum(getattr(m.get("tool_calls"), "reasoning_tokens", 0)
                  for m in messages if isinstance(m, dict))
    prompt += TOKENS_PER_IMAGE * sum(len(getattr(m, "images", ())) for m in messages)
    return prompt + stop_tokens(stop)


def request_tokens(body):
    """Include instructions and any replayed reasoning in the outgoing estimate."""
    if "input" in body:
        items = body["input"]
        if "instructions" in body:
            items = [{"role": "system", "content": body["instructions"]}, *items]
        return estimate(items, body.get("tools", []))
    return estimate(body["messages"], body.get("tools", []), stop=body.get("stop"))


def limit_key(body):
    return "max_output_tokens" if "input" in body else "max_tokens"


def cache_stats(usages):
    """Weight cache hits by input tokens, excluding requests with unknown counts."""
    requests = inputs = cached = 0
    for usage in usages:
        if not isinstance(usage, dict):
            continue
        prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
        details = usage.get("prompt_tokens_details", usage.get("input_tokens_details"))
        hits = details.get("cached_tokens") if isinstance(details, dict) else None
        if type(prompt) is int and type(hits) is int and prompt > 0 and 0 <= hits <= prompt:
            requests += 1
            inputs += prompt
            cached += hits
    if not requests:
        return None
    return dict(requests=requests, input_tokens=inputs, cached_tokens=cached,
                uncached_tokens=inputs - cached, hit_rate_pct=round(100 * cached / inputs, 2))


def used_tokens(payload, prompt):
    """Prefer provider counts, including generated reasoning and tool calls."""
    usage = payload.get("usage") or {}
    if not isinstance(usage, dict):
        usage = {}
    total = usage.get("total_tokens")
    if type(total) is int and total > 0:
        return total
    inputs = usage.get("prompt_tokens", usage.get("input_tokens"))
    outputs = usage.get("completion_tokens", usage.get("output_tokens"))
    if type(inputs) is not int or inputs <= 0:
        inputs = prompt
    if type(outputs) is not int or outputs < 0:
        items = payload.get("output", payload.get("choices"))
        outputs = estimate(items if isinstance(items, list) else [], [])
    return inputs + outputs


class TokenBudget:
    """Share a rolling 60-second budget across sequential model requests.

    prepare() waits for response space and records the estimated prompt.
    settle() updates that charge with reported usage or a local estimate.
    Keep failed attempts until they expire. Only cancel_unsent() removes
    the latest charge early, when cancellation preceded possible sending.
    """

    def __init__(self, limit):
        self.limit = limit
        self.charges = deque()

    def prepare(self, body, diagnostics, role, context_window):
        """Wait for prompt and response room, then count this HTTP attempt."""
        prompt = request_tokens(body)
        if prompt >= self.limit:
            raise ValueError(f"Estimated prompt ({prompt} tokens) leaves no response room "
                             f"at {self.limit} tokens per minute. Shorten the request or "
                             "increase --tokens-per-minute.")

        # Wait for useful response space instead of sending a nearly exhausted request.
        key = limit_key(body)
        maximum = min(body.get(key, self.limit), self.limit - prompt)
        reserve = min(maximum, 2048, max(1, self.limit // 5))
        while True:
            now = time.monotonic()
            while self.charges and self.charges[0][0] <= now - 60:
                self.charges.popleft()
            remaining = self.limit - sum(tokens for _, tokens in self.charges)
            if remaining >= prompt + reserve:
                break
            # Keep the charges until the wait completes. Ctrl+C can resume chat.
            for timestamp, tokens in self.charges:
                remaining += tokens
                if remaining >= prompt + reserve:
                    break
            delay = timestamp + 60 - now
            diagnostics.record("rate_limit_wait", body["model"], role=role,
                               delay=delay, tokens_per_minute=self.limit)
            with waiting(f"Shared token limit ({self.limit}/min). Waiting {delay:.1f}s", keep=True):
                pause(delay)

        # No concurrent requests. On failure retain the estimated prompt charge.
        self.charges.append((time.monotonic(), prompt))
        if remaining >= context_window:
            return body
        return {**body, key: min(maximum, remaining - prompt)}

    def cancel_unsent(self):
        # Only one attempt can be in flight. Leave earlier charges in place.
        self.charges.pop()

    def settle(self, payload):
        if isinstance(payload, dict):
            timestamp, prompt = self.charges[-1]
            self.charges[-1] = timestamp, used_tokens(payload, prompt)
