"""Agent interface shared by JALNIVA agents (M14 Site Selection, M16 Environmental Risk).

An agent is a set of named, typed tools over project data. Each call returns data plus
citations (the stored result or record ids it relied on). Tool schemas are JSON-schema
shaped so a planner — a LangGraph graph or an LLM with function calling — can drive the
agent later. No language model is configured: the agent runs only the tool requested,
deterministically, and never approves designs, clearances or land use.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.core.exceptions import ForbiddenError, ValidationAppError
from app.core.permissions import Permission, has_permission


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON schema for arguments
    fn: Callable[..., dict[str, Any]]
    # M34: the project permission a caller needs, and whether the tool changes records
    permission: Permission = Permission.PROJECT_READ
    writes: bool = False


@dataclass
class AgentContext:
    db: Session
    project_id: Any
    user_id: Any
    settings: Any
    # M34: the caller's project role (tool permissions are checked when set) and the
    # request's ProjectContext for tools that reuse endpoint logic.
    role: Any = None
    project_ctx: Any = None


@dataclass
class Agent:
    name: str
    purpose: str
    tools: dict[str, Tool] = field(default_factory=dict)
    guardrails: list[str] = field(default_factory=list)

    def tool(self, name: str, description: str, parameters: dict[str, Any],
             permission: Permission = Permission.PROJECT_READ, writes: bool = False):
        def deco(fn):
            self.tools[name] = Tool(name, description, parameters, fn, permission, writes)
            return fn
        return deco

    def describe(self) -> dict[str, Any]:
        return {"agent": self.name, "purpose": self.purpose, "guardrails": self.guardrails,
                "planner": "none configured — call a tool explicitly",
                "tools": [{"name": t.name, "description": t.description,
                           "parameters": t.parameters, "permission": t.permission.value,
                           "writes": t.writes} for t in self.tools.values()]}

    def call(self, ctx: AgentContext, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        t = self.tools.get(tool)
        if t is None:
            raise ValidationAppError(f"Unknown tool '{tool}'", details={"tools": list(self.tools)})
        required = t.parameters.get("required", [])
        missing = [r for r in required if r not in arguments]
        if missing:
            raise ValidationAppError(f"Missing arguments {missing}")
        extra = sorted(set(arguments) - set(t.parameters.get("properties", {})))
        if extra:
            raise ValidationAppError(f"Unexpected arguments {extra}")
        if ctx.role is not None and not has_permission(ctx.role, t.permission):
            raise ForbiddenError(f"Tool '{self.name}.{tool}' needs {t.permission.value}")
        out = t.fn(ctx, **arguments)
        return {"agent": self.name, "tool": tool, "guardrails": self.guardrails, **out}
