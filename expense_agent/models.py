# expense_agent/models.py
# Pydantic schemas shared by every node in the graph.
# Typed I/O prevents silent dict-shape bugs when data flows between nodes.

from __future__ import annotations

from typing import Optional
from pydantic import BaseModel, Field


class ExpenseData(BaseModel):
    """Parsed, validated expense extracted from the incoming Pub/Sub envelope."""

    amount: float = Field(..., description="Expense amount in USD.")
    submitter: str = Field(..., description="Name of the person who submitted the expense.")
    category: str = Field(..., description="Expense category, e.g. 'Travel', 'Software'.")
    description: str = Field(..., description="Free-text description of the expense.")
    date: str = Field(..., description="ISO-8601 date string, e.g. '2024-03-15'.")


class RiskReview(BaseModel):
    """Structured output produced by the LlmAgent risk-review node."""

    risk_level: str = Field(
        ...,
        description="Overall risk rating: LOW, MEDIUM, or HIGH.",
    )
    flags: list[str] = Field(
        default_factory=list,
        description="Specific risk signals identified (empty list if none).",
    )
    summary: str = Field(
        ...,
        description="One-paragraph narrative explaining the risk assessment.",
    )


class ApprovalResult(BaseModel):
    """Final record written by auto_approve or record_outcome."""

    expense: dict = Field(..., description="Snapshot of the original ExpenseData.")
    approved: bool = Field(..., description="True = approved, False = rejected.")
    method: str = Field(..., description="'auto' for rule-based, 'human' for manual review.")
    reason: str = Field(..., description="Human-readable explanation of the decision.")
    risk_review: Optional[dict] = Field(
        default=None,
        description="RiskReview snapshot; None for auto-approved expenses.",
    )
    # Security audit fields — populated by security_checkpoint via workflow state
    redacted_fields: list[str] = Field(
        default_factory=list,
        description="PII categories scrubbed from the description, e.g. ['SSN', 'credit-card'].",
    )
    security_event: bool = Field(
        default=False,
        description="True if a prompt-injection attempt was detected.",
    )
    injection_matches: list[str] = Field(
        default_factory=list,
        description="Rule labels that triggered if security_event is True.",
    )

