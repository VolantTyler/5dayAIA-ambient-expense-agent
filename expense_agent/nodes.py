# expense_agent/nodes.py
# Pure-Python function nodes — no LLM calls here.
# Each function is auto-wrapped by the Workflow engine as a FunctionNode.

from __future__ import annotations

import base64
import json
import logging

from google.adk.agents.context import Context
from google.adk.events.event import Event
from google.adk.events.request_input import RequestInput
from google.adk.workflow import node
from google.genai import types

from .config import APPROVAL_THRESHOLD
from .models import ApprovalResult, ExpenseData

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Node 1 — parse_expense
# ---------------------------------------------------------------------------
def parse_expense(node_input: types.Content) -> ExpenseData:
    """Decode the Pub/Sub envelope and return a validated ExpenseData.

    Accepts two envelope shapes:

    Real Pub/Sub (base64-encoded payload under "data"):
        {"data": "<base64-string>", "messageId": "...", ...}

    Local testing (plain JSON under "data", or the expense fields directly):
        {"data": {"amount": 150.0, "submitter": "Alice", ...}}
        {"amount": 150.0, "submitter": "Alice", ...}   # bare dict also accepted
    """
    # Extract the raw text carried by the Content message from START
    raw_text = "".join(
        part.text
        for part in node_input.parts
        if hasattr(part, "text") and part.text
    )

    envelope: dict = json.loads(raw_text)
    data = envelope.get("data", envelope)  # fall back to bare dict if no "data" key

    if isinstance(data, str):
        # Real Pub/Sub: "data" is a base64-encoded JSON string
        decoded = base64.b64decode(data + "==").decode("utf-8")  # pad to be safe
        expense_dict: dict = json.loads(decoded)
    else:
        # Local testing: "data" is already a plain dict
        expense_dict = data

    expense = ExpenseData(**expense_dict)
    logger.info(
        "Parsed expense: submitter=%s amount=%.2f category=%s",
        expense.submitter,
        expense.amount,
        expense.category,
    )
    return expense


# ---------------------------------------------------------------------------
# Node 2 — route_expense
# ---------------------------------------------------------------------------
def route_expense(ctx: Context, node_input: ExpenseData) -> Event:
    """Apply the dollar-threshold rule entirely in Python — zero LLM involvement.

    Routes:
      "auto_approve" → amount < APPROVAL_THRESHOLD
      "review"       → amount >= APPROVAL_THRESHOLD

    Also persists the expense snapshot in workflow state so later nodes
    (request_human_decision, record_outcome) can access it without having
    to thread it manually through every intermediate output.
    """
    expense_dict = node_input.model_dump()

    if node_input.amount < APPROVAL_THRESHOLD:
        logger.info(
            "Amount %.2f < %.2f threshold — routing to auto_approve",
            node_input.amount,
            APPROVAL_THRESHOLD,
        )
        return Event(
            output=expense_dict,        # ExpenseData dict → auto_approve node
            route="auto_approve",
            state={"expense": expense_dict},
        )

    # Format the expense as a readable block so the LlmAgent gets clean context
    expense_text = (
        f"Expense Report:\n"
        f"  Submitter : {node_input.submitter}\n"
        f"  Amount    : ${node_input.amount:.2f}\n"
        f"  Category  : {node_input.category}\n"
        f"  Description: {node_input.description}\n"
        f"  Date      : {node_input.date}"
    )
    logger.info(
        "Amount %.2f >= %.2f threshold — routing to LLM review",
        node_input.amount,
        APPROVAL_THRESHOLD,
    )
    return Event(
        output=expense_text,            # formatted string → llm_risk_review LlmAgent
        route="review",
        state={"expense": expense_dict},
    )


# ---------------------------------------------------------------------------
# Node 3a — auto_approve  (terminal node on the fast path)
# ---------------------------------------------------------------------------
def auto_approve(ctx: Context, node_input: dict) -> ApprovalResult:
    """Instantly approve low-value expenses. No LLM, no human gate."""
    expense = ExpenseData(**node_input)
    result = ApprovalResult(
        expense=node_input,
        approved=True,
        method="auto",
        reason=(
            f"Amount ${expense.amount:.2f} is below the "
            f"${APPROVAL_THRESHOLD:.0f} auto-approval threshold."
        ),
    )
    logger.info("AUTO-APPROVED: %s $%.2f", expense.submitter, expense.amount)

    # Emit a content event so the result is visible in the ADK web UI / playground
    yield Event(
        content=types.Content(
            role="model",
            parts=[types.Part.from_text(
                text=(
                    f"✅ Auto-approved\n"
                    f"Submitter: {expense.submitter} | "
                    f"Amount: ${expense.amount:.2f} | "
                    f"Category: {expense.category}\n"
                    f"{result.reason}"
                )
            )],
        )
    )
    yield Event(output=result.model_dump())


