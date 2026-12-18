"""The names Claude Code gives a Smart Tool MCP tool: `mcp__smart-tool__<tool>` when the server is registered directly and
`mcp__mcp-gateway__smart-tool__<tool>` when the session reaches it through the mcp-gateway.

Every rule of the hook is written for the direct name; a payload that carries the gateway name is read as the direct one,
so the routing, the denials and their text are the same behind either."""

SERVER = "smart-tool"
GATEWAY = "mcp-gateway"
DIRECT_PREFIX = f"mcp__{SERVER}__"
GATEWAY_PREFIX = f"mcp__{GATEWAY}__{SERVER}__"


def canonical(tool_name):
    """The direct name of a Smart Tool tool called through the gateway; any other value is returned as it came."""
    if isinstance(tool_name, str) and tool_name.startswith(GATEWAY_PREFIX) and len(tool_name) > len(GATEWAY_PREFIX):
        return DIRECT_PREFIX + tool_name[len(GATEWAY_PREFIX):]
    return tool_name


def canonical_payload(payload):
    """A copy of a hook payload with the direct tool name, or the payload itself when it is not a dict or the name needs
    no change."""
    if not isinstance(payload, dict):
        return payload
    name = canonical(payload.get("tool_name"))
    return payload if name == payload.get("tool_name") else {**payload, "tool_name": name}


def display(tool, call=""):
    """`tool` named for a text that sends the model to it: the gateway name for the session that reaches Smart Tool
    through the gateway, otherwise the direct name (with `call`, its argument text, when given)."""
    return f"{GATEWAY_PREFIX}{tool} through the {GATEWAY}, otherwise {DIRECT_PREFIX}{tool}{call}"


def select_query(tool):
    """The ToolSearch query text that loads `tool`: the direct name, and the gateway name for the other session."""
    return f'"select:{DIRECT_PREFIX}{tool}", or "select:{GATEWAY_PREFIX}{tool}" through the {GATEWAY}'


def lists_smart_tool(entry):
    """Whether an agent tool-list entry or a permission rule reaches Smart Tool: the wildcard, the server, or one of its
    tools, in the direct form or through the gateway (the whole gateway server includes it)."""
    return entry == "*" or entry.startswith(f"mcp__{SERVER}") or entry in (f"mcp__{GATEWAY}", f"mcp__{GATEWAY}__*") \
        or entry == GATEWAY_PREFIX[:-2] or entry.startswith(GATEWAY_PREFIX)
