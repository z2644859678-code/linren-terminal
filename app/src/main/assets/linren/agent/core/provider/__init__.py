# OpenAI-compatible upstream provider (Chat Completions + tools).
from .openai_compat import UpstreamError, stream_chat, accumulate_tool_call

__all__ = ["UpstreamError", "stream_chat", "accumulate_tool_call"]