# ---------------------------------------------------------------------------
# Node 3b — request_human_decision  (HITL gate on the review path)
# ---------------------------------------------------------------------------
@node(rerun_on_resume=True)
async def request_human_decision(ctx: Context, node_input: dict) -> None:
    """Pause the workflow and ask a human to approve or reject.

    node_input is either:
      - A RiskReview dict from llm_risk_review (normal review path), or
      - A synthetic dict with _security_event=True from security_checkpoint
        (injection path — LLM was bypassed).

    On first execution surfaces a decision prompt, then yields RequestInput.
    On resume (rerun_on_resume=True) interprets the human's reply and emits
    the final decision dict for record_outcome.
    """
    if "human_decision" not in ctx.resume_inputs:
        # ---- First pass: surface the decision prompt ----
        expense: dict = ctx.state.get("expense", {})
        flags = node_input.get("flags", [])
        flags_text = "\n    • ".join(flags) if flags else "none"
        is_security_event: bool = node_input.get("_security_event", False)

        # Header and footer differ for security incidents vs normal review
        if is_security_event:
            header = "⚠️  SECURITY ALERT — PROMPT INJECTION DETECTED"
            footer = (
                "\n⚠️  This expense bypassed AI review due to a security flag.\n"
                "    Do NOT approve without independent verification of the receipt.\n\n"
                "Reply with:  approve [reason]\n"
                "         or: reject  [reason]"
            )
        else:
            header = "─── EXPENSE APPROVAL REQUIRED ───"
            footer = (
                "\nReply with:  approve [optional reason]\n"
                "         or: reject  [optional reason]"
            )

        # Surface any PII redaction notice so the reviewer knows the description
        # may differ from the original submission.
        redacted = ctx.state.get("redacted_fields", [])
        redaction_note = (
            f"\n⚠️  PII redacted from description: {', '.join(redacted)}"
            if redacted else ""
        )

        message = (
            f"{header}\n"
            f"  Submitter  : {expense.get('submitter')}\n"
            f"  Amount     : ${expense.get('amount')}\n"
            f"  Category   : {expense.get('category')}\n"
            f"  Description: {expense.get('description')}\n"
            f"  Date       : {expense.get('date')}"
            f"{redaction_note}\n\n"
            f"Risk Level : {node_input.get('risk_level')}\n"
            f"Risk Flags :\n    • {flags_text}\n"
            f"Assessment : {node_input.get('summary')}"
            f"{footer}"
        )
        yield RequestInput(interrupt_id="human_decision", message=message)
        return  # workflow pauses here; resumes when the human replies

    # ---- Second pass (after resume): interpret the decision ----
    decision_text: str = ctx.resume_inputs["human_decision"]
    approved = decision_text.strip().lower().startswith("approve")
    expense: dict = ctx.state.get("expense", {})

    logger.info(
        "Human decision for %s $%.2f: %s",
        expense.get("submitter"),
        expense.get("amount", 0),
        "APPROVED" if approved else "REJECTED",
    )

    yield Event(
        output={
            "expense": expense,
            "risk_review": node_input,
            "approved": approved,
            "method": "human",
            "reason": decision_text,
        },
        state={"approved": approved, "decision": decision_text},
    )


# ---------------------------------------------------------------------------
# Node 4 — record_outcome  (terminal node on the review path)
# ---------------------------------------------------------------------------
def record_outcome(ctx: Context, node_input: dict) -> ApprovalResult:
    """Persist the final human decision and emit a UI-visible summary.

    Reads security metadata (redacted_fields, security_event, injection_matches)
    from workflow state written by security_checkpoint, and includes them in
    the final ApprovalResult so every audit record is self-contained.
    """
    approved = node_input.get("approved", False)
    expense = node_input.get("expense", {})
    status = "APPROVED" if approved else "REJECTED"

    result = ApprovalResult(
        expense=expense,
        approved=approved,
        method=node_input.get("method", "human"),
        reason=node_input.get("reason", ""),
        risk_review=node_input.get("risk_review"),
        # Pull security audit fields from state — written there by security_checkpoint
        redacted_fields=ctx.state.get("redacted_fields", []),
        security_event=ctx.state.get("security_event", False),
        injection_matches=ctx.state.get("injection_matches", []),
    )

    logger.info(
        "OUTCOME %s: %s $%.2f — %s",
        status,
        expense.get("submitter"),
        expense.get("amount", 0),
        result.reason,
    )

    icon = "✅" if approved else "❌"
    sec_note = " [SECURITY EVENT]" if result.security_event else ""
    pii_note = (
        f" [PII redacted: {', '.join(result.redacted_fields)}]"
        if result.redacted_fields else ""
    )
    yield Event(
        content=types.Content(
            role="model",
            parts=[types.Part.from_text(
                text=(
                    f"{icon} Human decision: {status}{sec_note}{pii_note}\n"
                    f"Submitter: {expense.get('submitter')} | "
                    f"Amount: ${expense.get('amount')} | "
                    f"Category: {expense.get('category')}\n"
                    f"Reason: {result.reason}"
                )
            )],
        )
    )
    yield Event(output=result.model_dump())
