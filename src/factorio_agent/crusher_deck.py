"""One launch for three pairs of long arms and their crusher deck."""

from .freighter_guard import load_kit
from .freighter_intake import _FRAME
from .freighter_resources import shipment

KIT = {"long-handed-inserter": 6, "space-platform-foundation": 44}
_READY = (
    _FRAME
    + """
local verified=intake(d.freighter_mills and d.freighter_mills.complete)
if not verified.ok or verified.status~="succeeded" then return failure("freighter_intake_required")end
"""
)
_CHECK, SEND = shipment(_READY, "crusher_deck", KIT, "deck_delivery")
SURVEY = _CHECK + "return deck_delivery()"


def proof(ex, obs, result, parameters):
    q = ex.game.query(SURVEY)
    return q if q.get("ok") and q.get("status") == "succeeded" else None


def step(ex, obs, parameters):
    return deliver(ex, obs, SURVEY, KIT, "crusher_deck", "crusher deck and paired long arms")


def deliver(ex, obs, survey, kit, capability, description):
    q = ex.game.query(survey)
    if not q.get("ok"):
        return dict(status="blocked", reason=q.get("reason", "deck_survey_failed"))
    if q["status"] == "succeeded":
        return dict(status="succeeded", reason=description + " delivered", evidence=q)
    if q["status"] != "cargo":
        return dict(status="waiting", reason=description + " in transit", cargo_in_transit=True)
    action = load_kit(ex, obs, q, kit, capability, "ship " + description)
    if action.get("type") == capability:
        action["engine"] = q["engine"]
    return action
