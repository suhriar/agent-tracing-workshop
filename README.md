# Catch an AI agent that calls the same tool over and over

**Level:** Intermediate

*Bahasa Indonesia: [README.id.md](README.id.md)*

An agent that keeps calling the same tool doesn't crash. When I scripted one that asks for the same order eight times, it finished with `stop_reason=end_turn`, the same as a request that needed one lookup, and the only place I could see the difference was its trace. In this workshop you send the traces of a small Strands agent to CloudWatch in your own AWS account, find the request that looped, raise an alarm on it, and then stop it in code.

It takes about 90 minutes and assumes you've used the AWS console and a terminal before. Everything runs in AWS CloudShell, so you don't need to install anything on your laptop.

## What you need

- Your own AWS account (personal or sandbox) where you can create CloudFormation stacks and change X-Ray settings. An admin user is simplest.
- The Region **Asia Pacific (Singapore), ap-southeast-1**. Everything in this workshop uses that one Region.
- Amazon Bedrock is optional. The agent uses Amazon Nova Lite for the first lab, and if Bedrock doesn't work in your account, `AGENT_MODEL=script` swaps in a scripted model that needs nothing.

## What it costs

Close to nothing, if you clean up at the end. The whole workshop sends a few hundred spans, well under 1 MB, and AWS lists span ingestion at $0.35 per GB (US East), with 100 GB of Application Signals data free for the first 3 months and 1% of spans indexed for free. Only the `normal` scenario calls Nova Lite, a few thousand tokens per run, which is a fraction of a cent. The custom metric and the two alarms fall inside the free tier (10 of each), and outside it they're billed by the hour. Logs Insights is billed per GB scanned, and you scan kilobytes.

Two things to watch: Transaction Search is an **account-wide** setting (Lab 0 explains), and the `aws/spans` log group stays until you delete it (Lab 7).

## Lab 0: Set up (15 minutes)

**Goal:** the code in CloudShell, Transaction Search on, the CloudFormation stack deployed.

Open the AWS console, switch the Region to Singapore, and click the CloudShell icon at the top. Then:

```bash
pip3 install --user uv
export PATH="$HOME/.local/bin:$PATH"
git clone https://github.com/suhriar/agent-tracing-workshop.git agent-workshop && cd agent-workshop
source workshop.env
uv sync
uv run pytest -q
```

`uv sync` downloads Python 3.12 and the packages (around 100 MB). `pytest` runs the agent with a scripted model and checks the output offline, with no AWS calls. You should see `10 passed`.

Now turn on Transaction Search. Without it, spans sent to the X-Ray OTLP endpoint have nowhere to go.

```bash
./scripts/enable-transaction-search.sh
```

It saves your current setting first, so the cleanup in Lab 7 can put it back. If your account already had Transaction Search on, the script leaves it alone. Transaction Search applies to the whole account in this Region: any other service here that sends traces to X-Ray will also start writing them to `aws/spans`. In a personal account that's fine. In a shared sandbox, ask first. The status says `PENDING` for a while, and AWS says it can take up to 10 minutes before spans are searchable, so do this first.

