"""HTTP for the chat: send a message (streamed reply), read the conversation, start a new one."""
import asyncio
import json
import logging
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .. import auth, config, db
from ..api import SSE_HEADERS, sse
from . import agent

router = APIRouter(prefix="/api/chat")
log = logging.getLogger("genie")
User = Annotated[dict, Depends(auth.current_user)]
_busy: set = set()                              # users with a reply in progress


class MessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    brain: Literal["auto", "llm", "planner"] = "auto"


def _load(user_id) -> dict:
    return db.one("INSERT INTO chat_sessions (user_id) VALUES (%s) ON CONFLICT (user_id) "
                  "DO UPDATE SET updated_at = now() RETURNING messages, state", (user_id,))


def _save(user_id, messages: list, state: dict) -> None:
    with db.tx() as conn:
        conn.execute("UPDATE chat_sessions SET messages = %s, state = %s, updated_at = now() WHERE user_id = %s",
                     (json.dumps(messages[-60:]), json.dumps(state), user_id))


@router.get("")
def conversation(user: User):
    return {"messages": _load(user["id"])["messages"], "llm": bool(config.LLM_PROVIDERS)}


@router.delete("")
def new_conversation(user: User):
    _save(user["id"], [], {})
    return {"ok": True}


@router.post("")
async def send(body: MessageIn, request: Request, user: User):
    """Reply as server-sent events: tool, text, cart, preview, order, chips, notice, then done."""
    auth.rate_limit(f"chat:{user['id']}", limit=30)
    if user["id"] in _busy:
        return StreamingResponse(iter([sse("error", {"message": "Genie is still answering your last message."})]),
                                 media_type="text/event-stream", headers=SSE_HEADERS)
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event: str, data) -> None:
        await queue.put(sse(event, data))

    async def work() -> None:
        started = time.perf_counter()
        try:
            session = await run_in_threadpool(_load, user["id"])
            messages, state = session["messages"], session["state"]
            turn = await agent.run_turn(user, auth.request_token(request), body.message, state,
                                        list(messages), emit, body.brain)
            messages += [{"role": "user", "content": body.message}, {"role": "assistant", "content": turn.text}]
            await run_in_threadpool(_save, user["id"], messages, state)
            await emit("done", {"brain": turn.brain, "tool_calls": turn.calls, "tokens_in": turn.tokens_in,
                                "tokens_out": turn.tokens_out, "ms": round((time.perf_counter() - started) * 1000)})
        except Exception:                       # the stream must always end with something the user can read
            log.exception("chat turn failed")
            await emit("error", {"message": "Something went wrong and nothing was ordered. Please try again."})
        finally:
            _busy.discard(user["id"])
            await queue.put(None)

    _busy.add(user["id"])
    # The task runs on its own: if the browser disconnects mid-reply, the turn still finishes and is saved.
    task = asyncio.create_task(work())

    async def stream():
        while (item := await queue.get()) is not None:
            yield item
        await task

    return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)
