"""Genie's connection to the Twiggy MCP server: the same endpoint, token and tools any other assistant uses."""
import json

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from .. import config


class ToolFailed(Exception):
    """A business rule said no. `code` is stable; `message` can be shown to the user."""

    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details or {}


class McpTools:
    def __init__(self, token: str):
        self._http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30)
        self._client = Client(streamable_http_client(config.INTERNAL_MCP_URL, http_client=self._http))

    async def __aenter__(self):
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *error):
        await self._client.__aexit__(*error)
        await self._http.aclose()

    async def list(self):
        return (await self._client.list_tools()).tools

    async def call(self, name: str, arguments: dict) -> dict:
        result = await self._client.call_tool(name, arguments)
        if not result.is_error:
            return result.structured_content
        text = result.content[0].text if result.content else "The tool failed."
        try:
            error = json.loads(text)
        except ValueError:                          # argument validation errors are plain text
            raise ToolFailed("TOOL_ERROR", text) from None
        raise ToolFailed(error["error"], error["message"], error)
