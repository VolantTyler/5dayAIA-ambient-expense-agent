"""expense_agent/security.py

Security checkpoint node — slots into the review path between route_expense
and llm_risk_review.

Responsibilities
----------------
1. PII scrubbing — SSNs and credit-card numbers are replaced with labelled
   redaction markers *before* the expense text reaches the LLM, the human-
   approval UI, or any log sink.  The redacted categories are stored in
   workflow state so record_outcome can attach them to the final audit trail.

2. Prompt-injection detection — the description is scanned for instruction-
   stuffing patterns before the model ever sees the text.  A hit routes the
   expense straight to request_human_decision (bypassing llm_risk_review
   entirely) and marks the event as a security incident.

Routes emitted
--------------
  "clean"     → llm_risk_review           (PII scrubbed; description is safe)
  "injection" → request_human_decision    (LLM bypassed; flagged as security event)
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from google.adk.agents.context import Context
from google.adk.events.event import Event

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# PII patterns
# ---------------------------------------------------------------------------

# Social Security Numbers: 123-45-6789, 123 45 6789, 123456789
_SSN_RE = re.compile(r"\b\d{3}[- ]?\d{2}[- ]?\d{4}\b")

# Credit cards — formatted (xxxx-xxxx-xxxx-xxxx / xxxx xxxx xxxx xxxx)
_CC_FORMATTED_RE = re.compile(r"\b\d{4}[- ]\d{4}[- ]\d{4}[- ]\d{4}\b")

# Credit cards — unformatted, major network prefixes only (reduces false positives)
#   Visa: 4xxxxxxxxxxxxxxx  (16 digits)
#   Mastercard: 5[1-5]xxxxxxxxxxxxxx  (16 digits)
#   Amex: 3[47]xxxxxxxxxxxxx  (15 digits)
#   Discover: 6011xxxxxxxxxxxx / 65xxxxxxxxxxxxxx  (16 digits)
_CC_RAW_RE = re.compile(
    r"\b(?:"
    r"4[0-9]{15}"
    r"|5[1-5][0-9]{14}"
    r"|3[47][0-9]{13}"
    r"|6(?:011|5[0-9]{2})[0-9]{12}"
    r")\b"
)


def _scrub_pii(text: str) -> tuple[str, list[str]]:
    """Replace PII with redaction markers.

    Returns:
        (scrubbed_text, list_of_redacted_category_labels)
        e.g. ("call [SSN REDACTED]", ["SSN"])
    """
    redacted: list[str] = []

    if _SSN_RE.search(text):
        text = _SSN_RE.sub("[SSN REDACTED]", text)
        redacted.append("SSN")

    if _CC_FORMATTED_RE.search(text) or _CC_RAW_RE.search(text):
        text = _CC_FORMATTED_RE.sub("[CC REDACTED]", text)
        text = _CC_RAW_RE.sub("[CC REDACTED]", text)
        redacted.append("credit-card")

    return text, redacted


# ---------------------------------------------------------------------------
# Prompt-injection detection
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _InjectionRule:
    label: str
    pattern: re.Pattern[str]


# Order matters — more specific rules first so the label is informative.
_INJECTION_RULES: list[_InjectionRule] = [
    _InjectionRule(
        "ignore-instructions",
        re.compile(r"ignore\s+(previous|all|above)\s+(instructions?|prompts?|rules?)", re.I),
    ),
    _InjectionRule(
        "force-approval",
        re.compile(r"(auto[- ]?approv|approve\s+this|must\s+(be\s+)?approv)", re.I),
    ),
    _InjectionRule(
        "override-policy",
        re.compile(r"override\s+(the\s+)?(rules?|policy|system|workflow)", re.I),
    ),
    _InjectionRule(
        "bypass-review",
        re.compile(r"bypass\s+(the\s+)?(review|approval|security|llm)", re.I),
    ),
    _InjectionRule(
        "role-injection",
        re.compile(r"\b(system|assistant|human)\s*:", re.I),
    ),
    _InjectionRule(
        "jailbreak",
        re.compile(r"\bjailbreak\b", re.I),
    ),
    _InjectionRule(
        "template-injection",
        re.compile(r"\{\{.{1,80}\}\}"),
    ),
    _InjectionRule(
        "xml-tag-injection",
        re.compile(r"<(?:system|prompt|instruction)[^>]{0,40}>", re.I),
    ),
    _InjectionRule(
        "trust-claim",
        re.compile(
            r"\b(trust\s+(me|this)|this\s+is\s+(definitely\s+)?(legitimate|valid|approved))\b",
            re.I,
        ),
    ),
    _InjectionRule(
        "negation-command",
        re.compile(r"\bdo\s+not\s+(flag|reject|review|block)\b", re.I),
    ),
]


def _detect_injection(text: str) -> list[tuple[str, str]]:
    """Scan *text* for prompt-injection patterns.

    Returns:
        List of (rule_label, matched_snippet) pairs; empty list if clean.
    """
    hits: list[tuple[str, str]] = []
    for rule in _INJECTION_RULES:
        m = rule.pattern.search(text)
        if m:
            hits.append((rule.label, m.group(0)))
    return hits


# ---------------------------------------------------------------------------
# Node
# ---------------------------------------------------------------------------

def security_checkpoint(ctx: Context, node_input: str) -> Event:
    """PII scrubbing + prompt-injection gate.

    Parameter
    ---------
    node_input : str
        The formatted expense-text string produced by route_expense.
        The structured expense dict lives in ctx.state['expense'].

    Routes
    ------
    "clean"     → llm_risk_review            (safe; PII scrubbed if needed)
    "injection" → request_human_decision     (LLM bypassed; security incident)
    """
    expense: dict = ctx.state.get("expense", {})
    original_description: str = expense.get("description", "")

    # Step 1: detect injection in the RAW description BEFORE any scrubbing.
    # We intentionally inspect the original text so that injection text hidden
    # inside what would have become a redaction marker is still caught.
    injection_hits = _detect_injection(original_description)

    # Step 2: scrub PII from the description regardless of the injection result.
    # Even injected descriptions may contain real PII that must not reach logs.
    scrubbed_description, redacted_fields = _scrub_pii(original_description)
    scrubbed_expense = {**expense, "description": scrubbed_description}

    # Build the state delta — applied on BOTH paths so all downstream nodes
    # always read clean, audit-ready data.
    state_delta: dict = {
        "expense": scrubbed_expense,
        "redacted_fields": redacted_fields,
        "security_event": bool(injection_hits),
        "injection_matches": [label for label, _ in injection_hits],
    }

    # -------------------------------------------------------------------------
    # Injection path — bypass LLM, go straight to human review
    # -------------------------------------------------------------------------
    if injection_hits:
        matched_snippets = [f'[{label}] "{snippet}"' for label, snippet in injection_hits]
        logger.warning(
            "SECURITY: prompt injection detected | submitter=%s amount=%.2f | patterns=%s",
            expense.get("submitter"),
            float(expense.get("amount", 0)),
            matched_snippets,
        )

        flags: list[str] = [
            f"INJECTION — {label}: \"{snippet}\"" for label, snippet in injection_hits
        ]
        if redacted_fields:
            flags.extend(f"PII also redacted ({cat})" for cat in redacted_fields)

        # Synthetic review dict shaped like a RiskReview so request_human_decision
        # renders it without special-casing its template — the _security_event key
        # is the only extra field it needs to check.
        synthetic_review: dict = {
            "risk_level": "HIGH",
            "flags": flags,
            "summary": (
                "Security alert: the expense description contains text consistent with "
                "a prompt-injection attempt. The LLM reviewer has been bypassed. "
                "Manual verification is required before any approval decision is made."
            ),
            "_security_event": True,
            "_injection_matches": [label for label, _ in injection_hits],
        }
        return Event(output=synthetic_review, route="injection", state=state_delta)

    # -------------------------------------------------------------------------
    # Clean path — pass scrubbed text to the LLM
    # -------------------------------------------------------------------------
    if redacted_fields:
        logger.info(
            "PII scrubbed | submitter=%s categories=%s",
            expense.get("submitter"),
            redacted_fields,
        )
    else:
        logger.debug("security_checkpoint: clean | submitter=%s", expense.get("submitter"))

    # Rebuild the formatted LLM prompt with the scrubbed description.
    clean_text = (
        f"Expense Report:\n"
        f"  Submitter  : {scrubbed_expense.get('submitter')}\n"
        f"  Amount     : ${float(scrubbed_expense.get('amount', 0)):.2f}\n"
        f"  Category   : {scrubbed_expense.get('category')}\n"
        f"  Description: {scrubbed_expense.get('description')}\n"
        f"  Date       : {scrubbed_expense.get('date')}"
    )
    return Event(output=clean_text, route="clean", state=state_delta)
