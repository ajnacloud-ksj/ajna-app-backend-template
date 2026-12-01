"""The app's prefix in group names (``{prefix}-{org}-{role}``): ONE source, the cockpit's app record.

The cockpit writes a person's groups with the record's prefix, and the deploy gives the app the
same value as ``APP_PREFIX`` (the cloud stack; on the local kit, the kit's runtime settings). So
the app reads it here and never writes it: a literal here and a different record make every role
resolve to nothing (a person signed in with an empty role).
"""
import os


class AppPrefixMissing(RuntimeError):
    """APP_PREFIX is not set: the deploy did not pass the cockpit record's prefix."""


def app_prefix() -> str:
    value = (os.environ.get("APP_PREFIX") or "").strip()
    if not value:
        raise AppPrefixMissing("APP_PREFIX is not set: it comes from the cockpit's app record "
                               "(the stack in the cloud, the kit's runtime settings locally)")
    return value
