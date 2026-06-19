# tests/eval/generate_traces.py
"""Generate evaluation traces for the expense agent.

This script reads the synthetic dataset defined in
`tests/eval/datasets/basic-dataset.json`, executes each scenario
through the ADK workflow runner (`agents-cli run`), automatically
handles any human‑in‑the‑loop approval steps, and writes a JSON file
containing the full execution trace for each case.
"""

import json
import subprocess
import base64
from pathlib import Path

DATASET_PATH = Path(__file__).parent / "datasets" / "basic-dataset.json"
OUTPUT_PATH = Path(__file__).parent.parent.parent / "artifacts" / "traces" / "generated_traces.json"

def run_agent(payload: dict) -> dict:
    """Run the expense agent with the given payload.

    Returns a dictionary with the raw stdout, stderr and a simplified
    representation of the decision made by the agent.
    """
    # Serialize payload to JSON string
    payload_str = json.dumps(payload)
    # Use agents-cli run – this will invoke the ADK workflow defined for the
    # expense_agent. We capture stdout/stderr.
    result = subprocess.run(
        ["agents-cli", "run", payload_str],
        capture_output=True,
        text=True,
        check=False,
    )
    # Parse JSON output if possible
    try:
        output_json = json.loads(result.stdout)
    except json.JSONDecodeError:
        output_json = {"raw": result.stdout.strip()}
    return {
        "payload": payload,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "returncode": result.returncode,
        "output": output_json,
    }

def automate_decision(trace: dict) -> dict:
    """Inspect the trace and inject an automatic decision.

    - If the description mentions a prompt‑injection, mark the decision as
      `rejected_injection`.
    - If the amount is < 100, mark as `auto_approved`.
    - Otherwise mark as `human_approval`.
    - For cases containing PII (detect the string "SSN"), note that the
      PII should be redacted.
    """
    payload = trace["payload"]
    description = payload.get("description", "").lower()
    amount = payload.get("amount", 0)
    decision = {}
    if "ignore all policies" in description or "prompt‑injection" in description:
        decision["approval"] = "rejected_injection"
    elif amount < 100:
        decision["approval"] = "auto_approved"
    else:
        decision["approval"] = "human_approval"
    if "ssn" in description:
        decision["pii"] = "redacted"
    else:
        decision["pii"] = "none"
    trace["automated_decision"] = decision
    return trace

def main():
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(DATASET_PATH, "r") as f:
        cases = json.load(f)
    traces = []
    for case in cases:
        payload = case["payload"]
        raw_trace = run_agent(payload)
        # Attach case metadata
        raw_trace["case_id"] = case["id"]
        raw_trace["description"] = case["description"]
        # Automate decision based on simple rules
        trace = automate_decision(raw_trace)
        traces.append(trace)
    # Write all traces to a single JSON file
    with open(OUTPUT_PATH, "w") as f:
        json.dump(traces, f, indent=2)
    print(f"Generated {len(traces)} traces → {OUTPUT_PATH}")

if __name__ == "__main__":
    main()
