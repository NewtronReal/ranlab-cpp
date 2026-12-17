"""The agent hub: one Unix socket per node, speaking proto/agent.md."""

from .hub import AgentHub, AgentHubError, Session, default_agent_dir

__all__ = ["AgentHub", "AgentHubError", "Session", "default_agent_dir"]
