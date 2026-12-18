"""Clean spans in the process, before they leave for AWS.

There is no collector in this workshop, so this exporter wrapper does the job the
collector's attributes processor did in the original article:

- tool arguments are replaced by an HMAC, so the detector can still tell "A-1 eight
  times" from "A-0 .. A-6", but nobody can recompute it from a guessed order id
- prompts, answers, tool results and the system prompt are deleted
- span events named gen_ai.* are dropped. Without gen_ai_span_attributes_only, Strands
  puts the prompt and the tool arguments there.

REDACT=off turns all of this off (Lab 6 uses it to show what leaks).
"""

import hashlib
import hmac
import os
from collections.abc import Sequence

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

ARGS_KEY = "gen_ai.tool.call.arguments"
CONTENT_KEYS = (
    "gen_ai.tool.call.result",
    "gen_ai.input.messages",
    "gen_ai.output.messages",
    "gen_ai.system_instructions",
)
PLACEHOLDER = "[REDACTED]"  # what Strands writes when its own redaction is on


def fingerprint(value: str, key: bytes) -> str:
    return "hmac:" + hmac.new(key, value.encode(), hashlib.sha256).hexdigest()[:16]


class RedactingExporter(SpanExporter):
    def __init__(self, inner: SpanExporter, key: bytes | None = None, hash_placeholder: bool = False):
        self.inner = inner
        # A random key per process is enough here: the detector compares calls inside one trace.
        self.key = key or os.urandom(32)
        # True reproduces the article's bug: every "[REDACTED]" gets the same hash.
        self.hash_placeholder = hash_placeholder

    def clean(self, span: ReadableSpan) -> ReadableSpan:
        attrs = dict(span.attributes or {})
        for k in CONTENT_KEYS:
            attrs.pop(k, None)
        args = attrs.get(ARGS_KEY)
        if args is not None and (args != PLACEHOLDER or self.hash_placeholder):
            attrs[ARGS_KEY] = fingerprint(str(args), self.key)
        events = [e for e in span.events if not e.name.startswith("gen_ai.")]
        return ReadableSpan(
            name=span.name,
            context=span.context,
            parent=span.parent,
            resource=span.resource,
            attributes=attrs,
            events=events,
            links=span.links,
            kind=span.kind,
            status=span.status,
            start_time=span.start_time,
            end_time=span.end_time,
            instrumentation_scope=span.instrumentation_scope,
        )

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self.inner.export([self.clean(s) for s in spans])

    def shutdown(self) -> None:
        self.inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self.inner.force_flush(timeout_millis)
