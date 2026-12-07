"""The app's name in the platform (``APP_PREFIX``): ONE source, the cockpit's app record.

The deploy gives the app the record's value as ``APP_PREFIX`` (the cloud stack; on the local kit,
the kit's runtime settings). The app reads it here and never writes it: the auth handlers and the
``/v1/me`` routes name the app with it.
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
