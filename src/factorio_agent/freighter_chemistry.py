"""Ship ice melting and propellant equipment to the freighter with operating crushers."""

from .crusher_deck import deliver
from .freighter_mills import _PLAN
from .freighter_resources import shipment

KIT = {
    "chemical-plant": 3,
    "long-handed-inserter": 3,
    "pipe-to-ground": 4,
    "pipe": 32,
    "space-platform-foundation": 20,
}
_READY = (
    _PLAN
    + """
local verified=mills(d.freighter_water and d.freighter_water.complete)
if not verified.ok or verified.status~="succeeded" then return failure("operating_crushers_required")end
"""
)
_CHECK, SEND = shipment(_READY, "freighter_chemistry", KIT, "chem_delivery")
SURVEY = _CHECK + "return chem_delivery()"


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None


def step(ex, obs, parameters):
    return deliver(ex, obs, SURVEY, KIT, "freighter_chemistry", "chemical plants and water connections")
