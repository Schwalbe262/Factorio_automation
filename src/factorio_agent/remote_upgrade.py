"""A single paid replacement on a commissioned remote plate feed."""

from . import planned_tap
from .furnace_upgrade import PaidFurnaceReplacement, _replan, _revision, upgrade_ready
from .steel_production import smelting_rates
from .transport import xy


class RemoteReplacement(PaidFurnaceReplacement):
    def __init__(self, controller):
        self.ctl = controller
        self.game, self.builder, self.state = controller.game, controller.builder, controller.state

    def step(self, obs):
        ctl, state = self.ctl, self.state
        if state.get("remote_upgrade_receipt"):
            return None
        actual = ctl._live(obs)
        feed = state["taps"][0]
        pending = state.get("remote_replacement")
        published = (ctl._board(obs) or {}).get("blocks", {}).get(ctl.kind.owner)
        revisions = {_revision(state["plan"])}
        if pending:
            revisions.add(pending["previous_revision"])
        if not published or published.get("owner") != "remote_smelting" or _revision(published) not in revisions:
            return dict(status="blocked", reason="remote_upgrade_publication_changed")
        if not pending:
            if state.get("phase") != "verified" or not feed.get("built") or feed.get("awaiting_delivery"):
                return dict(status="blocked", reason="remote_upgrade_requires_commissioned_feed")
            if not (obs.get("enabled_recipes") or {}).get("steel-furnace"):
                return dict(status="blocked", reason="remote_steel_furnace_locked")
            specs = [e for row in state["bank"]["producer_rows"].values() for e in row]
            if len(specs) < 2 or any(e["name"] != "stone-furnace" for e in specs):
                return dict(status="blocked", reason="remote_upgrade_requires_parallel_stone_rows")
            raw = ctl.kind.raw
            stone = smelting_rates(ctl.catalog, raw, ctl.kind.product, len(specs))
            steel = smelting_rates(ctl.catalog, raw, ctl.kind.product, 2, "steel-furnace")
            rated = dict(stone, furnace_mix={"stone-furnace": len(specs) - 1, "steel-furnace": 1})
            for key in ("raw_per_minute", "product_per_minute", "coal_per_minute_at_max_catalog_usage", "burner_watts"):
                rated[key] += steel[key] / 2 - stone[key] / len(specs)
            rated["crafting_speed"] = (stone["crafting_speed"] * (len(specs) - 1) + steel["crafting_speed"]) / len(
                specs
            )
            from .remote_smelting import feed_capacity

            supply = feed_capacity(rated, state["ore_per_minute"])
            if (
                feed.get("supply_per_minute") != stone["product_per_minute"]
                or supply <= feed["supply_per_minute"]
                or rated["burner_watts"] > stone["burner_watts"]
            ):
                return dict(status="blocked", reason="remote_upgrade_no_funded_gain")
            if not self._normal_stock():
                return self._acquire_replacement(obs)
            if not ctl.proof(obs):
                return dict(status="waiting", reason="remote_upgrade_awaits_existing_delivery")
            ready = [actual.get((e["name"], *xy(e))) for e in specs]
            ready = [e for e in ready if upgrade_ready(e, raw) and e.get("unit_number") and not e.get("direction", 0)]
            if len(ready) < 2:
                return dict(status="waiting", reason="remote_upgrade_needs_parallel_production")
            target = ready[0]
            check = ctl.check(
                self.game,
                self.builder,
                obs,
                [dict(name="steel-furnace", position=target["position"], direction=0)],
                ignored_units=(target["unit_number"],),
            )
            if not check.get("ok"):
                return dict(status="blocked", reason="remote_upgrade_preflight_failed", preflight=check)
            pending = dict(
                name="stone-furnace",
                direction=0,
                position=target["position"],
                unit_number=target["unit_number"],
                rated=rated,
                supply=supply,
                previous=feed["supply_per_minute"],
                previous_revision=_revision(state["plan"]),
            )
            for key in ("bank", "plan"):
                state[key] = _replan(state[key], {xy(target)})
            state.update(phase="remote_upgrade", remote_replacement=pending)
            ctl._save()
        blocked = ctl._publish(obs)
        if blocked:
            return blocked
        old = actual.get(("stone-furnace", *xy(pending)))
        new = actual.get(("steel-furnace", *xy(pending)))
        if old:
            if (
                old.get("unit_number") != pending["unit_number"]
                or old.get("direction", 0)
                or pending.get("replacement_unit")
            ):
                return dict(status="blocked", reason="remote_upgrade_target_changed")
            if not self._normal_stock():
                return self._acquire_replacement(obs)
            if not any(
                xy(e) != xy(old) and upgrade_ready(actual.get((e["name"], *xy(e))), ctl.kind.raw)
                for row in state["bank"]["producer_rows"].values()
                for e in row
            ):
                return dict(status="waiting", reason="remote_upgrade_needs_parallel_production")
            return self._mine(pending, obs["world_id"])
        if not new:
            if pending.get("replacement_unit"):
                return dict(status="blocked", reason="remote_replacement_lost")
            if not self._normal_stock():
                return self._acquire_replacement(obs)
            spec = dict(name="steel-furnace", position=pending["position"], direction=0)
            if not self.builder.can_place([spec]).get("ok"):
                recovery = self._recover_gap_spill(obs, pending)
                if recovery and recovery.get("type") == "build_furnace_gap":
                    recovery["remote"] = True
                return recovery or dict(status="blocked", reason="remote_replacement_gap_obstructed")
            return dict(spec, type="build", item="steel-furnace", reason="install the prepaid remote furnace")
        if (
            not new.get("unit_number")
            or new["unit_number"] == pending["unit_number"]
            or new.get("direction", 0)
            or new["unit_number"] != pending.get("replacement_unit", new["unit_number"])
        ):
            return dict(status="blocked", reason="remote_replacement_identity_changed")
        if not pending.get("replacement_unit"):
            pending["replacement_unit"] = new["unit_number"]
            ctl._save()
        if not pending.get("produced"):
            if new.get("products_finished", 0) > 0:
                pending["produced"] = True
                ctl._delivery_sample = ctl._port_sample = None
                ctl._save()
            return dict(status="waiting", reason="remote_replacement_awaits_output")
        if not ctl.proof(obs):
            return dict(status="waiting", reason="remote_replacement_awaits_delivery")
        updated = dict(feed, supply_per_minute=pending["supply"])
        blocked = planned_tap.publish(
            ctl.root, obs["world_id"], [updated], confirm_feed=True, previous_supply=pending["previous"]
        )
        if blocked:
            return blocked
        feed.update(updated)
        state.update(phase="verified", rated=pending["rated"], remote_upgrade_receipt=state.pop("remote_replacement"))
        ctl._save()
        return None
