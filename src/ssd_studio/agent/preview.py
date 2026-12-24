"""Dev Studio preview requests travel only on the calling chat's tool result stream."""

import json
from typing import ClassVar

from agent_core import Tool, ToolContext, ToolError
from pydantic import BaseModel, ConfigDict, Field

from ssd_studio.agent.scope import WorkspaceScope
from ssd_studio.errors import InvalidRequestError
from ssd_studio.services.preview import validate_preview_url


class PreviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=8192)


class PreviewOpenTool(Tool[PreviewInput]):
    name = "preview_open"
    description = (
        "Suggest a development or deployment URL for the user to open in a new Edge "
        "window on Windows. Use HTTP(S) without credentials or secrets. This does not "
        "launch a browser, inspect the page or confirm it loaded."
    )
    input_model = PreviewInput
    capabilities: ClassVar[frozenset[str]] = frozenset({"studio.preview.open"})

    def __init__(self, scope: WorkspaceScope) -> None:
        self._scope = scope

    async def run(self, args: PreviewInput, ctx: ToolContext) -> str:
        if not self._scope.dev:
            raise ToolError("Preview requests are available only in Dev Studio.")
        try:
            url = validate_preview_url(args.url)
        except InvalidRequestError:
            raise ToolError("Expected an HTTP(S) URL without credentials.") from None
        # Opening the suggested address requires a separate explicit action in the UI.
        return json.dumps({"url": url, "status": "requested"})
