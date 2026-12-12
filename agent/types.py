from typing import Any

from pydantic_ai import Agent, ModelRequest, ModelResponse

from backend.plugin.ai_buddy.dataclasses import ChatAgentDeps

type ChatModelMessage = ModelRequest | ModelResponse
type ChatAgent = Agent[ChatAgentDeps, Any]
