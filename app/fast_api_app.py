# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
import os

import google.auth
from fastapi import FastAPI, Request
from google.adk.cli.fast_api import get_fast_api_app
from google.adk.cli.cli import run_once_cli
import logging

from app.app_utils.telemetry import setup_telemetry
from app.app_utils.typing import Feedback

setup_telemetry()
_, project_id = google.auth.default()
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
allow_origins = (
    os.getenv("ALLOW_ORIGINS", "").split(",") if os.getenv("ALLOW_ORIGINS") else None
)

# Artifact bucket for ADK (created by Terraform, passed via env var)
logs_bucket_name = os.environ.get("LOGS_BUCKET_NAME")

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# In-memory session configuration - no persistent storage
session_service_uri = None

artifact_service_uri = f"gs://{logs_bucket_name}" if logs_bucket_name else None

app: FastAPI = get_fast_api_app(
    agents_dir=AGENT_DIR,
    web=True,
    artifact_service_uri=artifact_service_uri,
    allow_origins=allow_origins,
    session_service_uri=session_service_uri,
    otel_to_cloud=False,
)
app.title = "ambient-expense-agent"
app.description = "API for interacting with the Agent ambient-expense-agent"


@app.post("/feedback")
def collect_feedback(feedback: Feedback) -> dict[str, str]:
    """Collect and log feedback.

    Args:
        feedback: The feedback data to log

    Returns:
        Success message
    """
    logger.info("Feedback received: %s", feedback.model_dump())
    return {"status": "success"}


def normalize_subscription(full_path: str) -> str:
    """Extract short subscription name from full Pub/Sub subscription path."""
    return full_path.rstrip("/").split("/")[-1]


@app.post("/pubsub/push")
async def pubsub_push(request: Request) -> dict:
    """Receive Pub/Sub push messages, normalize subscription, and forward to workflow."""
    payload = await request.json()
    # Try to get subscription from top‑level field; fall back to message attributes.
    subscription = payload.get("subscription", "")
    if not subscription:
        message = payload.get("message", {})
        attrs = message.get("attributes", {})
        subscription = attrs.get("subscription", "")
    normalized = normalize_subscription(subscription)
    logger.info("Received Pub/Sub message on subscription %s", normalized)

    # Run the ADK workflow with the original Pub/Sub payload.
    try:
        # Use ADK run_once_cli to execute the agent with the payload as a JSON query
        import json
        query_str = json.dumps(payload)
        result = run_once_cli(
            agent_parent_dir=AGENT_DIR,
            agent_folder_name='expense_agent',
            query=query_str,
            timeout='30s',
        )
        logger.info("ADK workflow completed, result: %s", result)
    except Exception as exc:  # pragma: no‑cover
        logger.error("Failed to run ADK workflow: %s", exc)

    return {"status": "received", "subscription": normalized}

# Main execution
if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
