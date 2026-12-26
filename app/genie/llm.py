"""A small streaming client for any OpenAI-compatible chat API, with provider fallback."""
import json
import logging
from dataclasses import dataclass, field

import httpx

from .. import config

log = logging.getLogger("genie.llm")


class LLMUnavailable(Exception):
    """No provider answered. The caller falls back to the built-in planner."""


@dataclass
class Reply:
    text: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    model: str = ""


async def chat(messages: list[dict], tools: list[dict], on_text) -> Reply:
    """Try each configured provider in turn. A provider that already streamed text is not retried."""
    problems = []
    for provider in config.LLM_PROVIDERS:
        streamed = False

        async def forward(piece: str):
            nonlocal streamed
            streamed = True
            await on_text(piece)

        try:
            return await _stream(provider, messages, tools, forward)
        except (httpx.HTTPError, ValueError, KeyError) as error:
            problems.append(f"{provider['name']}: {error!r}"[:300])
            if streamed:
                break
    log.warning("LLM unavailable: %s", "; ".join(problems) or "no API key set")
    raise LLMUnavailable("; ".join(problems) or "no API key set")


async def _stream(provider: dict, messages: list[dict], tools: list[dict], on_text) -> Reply:
    body = {"model": provider["model"], "messages": messages, "stream": True,
            "stream_options": {"include_usage": True}, **provider.get("extra", {})}
    if tools:
        body["tools"] = tools
    reply = Reply(model=f"{provider['name']}/{provider['model']}")
    headers = {"Authorization": f"Bearer {provider['api_key']}"}
    async with httpx.AsyncClient(timeout=config.LLM_TIMEOUT_SECONDS) as http:
        async with http.stream("POST", provider["base_url"].rstrip("/") + "/chat/completions",
                               json=body, headers=headers) as response:
            if response.status_code >= 400:
                detail = (await response.aread()).decode(errors="replace")[:200]
                raise ValueError(f"HTTP {response.status_code} {detail}")
            async for line in response.aiter_lines():
                if not line.startswith("data:") or line.strip() == "data: [DONE]":
                    continue
                chunk = json.loads(line[5:])
                if chunk.get("error"):
                    raise ValueError(str(chunk["error"])[:200])
                if usage := chunk.get("usage"):
                    reply.tokens_in = usage.get("prompt_tokens") or 0
                    # total - prompt also counts hidden thinking tokens, which are billed as output
                    reply.tokens_out = max(usage.get("completion_tokens") or 0,
                                           (usage.get("total_tokens") or 0) - reply.tokens_in)
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        reply.text += delta["content"]
                        await on_text(delta["content"])
                    for part in delta.get("tool_calls") or []:
                        _merge_tool_call(reply.tool_calls, part)
    if not reply.text and not reply.tool_calls:
        raise ValueError("empty reply")
    return reply


def _merge_tool_call(calls: list[dict], part: dict) -> None:
    """Tool calls arrive in pieces. Same index and no new id: continue the last piece; otherwise start a call.

    Unknown keys are kept, because Gemini puts a signature in `extra_content` that must be sent back.
    """
    function = part.get("function") or {}
    index = part.get("index")
    found = next((c for c in calls if index is not None and c["_index"] == index), None)
    if found is None or (part.get("id") and found["id"] and part["id"] != found["id"]):
        extra = {k: v for k, v in part.items() if k not in ("index", "id", "type", "function")}
        found = {"_index": index if index is not None else len(calls), "id": part.get("id") or f"call_{len(calls)}",
                 "type": "function", "function": {"name": "", "arguments": ""}, **extra}
        calls.append(found)
    found["function"]["name"] += function.get("name") or ""
    found["function"]["arguments"] += function.get("arguments") or ""


def as_message(reply: Reply) -> dict:
    """The assistant message to append to the conversation, without our private _index key."""
    calls = [{k: v for k, v in call.items() if k != "_index"} for call in reply.tool_calls]
    return {"role": "assistant", "content": reply.text or None, **({"tool_calls": calls} if calls else {})}
