"""Decision journal for an AI trading agent.

Public API:
    Journal          SQLite record store
    JournalError     refused operation with a stable code
    TOOLS            JSON schemas for agent function calling
    call_tool        dispatch a tool call and return a JSON-ready dict
"""

from .core import Journal, JournalError
from .tools import TOOLS, call_tool

__all__ = ["Journal", "JournalError", "TOOLS", "call_tool"]
__version__ = "1.0.0"