Then deploy the stack. Put your email address in if you want the alarm by email (you'll get a confirmation mail from SNS; click the link in it):

```bash
aws cloudformation deploy --stack-name agent-workshop \
  --template-file infra/template.yaml \
  --parameter-overrides NotificationEmail=you@example.com
```

The stack has an SNS topic, an alarm, and three saved Logs Insights queries. Look at `infra/template.yaml` if you want to know exactly what's in there.

## Lab 1: One normal request (12 minutes)

**Goal:** find the trace of one request and read its span tree.

```bash
uv run agent_run.py normal
```

Output looks like this (your trace id will differ):

```text
normal: session=demo-normal model=apac.amazon.nova-lite-v1:0 stop_reason=end_turn tool_calls=1
trace id: 4bf92f3577b34da6a3ce929d0e0e4736  (X-Ray format: 1-4bf92f35-77b34da6a3ce929d0e0e4736)
```

The agent asks Nova Lite where order A-1 is, Nova Lite calls the `lookup_order` tool, and the tool answers "pending". A real model may call the tool more than once. That's fine, it's the next lab's topic.

If you get `AccessDeniedException` or a Region error from Bedrock, run `export AGENT_MODEL=script` and try again. The rest of the workshop doesn't need Bedrock.

**Look at:** CloudWatch console, **Application Signals** > **Transaction Search**. Filter on `session.id = demo-normal` (or paste the trace id) and open the trace. Give it a minute or two the first time.

You should see this tree:

```text
handle_request                      <- my own span around the request
└─ invoke_agent order-agent
   ├─ execute_event_loop_cycle      <- one per turn of the agent
   │  ├─ chat                       <- the model call
   │  └─ execute_tool lookup_order  <- the tool call
   └─ execute_event_loop_cycle
      └─ chat                       <- the model writes its answer
```

Click `execute_tool lookup_order` and look at its attributes. `gen_ai.operation.name` is `execute_tool`, and `gen_ai.tool.call.arguments` is a value like `hmac:421588f9c45ec36b` instead of `{"order_id": "A-1"}` (Lab 6 is about why).

**What it shows:** every tool call is its own span, so counting tool calls means counting spans in a trace. Match on `gen_ai.operation.name`, not on span names: the Strands docs call the cycle span `execute_agent_loop_cycle`, but Strands 1.70.0 names it `execute_event_loop_cycle`.

## Lab 2: The agent that loops (10 minutes)

**Goal:** see a loop in the trace while the agent itself reports nothing wrong.

```bash
uv run agent_run.py loop
uv run agent_run.py wide
```

```text
loop: session=demo-loop model=script stop_reason=end_turn tool_calls=8
wide: session=demo-wide model=script stop_reason=end_turn tool_calls=7
```

Both use the scripted model, always, even if Bedrock works for you. A real model only loops sometimes, and a workshop can't wait for that, so `loop` is a script that asks for order A-1 eight times and gets "pending" back each time. `wide` looks up seven different orders.

**Look at:** the `demo-loop` trace in Transaction Search. It has 28 spans: 9 cycles, 9 `chat` and 8 `execute_tool lookup_order`. Open a few tool spans: they all carry the same `gen_ai.tool.call.arguments` value. In `demo-wide` the 7 values are all different.

**What it shows:** `stop_reason=end_turn` for 1 tool call, for 8 identical calls and for 7 different ones. If you only log the result, the three look alike.

## Lab 3: Find loops with Logs Insights (15 minutes)

**Goal:** count tool calls per trace across every span in `aws/spans`.

With Transaction Search on, each span is one log event in the `aws/spans` log group. First look at one, to see the field names CloudWatch gives it:

```bash
uv run detect.py --raw
```

You should see the span as JSON, with the attributes from Lab 1 under `attributes`. The queries below assume that layout. If your output looks different, tell the speaker, and adjust the field names in `queries/`.

**Look at:** CloudWatch console, **Logs** > **Logs Insights**. Open **Saved queries** and run `agent-workshop/1-tool-calls-per-trace` and then `agent-workshop/2-repeated-tool-calls` (log group `aws/spans`, last 30 minutes). The second one is:

```text
filter `attributes.gen_ai.operation.name` = "execute_tool"
| stats count(*) as calls by traceId, `attributes.gen_ai.tool.name`, `attributes.gen_ai.tool.call.arguments`
| sort calls desc
| limit 20
```

The loop's trace is at the top with 8. The `wide` trace shows up as 7 rows of 1, because every argument is different.

The same check as a script, with thresholds (more than 5 tool calls, or the same call 3 times):

```bash
uv run detect.py
```

```text
ok   trace=ef31af93 session=demo-normal tools=1
FLAG trace=2e3107cf session=demo-loop tools=8 8 tool calls > 5; lookup_order called 8x with identical arguments
FLAG trace=7b8a5ac6 session=demo-wide tools=7 7 tool calls > 5
```

**What it shows:** a loop is a pattern across many spans of one trace. One log event is one span, so you need something that groups by `traceId`: a Logs Insights query, or a script that runs one. I picked 5 and 3 without much thought because a normal request here makes one call, so pick yours from what your own normal requests look like.

## Lab 4: An alarm (10 minutes)

**Goal:** get told about a looping request without opening the console.

```bash
uv run detect.py --publish
```

This sends the number of flagged requests to the metric `AgentWorkshop/FlaggedRequests`. **Look at:** CloudWatch > **Alarms** > `agent-workshop-flagged-requests`. Within a couple of minutes it goes to **In alarm**, and if you confirmed the SNS subscription, an email arrives. When you publish again with no new loops in the window (`--minutes 1`), it goes back to OK.

The detector only knows what happened when someone runs it. In production you'd run it on a schedule, for example from a Lambda function every 5 minutes.

There's a second way that needs no detector. `agent_run.py` writes the number of tool calls on its own `handle_request` span as `agent_tool_calls` (without dots in the name, so a metric filter can read it). A metric filter on `aws/spans` can turn that into a metric directly. Deploy the stack again with the filter switched on, and run the loop once more:

```bash
aws cloudformation deploy --stack-name agent-workshop \
  --template-file infra/template.yaml \
  --parameter-overrides NotificationEmail=you@example.com SpansLogGroupExists=true
uv run agent_run.py loop
```

Watch the alarm `agent-workshop-tool-calls` and the metric `AgentWorkshop/ToolCallsPerRequest`.

**What it shows:** a metric filter reads one log event at a time, so it can't count spans per trace. It works here only because the count was already put on a single span by the code that knew it.

## Lab 5: Stop it in code (8 minutes)

**Goal:** limit how many turns the agent may take.

A plain Strands `Agent` has no turn limit, which is how the loop got to eight. You pass a limit per call:

```python
limits = {"turns": turns} if turns else None
result = agent(PROMPT, limits=limits)
```

```bash
uv run agent_run.py loop --turns 4 --tag limit
```

```text
loop: session=demo-loop-limit model=script stop_reason=limit_turns tool_calls=4
```

**Look at:** the `demo-loop-limit` trace. It stops after 4 tool calls. Click `invoke_agent order-agent`: its status is OK, not an error. Then click `handle_request`: `agent_stop_reason` is `limit_turns`. That attribute is there because `agent_run.py` writes it; without it, nothing in the trace says the limit was hit. `uv run detect.py` still flags this trace, because 4 identical calls is above the repeat threshold of 3.

**What it shows:** the limit is what actually stops the loop. The trace and the alarm tell you it happened, after the fact.

## Lab 6: What ends up in the spans (15 minutes)

**Goal:** see which data leaves your code, and how redaction can fool the detector.

The prompt contains a made-up email address, `budi@example.com`. Strands records prompts, answers and tool arguments in spans, and where it puts them depends on `OTEL_SEMCONV_STABILITY_OPT_IN`. In this workshop, `redact.py` cleans each span before it's sent: it replaces tool arguments with an HMAC, deletes prompts, answers and tool results, and drops span events named `gen_ai.*`. There's no collector in between, so this is the only place it can happen.

**6a. Without any of it.** Turn off both the opt-in values and the redaction:

```bash
OTEL_SEMCONV_STABILITY_OPT_IN= REDACT=off AGENT_MODEL=script uv run agent_run.py normal --tag leak
```

Run the saved query `agent-workshop/3-find-the-email`. It finds the email: by default Strands writes the prompt and the tool arguments into span events, and they went to CloudWatch as they were.

**6b. Redaction on, opt-in off.**

```bash
OTEL_SEMCONV_STABILITY_OPT_IN= uv run agent_run.py loop --tag no-opt-in
uv run detect.py --minutes 5
```

No email this time, because `redact.py` dropped the events. But the detector now says `arguments not readable; repeat check skipped` for this trace: the arguments were in those events too. With `gen_ai_span_attributes_only` (set in `workshop.env`), Strands puts them in span attributes, where they can be hashed instead of thrown away.

**6c. Strands' own redaction, hashed.** Strands can redact by itself, with a third value in the same variable. Then every tool argument becomes the string `[REDACTED]`. `HASH_EVERYTHING=1` makes `redact.py` hash that string like any other value:

```bash
OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental,gen_ai_span_attributes_only,gen_ai_unredacted_attributes= \
  HASH_EVERYTHING=1 uv run agent_run.py wide --tag hashed-placeholder
uv run detect.py --minutes 5
```

The detector says `lookup_order called 7x with identical arguments` for `wide`, which looked up seven different orders. This is the bug I hit when I first built this with a collector: Strands had replaced the arguments, the collector had hashed the placeholder, and my detector, which skipped the word `[REDACTED]`, never saw the word. Every `[REDACTED]` gets the same hash, and after hashing there's no way to tell it was a placeholder. Run it once more without `HASH_EVERYTHING=1`: now the spans show `[REDACTED]`, and the detector skips the repeat check and only counts.

**What it shows:** redaction and hashing have to know about each other. Decide what you keep before you hash it.

## Lab 7: Clean up (5 minutes)

```bash
./scripts/cleanup.sh
```

This deletes the stack and puts Transaction Search back how it was before Lab 0. If it was off before, traces go back to plain X-Ray. The `aws/spans` log group with your spans (and the fake email from Lab 6a) stays until you delete it:

```bash
DELETE_SPANS=yes ./scripts/disable-transaction-search.sh
```

That deletion is permanent. Only run it if nothing else in the account writes to `aws/spans`. If you ran cleanup already, delete the log group in the console under **Logs** > **Log groups** instead.

## Running it from a laptop

The same commands work on macOS or Linux with [uv](https://docs.astral.sh/uv/) and AWS CLI v2. Log in with `aws configure` or `aws sso login` first. If your user isn't an admin, `infra/agent-policy.json` lists what the agent and the detector call. Enabling Transaction Search needs the X-Ray and Logs permissions on [this page](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Enable-TransactionSearch.html).

To use another Region, set `AWS_REGION` in `workshop.env` and a Nova Lite profile that exists there, for example `us-east-1` with `us.amazon.nova-lite-v1:0`.

## How the spans get to AWS

There's no collector. `tracing.py` points the OpenTelemetry OTLP exporter at `https://xray.<region>.amazonaws.com/v1/traces`, and `sigv4.py` signs each request with your AWS credentials. The original version of this demo used the ADOT Collector in Docker for the same job. Dropping it means one less thing to run in CloudShell, and the redaction moved from the collector config into `redact.py`.

`TRACES_EXPORT=file` writes the same cleaned spans to `out/spans.jsonl` instead, and `uv run detect.py --file out/spans.jsonl` reads them. That's how the tests run without AWS.

## Files

| File | What it does |
|---|---|
| `agent_run.py` | One request in a `handle_request` span; `normal`, `loop`, `wide`; `--turns`, `--tag` |
| `tracing.py`, `sigv4.py` | Exporter setup: X-Ray OTLP endpoint with SigV4, or a local file |
| `redact.py` | HMAC for tool arguments, deletes content, drops `gen_ai.*` events |
| `detect.py` | Logs Insights query over `aws/spans`, flags, `--publish` |
| `scripted_model.py` | The model that loops on purpose |
| `infra/template.yaml` | SNS topic, alarms, saved queries, optional metric filter |
| `scripts/` | Transaction Search on and off, cleanup |
| `queries/` | The Logs Insights queries as text, to paste |
| `tests/` | Offline tests, no AWS needed |

Pinned: `strands-agents[otel]` 1.70.0 and OpenTelemetry 1.46.2, see `uv.lock`.

## Sources

- [CloudWatch: OTLP endpoints](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch-OTLPEndpoint.html)
- [CloudWatch: enable Transaction Search](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Enable-TransactionSearch.html) and [searching spans with Logs Insights](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch-Transaction-Search-search-analyze-spans.html)
- [CloudWatch: what works on the aws/spans log group](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch-Transaction-Search-ingesting-span-log-groups.html)
- [Bedrock: Nova Lite model card and inference profiles](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-nova-lite.html), [model access](https://docs.aws.amazon.com/bedrock/latest/userguide/model-access.html)
- [Strands: traces](https://strandsagents.com/latest/documentation/docs/user-guide/observability-evaluation/traces/), [lifecycle controls and limits](https://strandsagents.com/docs/user-guide/sdk/agents/lifecycle-controls/)
- [CloudWatch pricing](https://aws.amazon.com/cloudwatch/pricing/)
