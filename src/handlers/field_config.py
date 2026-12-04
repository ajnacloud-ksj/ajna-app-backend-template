"""
Field config for {{app-name}} — thin wrapper around ajna_cloud SDK.

Per-tenant custom field definitions for entities (e.g. ``items``). The SDK gates them: reading
needs ``scope.read``, changing needs ``settings.write``.

Routes (wired in app.py):
    GET    /v1/field-config/{entity_type}
    POST   /v1/field-config/{entity_type}
    DELETE /v1/field-config/{entity_type}/{field_key}
"""
from ajna_cloud import make_field_config_handlers

_h = make_field_config_handlers()

get_field_config = _h.list_field_config
upsert_field_config = _h.upsert_field_config
delete_field_config = _h.delete_field_config
