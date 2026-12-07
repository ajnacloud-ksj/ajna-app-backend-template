"""
The request tenant's own record (``app_tenant_config``) for {{app-name}}.

Thin wrapper around the SDK's ``make_tenant_admin_handlers``. Every route acts on the request's
tenant (the ``X-Tenant-ID`` selector) and on no other. Reading needs ``scope.read``, changing
needs ``settings.write`` (the SDK gates both).

Routes registered in src/app.py:
  POST   /v1/admin/tenants              (410 Gone: customers are added in the cockpit)
  GET    /v1/admin/tenants/{tenant_id}
  PUT    /v1/admin/tenants/{tenant_id}

The app does not create orgs, members or roles. The cockpit adds an org to the app ("add org to
app") and provisions it; the deploy-time db-setup creates the tables. Members and roles are the
cockpit's (``/v1/scopes/{scope}/...``).
"""
from ajna_cloud import make_tenant_admin_handlers
from ajna_cloud.http import respond

from src.config.tables import TENANT_CONFIG_TABLE

_tenant_admin = make_tenant_admin_handlers(table=TENANT_CONFIG_TABLE)

TENANT_CREATE_GONE = (
    "Tenants are not created by the app. Add the customer in the cockpit: "
    "Organizations -> add org to app. The cockpit creates the org and the tenant, "
    "then provisions this app."
)


def create_tenant(event, context):
    """POST /v1/admin/tenants: disabled, always 410.

    The cockpit's "add org to app" is the only create path; it provisions this app through the
    `_provision` Lambda event, not through this route (ajna-app-backend-template#13).
    """
    return respond(410, {"error": TENANT_CREATE_GONE, "status": "gone"}, event=event)


get_tenant = _tenant_admin.get_tenant
update_tenant = _tenant_admin.update_tenant
