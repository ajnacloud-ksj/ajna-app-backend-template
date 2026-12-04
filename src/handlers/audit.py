"""Audit changelog and record history endpoints. Reading needs ``audit.read`` (the SDK gates it)."""
from ajna_cloud.handlers.audit import make_audit_handlers

_handlers = make_audit_handlers()

list_changelog = _handlers.list_changelog
get_record_history = _handlers.get_record_history
