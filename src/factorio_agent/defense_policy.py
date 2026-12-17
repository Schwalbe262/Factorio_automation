"""Bounded current-risk defense targets, distinct from all-factory coverage."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math

from .defense_coverage import coverage_cells, native_candidate_survey
from .actor_client import CHUNK_CHARTED_LUA


PRODUCERS = {
    "mining-drill",
    "furnace",
    "assembling-machine",
    "lab",
    "boiler",
    "generator",
    "offshore-pump",
    "mining-drill",
}
# Below this evolution a map with no enemy near any producer needs no post
# (``assess_risk``); attacks still raise the level through damage evidence.
QUIET_EVOLUTION = 0.1
# Enemy search radius around each producer in ``SURVEY_LUA``.
THREAT_RADIUS = 96
# Attack sources beyond that radius (``attack_sources``): an attack group forms at a nest the
# pollution cloud reaches, wherever it is; a group of units away from any nest is already on
# its way (attack or expansion). Charted chunks only, around the force spawn.
ATTACK_SOURCE_RADIUS = 384
GROUP_RADIUS = 192
GROUP_NEST_RADIUS = 24
ATTACK_SOURCE_LIMIT = 32
SURVEY_ARGUMENTS = dict(
    source_radius=ATTACK_SOURCE_RADIUS,
    group_radius=GROUP_RADIUS,
    nest_radius=GROUP_NEST_RADIUS,
    source_limit=ATTACK_SOURCE_LIMIT,
)
# Site-plan area kinds a defense post may never occupy, even as a fallback.
NEVER_RELAXED = frozenset({"bus", "rail", "corridor"})
# Ranked producers tried as a post's focus before the step reports no site.
FOCUS_TRIES = 8
SURVEY_LUA = (
    CHUNK_CHARTED_LUA
    + r"""
