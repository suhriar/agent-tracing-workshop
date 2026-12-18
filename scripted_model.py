"""Deterministic scripted Model implementation for offline Strands tests."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, AsyncIterable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from strands.models.model import Model
from strands.types.content import Messages, SystemContentBlock
from strands.types.streaming import StreamEvent
from strands.types.tools import ToolChoice, ToolSpec

T = TypeVar("T")


@dataclass(frozen=True)
class ToolCallSpec:
    name: str
    input_data: dict[str, Any]
    tool_use_id: str | None = None


@dataclass(frozen=True)
class ScriptedTurn:
    tool_calls: list[ToolCallSpec] = field(default_factory=list)
    text: str | None = None


class ScriptedModel(Model):
    """Yields pre-scripted assistant turns as Bedrock-shaped StreamEvents."""

    def __init__(self, turns: list[ScriptedTurn]) -> None:
        self._turns = list(turns)
        self._config: dict[str, Any] = {"model_id": "scripted-local-model"}
        self._turn_counter = 0

    def update_config(self, **model_config: Any) -> None:
        self._config.update(model_config)

    def get_config(self) -> dict[str, Any]:
        return dict(self._config)

    @property
    def config(self) -> dict[str, Any]:
        # Strands reads model.config["model_id"] for gen_ai.request.model on the chat span.
        return self.get_config()

    async def structured_output(
        self,
        output_model: type[T],
        prompt: Messages,
        system_prompt: str | None = None,
        **kwargs: Any,
    ) -> AsyncGenerator[dict[str, T | Any], None]:
        raise NotImplementedError("ScriptedModel does not implement structured_output")
        yield {}

    async def stream(
        self,
        messages: Messages,
        tool_specs: list[ToolSpec] | None = None,
        system_prompt: str | None = None,
        *,
        tool_choice: ToolChoice | None = None,
        system_prompt_content: list[SystemContentBlock] | None = None,
        **kwargs: Any,
    ) -> AsyncIterable[StreamEvent]:
        self._turn_counter += 1
        turn = (
            self._turns.pop(0)
            if self._turns
            else ScriptedTurn(text="Finished processing request.")
        )

        yield {"messageStart": {"role": "assistant"}}

        block_idx = 0
        if turn.text:
            yield {"contentBlockStart": {"contentBlockIndex": block_idx, "start": {}}}
            yield {
                "contentBlockDelta": {
                    "contentBlockIndex": block_idx,
                    "delta": {"text": turn.text},
                }
            }
            yield {"contentBlockStop": {"contentBlockIndex": block_idx}}
            block_idx += 1

        for call_idx, call in enumerate(turn.tool_calls, start=1):
            tool_use_id = call.tool_use_id or f"call-{self._turn_counter}-{call_idx}"
            yield {
                "contentBlockStart": {
                    "contentBlockIndex": block_idx,
                    "start": {
                        "toolUse": {
                            "toolUseId": tool_use_id,
                            "name": call.name,
                        }
                    },
                }
            }
            yield {
                "contentBlockDelta": {
                    "contentBlockIndex": block_idx,
                    "delta": {"toolUse": {"input": json.dumps(call.input_data)}},
                }
            }
            yield {"contentBlockStop": {"contentBlockIndex": block_idx}}
            block_idx += 1

        stop_reason = "tool_use" if turn.tool_calls else "end_turn"
        yield {"messageStop": {"stopReason": stop_reason}}
        yield {
            "metadata": {
                "usage": {"inputTokens": 10, "outputTokens": 10, "totalTokens": 20},
                "metrics": {"latencyMs": 1},
            }
        }
