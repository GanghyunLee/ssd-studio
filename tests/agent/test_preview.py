import json
from dataclasses import replace
from typing import Any

import pytest
from agent_core import ToolContext, ToolError

from ssd_studio.agent.preview import PreviewInput, PreviewOpenTool


@pytest.mark.parametrize(
    "url", ["http://localhost:5174/projects?tab=files#L2", "https://intranet.example.test:4210/"]
)
async def test_preview_is_a_dev_only_request(world: Any, tool_ctx: ToolContext, url: str) -> None:
    args = PreviewInput(url=url)
    with pytest.raises(ToolError):
        await PreviewOpenTool(world.scope).run(args, tool_ctx)
    tool = PreviewOpenTool(replace(world.scope, dev=True))
    assert json.loads(await tool.run(args, tool_ctx)) == {"url": args.url, "status": "requested"}


@pytest.mark.parametrize(
    "url",
    [
        "https://bad host",
        "http://localhost:5173@evil.example/",
        "http://user@127.0.0.1",
        "http://127.0.0.1:65536",
        "file:///tmp/index.html",
        "http://localhost/\n",
    ],
)
async def test_preview_rejects_invalid_url(world: Any, tool_ctx: ToolContext, url: str) -> None:
    tool = PreviewOpenTool(replace(world.scope, dev=True))
    with pytest.raises(ToolError):
        await tool.run(PreviewInput(url=url), tool_ctx)
