"""Deliver the two metering pumps and foundations in one rocket."""

from .crusher_deck import deliver
from .freighter_resources import shipment
from .freighter_water import _PLAN

# Load pumps first so even a partial legacy shipment is unambiguous.
KIT = {"pump": 2, "space-platform-foundation": 48}
_READY = (
    _PLAN
    + """
local wet=water()
if not wet.ok or wet.status~="succeeded" then return failure("freighter_water_required")end
"""
)
_CHECK, SEND = shipment(
    _READY,
    "freighter_wings",
    KIT,
    "wing_delivery",
    legacy_foundations=50,
)
SURVEY = _CHECK + "return wing_delivery()"


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None


def step(ex, obs, parameters):
    return deliver(ex, obs, SURVEY, KIT, "freighter_wings", "propellant deck foundations")
