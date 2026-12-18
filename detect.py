"""Find agent requests with too many tool calls, or the same call repeated.

    uv run detect.py                      # query aws/spans for the last 30 minutes
    uv run detect.py --raw                # print one raw execute_tool span from aws/spans
    uv run detect.py --publish            # also send the number of flagged requests to CloudWatch
    uv run detect.py --file out/spans.jsonl   # read a local file instead (TRACES_EXPORT=file)

Exits 1 if any request is flagged.
"""

import argparse
import collections
import json
import os
import sys
import time

LOG_GROUP = "aws/spans"
NAMESPACE = os.getenv("METRIC_NAMESPACE", "AgentWorkshop")
PLACEHOLDER = "[REDACTED]"

# One row per tool call. Dotted attribute names go in backticks.
QUERY_TOOL_SPANS = """fields traceId,
  `attributes.session.id` as session,
  `attributes.gen_ai.tool.name` as tool,
  `attributes.gen_ai.tool.call.arguments` as args
| filter `attributes.gen_ai.operation.name` = "execute_tool"
| limit 10000"""

QUERY_RAW = """fields @timestamp, @message
| filter @message like "execute_tool"
| sort @timestamp desc
| limit 1"""


def rows_from_file(path):
    """Read out/spans.jsonl (written by TRACES_EXPORT=file) into the same rows the query returns."""
    with open(path) as f:
        for line in f:
            span = json.loads(line)
            a = span.get("attributes", {})
            if a.get("gen_ai.operation.name") != "execute_tool":
                continue
            args = a.get("gen_ai.tool.call.arguments")
            if args is None:  # default conventions, REDACT=off: the arguments sit in a span event
                for ev in span.get("events", []):
                    if ev["name"] == "gen_ai.tool.message":
                        args = ev["attributes"].get("content")
            yield {"traceId": span["traceId"], "session": a.get("session.id", ""), "tool": a.get("gen_ai.tool.name"), "args": args}


def check(rows, max_tools=5, max_repeat=3):
    """Group rows by trace. Returns a list of (trace_id, session, tool_calls, flagged, reasons)."""
    traces = collections.defaultdict(list)
    for r in rows:
        traces[r["traceId"]].append(r)
    out = []
    for trace_id, calls in traces.items():
        readable = [(c.get("tool"), c.get("args")) for c in calls if c.get("args") not in (None, "", PLACEHOLDER)]
        repeats = collections.Counter(readable)
        flagged, reasons = False, []
        if len(calls) > max_tools:
            flagged = True
            reasons.append(f"{len(calls)} tool calls > {max_tools}")
        for (tool, _), n in repeats.items():
            if n >= max_repeat:
                flagged = True
                reasons.append(f"{tool} called {n}x with identical arguments")
        if calls and not readable:
            reasons.append("arguments not readable; repeat check skipped")
        session = next((c.get("session") for c in calls if c.get("session")), "")
        out.append((trace_id, session, len(calls), flagged, reasons))
    return out


def run_query(logs, query, minutes):
    end = int(time.time())
    qid = logs.start_query(logGroupName=LOG_GROUP, startTime=end - minutes * 60, endTime=end, queryString=query)["queryId"]
    while True:
        res = logs.get_query_results(queryId=qid)
        if res["status"] in ("Complete", "Failed", "Cancelled", "Timeout"):
            break
        time.sleep(1)
    if res["status"] != "Complete":
        raise SystemExit(f"query {res['status']}")
    return [{f["field"]: f["value"] for f in row} for row in res["results"]]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--file", help="read spans from a local JSON lines file instead of CloudWatch")
    p.add_argument("--raw", action="store_true", help="print one raw execute_tool span from aws/spans and exit")
    p.add_argument("--publish", action="store_true", help=f"put the flagged count in {NAMESPACE}/FlaggedRequests")
    p.add_argument("--minutes", type=int, default=30)
    p.add_argument("--max-tools", type=int, default=5)
    p.add_argument("--max-repeat", type=int, default=3)
    o = p.parse_args()

    if o.file:
        rows = list(rows_from_file(o.file))
    else:
        import boto3

        logs = boto3.client("logs")
        if o.raw:
            found = run_query(logs, QUERY_RAW, o.minutes)
            if not found:
                raise SystemExit("no execute_tool span in aws/spans yet; wait a minute and try again")
            print(json.dumps(json.loads(found[0]["@message"]), indent=2))
            return
        rows = run_query(logs, QUERY_TOOL_SPANS, o.minutes)

    results = check(rows, o.max_tools, o.max_repeat)
    for trace_id, session, n, flagged, reasons in results:
        print(f"{'FLAG' if flagged else 'ok  '} trace={trace_id[:8]} session={session} tools={n} {'; '.join(reasons)}".rstrip())
    if not results:
        print(f"no tool spans in the last {o.minutes} minutes")
    flagged = sum(r[3] for r in results)

    if o.publish:
        import boto3

        boto3.client("cloudwatch").put_metric_data(
            Namespace=NAMESPACE,
            MetricData=[{"MetricName": "FlaggedRequests", "Value": flagged, "Unit": "Count"}],
        )
        print(f"published {NAMESPACE}/FlaggedRequests = {flagged}")
    sys.exit(1 if flagged else 0)


if __name__ == "__main__":
    main()
