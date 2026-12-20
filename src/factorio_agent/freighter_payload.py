"""Ship the first Vulcanus receiving pad to the armed freighter at Nauvis."""

from .crusher_deck import deliver
from .freighter_resources import shipment
from .freighter_workshop import _PLAN
from .orbital_return import PAD

KIT = {PAD: 1}
_READY = (
    _PLAN
    + """
local shop=workshop()
if not shop.ok or shop.status~="succeeded" then return failure("freighter_workshop_required")end
local ship=d.vulcanus_freighter.platform
if not ship.paused or ship.schedule then return failure("freighter_not_parked")end
"""
)
_CHECK, SEND = shipment(_READY, "freighter_payload", KIT, "payload_delivery")
SURVEY = _CHECK + "return payload_delivery()"


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None


def step(ex, obs, parameters):
    return deliver(ex, obs, SURVEY, KIT, "freighter_payload", "Vulcanus cargo landing pad")
