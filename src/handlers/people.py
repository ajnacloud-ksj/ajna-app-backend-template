"""The people in this scope: GET /v1/people (the SDK's ``make_people_routes``).

Reading it needs ``scope.read``. It answers ``{people: [{sub, display_name, email?}]}``; the email
appears only for a ``members.read`` holder. An app stores a person by ``sub`` (an assignee, a
filter), never by name or email. Never hand-list the routes: serve the SDK's map.
"""
from ajna_cloud.handlers.people import make_people_routes

routes = make_people_routes()
