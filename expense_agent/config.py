# expense_agent/config.py
# All tuneable knobs live here; logic nodes import from this module only.

# Dollar amount at or above which an expense requires LLM review + human sign-off.
APPROVAL_THRESHOLD: float = 100.0

# Gemini model used exclusively for the risk-review LlmAgent node.
MODEL_NAME: str = "gemini-1.5-flash"

# use default Gemini project with billing
PROJECT_ID: str = "gen-lang-client-0401312416"