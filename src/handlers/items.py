"""
Items Handler — the example ``items`` entity: schema CRUD plus a rich query.

This is the reference RICH-entity pattern for {{app-name}}: rename ``items`` to your domain entity
(and ``app.items.write`` in src/capabilities.py), or add more handlers modelled on this one.

Access (ajna-cloud-sdk docs/ROLES_MIGRATION.md): a read needs ``scope.read`` (every role has it).
A write needs ``app.items.write``, the app capability that claims this table: an admin or owner,
or a role that holds it (the ``item_editor`` starter role). A member's ``data.write`` is not enough.

Bound handlers (registered in app.py):
  list_items    → GET    /v1/items
  create_item   → POST   /v1/items
  get_item      → GET    /v1/items/{item_id}
  update_item   → PUT    /v1/items/{item_id}
  delete_item   → DELETE /v1/items/{item_id}
  query_items   → POST   /v1/items/query  (rich filter/sort/pagination)
"""
import json
import os
from typing import Any, Dict

from ajna_cloud import make_crud_handlers, require
from ajna_cloud.http import error_response, respond
from ajna_cloud.logger import log_handler
from src.lib.sanitize import sanitize
from src.config.tables import TABLE_PREFIX, ITEMS, ITEM_TABLE

# The schema's write_capability makes the SDK's CRUD check the same capability on every write.
_SCHEMA_PATH = os.path.join(os.path.dirname(__file__), '..', 'schemas', f'{ITEMS}.json')
with open(_SCHEMA_PATH) as _f:
    _ITEM_SCHEMA = {**json.load(_f), 'write_capability': 'app.items.write'}

_crud = make_crud_handlers(table_prefix=TABLE_PREFIX, schemas={ITEMS: _ITEM_SCHEMA})

# ── Bound handlers ─────────────────────────────────────────────────────────────
# Each handler names its capability: the check IS the declaration capability_gen reads.

list_items  = require('scope.read')(_crud.list(ITEMS))
get_item    = require('scope.read')(_crud.get(ITEMS, id_param='item_id'))
create_item = require('app.items.write')(_crud.create(ITEMS))
update_item = require('app.items.write')(_crud.update(ITEMS, id_param='item_id'))
delete_item = require('app.items.write')(_crud.delete(ITEMS, id_param='item_id'))


# ── Rich query handler ─────────────────────────────────────────────────────────

@log_handler
@require('scope.read')
def query_items(event: Dict[str, Any], context: Dict[str, Any]) -> Dict[str, Any]:
    """POST /v1/items/query — rich filter/sort/pagination query."""
    db = context['db']
    body: Dict[str, Any] = {}
    if event.get('body'):
        try:
            body = json.loads(event['body'])
        except json.JSONDecodeError:
            return respond(400, {"error": "Invalid JSON"}, event=event)

    limit  = min(int(body.get('limit', 50)), 1000)
    offset = int(body.get('offset', 0))

    try:
        # Plain list reads use the SDK's default read cache. Pass use_cache=False only when
        # the read gates a write in this request (duplicate/existence check), supplies values
        # written onto a record, or re-reads a record this request just wrote.
        kwargs: Dict[str, Any] = {"limit": limit}
        if body.get('filters'):
            kwargs['filters'] = body['filters']
        if body.get('sort'):
            kwargs['sort'] = body['sort']
        if body.get('projection'):
            kwargs['projection'] = body['projection']
            # The SDK cache key covers table/filters/sort/limit/offset (+ caller), NOT the
            # projection — a cached full-row result could be replayed for a projected read
            # (or vice versa). Bypass the cache whenever the caller picks the columns.
            kwargs['use_cache'] = False
        if offset > 0:
            kwargs['offset'] = offset

        result = db.query(ITEM_TABLE, **kwargs)
        if result and result.get('success'):
            records = [sanitize(r) for r in result.get('data', {}).get('records', [])]
            return respond(200, {"success": True, "data": records, "count": len(records)}, event=event)

        return error_response(500, "Failed to retrieve items", event=event, code="ITEMS_QUERY_FAILED")

    except Exception as exc:  # noqa: BLE001 - the caller gets a sentence; the log gets the text
        # error_response never echoes the exception (ajna-cloud-sdk#1027): it goes to one log line.
        return error_response(500, "Failed to retrieve items", exc, event, code="ITEMS_QUERY_FAILED")
