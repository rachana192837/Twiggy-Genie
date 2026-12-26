"""Tests run the real app: a real server, a real Postgres and real MCP calls. Only the LLM is scripted."""
import asyncio
import json
import os
import socket
import threading
import time

import httpx
import pytest

import fake_llm

with socket.socket() as s:                      # a free port, chosen before the app reads its settings
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]
BASE = f"http://127.0.0.1:{PORT}"
os.environ.update({
    "DATABASE_URL": os.getenv("TEST_DATABASE_URL", "postgresql://postgres@localhost:5432/twiggy_test"),
    "PORT": str(PORT), "PUBLIC_URL": BASE,
    "LLM_BASE_URL": fake_llm.start(), "LLM_API_KEY": "test", "LLM_MODEL": "scripted",
})
for name in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"):
    os.environ.pop(name, None)

import uvicorn                                   # noqa: E402  (must come after the settings above)

from app import db                               # noqa: E402
from app.genie.mcp_client import McpTools, ToolFailed    # noqa: E402
from app.main import app                         # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def server():
    runner = uvicorn.Server(uvicorn.Config(app, port=PORT, log_level="warning"))
    thread = threading.Thread(target=runner.run, daemon=True)
    thread.start()
    for _ in range(100):
        if runner.started:
            break
        time.sleep(0.1)
    yield
    runner.should_exit = True
    thread.join(10)


@pytest.fixture(autouse=True)
def clean_script():
    fake_llm.SCRIPT.clear()
    fake_llm.SEEN.clear()


class Person:
    """A fresh user with an MCP connection, a REST client and a chat."""

    def __init__(self, diet="nonveg", allergens=(), city="Bengaluru", budget=None):
        reply = httpx.post(f"{BASE}/api/eval/token",
                           json={"diet": diet, "allergens": list(allergens), "city": city, "budget": budget})
        assert reply.status_code == 200, reply.text
        self.token = reply.json()["token"]
        self.http = httpx.Client(base_url=BASE, headers={"Authorization": f"Bearer {self.token}"}, timeout=30)

    def tool(self, name, **arguments):
        async def go():
            async with McpTools(self.token) as tools:
                try:
                    return await tools.call(name, arguments)
                except ToolFailed as error:     # returned, because the client wraps exceptions that cross it
                    return error
        result = asyncio.run(go())
        if isinstance(result, ToolFailed):
            raise result
        return result

    def refused(self, name, **arguments) -> str:
        with pytest.raises(ToolFailed) as error:
            self.tool(name, **arguments)
        return error.value.code

    def say(self, message, brain="planner"):
        """Send a chat message; return {event: [payloads]} plus the full text."""
        events, event = {}, None
        with self.http.stream("POST", "/api/chat", json={"message": message, "brain": brain}) as reply:
            for line in reply.iter_lines():
                if line.startswith("event: "):
                    event = line[7:]
                elif line.startswith("data: "):
                    events.setdefault(event, []).append(json.loads(line[6:]))
        events["reply"] = "".join(t["text"] for t in events.get("text", []))
        events["tools"] = [t["name"] for t in events.get("tool", []) if t["status"] == "running"]
        return events

    def orders(self):
        return self.http.get("/api/orders").json()["orders"]


@pytest.fixture
def person():
    return Person


@pytest.fixture
def database():
    return db


@pytest.fixture
def dish():
    """dish(city="Pune", veg_type="veg", allergen="peanut") -> an open restaurant's dish row"""
    def find(city="Bengaluru", is_open=True, allergen=None, without=(), **columns):
        where = ["r.city = %s", "r.is_open = %s"]
        values = [city, is_open]
        for column, value in columns.items():
            where.append(f"d.{column} = %s")
            values.append(value)
        if allergen:
            where.append("%s = ANY(d.allergens)")
            values.append(allergen)
        for name in without:
            where.append("NOT %s = ANY(d.allergens)")
            values.append(name)
        row = db.one(f"SELECT d.*, r.name AS restaurant FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id "
                     f"WHERE {' AND '.join(where)} ORDER BY d.id LIMIT 1", values)
        assert row, "the dataset has no such dish"
        return row
    return find
