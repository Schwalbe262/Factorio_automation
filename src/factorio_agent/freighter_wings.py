"""Deliver a full foundation payload for both propellant lines."""

from .crusher_deck import deliver
from .freighter_resources import shipment
from .freighter_water import _PLAN

KIT = {"space-platform-foundation": 50}
_READY = (
    _PLAN
    + """
local wet=water()
if not wet.ok or wet.status~="succeeded" then return failure("freighter_water_required")end
"""
)
_CHECK, SEND = shipment(_READY, "freighter_wings", KIT, "wing_delivery")
SURVEY = _CHECK + "return wing_delivery()"


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None


def step(ex, obs, parameters):
    return deliver(ex, obs, SURVEY, KIT, "freighter_wings", "propellant deck foundations")
