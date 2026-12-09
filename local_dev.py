"""Local dev server — wraps the Lambda handler in a FastAPI app.

The same file in every app (ci/template_parity.py). The app's own settings (its display name,
app-only local routes) are in local_dev_hooks.py.
"""
from dotenv import load_dotenv

load_dotenv()

from ajna_cloud.dev import create_local_app

import local_dev_hooks
from src.app import lambda_handler

app = create_local_app(lambda_handler, title=f"{local_dev_hooks.DISPLAY_NAME} (Local Dev)")
local_dev_hooks.extend(app)
