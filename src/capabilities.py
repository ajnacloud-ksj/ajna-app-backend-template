"""The app's capabilities: labels and starter roles (the capability menu's only hand-written part).

EXAMPLE: replace ``app.items.*`` with your app's own capabilities when you rename ``items``.

Access comes from the person's membership record, never from a role name: a handler asks for a
CAPABILITY (``@require("app.items.write")`` or ``can(context, event, "app.items.write")``), and
that check IS the declaration. This file gives each ``app.*`` capability a label, and may offer
starter roles (a base role plus app capabilities) that the platform copies into each org.

    viewer {scope.read} < member +{data.write} < admin +{members.*, settings.write, audit.read,
    data.export, data.import, roles.define} < owner +{owners.manage, scope.delete}

An admin or owner holds every app capability. ``capability_gen`` builds the menu from the code and
this file; CI runs it with ``--check`` (ci/test.sh, tests/test_capabilities.py):

    python -m ajna_cloud.capability_gen src --table-prefix app_ --schemas src/schemas --out capabilities.generated.json

Contract: ajna-cloud-sdk docs/ROLES_MIGRATION.md.
"""
from ajna_cloud import Registry

registry = Registry()

# The items table is CLAIMED by this capability: a member's data.write does not change it.
# ``tables`` names it because the CRUD factory writes it (the generator sees no db call).
# tables= is the PHYSICAL name the data call sends (app_items, not items): the data service
# matches a claim by that exact name, so an unprefixed name would claim nothing.
registry.capability("app.items.write", "Change items", tables=["app_items"])

# A member who may also change items. Org admins can change or add roles in the org portal.
registry.starter_role("item_editor", base="member", capabilities=["app.items.write"])