local x=helpers.json_to_table(PAYLOAD)
if not d or d.world_id~=x.world_id or s.name~="nauvis"then return {ok=false,reason="defense_policy_world_or_surface_changed"}end
local enemy=game.forces.enemy;local proto=prototypes.entity["gun-turret"]
if not enemy or not proto or not proto.attack_parameters then return {ok=false,reason="defense_policy_native_fields_missing"}end
local kinds={["mining-drill"]=true,furnace=true,["assembling-machine"]=true,lab=true,boiler=true,generator=true,["offshore-pump"]=true}
local assets={};local guns={};local truncated=false;local ammo_machine=false
for _,e in pairs(s.find_entities_filtered{force=f})do
 if e.valid and e.unit_number and kinds[e.type]then
  assets[#assets+1]={unit_number=e.unit_number,name=e.name,type=e.type,position={x=e.position.x,y=e.position.y},health=e.health,max_health=e.max_health}
  if e.type=="assembling-machine"and e.energy>0 then
   local recipe=e.get_recipe();if recipe and recipe.name=="firearm-magazine"and e.products_finished>0 then ammo_machine=true end
  end
 elseif e.valid and e.name=="gun-turret"then
  guns[#guns+1]={unit_number=e.unit_number,position={x=e.position.x,y=e.position.y}}
 end
end
table.sort(assets,function(a,b)return a.unit_number<b.unit_number end)
while #assets>128 do assets[#assets]=nil;truncated=true end
local targets={};local seen={}
local hostile=not f.get_friend(enemy)and not f.get_cease_fire(enemy)
if hostile then for _,asset in ipairs(assets)do
 for _,e in pairs(s.find_entities_filtered{position=asset.position,radius=96,force=enemy,type={"unit","unit-spawner","turret"},limit=129})do
  if e.valid and not seen[e.unit_number]and chunk_charted(math.floor(e.position.x/32),math.floor(e.position.y/32))then
   if #targets>=128 then truncated=true;break end
   seen[e.unit_number]=true
   local attack=e.prototype.attack_parameters
   targets[#targets+1]={unit_number=e.unit_number,name=e.name,type=e.type,position={x=e.position.x,y=e.position.y},health=e.health,max_health=e.max_health,range=attack and attack.range or 0}
  end
 end
end end
local sources={};local sources_truncated=false;local origin=f.get_spawn_position(s)
if hostile then
 for _,e in pairs(s.find_entities_filtered{position=origin,radius=x.source_radius,force=enemy,type="unit-spawner",limit=257})do
  if #sources>=x.source_limit then sources_truncated=true;break end
  if e.valid and chunk_charted(math.floor(e.position.x/32),math.floor(e.position.y/32))then
   local p=s.get_pollution(e.position)
   if p>0 then sources[#sources+1]={unit_number=e.unit_number,name=e.name,type=e.type,kind="polluted_spawner",
    position={x=e.position.x,y=e.position.y},pollution=p}end
  end
 end
 for _,e in pairs(s.find_entities_filtered{position=origin,radius=x.group_radius,force=enemy,type="unit",limit=65})do
  if #sources>=x.source_limit then sources_truncated=true;break end
  if e.valid and not seen[e.unit_number]and chunk_charted(math.floor(e.position.x/32),math.floor(e.position.y/32))
   and s.count_entities_filtered{position=e.position,radius=x.nest_radius,force=enemy,type="unit-spawner",limit=1}==0 then
   sources[#sources+1]={unit_number=e.unit_number,name=e.name,type=e.type,kind="moving_group",position={x=e.position.x,y=e.position.y}}
  end
 end
end
local technologies={};for _,name in ipairs{"automation","military","military-2","logistic-science-pack","chemical-science-pack"}do
 technologies[name]=f.technologies[name]and f.technologies[name].researched or false
end
return {ok=true,world_id=d.world_id,tick=game.tick,surface_index=s.index,force_index=f.index,assets=assets,guns=guns,targets=targets,
 evolution_factor=enemy.get_evolution_factor(s),gun_range=proto.attack_parameters.range,technologies=technologies,truncated=truncated,ammo_machine_observed=ammo_machine,
 attack_sources=sources,attack_sources_truncated=sources_truncated}
"""
)


def _distance(a, b):
    return math.hypot(a["x"] - b["x"], a["y"] - b["y"])


def sizing_note(level, minimum, evolution, tier):
    """One line for job evidence: why this many posts (``assess_risk``)."""
    if minimum == 0:
        return (
            f"quiet map, no posts required: no enemy within {THREAT_RADIUS} tiles of a producer "
            f"and evolution {evolution:.3f} below {QUIET_EVOLUTION}"
        )
    if level == 0:
        return f"quiet but evolution {evolution:.3f} >= {QUIET_EVOLUTION}: {minimum} {tier}-tier reserve post(s)"
    return f"{('quiet', 'approaching', 'high', 'critical')[level]} threat: {minimum} post(s) on the threatened side"


def _box_overlaps(a, b):
    return a[0][0] < b[1][0] and a[1][0] > b[0][0] and a[0][1] < b[1][1] and a[1][1] > b[0][1]


def outside_plan(position, boxes):
    """True when the 2x2 gun footprint at ``position`` overlaps none of ``boxes``."""
    footprint = [[position["x"] - 1, position["y"] - 1], [position["x"] + 1, position["y"] + 1]]
    return not any(_box_overlaps(footprint, box) for box in boxes)


def plan_exclusions(plan, protected):
    """``(strict, relaxed)`` site-plan boxes a new post must avoid.

    ``plan`` is ``site_plan_areas`` output (``None``: no site service, nothing
    to avoid). Strict: every planned area. Relaxed (fallback when no strict
    site covers the target): the zone or strip that hosts ``protected`` may
    take a post on free land; bus band, rail and corridor areas never.
    """
    if not plan:
        return [], []
    strict = [row["area"] for row in plan]
    relaxed = [
        row["area"]
        for row in plan
        if row["kind"] in NEVER_RELAXED or not any(_box_overlaps(row["area"], box) for box in protected)
    ]
    return strict, relaxed


def assess_risk(facts, world_id):
    if (
        not facts.get("ok")
        or facts.get("world_id") != world_id
        or type(facts.get("tick")) is not int
        or type(facts.get("surface_index")) is not int
        or type(facts.get("force_index")) is not int
        or type(facts.get("evolution_factor")) not in (int, float)
        or not math.isfinite(facts["evolution_factor"])
        or not 0 <= facts["evolution_factor"] <= 1
        or type(facts.get("gun_range")) not in (int, float)
        or not math.isfinite(facts["gun_range"])
        or not 2 < facts["gun_range"] <= 128
    ):
        raise ValueError("current native defense risk fields unavailable")
    assets = facts.get("assets")
    targets = facts.get("targets")
    if (
        not isinstance(assets, list)
        or not assets
        or len(assets) > 128
        or not isinstance(targets, list)
        or len(targets) > 128
    ):
        raise ValueError("bounded current producer/threat survey required")
    for row in assets + targets + facts.get("guns", []):
        p = row.get("position", {})
        if (
            type(row.get("unit_number")) is not int
            or row["unit_number"] <= 0
            or set(p) != {"x", "y"}
            or any(type(p[k]) not in (int, float) or not math.isfinite(p[k]) for k in p)
        ):
            raise ValueError("native producer/threat identity or position unavailable")
    for row in assets + targets:
        if (
            any(
                type(row.get(k)) not in (int, float) or not math.isfinite(row[k]) or row[k] < 0
                for k in ("health", "max_health")
            )
            or row["max_health"] <= 0
        ):
            raise ValueError("native producer/threat health unavailable")
    sources = facts.get("attack_sources") or []
    if not isinstance(sources, list) or len(sources) > ATTACK_SOURCE_LIMIT:
        raise ValueError("bounded attack source survey required")
    for row in sources:
        p = row.get("position", {}) if isinstance(row, dict) else {}
        if set(p) != {"x", "y"} or any(type(p[k]) not in (int, float) or not math.isfinite(p[k]) for k in p):
            raise ValueError("native attack source position unavailable")
    units = [r for r in targets if r["type"] == "unit"]
    nests = [r for r in targets if r["type"] == "unit-spawner"]
    nearest = lambda rows: min((_distance(a["position"], t["position"]) for a in assets for t in rows), default=None)
    near_unit = nearest(units)
    near_nest = nearest(nests)
    near_any = nearest(targets)
    damaged = [a["unit_number"] for a in assets if a["health"] < a["max_health"] * 0.95]
    strongest = max((r["max_health"] for r in units), default=0)
    tech = facts.get("technologies", {})
    tier = (
        "advanced"
        if tech.get("chemical-science-pack")
        else "mid"
        if tech.get("military-2") or tech.get("logistic-science-pack")
        else "early"
    )
    level = 0
    if (
        facts.get("truncated")
        or (near_unit is not None and near_unit <= 64)
        or (near_nest is not None and near_nest <= 64)
    ):
        level = 1
    # An attack is expected (a polluted charted nest, a moving group): the threatened side gets
    # its posts before the group arrives, whatever the evolution (all-1114-0107-1075833632 lost
    # its actor at the spawn at 30.7 min on a "quiet" map: no enemy within 96 tiles, no post).
    expected = [r for r in sources if r.get("kind") in ("polluted_spawner", "moving_group")]
    if expected or facts.get("attack_sources_truncated"):
        level = max(level, 1)
    pressure = bool(facts.get("recent_damage_units")) or (near_any is not None and near_any <= 64)
    if (
        (damaged and pressure)
        or (near_unit is not None and near_unit <= 40)
        or (near_any is not None and near_any <= 32)
    ):
        level = 2
    if (near_unit is not None and near_unit <= 24 and strongest >= 75) or (
        pressure and any(a["health"] < a["max_health"] * 0.5 for a in assets)
    ):
        level = 3
    if facts["evolution_factor"] >= 0.4 and near_any is not None and near_any <= 64:
        level = max(level, 2)
    minimum = (0, 2, 3, 4)[level]
    # Tier reserve guards only once evolution says attacks from beyond the
    # survey radius are likely; a quiet low-evolution map buys no turret.
    if level == 0 and facts["evolution_factor"] >= QUIET_EVOLUTION:
        minimum = {"early": 0, "mid": 1, "advanced": 2}[tier]
    sizing = sizing_note(level, minimum, facts["evolution_factor"], tier)
    nearest_source = min((_distance(a["position"], q["position"]) for a in assets for q in expected), default=None)
    if expected and level == 1 and (near_any is None or near_any > 64):
        kinds = sorted({q["kind"] for q in expected})
        sizing = (
            f"attack expected: {len(expected)} {'/'.join(kinds)} beyond {THREAT_RADIUS} tiles"
            f" (nearest {nearest_source:.0f}): {minimum} post(s) toward them"
        )
    return dict(
        risk=("quiet", "approaching", "high", "critical")[level],
        level=level,
        sizing=sizing,
        attack_sources=len(expected),
        nearest_attack_source=nearest_source,
        minimum_posts=minimum,
        maximum_posts=minimum,
        ammo_target=10 if level < 2 else 20,
        refill_below=5 if level < 2 else 10,
        native_tier=tier,
        evolution_factor=facts["evolution_factor"],
        nearest_unit=near_unit,
        nearest_spawner=near_nest,
        maximum_observed_unit_health=strongest,
        damaged_producer_units=damaged,
        truncated=bool(facts.get("truncated")),
        native_gun_range=facts["gun_range"],
        maximum_enemy_range=max((t.get("range", 0) for t in targets), default=0),
        firepower_gap=any(t["type"] == "turret" and t.get("range", 0) >= facts["gun_range"] for t in targets),
        ammo_supply="native_machine_observed" if facts.get("ammo_machine_observed") else "finite_normal_stock",
        producer_count=len(assets),
        scope="current-risk armed targets; not whole-factory coverage or a combat guarantee",
    )


def _obsolete_plans(state, guns):
    """Only discard abandoned sketches, never paid posts or scope references."""
    held = set(state.get("adaptive_policy", {}).get("active_posts", []))
    for group in ("coverage_scopes", "deferred_scopes"):
        for scope in state.get(group, {}).values():
            held.update(scope.get("covering_posts", []))
            held.update(scope.get("new_posts", []))
    return [
        p["name"]
        for p in state["posts"]
        if p["name"].startswith("adaptive_")
        and p["name"] not in held
        and p.get("deferred_by_policy") is True
        and p.get("commissioned") is False
        and not any(p.get(k) for k in ("unit_number", "lost_unit_number", "lost_unit_origin", "lost_unit_numbers"))
        and not any(g["position"] == p["position"] for g in guns)
    ]


class DefensePolicy:
    def __init__(self, game, catalog):
        self.game, self.catalog = game, catalog
        self.cache = None

    def _key(self, obs):
        rows = [
            (e.get("unit_number"), e.get("position"), e.get("health"), e.get("max_health"))
            for e in obs.get("entities", [])
            if e.get("type") in PRODUCERS
        ]
        return hashlib.sha256(
            json.dumps([obs["world_id"], rows, obs.get("technologies", {})], sort_keys=True).encode()
        ).hexdigest()

    def survey(self, obs):
        key = self._key(obs)
        if (
            self.cache
            and self.cache["key"] == key
            and 0 <= obs["tick"] - self.cache["observed_tick"] < self.cache["interval"]
        ):
            return deepcopy(self.cache["facts"])
        payload = json.dumps(json.dumps(dict(SURVEY_ARGUMENTS, world_id=obs["world_id"]), separators=(",", ":")))
        facts = self.game.query(SURVEY_LUA.replace("PAYLOAD", payload))
        # Factorio serializes an empty Lua sequence as an empty JSON object.
        # No enemies is a valid quiet survey, not unavailable threat evidence.
        for field in ("assets", "guns", "targets", "attack_sources"):
            if facts.get(field) == {}:
                facts[field] = []
        previous = {a["unit_number"]: a["health"] for a in self.cache["facts"].get("assets", [])} if self.cache else {}
        facts["recent_damage_units"] = [
            a["unit_number"]
            for a in facts.get("assets", [])
            if a.get("unit_number") in previous
            and type(a.get("health")) in (int, float)
            and a["health"] < previous[a["unit_number"]]
        ]
        risk = assess_risk(facts, obs["world_id"])
        self.cache = dict(
            key=key, observed_tick=obs["tick"], interval=120 if risk["level"] >= 2 else 600, facts=deepcopy(facts)
        )
        return facts

    def _site(self, focus, posts, targets, radius, reserved, blocked, gun_range):
        """Nearest-to-threat legal gun site that fully covers ``focus``: ``(site, error)``."""
        area = [
            [focus["position"]["x"] - 2, focus["position"]["y"] - 2],
            [focus["position"]["x"] + 2, focus["position"]["y"] + 2],
        ]
        cells = coverage_cells([area])
        cx = round(focus["position"]["x"])
        cy = round(focus["position"]["y"])
        reach = math.floor(radius)
        raiders = [t["position"] for t in targets if t["type"] == "unit"]

        def key(p):
            # Prefer a firing position outside melee over building in the pack.
            distances = [_distance(p, u) for u in raiders]
            hits = sum(d <= gun_range - 1 for d in distances)
            side = min((_distance(p, t["position"]) for t in targets), default=0)
            return (min(distances, default=math.inf) < 8, -hits, side, _distance(p, focus["position"]), p["x"], p["y"])

        candidates = []
        for x in range(cx - reach, cx + reach + 1, 2):
            for y in range(cy - reach, cy + reach + 1, 2):
                p = {"x": x, "y": y}
                if any(_distance(p, q["position"]) < 3 for q in posts):
                    continue
                if not all(math.hypot(x - px, y - py) <= radius for c in cells for px, py in c["corners"]):
                    continue
                if any(t["type"] == "turret" and _distance(p, t["position"]) <= t.get("range", 0) + 2 for t in targets):
                    continue
                if not outside_plan(p, blocked):
                    continue
                candidates.append(p)
        candidates.sort(key=key)
        bounds = [[cx - reach - 3, cy - reach - 3], [cx + reach + 3, cy + reach + 3]]
        if (bounds[1][0] - bounds[0][0] + 1) * (bounds[1][1] - bounds[0][1] + 1) > 65536:
            return None, "adaptive_defense_survey_budget_exceeded"
        if not candidates:
            return None, None
        native = native_candidate_survey(self.game, candidates[:256], [area], reserved, bounds)
        if not native.get("ok") or native.get("range") != gun_range:
            return None, "adaptive_defense_no_clear_current_producer_site"
        if not native.get("candidates"):
            return None, None
        return min(native["candidates"], key=lambda q: key(q["position"])), None

    def _first_site(self, focuses, posts, targets, radius, reserved, plan_areas, gun_range):
        """Try ranked focuses off every planned area, then with the hosting zone relaxed."""
        modes = ("strict", "relaxed") if plan_areas else ("board",)
        for mode in modes:
            for focus in focuses:
                protected = [
                    [
                        [focus["position"]["x"] - 2, focus["position"]["y"] - 2],
                        [focus["position"]["x"] + 2, focus["position"]["y"] + 2],
                    ]
                ]
                strict, relaxed = plan_exclusions(plan_areas, protected)
                if mode == "relaxed" and relaxed == strict:
                    continue
                blocked = relaxed if mode == "relaxed" else strict
                site, error = self._site(focus, posts, targets, radius, reserved, blocked, gun_range)
                if error:
                    return {"error": error, "focus_unit": focus["unit_number"]}
                if site:
                    return {"site": site, "focus": focus, "placement": mode}
        return {}

    def prepare(self, obs, state, reserved, plan_areas=None):
        """Sized post targets; ``plan_areas`` (``site_plan_areas``) is land no new post may take."""
        try:
            facts = self.survey(obs)
            risk = assess_risk(facts, obs["world_id"])
            radius = facts["gun_range"] - 2
            assets = facts["assets"]
            posts = state.get("posts", [])
            live = {g["unit_number"]: g for g in facts.get("guns", [])}
            paid = [
                p for p in posts if p.get("unit_number") in live and p["position"] == live[p["unit_number"]]["position"]
            ]
            # Nothing within the survey radius: the expected attack's sources give the threatened side.
            targets = facts["targets"] or [
                dict(q, health=1, max_health=1, range=0) for q in facts.get("attack_sources") or []
            ]

            raiders = [t["position"] for t in targets if t["type"] == "unit"]

            def rank(asset):
                near = min((_distance(asset["position"], t["position"]) for t in targets), default=10000)
                under_attack = any(_distance(asset["position"], u) <= radius for u in raiders)
                damaged = bool(
                    asset.get("max_health")
                    and asset.get("health") is not None
                    and asset["health"] / asset["max_health"] < 0.95
                )
                density = sum(_distance(asset["position"], a["position"]) <= radius for a in assets)
                return (not under_attack, not damaged, near, -density, asset["unit_number"])

            # A raid can cut the power line beyond the last surviving producer.
            # Include live poles under attack as siting anchors, never as producers.
            anchors = [
                e
                for e in obs.get("entities", [])
                if e.get("name") == "small-electric-pole"
                and e.get("unit_number")
                and any(_distance(e["position"], u) <= 8 for u in raiders)
            ]
            ranked = sorted(assets + anchors, key=rank)
            chosen = []
            additions = []
            focuses = []
            keyed = [
                obs["world_id"],
                risk["level"],
                risk["minimum_posts"],
                [(a["unit_number"], a["position"]) for a in ranked],
                reserved,
            ]
            if plan_areas:
                keyed.append([row["area"] for row in plan_areas])
            intent_key = hashlib.sha256(json.dumps(keyed, sort_keys=True).encode()).hexdigest()
            previous = state.get("adaptive_policy", {})
            by_name = {p["name"]: p for p in posts}
            if (
                previous.get("intent_key") == intent_key
                and len(previous.get("active_posts", [])) == risk["minimum_posts"]
                and all(name in by_name for name in previous["active_posts"])
            ):
                policy = deepcopy(previous)
                policy.update(surveyed_tick=facts["tick"], risk=risk)
                return {"ok": True, "range": facts["gun_range"], "policy": policy, "new_posts": [], "risk": risk}
            # Reuse quiet paid guards even if old geometry covers only part of
            # today's factory. Disclose uncovered assets rather than buy a ninth
            # future post or claim that a reserve guard protects every producer.
            if risk["level"] == 0 and paid:
                chosen = sorted(
                    paid,
                    key=lambda p: (
                        -sum(_distance(p["position"], a["position"]) <= radius for a in assets),
                        min(_distance(p["position"], a["position"]) for a in assets),
                        p["name"],
                    ),
                )[: risk["minimum_posts"]]
            obsolete = []
            for index in range(len(chosen), risk["minimum_posts"]):
                spread = [
                    a for a in ranked if all(_distance(a["position"], q["position"]) > radius for q in focuses)
                ] or [ranked[0]]
                reusable = [
                    p for p in paid if p not in chosen and _distance(p["position"], spread[0]["position"]) <= radius - 3
                ]
                if reusable:
                    focuses.append(spread[0])
                    chosen.append(
                        min(reusable, key=lambda p: (_distance(p["position"], spread[0]["position"]), p["name"]))
                    )
                    continue
                if len(posts) + len(additions) >= 128 and not obsolete:
                    obsolete = _obsolete_plans(state, live.values())
                    posts = [p for p in posts if p["name"] not in obsolete]
                # Keep lost gun identities for reconciliation without charging them
                # against active capacity. Bound the registry including history.
                lost = sum(
                    bool(p.get("lost_unit_numbers"))
                    and not p.get("unit_number")
                    and p.get("deferred_by_policy", False) is True
                    for p in posts
                )
                if len(posts) + len(additions) >= 128 + min(lost, 32):
                    return {"ok": False, "reason": "adaptive_defense_registered_post_budget_reached", "risk": risk}
                found = self._first_site(
                    spread[:FOCUS_TRIES], posts + additions, targets, radius, reserved, plan_areas, facts["gun_range"]
                )
                if found.get("error"):
                    return {"ok": False, "reason": found["error"], "risk": risk, "focus_unit": found["focus_unit"]}
                # When the first focus has no site, another ranked focus may
                # already be protected. Do not buy a duplicate at that focus.
                # Only native site surveys need the FOCUS_TRIES budget. Checking
                # existing live guns against the remaining producers is local.
                alternatives = [found["focus"]] if found.get("site") else spread[1:]
                for focus in alternatives:
                    guards = [
                        p for p in paid if p not in chosen and _distance(p["position"], focus["position"]) <= radius - 3
                    ]
                    if guards:
                        focuses.append(focus)
                        chosen.append(
                            min(guards, key=lambda p: (_distance(p["position"], focus["position"]), p["name"]))
                        )
                        break
                if len(chosen) > index:
                    continue
                if not found.get("site"):
                    return {
                        "ok": False,
                        "reason": "adaptive_defense_no_clear_current_producer_site",
                        "risk": risk,
                        "focus_unit": spread[0]["unit_number"],
                    }
                focus = found["focus"]
                focuses.append(focus)
                suffix = len(by_name) + len(additions) + 1
                prefix = f"adaptive_{focus['unit_number']}_"
                while prefix + str(suffix) in by_name or any(p["name"] == prefix + str(suffix) for p in additions):
                    suffix += 1
                name = prefix + str(suffix)
                post = dict(
                    found["site"],
                    name=name,
                    anchor=deepcopy(focus["position"]),
                    focus=deepcopy(focus["position"]),
                    placement=found["placement"],
                    commissioned=False,
                )
                additions.append(post)
                chosen.append(post)
            covered = [
                a["unit_number"]
                for a in assets
                if any(_distance(a["position"], p["position"]) <= radius - 3 for p in chosen)
            ]
            policy = dict(
                schema_version=1,
                world_id=obs["world_id"],
                catalog_fingerprint=self.catalog.fingerprint,
                surveyed_tick=facts["tick"],
                risk=risk,
                active_posts=[p["name"] for p in chosen],
                focus_units=[a["unit_number"] for a in focuses],
                covered_producer_units=covered,
                uncovered_producer_units=[a["unit_number"] for a in assets if a["unit_number"] not in covered],
                ammo_item="firearm-magazine",
                status="deploy",
                intent_key=intent_key,
            )
            return {
                "ok": True,
                "range": facts["gun_range"],
                "policy": policy,
                "new_posts": additions,
                "risk": risk,
                "obsolete_plans": obsolete,
            }
        except (KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
            return {"ok": False, "reason": "adaptive_defense_policy_unavailable", "detail": str(exc)[:200]}
