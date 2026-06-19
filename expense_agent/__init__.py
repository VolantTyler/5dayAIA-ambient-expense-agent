# expense_agent/__init__.py
# The agents-cli manifest (and ADK runner) discover the app via this export.

from .agent import app, root_agent

__all__ = ["app", "root_agent"]
