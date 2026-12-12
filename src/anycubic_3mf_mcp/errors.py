"""The error whose message reaches the client. The SDK hides the text of any other exception."""

from mcp.server.mcpserver.exceptions import ToolError

__all__ = ["ToolError"]
