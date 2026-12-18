"""Where the spans go.

TRACES_EXPORT=xray  (default) straight to https://xray.<region>.amazonaws.com/v1/traces, SigV4-signed
TRACES_EXPORT=file  one JSON object per span in out/spans.jsonl (no AWS needed)
TRACES_EXPORT=none  nothing is exported

Spans pass through redact.RedactingExporter first unless REDACT=off.
"""

import json
import os
from collections.abc import Sequence
from pathlib import Path

from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from strands.telemetry.config import get_otel_resource

from redact import RedactingExporter


class JsonLinesExporter(SpanExporter):
    """Writes spans roughly the way they look in aws/spans: attributes as a flat map."""

    def __init__(self, path: str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        with self.path.open("a") as f:
            for s in spans:
                f.write(json.dumps(span_to_dict(s), default=str) + "\n")
        return SpanExportResult.SUCCESS


def span_to_dict(s: ReadableSpan) -> dict:
    return {
        "traceId": format(s.context.trace_id, "032x"),
        "spanId": format(s.context.span_id, "016x"),
        "parentSpanId": format(s.parent.span_id, "016x") if s.parent else "",
        "name": s.name,
        "kind": s.kind.name,
        "startTimeUnixNano": s.start_time,
        "durationNano": (s.end_time or 0) - (s.start_time or 0),
        "attributes": dict(s.attributes or {}),
        "events": [{"name": e.name, "attributes": dict(e.attributes or {})} for e in s.events],
        "resource": {"attributes": dict(s.resource.attributes)},
        "status": {"code": s.status.status_code.name},
    }


def setup_tracing() -> TracerProvider:
    mode = os.getenv("TRACES_EXPORT", "xray")
    region = os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "ap-southeast-1"

    if mode == "xray":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        from sigv4 import signed_session

        exporter: SpanExporter = OTLPSpanExporter(
            # XRAY_OTLP_ENDPOINT exists only so the tests can point this at a local server.
            endpoint=os.getenv("XRAY_OTLP_ENDPOINT", f"https://xray.{region}.amazonaws.com/v1/traces"),
            session=signed_session("xray", region),
        )
    elif mode == "file":
        exporter = JsonLinesExporter(os.getenv("TRACES_FILE", "out/spans.jsonl"))
    elif mode == "none":
        exporter = None
    else:
        raise SystemExit(f"TRACES_EXPORT must be xray, file or none, not {mode!r}")

    provider = TracerProvider(resource=get_otel_resource())
    if exporter is not None:
        if os.getenv("REDACT", "on") != "off":
            exporter = RedactingExporter(exporter, hash_placeholder=os.getenv("HASH_EVERYTHING") == "1")
        provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    return provider
