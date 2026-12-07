"""
Auth and the person's own routes: the SDK's canonical maps, spread into src/app.py.

The app carries no sign-in code: people sign in at the platform sign-in host and arrive through
the portal hand-off or the SDK's org-door sign-in (``/v1/auth/oidc/*``, cookie session).

``routes`` is the SDK's auth map (``AuthHandlers.auth_routes()``): ``/v1/auth/me`` (the person,
and for the request's tenant their role name and capabilities), logout, config and the OIDC
cookie-session routes. ``me_routes`` is ``make_me_routes``: ``/v1/me`` (profile, change password,
authenticator, sign-out everywhere, memberships). Both need a session only, no capability.

Never hand-list these routes. The edge advertises logout as public, so a route missing from a
hand-written list 404s at the Lambda — sign-out then leaves the session valid
(ajna-cloud-sdk#270, ajna-app-infra#337). To wrap one handler, override its key AFTER the spread
in src/app.py; spreading alone serves the SDK's bare handler.
"""
from ajna_cloud import make_auth_handlers, make_me_routes
from src.config.app_prefix import app_prefix

_auth = make_auth_handlers(app_prefix=app_prefix())

routes = _auth.auth_routes()

#: The app's name (ajna.manifest.json "app"); it names the authenticator entry.
APP_NAME = '{{app-name}}'

me_routes = make_me_routes(app_name=APP_NAME)
