"""Offline checks: the agent in scripted mode writes spans to a file, nothing calls AWS."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import requests
from botocore.credentials import Credentials

from detect import check, rows_from_file
from sigv4 import SigV4Auth

ROOT = Path(__file__).resolve().parent.parent
LATEST = "gen_ai_latest_experimental,gen_ai_span_attributes_only"
STRANDS_REDACTION = LATEST + ",gen_ai_unredacted_attributes="


def run(tmp_path, scenario, *extra, **env):
    out = tmp_path / f"{scenario}-{len(list(tmp_path.iterdir()))}.jsonl"
    full_env = {k: v for k, v in os.environ.items() if not k.startswith(("AWS_", "OTEL_"))}
    full_env.update(
        TRACES_EXPORT="file",
        TRACES_FILE=str(out),
        AGENT_MODEL="script",
        # Point boto3 at nothing, so an accidental AWS call fails instead of using real credentials.
        AWS_CONFIG_FILE="/dev/null",
        AWS_SHARED_CREDENTIALS_FILE="/dev/null",
        AWS_EC2_METADATA_DISABLED="true",
    )
    full_env.update(env)
    proc = subprocess.run(
        [sys.executable, "agent_run.py", scenario, *extra], cwd=ROOT, env=full_env, capture_output=True, text=True, timeout=120
    )
    assert proc.returncode == 0, proc.stderr
    return out, proc.stdout


def spans(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def by_name(path):
    counts = {}
    for s in spans(path):
        counts[s["name"].split(" ")[0]] = counts.get(s["name"].split(" ")[0], 0) + 1
    return counts


def test_normal_trace_shape(tmp_path):
    out, stdout = run(tmp_path, "normal", OTEL_SEMCONV_STABILITY_OPT_IN=LATEST)
    assert "stop_reason=end_turn tool_calls=1" in stdout and "session=demo-normal " in stdout
    assert by_name(out) == {"handle_request": 1, "invoke_agent": 1, "execute_event_loop_cycle": 2, "chat": 2, "execute_tool": 1}
    root = next(s for s in spans(out) if s["name"] == "handle_request")
    assert root["attributes"]["agent_tool_calls"] == 1
    assert root["parentSpanId"] == ""


def test_loop_is_flagged_and_wide_only_for_count(tmp_path):
    loop, _ = run(tmp_path, "loop", OTEL_SEMCONV_STABILITY_OPT_IN=LATEST)
    wide, _ = run(tmp_path, "wide", OTEL_SEMCONV_STABILITY_OPT_IN=LATEST)
    [(_, session, n, flagged, reasons)] = check(rows_from_file(loop))
    assert (session, n, flagged) == ("demo-loop", 8, True)
    assert "lookup_order called 8x with identical arguments" in reasons
    [(_, _, n, flagged, reasons)] = check(rows_from_file(wide))
    assert (n, flagged, reasons) == (7, True, ["7 tool calls > 5"])


def test_arguments_are_hmac_and_content_is_gone(tmp_path):
    out, _ = run(tmp_path, "loop", OTEL_SEMCONV_STABILITY_OPT_IN=LATEST)
    text = out.read_text()
    assert "budi@example.com" not in text
    assert "A-1" not in text
    assert "You help customers" not in text
    args = {s["attributes"]["gen_ai.tool.call.arguments"] for s in spans(out) if s["name"].startswith("execute_tool")}
    assert len(args) == 1 and next(iter(args)).startswith("hmac:")


def test_redact_off_without_opt_in_leaks_the_email_in_events(tmp_path):
    out, _ = run(tmp_path, "normal", REDACT="off")
    assert "budi@example.com" in out.read_text()
    events = {e["name"] for s in spans(out) for e in s["events"]}
    assert "gen_ai.tool.message" in events


def test_redactor_drops_events_when_opt_in_is_missing(tmp_path):
    out, _ = run(tmp_path, "loop")
    assert "budi@example.com" not in out.read_text()
    [(_, _, n, flagged, reasons)] = check(rows_from_file(out))
    assert n == 8 and flagged
    assert "arguments not readable; repeat check skipped" in reasons


@pytest.mark.parametrize("hash_everything, expect_false_repeat", [("1", True), ("0", False)])
def test_placeholder_hash_makes_wide_look_like_a_loop(tmp_path, hash_everything, expect_false_repeat):
    out, _ = run(tmp_path, "wide", OTEL_SEMCONV_STABILITY_OPT_IN=STRANDS_REDACTION, HASH_EVERYTHING=hash_everything)
    [(_, _, n, _, reasons)] = check(rows_from_file(out))
    assert n == 7
    assert any("called 7x with identical arguments" in r for r in reasons) is expect_false_repeat


def test_turn_limit(tmp_path):
    out, stdout = run(tmp_path, "loop", "--turns", "4", "--tag", "limit", OTEL_SEMCONV_STABILITY_OPT_IN=LATEST)
    assert "stop_reason=limit_turns tool_calls=4" in stdout
    root = next(s for s in spans(out) if s["name"] == "handle_request")
    assert root["attributes"]["agent_stop_reason"] == "limit_turns"
    assert root["attributes"]["session.id"] == "demo-loop-limit"
    [(_, session, n, flagged, reasons)] = check(rows_from_file(out))
    assert (session, n, flagged) == ("demo-loop-limit", 4, True)
    assert reasons == ["lookup_order called 4x with identical arguments"]
    agent = next(s for s in spans(out) if s["name"].startswith("invoke_agent"))
    assert agent["status"]["code"] != "ERROR"


def test_sigv4_signs_for_xray_without_calling_aws():
    req = requests.Request(
        "POST", "https://xray.ap-southeast-1.amazonaws.com/v1/traces", data=b"\x0a\x00", headers={"Content-Type": "application/x-protobuf"}
    ).prepare()
    signed = SigV4Auth("xray", "ap-southeast-1", Credentials("AKIDEXAMPLE", "secret", "token"))(req)
    assert "Credential=AKIDEXAMPLE/" in signed.headers["Authorization"]
    assert "/ap-southeast-1/xray/aws4_request" in signed.headers["Authorization"]
    assert "content-type;host;x-amz-date" in signed.headers["Authorization"]
    assert signed.headers["X-Amz-Security-Token"] == "token"


def test_xray_mode_sends_signed_protobuf_to_the_endpoint(tmp_path):
    """TRACES_EXPORT=xray against a local server with fake keys: checks the request, not AWS."""
    import http.server
    import threading

    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

    received = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((self.path, dict(self.headers), body))
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        run(
            tmp_path,
            "loop",
            TRACES_EXPORT="xray",
            XRAY_OTLP_ENDPOINT=f"http://127.0.0.1:{server.server_port}/v1/traces",
            AWS_REGION="ap-southeast-1",
            AWS_ACCESS_KEY_ID="AKIDEXAMPLE",
            AWS_SECRET_ACCESS_KEY="secret",
            OTEL_SEMCONV_STABILITY_OPT_IN=LATEST,
        )
    finally:
        server.shutdown()

    assert received
    path, headers, body = received[0]
    assert path == "/v1/traces"
    assert headers["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/")
    assert "/ap-southeast-1/xray/aws4_request" in headers["Authorization"]
    req = ExportTraceServiceRequest()
    for _, _, b in received:
        req.MergeFromString(b)
    names = [s.name for rs in req.resource_spans for ss in rs.scope_spans for s in ss.spans]
    assert names.count("execute_tool lookup_order") == 8
    assert b"budi@example.com" not in b"".join(b for _, _, b in received)
