"""Lambda entry point for {{app-name}} backend.

Access is by CAPABILITY, never by a role name (ajna-cloud-sdk docs/ROLES_MIGRATION.md): every
route that is not public needs ``scope.read`` (the Router's default), and a handler that needs
more names its capability with ``@require`` (the SDK's handlers do it themselves; the app's own
are in src/handlers/items.py, labelled in src/capabilities.py).
"""
from ajna_cloud import create_lambda_app, Router, make_database_admin_handlers, make_tenant_config_handlers
from ajna_cloud.app import make_tenant_db_factory
from src.config.service_users import SEED_USER
from src.config.settings import settings
from src.config.tables import TABLE_PREFIX, ESSENTIAL_TABLES, SCHEMA_DIR, url_segment
from src.handlers import health, items, admin, storage, audit, auth, field_config, people
from src.handlers import imports, exports
# Side effect: registers the @scheduled example job (runs as the job service user).
from src.handlers import housekeeping  # noqa: F401
from src.seed import seed_defaults

_SCHEMA_DIR = SCHEMA_DIR

# Setup and health need settings.write; reset and cleanup need scope.delete (the SDK gates them).
_db_admin = make_database_admin_handlers(
    essential_tables=ESSENTIAL_TABLES,
    table_prefix=TABLE_PREFIX,
    confirm_token='DELETE_{{APP_NAME}}',
    schemas_dir=_SCHEMA_DIR,
    # Token only: the deploy actor writes no rows, so the seed runs as a one-shot job as this
    # declared job service user (ajna.manifest.json). seed_defaults must stay idempotent.
    seed_fn=seed_defaults,
    seed_service_user=SEED_USER,
)

# COCKPIT_API_URL unset/empty = no cockpit: the handler reads tenant branding from the
# app's own IbexDB table (local DB mode) instead of proxying to a cockpit.
_tenant_config = make_tenant_config_handlers(
    cockpit_url=settings.config.cockpit_api_url,
    app_name='{{app-name}}',
)

router = Router({
    # ── Health ─────────────────────────────────────────────────────────────────
    ('GET',  '/health'):  health.check,
    ('GET',  '/ready'):   health.ready,
    ('GET',  '/status'):  health.status,

    # ── Public — tenant branding (no auth required) ────────────────────────────
    ('GET',  '/v1/public/tenant/{slug}/config'):  _tenant_config.get_config,

    # ── Auth and the person's own routes (a session only) ──────────────────────
    # The SDK's canonical maps: /v1/auth/* (me, logout, config, the org-door sign-in) and
    # /v1/me/*. Never hand-list them: see handlers/auth.py.
    **auth.routes,
    **auth.me_routes,
    # The people in this scope (an assignee or a filter picks from it; scope.read). handlers/people.py.
    **people.routes,

    # ── Database Admin ─────────────────────────────────────────────────────────
    ('POST',   '/v1/admin/database/setup'):        _db_admin.setup_database,
    ('DELETE', '/v1/admin/database/cleanup'):      _db_admin.cleanup_database,
    ('POST',   '/v1/admin/database/reset'):        _db_admin.reset_database,
    ('GET',    '/v1/admin/database/health'):       _db_admin.database_health,
    ('GET',    '/v1/admin/database/tables'):       _db_admin.list_tables,
    ('POST',   '/v1/admin/database/reset-table'):  _db_admin.reset_table,
    ('POST',   '/v1/admin/database/optimize'):     _db_admin.optimize_table,
    ('POST',   '/v1/admin/database/optimize-all'): _db_admin.optimize_all_tables,

    # ── The request tenant's own record ────────────────────────────────────────
    # Create is disabled (410): customers are added in the cockpit ("add org to app").
    # Members and roles are the cockpit's (/v1/scopes/{scope}/...), never the app's.
    ('POST',   '/v1/admin/tenants'):                       admin.create_tenant,
    ('GET',    '/v1/admin/tenants/{tenant_id}'):           admin.get_tenant,
    ('PUT',    '/v1/admin/tenants/{tenant_id}'):           admin.update_tenant,

    # ── Field Config (per-tenant custom fields) ────────────────────────────────
    ('GET',    '/v1/field-config/{entity_type}'):              field_config.get_field_config,
    ('POST',   '/v1/field-config/{entity_type}'):              field_config.upsert_field_config,
    ('DELETE', '/v1/field-config/{entity_type}/{field_key}'):  field_config.delete_field_config,

    # ── Items: the EXAMPLE rich entity (rename `items` to your domain entity) ────
    # A read needs scope.read; a write needs app.items.write (src/handlers/items.py).
    ('GET',    '/v1/items'):            items.list_items,
    ('POST',   '/v1/items'):            items.create_item,
    ('GET',    '/v1/items/{item_id}'):  items.get_item,
    ('PUT',    '/v1/items/{item_id}'):  items.update_item,
    ('DELETE', '/v1/items/{item_id}'):  items.delete_item,
    ('POST',   '/v1/items/query'):      items.query_items,

    # ── Export / Import routes are registered below from the handler registries ─

    # ── Audit ──────────────────────────────────────────────────────────────────
    ('GET', '/v1/audit/changelog'):       audit.list_changelog,
    ('GET', '/v1/audit/record-history'):  audit.get_record_history,

    # ── Storage ────────────────────────────────────────────────────────────────
    ('POST', '/v1/storage/upload-url'):   storage.get_upload_url,
    ('POST', '/v1/storage/download-url'): storage.get_download_url,
})

# ── Bulk export/import — one POST route per table, from the handler registries ─
# URL segment is derived from the table name (tenant_config -> tenant-config),
# so there is nothing to keep in sync.
for _table, _handler in exports.handlers.items():
    router.add('POST', f'/v1/{url_segment(_table)}/export', _handler)
for _table, _handler in imports.handlers.items():
    router.add('POST', f'/v1/{url_segment(_table)}/import', _handler)

lambda_handler = create_lambda_app(
    router=router,
    settings=settings,
    schema_dir=_SCHEMA_DIR,
    service_name='{{app-name}}',
    db_factory=make_tenant_db_factory(settings),
    db_admin=_db_admin,
)
