"""Run one order-agent request and send its trace to CloudWatch.

    uv run agent_run.py normal|loop|wide [--turns N] [--tag TEXT]

normal  uses Amazon Bedrock (AGENT_MODEL=script switches to the scripted model)
loop    always scripted: asks for order A-1 eight times, so the loop happens every run
wide    always scripted: seven lookups for seven different orders

Settings come from the environment (see workshop.env).
"""

import argparse
import json
import os

from opentelemetry import trace
from strands import Agent, tool
from strands.hooks import AfterToolCallEvent

from scripted_model import ScriptedModel, ScriptedTurn, ToolCallSpec
from tracing import setup_tracing

provider = setup_tracing()
tracer = trace.get_tracer("order-service")

PROMPT = "Where is order A-1? My email is budi@example.com"


@tool
def lookup_order(order_id: str) -> str:
    """Look up an order by id."""
    return json.dumps({"order_id": order_id, "status": "pending"})


def call(order_id: str) -> ScriptedTurn:
    return ScriptedTurn(tool_calls=[ToolCallSpec("lookup_order", {"order_id": order_id})])


SCRIPTS = {
    "normal": lambda: [call("A-1"), ScriptedTurn(text="Order A-1 is pending.")],
    "loop": lambda: [call("A-1") for _ in range(8)] + [ScriptedTurn(text="Still pending.")],
    "wide": lambda: [call(f"A-{i}") for i in range(7)] + [ScriptedTurn(text="Done.")],
}


def pick_model(scenario: str):
    if scenario != "normal" or os.getenv("AGENT_MODEL", "bedrock") == "script":
        return ScriptedModel(SCRIPTS[scenario]()), "script"

    from strands.models import BedrockModel

    model_id = os.getenv("BEDROCK_MODEL_ID", "apac.amazon.nova-lite-v1:0")
    region = os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "ap-southeast-1"
    return BedrockModel(model_id=model_id, region_name=region, temperature=0, max_tokens=512), model_id


def handle_request(scenario: str, turns: int | None, tag: str | None = None) -> None:
    model, model_name = pick_model(scenario)
    session = f"demo-{scenario}" + (f"-{tag}" if tag else "")
    agent = Agent(
        model=model,
        tools=[lookup_order],
        name="order-agent",
        system_prompt="You help customers with their orders. Use lookup_order to check an order.",
        callback_handler=None,
        trace_attributes={"session.id": session},
    )
    tool_calls = 0

    def count(event: AfterToolCallEvent) -> None:
        nonlocal tool_calls
        tool_calls += 1

    agent.hooks.add_callback(AfterToolCallEvent, count)
    limits = {"turns": turns} if turns else None

    with tracer.start_as_current_span("handle_request") as span:
        span.set_attribute("session.id", session)
        result = agent(PROMPT, limits=limits)
        # No dots in these two names on purpose: a metric filter can read them as
        # $.attributes.agent_tool_calls without guessing how CloudWatch nests dotted keys.
        span.set_attribute("agent_tool_calls", tool_calls)
        span.set_attribute("agent_stop_reason", str(result.stop_reason))
        trace_id = format(span.get_span_context().trace_id, "032x")

    print(f"{scenario}: session={session} model={model_name} stop_reason={result.stop_reason} tool_calls={tool_calls}")
    print(f"trace id: {trace_id}  (X-Ray format: 1-{trace_id[:8]}-{trace_id[8:]})")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("scenario", choices=SCRIPTS)
    p.add_argument("--turns", type=int, help="stop the agent loop after N turns")
    p.add_argument("--tag", help="added to session.id, so you can tell runs apart in CloudWatch")
    args = p.parse_args()
    handle_request(args.scenario, args.turns, args.tag)
    provider.force_flush()  # a short script exits before the batch is sent otherwise
    provider.shutdown()
