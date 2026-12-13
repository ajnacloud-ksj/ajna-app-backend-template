"""Health check endpoints — backed by the SDK's make_health_handlers factory.

Exposes module-level check/ready/status so app.py can route them directly:
    ('GET', '/health'): health.check
    ('GET', '/ready'):  health.ready
    ('GET', '/status'): health.status
"""
from ajna_cloud import make_health_handlers

# The health "service" is the app's registry id (APP_NAME) from config, set by the SDK: no app
# passes a name (platform standard, ajna-app-infra#1836).
_handlers = make_health_handlers()

check = _handlers.check
ready = _handlers.ready
status = _handlers.status
