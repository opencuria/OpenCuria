"""Permission words and tool sets every engine's gate shares.

The native dispatcher, the Claude bridge and hooks and the Codex managed tool
invoker decide the same questions; their answers and refusals come from here
so a change reaches every engine at once.
"""

from __future__ import annotations

#: Answers to a permission prompt that approve the call.
APPROVAL_ANSWERS = frozenset({"once", "always", "allow", "approved", "yes"})

#: Claude Code native tools that change files; read-only explore agents never
#: run them.
EXPLORE_FILE_TOOLS = frozenset({"Write", "Edit", "NotebookEdit"})
#: Claude Code native tools that start a subagent (explore agents never
#: delegate).
DELEGATION_TOOLS = frozenset({"Task", "Agent"})
#: The registry tools behind those Claude tools, refused to explore agents.
EXPLORE_DENIED_REGISTRY_TOOLS = frozenset({"write", "edit", "task", "browser_login"})
#: Registry tools the Claude and Codex engines run through OpenCuria (besides
#: the ``process_`` and ``mcp_`` families), never their own duplicates.
EXTENSION_TOOLS = frozenset({"question", "todowrite", "browser_login"})
#: Registry tool families refused to explore agents (MCP, managed processes).
EXPLORE_DENIED_REGISTRY_PREFIXES = ("mcp_", "process_")

#: Refusal of a call whose Claude subagent identity is not mapped to a run.
UNMAPPED_SUBAGENT = "Unmapped Claude subagent identity"
