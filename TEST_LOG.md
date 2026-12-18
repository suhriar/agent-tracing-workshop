# Test log

18 December 2026, macOS, uv 0.13.7, Python 3.12, `strands-agents[otel]` 1.70.0, OpenTelemetry 1.46.2, cfn-lint 1.64.0.
No AWS credentials were used and nothing here called AWS. Run in a fresh copy of this folder without `.venv`.

```text
$ uv sync --quiet
[exit 0]

$ uv run pytest -q
10 passed in 8.19s

$ uvx cfn-lint infra/template.yaml
[exit 0]

$ bash -n scripts/*.sh
[exit 0]
```

The tests run `agent_run.py` in a subprocess with the scripted model, with boto3 pointed at empty config files so an accidental AWS call fails. They check:

- `normal`: 7 spans (`handle_request`, `invoke_agent`, 2 `execute_event_loop_cycle`, 2 `chat`, 1 `execute_tool`), `agent_tool_calls=1` on the root span
- `loop` flagged for 8 calls and "called 8x with identical arguments"; `wide` flagged for the count only
- with the redactor on: no email, no `A-1`, no system prompt in the output; arguments are `hmac:...`
- `REDACT=off` and no opt-in: the email is in the output, in span events
- redactor on, no opt-in: no email, and the detector reports "arguments not readable"
- Strands redaction plus `HASH_EVERYTHING=1`: `wide` comes out as "called 7x with identical arguments"; without it, it doesn't
- `--turns 4`: `stop_reason=limit_turns`, 4 tool calls, `invoke_agent` not ERROR, `agent_stop_reason` on the root span
- SigV4: signing a request with fake keys gives an `xray` scope for `ap-southeast-1`
- `TRACES_EXPORT=xray` against a local HTTP server (via `XRAY_OTLP_ENDPOINT`) with fake keys: the request arrives at `/v1/traces`, signed, as OTLP protobuf with 8 `execute_tool lookup_order` spans and no email

The Transaction Search scripts and `cleanup.sh` were run with a stub `aws` command that only logs its arguments, to check the order of calls and the saved state file. Nothing reached AWS.

Local run with `TRACES_EXPORT=file AGENT_MODEL=script`:

```text
$ uv run detect.py --file out/spans.jsonl
ok   trace=ef31af93 session=demo-normal tools=1
FLAG trace=2e3107cf session=demo-loop tools=8 8 tool calls > 5; lookup_order called 8x with identical arguments
FLAG trace=7b8a5ac6 session=demo-wide tools=7 7 tool calls > 5
FLAG trace=131ebd08 session=demo-loop-limit tools=4 lookup_order called 4x with identical arguments
```

## Not run against AWS yet

Everything that talks to AWS: the X-Ray OTLP endpoint accepting these signed requests, Transaction Search and the `aws/spans` log group, the field names spans get there, the Logs Insights queries, the metric filter, the alarms, the CloudFormation deploy, Bedrock with Nova Lite, and CloudShell itself (`pip3 install --user uv`, disk space). The Lab 1 output in the README with `model=apac.amazon.nova-lite-v1:0` is what the code prints, not a captured run.
