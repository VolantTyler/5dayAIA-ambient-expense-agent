# expense_agent/agent.py
# Wires all nodes together into the Workflow graph and exports root_agent + app.

from __future__ import annotations

from google.adk.agents import LlmAgent
from google.adk.apps import App
from google.adk.workflow import Workflow

from .config import MODEL_NAME
from .models import RiskReview
from .nodes import (
    auto_approve,
    parse_expense,
    record_outcome,
    request_human_decision,
    route_expense,
)
from .security import security_checkpoint

# ---------------------------------------------------------------------------
# LLM node — only node that calls a model; defined here so it sits next to
# the graph that uses it, keeping all wiring in one place.
# ---------------------------------------------------------------------------
llm_risk_review = LlmAgent(
    name="llm_risk_review",
    model=MODEL_NAME,
    instruction=(
        "You are a corporate expense-policy compliance specialist. "
        "Analyze the expense report provided and identify any risk factors "
        "that warrant closer scrutiny. Consider:\n"
        "  • Unusually high amounts relative to the stated category\n"
        "  • Vague or non-business descriptions\n"
        "  • Submissions on weekends or public holidays\n"
        "  • Categories that typically require receipts or pre-approval\n"
        "Return a structured risk assessment with a risk_level of LOW, MEDIUM, "
        "or HIGH, a list of specific flags (empty list if none), and a one-paragraph "
        "summary justifying the rating."
    ),
    output_schema=RiskReview,   # forces structured JSON output; downstream gets a dict
    output_key="risk_review",   # also writes the result into ctx.state["risk_review"]
)

# ---------------------------------------------------------------------------
# The graph
# ---------------------------------------------------------------------------
#
#   START
#     └─► parse_expense           ← decodes Pub/Sub envelope (base64 or plain JSON)
#           └─► route_expense     ← Python threshold check; NO model call
#                 ├─[auto_approve]──► auto_approve          ← terminal; fast path
#                 └─[review]──────► security_checkpoint   ← PII scrub + injection gate
#                                        ├─[clean]───► llm_risk_review      ← LlmAgent
#                                        └─[injection]─►┐           └─► request_human_decision ← HITL
#                                                       │                 └─► record_outcome  ← terminal
#                                                       └──────────────►┘ (LLM bypassed)
#
root_agent = Workflow(
    name="expense_approval",
    edges=[
        ("START",              parse_expense),
        (parse_expense,        route_expense),
        # Python threshold gate: fast path goes to auto_approve; review path enters security gate.
        (route_expense,        {"auto_approve": auto_approve, "review": security_checkpoint}),
        # Security gate: clean expenses reach the LLM; injections bypass it entirely.
        (security_checkpoint,  {"clean": llm_risk_review, "injection": request_human_decision}),
        (llm_risk_review,      request_human_decision),
        (request_human_decision, record_outcome),
    ],
)

app = App(
    name="expense_agent",
    root_agent=root_agent,
)
