"""A produce row asked for more than its reserved frame holds: a sibling row or a rebuild, by cost (pure).

Owner rules: growth stays inside the reserved frame while it fits (``production_layout.extend_line``,
``blocks/row.extend_row``); a higher rate the built hardware carries is a re-rate
(``ProductionRows._rerate``). Beyond the frame there are two changes:

* ``sibling``: a second row of the item (``production_row_<key>__row2``) for the shortfall, placed in
  the family's frame by the planned floor (``site/floorplan``: a ``__row<n>`` name is a sibling of
  its row, like the ``__belt`` row). The built row keeps producing; cost = the new row's entities.
* ``rebuild``: the row mined (paid, guarded) and rebuilt at the full rate in a larger frame, the plan
  republished first. Cost = mining every entity, building the larger row, and the output lost while
  the row is down (the consumers' share of the rate that stops).

Both are priced with the inputs every wait-vs-spend comparison uses (``throughput_growth``: actor
seconds per entity and one trip; materials as item counts; lost output as consumer seconds), and the
cheaper feasible one is chosen (:func:`choose`). The rebuild is not executable yet
(``REBUILD_EXECUTABLE``): it is priced and reported, and named as the change when no sibling fits.
"""

from __future__ import annotations

import math
from collections import Counter

SIBLING_SUFFIX = "__row2"
REBUILD_EXECUTABLE = False  # a whole-row rebuild needs its old units ignored by the new plan's preflight


def _seconds():
    from .throughput_growth import SECONDS_PER_ENTITY, TRIP_SECONDS

    return SECONDS_PER_ENTITY, TRIP_SECONDS


def _scaled(entities, factor: float) -> Counter:
    counts = Counter(e["name"] for e in entities)
    return Counter({name: math.ceil(n * factor) for name, n in counts.items()})


def options(state: dict, target: float, *, output_limit: float = math.inf) -> list[dict]:
    """Priced ``sibling`` and ``rebuild`` options for raising the row of ``state`` to ``target``/min."""
    line = state["line"]
    main = line["main"]
    count = int(main["count"])
    remaining = int((main.get("growth") or {}).get("remaining_slots") or 0)
    per = float(main["rated_per_minute"]) / max(1, count)
    rate_now = float(main["rated_per_minute"])
    frame_rate = min(output_limit, per * (count + remaining))
    shortfall = max(0.0, target - frame_rate)
    extra = math.ceil(shortfall / per - 1e-9) if per > 0 else 0
    entities = list(state["plan"]["entities"])
    per_entity, trip = _seconds()
    sibling_items = _scaled(entities, max(1, extra) / max(1, count))
    sibling_actions = sum(sibling_items.values())
    rebuild_count = count + remaining + extra
    rebuild_items = _scaled(entities, rebuild_count / max(1, count))
    rebuild_actions = len(entities) + sum(rebuild_items.values())  # mine every entity, build the larger row
    down_seconds = rebuild_actions * per_entity + trip
    lost = down_seconds * min(1.0, rate_now / target) if target > 0 else 0.0
    net = rebuild_items - Counter(e["name"] for e in entities)  # the mined row's items come back
    return [
        {
            "kind": "sibling",
            "rate": round(shortfall, 3),
            "machines": extra,
            "materials": dict(sibling_items),
            "actions": sibling_actions,
            "lost_output_seconds": 0.0,
            "seconds": round(sibling_actions * per_entity + trip, 1),
            # One sibling at most doubles the row (growth_providers.GENERIC_STEP_MAX); a larger jump is
            # a new block sized for it, not a copy of this frame.
            "feasible": 0 < shortfall <= frame_rate + 1e-9,
            **({} if shortfall <= frame_rate + 1e-9 else {"reason": "shortfall above the frame's own rate"}),
        },
        {
            "kind": "rebuild",
            "rate": round(target, 3),
            "machines": rebuild_count,
            "materials": dict(net),
            "actions": rebuild_actions,
            "lost_output_seconds": round(lost, 1),
            "seconds": round(rebuild_actions * per_entity + trip + lost, 1),
            "feasible": REBUILD_EXECUTABLE,
            **({} if REBUILD_EXECUTABLE else {"reason": "a whole-row rebuild is priced, not executable yet"}),
        },
    ]


def choose(rows: list[dict]) -> dict | None:
    """The cheapest feasible option (seconds, then materials), or None."""
    feasible = [r for r in rows if r.get("feasible")]
    if not feasible:
        return None
    return min(feasible, key=lambda r: (r["seconds"], sum(r["materials"].values())))
