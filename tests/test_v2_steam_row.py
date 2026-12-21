import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from factorio_agent import mine_trunk, steam_row
from factorio_agent.core.factory_templates import DIRECTIONS, build_template
from factorio_agent.steam_layout import adjacent_layouts, plant_frame, overlaps, water_connected


class SteamRow(unittest.TestCase):
    def test_turn_from_coal_approach_uses_short_boiler_outlet(self):
        for rotation in DIRECTIONS:
            frame = dict(anchor=dict(x=15.5, y=20.5), rotation=rotation)
            core = build_template("steam_bank", **frame, coal_entry="east")
            belt = steam_row.entity("transport-belt", *steam_row.world_point(frame, 0, 4), rotation)
            rows = [e for e in core["entities"] if e["name"] != "transport-belt"] + [belt]
            [(layout, found)] = steam_row.outlet_banks(core, [belt], rows)
            self.assertEqual(found["coal_port"]["position"], belt["position"])
            self.assertEqual(layout["rotation"], (rotation + 4) % 16)
            pipes = [e for e in found["entities"] if e["name"] == "pipe"]
            self.assertEqual(len(pipes), 2)
            self.assertFalse(any(e["name"] == "transport-belt" for e in found["entities"]))
            blocker = dict(pipes[0], name="small-electric-pole")
            self.assertFalse(list(steam_row.outlet_banks(core, [belt], rows + [blocker])))

    def test_flush_reverse_bank_picks_up_from_a_downstream_turn(self):
        for rotation in DIRECTIONS:
            base = build_template("steam_bank", anchor={"x": 10.5, "y": 20.5}, rotation=rotation, coal_entry="east")
            frame = plant_frame(base)
            base["layout"] = dict(kind="feeder_bank", coal_entry="shared")
            base["entities"] = [e for e in base["entities"] if e["name"] not in ("transport-belt", "pipe")]
            leg = [
                steam_row.entity("transport-belt", *steam_row.world_point(frame, -i, 3), (rotation + 12) % 16)
                for i in range(4)
            ]
            leg[-1]["direction"] = (rotation + 8) % 16
            rows = base["entities"] + leg
            layout, found = steam_row.compact_bank(frame, base, rows, shared_leg=leg, reverse=True)
            self.assertEqual(found["coal_port"]["position"], leg[-1]["position"])
            self.assertEqual(found["coal_port"]["facing"], leg[-1]["direction"])
            self.assertFalse(overlaps(rows, found["entities"]))
            self.assertTrue(water_connected(rows + found["entities"], layout["old_boiler"], found["boiler"]))
            poles = {steam_row.xy(e) for e in found["entities"] if e["name"] == "small-electric-pole"}
            self.assertEqual(poles, {steam_row.world_point(frame, -5, y) for y in (0, -4, -8)})
            leg[1]["direction"] = rotation
            self.assertIsNone(steam_row.compact_bank(frame, base, rows, shared_leg=leg, reverse=True))

    def test_transverse_water_link_shares_existing_poles_in_each_rotation(self):
        for rotation in DIRECTIONS:
            frame = dict(anchor=dict(x=20.5, y=10.5), rotation=rotation)
            boiler = steam_row.entity("boiler", *steam_row.world_point(frame, 12, -2.5), rotation)
            header = [steam_row.entity("pipe", *steam_row.world_point(frame, x, -2)) for x in (9, 10)]
            belt = steam_row.entity("transport-belt", 20.5, 10.5, (rotation + 4) % 16)
            pole = steam_row.entity("small-electric-pole", *steam_row.world_point(frame, 2, -3))
            core = dict(entities=[boiler, *header])
            rows = [*core["entities"], belt, pole]
            self.assertFalse(list(steam_row.parallel_banks(core, [belt], rows)))
            poles = {steam_row.xy(pole)}
            [(_, found)] = steam_row.parallel_banks(core, [belt], rows, live_poles=poles)
            self.assertNotIn(pole, found["entities"])
            [pair] = found["fluid_underground_pairs"]
            self.assertEqual(pair["span"], 6)
            self.assertEqual(pair["direction"], (rotation - 4) % 16)
            self.assertTrue(water_connected(rows + found["entities"], boiler, found["boiler"], [pair]))
            blocker = steam_row.entity("pipe-to-ground", *steam_row.world_point(frame, 5, -2))
            self.assertFalse(list(steam_row.parallel_banks(core, [belt], rows + [blocker], live_poles=poles)))

    def test_underground_mouth_has_one_surface_opening_next_to_engine(self):
        from factorio_agent.steam_layout import fluid_conflicts

        engine = steam_row.entity("steam-engine", 10.5, 10.5, 4)
        for direction in DIRECTIONS:
            mouth = steam_row.entity("pipe-to-ground", 10.5, 12.5, direction)
            self.assertEqual(bool(fluid_conflicts([mouth], [engine])), direction == 0)
        self.assertTrue(fluid_conflicts([steam_row.entity("pipe", 10.5, 12.5)], [engine]))

    def test_bank_between_parallel_header_and_coal_feed(self):
        for rotation in DIRECTIONS:
            frame = dict(anchor=dict(x=10.5, y=20.5), rotation=rotation)
            for sign in (-1, 1):
                side = sign * 3
                boiler = steam_row.entity("boiler", *steam_row.world_point(frame, sign * 5, -17.5), rotation)
                pipe = steam_row.entity("pipe", *steam_row.world_point(frame, side, -17))
                core = dict(entities=[boiler, pipe])
                for turn in (4, 12):
                    belt = steam_row.entity("transport-belt", 10.5, 20.5, (rotation + turn) % 16)
                    existing = [boiler, pipe, belt]
                    [(layout, found)] = steam_row.parallel_banks(core, [belt], existing)
                    self.assertEqual(found["coal_port"]["position"], belt["position"])
                    self.assertEqual(found["coal_port"]["facing"], belt["direction"])
                    self.assertFalse(overlaps(existing, found["entities"]))
                    pairs = found["fluid_underground_pairs"]
                    self.assertEqual(pairs[0]["direction"], (rotation + 8) % 16)
                    self.assertEqual(pairs[0]["span"], 10)
                    self.assertTrue(
                        water_connected(existing + found["entities"], layout["old_boiler"], found["boiler"], pairs)
                    )
                    for name, x, y in (
                        ("pipe-to-ground", side, -10),
                        ("pipe", side + sign, -4),
                        ("transport-belt", 0, -3),
                    ):
                        block = steam_row.entity(name, *steam_row.world_point(frame, x, y))
                        self.assertFalse(list(steam_row.parallel_banks(core, [belt], existing + [block])))

    def test_offset_header_clears_pole_without_another_coal_tap(self):
        for rotation in DIRECTIONS:
            frame = dict(anchor=dict(x=10.5, y=20.5), rotation=rotation)

            def at(name, x, y, d=0, frame=frame):
                return steam_row.entity(name, *steam_row.world_point(frame, x, y), d)

            for sign in (-1, 1):
                for depth in (14, 15, 16):
                    boiler = at("boiler", sign * (depth + 2), -1.5, rotation)
                    pipe = at("pipe", sign * depth, -1)
                    core = dict(entities=[boiler, pipe])
                    belt = at("transport-belt", 0, 0, (rotation + 4) % 16)
                    pole = at("small-electric-pole", sign * 3, -2)
                    existing = [boiler, pipe, belt, pole]
                    [(layout, found)] = steam_row.parallel_banks(core, [belt], existing)
                    self.assertEqual(found["coal_port"]["position"], belt["position"])
                    self.assertFalse(overlaps(existing, found["entities"]))
                    self.assertFalse(any(e["name"] == "transport-belt" for e in found["entities"]))
                    pairs = found["fluid_underground_pairs"]
                    self.assertTrue(
                        water_connected(existing + found["entities"], layout["old_boiler"], found["boiler"], pairs)
                    )
                    block = at("pipe-to-ground", sign * 6, -1)
                    self.assertFalse(list(steam_row.parallel_banks(core, [belt], existing + [block])))

    def test_parallel_water_header_under_live_feed(self):
        for rotation in DIRECTIONS:
            frame = dict(anchor=dict(x=10.5, y=20.5), rotation=rotation)
            boiler = steam_row.entity("boiler", *steam_row.world_point(frame, -5, 10.5), rotation)
            inlet = steam_row.entity("pipe", *steam_row.world_point(frame, -3, 11))
            pipe = steam_row.entity("pipe", *steam_row.world_point(frame, -2, 11))
            core = dict(entities=[boiler, inlet, pipe])
            for turn in (4, 12):
                belt = steam_row.entity("transport-belt", 10.5, 20.5, (rotation + turn) % 16)
                existing = [boiler, inlet, pipe, belt]
                options = list(steam_row.parallel_banks(core, [belt], existing))
                self.assertEqual(len(options), 1)
                layout, found = options[0]
                self.assertEqual(found["coal_port"]["position"], belt["position"])
                self.assertFalse(overlaps(existing, found["entities"]))
                pairs = found["fluid_underground_pairs"]
                self.assertEqual(pairs[0]["span"], 10)
                self.assertTrue(
                    water_connected(existing + found["entities"], layout["old_boiler"], found["boiler"], pairs)
                )
                for name, x, y in (("pipe-to-ground", -2, 4), ("pipe", -1, 10), ("transport-belt", 0, -1)):
                    block = steam_row.entity(name, *steam_row.world_point(frame, x, y))
                    self.assertFalse(list(steam_row.parallel_banks(core, [belt], existing + [block])))

    def test_turn_under_shared_fuel_at_a_water_elbow(self):
        for d in DIRECTIONS:
            frame = dict(anchor=dict(x=10.5, y=20.5), rotation=d)
            for side in (1, -1):
                boiler = steam_row.entity("boiler", *steam_row.world_point(frame, -1.5, 0), (d + 4) % 16)
                pipe = steam_row.entity("pipe", *steam_row.world_point(frame, -2, 2 * side))
                belt = steam_row.entity("transport-belt", 10.5, 20.5, d)
                core = dict(entities=[boiler, pipe])
                existing = core["entities"] + [belt]
                options = list(steam_row.corner_banks(core, [belt], existing))
                self.assertEqual(len(options), 1)
                layout, found = options[0]
                self.assertEqual(found["coal_port"]["position"], belt["position"])
                self.assertFalse(any(e["name"] == "transport-belt" for e in found["entities"]))
                pair = found["fluid_underground_pairs"][0]
                self.assertEqual(pair["span"], 2)
                args = (existing + found["entities"], boiler, found["boiler"])
                self.assertTrue(water_connected(*args, [pair]))
                self.assertFalse(water_connected(*args))
                block = steam_row.entity("pipe-to-ground", *pair["first"], d)
                self.assertFalse(list(steam_row.corner_banks(core, [belt], existing + [block])))
                self.assertFalse(list(steam_row.corner_banks(core, [], existing)))

    def test_feeder_bank_uses_owned_belt_and_unobstructed_water_crossing(self):
        for d in DIRECTIONS:
            frame = dict(anchor=dict(x=10.5, y=20.5), rotation=d)
            x, y = steam_row.world_point(frame, 6, -19)
            base = build_template("steam_bank", anchor=dict(x=x, y=y), rotation=(d + 8) % 16, coal_entry="east")
            belt = steam_row.entity("transport-belt", 10.5, 20.5, d)
            existing = base["entities"] + [belt]
            options = list(steam_row.feeder_banks(base, [belt], existing))
            self.assertTrue(options)
            self.assertFalse(list(steam_row.feeder_banks(base, [], existing)))
            blockers = []
            for layout, found in options:
                self.assertEqual(found["coal_port"]["position"], belt["position"])
                self.assertFalse(overlaps(existing, found["entities"]))
                pairs = found["fluid_underground_pairs"]
                self.assertTrue(
                    water_connected(existing + found["entities"], layout["old_boiler"], found["boiler"], pairs)
                )
                a, b = pairs[0]["first"], pairs[0]["last"]
                blockers.append(steam_row.entity("pipe-to-ground", (a[0] + b[0]) / 2, (a[1] + b[1]) / 2, d))
            self.assertFalse(list(steam_row.feeder_banks(base, [belt], existing + blockers)))

    def test_mirror_across_owned_return_belt_shares_both_water_and_fuel(self):
        for rotation in DIRECTIONS:
            base = build_template("steam_bank", anchor={"x": 10.5, "y": 20.5}, rotation=rotation, coal_entry="west")
            base["layout"] = dict(coal_entry="west")
            frame = plant_frame(base)
            feed = [
                steam_row.entity("transport-belt", *steam_row.world_point(frame, i, 4), (rotation + 12) % 16)
                for i in range(-4, 6)
            ]
            rows = base["entities"] + feed
            self.assertIsNone(steam_row.mirrored_bank(frame, base, rows))
            self.assertIsNone(steam_row.mirrored_bank(frame, base, rows, return_feed=[]))
            _, mirror = steam_row.mirrored_bank(frame, base, rows, return_feed=feed)
            self.assertEqual(mirror["coal_port"]["position"], feed[4]["position"])
            self.assertEqual(mirror["fluid_underground_pairs"][0]["span"], 3)
            self.assertFalse(overlaps(rows, mirror["entities"]))
            _, compact = steam_row.compact_bank(frame, base, rows)
            core = compact["bank"]
            core["layout"] = dict(coal_entry="west")
            existing = rows + mirror["entities"] + compact["entities"]
            _, second = steam_row.mirrored_bank(
                plant_frame(core), core, existing, sibling=mirror["boiler"], return_feed=feed
            )
            self.assertFalse(overlaps(existing, second["entities"]))
            other = mirror["bank"]
            other["layout"] = dict(coal_entry="shared")
            old = existing + second["entities"]
            opposite = plant_frame(other)
            self.assertIsNone(steam_row.compact_bank(opposite, other, old, shared_leg=feed[1:]))
            _, third = steam_row.compact_bank(opposite, other, old, shared_leg=feed)
            self.assertEqual(third["coal_port"]["position"], feed[0]["position"])
            self.assertFalse(any(e["name"] == "transport-belt" for e in third["entities"]))
            self.assertFalse(overlaps(old, third["entities"]))

    def test_extend_shared_feed_on_water_inlet_side(self):
        for rotation in DIRECTIONS:
            base = build_template("steam_bank", anchor={"x": 10.5, "y": 20.5}, rotation=rotation, coal_entry="east")
            frame = plant_frame(base)
            base["layout"] = dict(kind="feeder_bank", coal_entry="shared")
            base["entities"] = [e for e in base["entities"] if e["name"] not in ("transport-belt", "pipe")]
            for turn in (4, 12):
                leg = [
                    steam_row.entity("transport-belt", *steam_row.world_point(frame, i, 3), (rotation + turn) % 16)
                    for i in range(-4, 1)
                ]
                inlet = steam_row.entity("pipe", *steam_row.world_point(frame, -2, 1))
                pole = steam_row.entity("small-electric-pole", *steam_row.world_point(frame, -2, 0))
                rows = base["entities"] + leg + [inlet, pole]

                def option(feed, live):
                    return steam_row.reverse_bank(frame, base, rows, feed, live)

                poles = {steam_row.xy(pole)}
                self.assertIsNone(option(leg, set()))
                self.assertIsNone(option(leg[:2] + leg[3:], poles))
                layout, found = option(leg, poles)
                self.assertEqual(found["coal_port"]["position"], leg[0]["position"])
                self.assertFalse(overlaps(rows, found["entities"]))
                self.assertTrue(water_connected(rows + found["entities"], layout["old_boiler"], found["boiler"]))
                self.assertEqual(sum(e["name"] == "small-electric-pole" for e in found["entities"]), 2)
                self.assertFalse(any(e["name"] in ("pipe", "transport-belt") for e in found["entities"]))
                more = [
                    steam_row.entity("transport-belt", *steam_row.world_point(frame, i, 3), (rotation + turn) % 16)
                    for i in range(-8, -4)
                ]
                second = dict(entities=found["entities"], layout=dict(kind="compact_bank", coal_entry="shared"))
                existing = rows + found["entities"] + more
                _, third = steam_row.reverse_bank(plant_frame(second), second, existing, more + leg, poles)
                self.assertTrue(water_connected(existing + third["entities"], layout["old_boiler"], third["boiler"]))
                self.assertEqual(third["coal_port"]["position"], more[0]["position"])

    def test_shared_feeder_can_extend_against_incoming_coal_without_replacing_belts(self):
        for rotation in DIRECTIONS:
            base = build_template("steam_bank", anchor={"x": 10.5, "y": 20.5}, rotation=rotation, coal_entry="east")
            frame = plant_frame(base)
            base["layout"] = dict(kind="feeder_bank", coal_entry="shared")
            base["entities"] = [e for e in base["entities"] if e["name"] not in ("transport-belt", "pipe")]
            leg = [
                steam_row.entity("transport-belt", *steam_row.world_point(frame, i, 3), (rotation + 12) % 16)
                for i in range(5)
            ]
            rows = base["entities"] + leg
            _, found = steam_row.compact_bank(frame, base, rows, shared_leg=leg)
            self.assertEqual(found["coal_port"]["position"], leg[-1]["position"])
            self.assertFalse(overlaps(rows, found["entities"]))
            self.assertFalse(any(e["name"] == "transport-belt" for e in found["entities"]))
            leg[2]["direction"] = rotation
            self.assertIsNone(steam_row.compact_bank(frame, base, rows, shared_leg=leg))

    def test_short_inlet_feeds_third_boiler_at_near_edge(self):
        for rotation in DIRECTIONS:
            base = build_template("steam_bank", anchor={"x": 10.5, "y": 20.5}, rotation=rotation, coal_entry="east")
            base["layout"] = dict(coal_entry="east")
            frame = plant_frame(base)
            rows = base["entities"]
            _, sibling = steam_row.compact_bank(frame, base, rows)
            core = dict(entities=sibling["entities"], layout=dict(kind="compact_bank", coal_entry="shared"))
            second = plant_frame(core)
            leg = [
                steam_row.entity("transport-belt", *steam_row.world_point(second, i, 3), (rotation + 12) % 16)
                for i in (1, 2)
            ]
            feed = rows + leg
            existing = feed + core["entities"]
            _, third = steam_row.compact_bank(second, core, existing, shared_leg=feed)
            arm = next(e for e in third["entities"] if e["name"] == "burner-inserter")
            self.assertEqual(steam_row.xy(arm), steam_row.world_point(second, 2, 2))
            self.assertEqual(arm.get("direction", 0), (rotation + 8) % 16)
            self.assertEqual(third["coal_port"]["position"], leg[-1]["position"])
            self.assertFalse(overlaps(existing, third["entities"]))
            self.assertTrue(water_connected(existing + third["entities"], sibling["boiler"], third["boiler"]))
            self.assertFalse(any(e["name"] in ("transport-belt", "pipe") for e in third["entities"]))
            self.assertIsNone(steam_row.compact_bank(second, core, existing, shared_leg=feed[:-1]))
            leg[0]["direction"] = rotation
            self.assertIsNone(steam_row.compact_bank(second, core, existing, shared_leg=feed))

    def test_second_mirror_takes_sibling_water_without_recutting_coal(self):
        for rotation in DIRECTIONS:
            base = build_template("steam_bank", anchor={"x": 10.5, "y": 20.5}, rotation=rotation, coal_entry="west")
            base["layout"] = dict(coal_entry="west")
            rows = base["entities"]
            frame = plant_frame(base)
            _, mirror = steam_row.mirrored_bank(frame, base, rows)
            _, compact = steam_row.compact_bank(frame, base, rows)
            core = compact["bank"]
            core["layout"] = dict(coal_entry="west")
            frame = plant_frame(core)
            old = rows + mirror["entities"] + compact["entities"]
            old.append(steam_row.entity("small-electric-pole", *steam_row.world_point(frame, -2, 6)))
            sibling = mirror["boiler"]
            layout, found = steam_row.mirrored_bank(frame, core, old, sibling=sibling)
            self.assertEqual(layout["old_boiler"], sibling)
            self.assertFalse(overlaps(found["entities"], old))
            self.assertTrue(water_connected(old + found["entities"], sibling, found["boiler"]))
            self.assertFalse(any(e["name"] in ("transport-belt", "pipe-to-ground") for e in found["entities"]))
            self.assertIsNone(steam_row.mirrored_bank(frame, core, old, sibling=compact["boiler"]))

    def test_shared_feed_only_uses_empty_belt_space(self):
        belt = steam_row.entity("transport-belt", 3.5, 4.5, 4)
        mirror = dict(reserved_area=[[2, 3], [6, 5]], entities=[steam_row.entity("burner-inserter", 4.5, 4.5)])
        self.assertTrue(steam_row.shared_feed_clear([belt], mirror))
        self.assertFalse(steam_row.shared_feed_clear([dict(belt, name="pipe")], mirror))
        self.assertFalse(steam_row.shared_feed_clear([dict(belt, position=dict(x=4.5, y=4.5))], mirror))

    def test_compact_pair_on_existing_east_inlet_needs_no_new_belt_or_poles(self):
        from factorio_agent.steam_layout import tiles, world_point

        for rotation in DIRECTIONS:
            core = build_template("steam_bank", anchor={"x": 10.5, "y": 20.5}, rotation=rotation, coal_entry="east")
            core["layout"] = dict(coal_entry="east")
            frame = plant_frame(core)
            rows = core["entities"]
            layout, found = steam_row.compact_bank(frame, core, rows)
            self.assertEqual(found["entry"], "shared")
            self.assertEqual(steam_row.xy(found["coal_port"]), world_point(frame, 4, 3))
            fresh = found["entities"]
            self.assertFalse(tiles(rows) & tiles(fresh))
            self.assertFalse(any(e["name"] in ("transport-belt", "small-electric-pole") for e in fresh))
            self.assertTrue(water_connected(rows + fresh, layout["old_boiler"], found["boiler"]))
            belt = next(e for e in rows if steam_row.xy(e) == world_point(frame, 2, 3))
            belt["direction"] = (rotation + 4) % 16
            self.assertIsNone(steam_row.compact_bank(frame, core, rows))
            rows.remove(belt)
            self.assertIsNone(steam_row.compact_bank(frame, core, rows))

    def test_repeat_compact_water_and_coal_row_without_moving_any_paid_equipment(self):
        from factorio_agent.steam_layout import tiles, world_point

        for rotation in DIRECTIONS:
            core = build_template("steam_bank", anchor={"x": 10.5, "y": 20.5}, rotation=rotation, coal_entry="west")
            core["layout"] = dict(coal_entry="west")
            frame = plant_frame(core)
            rows = list(core["entities"])
            first = next(e for e in rows if e["name"] == "boiler")
            offset = 0
            for pitch in (4, 3, 4, 3):
                layout, found = steam_row.compact_bank(plant_frame(core), core, rows)
                self.assertEqual(layout["pitch"], pitch)
                fresh = found["entities"]
                self.assertFalse(tiles(rows) & tiles(fresh))
                self.assertEqual(sum(e["name"] == "pipe" for e in fresh), int(pitch == 4))
                self.assertEqual(sum(e["name"] == "small-electric-pole" for e in fresh), 3 if pitch == 3 else 0)
                offset += pitch
                rows.extend(fresh)
                self.assertTrue(water_connected(rows, first, found["boiler"]))
                self.assertTrue(water_connected(rows, found["boiler"], first))
                core = dict(entities=fresh, ports=[found["coal_port"]], layout=dict(coal_entry=found["entry"]))
            belts = {steam_row.xy(e) for e in rows if e["name"] == "transport-belt"}
            self.assertEqual(belts, {world_point(frame, x, 3) for x in range(-4, offset + 1)})
            self.assertEqual(sum(e["name"] == "steam-engine" for e in rows), 10)

    def test_mirror_shares_exact_feed_tile_and_crosses_under_it_in_all_rotations(self):
        from factorio_agent.steam_layout import tiles, world_point

        for rotation in DIRECTIONS:
            for entry in ("west", "east", "south"):
                core = build_template("steam_bank", anchor={"x": 10.5, "y": 20.5}, rotation=rotation, coal_entry=entry)
                core["layout"] = {"coal_entry": entry}
                frame = plant_frame(core)
                rows = core["entities"]
                result = steam_row.mirrored_bank(frame, core, rows)
                if entry == "south":
                    self.assertIsNone(result)
                    continue
                layout, found = result
                fresh = found["entities"]
                self.assertFalse(tiles(rows) & tiles(fresh))
                self.assertEqual(sum(e["name"] == "steam-engine" for e in fresh), 2)
                self.assertNotIn("transport-belt", [e["name"] for e in fresh])
                self.assertEqual(steam_row.xy(found["coal_port"]), world_point(frame, 0, 3))
                arm = next(e for e in fresh if e["name"] == "burner-inserter")
                self.assertEqual(steam_row.xy(arm), world_point(frame, 0, 4))
                self.assertEqual(arm.get("direction", 0), rotation)
                args = rows + fresh, layout["old_boiler"], found["boiler"]
                self.assertFalse(water_connected(*args))
                self.assertTrue(water_connected(*args, found["fluid_underground_pairs"]))
                self.assertIsNone(steam_row.mirrored_bank(frame, core, rows + fresh))

    def test_only_extend_downstream_in_all_rotations(self):
        for rotation in DIRECTIONS:
            for entry, side in (("west", 1), ("east", -1), ("south", None)):
                core = build_template("steam_bank", anchor={"x": 10.5, "y": 20.5}, rotation=rotation, coal_entry=entry)
                core["layout"] = {"coal_entry": entry}
                valid = []
                for layout in adjacent_layouts(plant_frame(core), core, core["entities"]):
                    for found in layout["variants"]:
                        links = steam_row.bridge(core, found, layout["side"])
                        if links:
                            self.assertEqual(len(links), 3)
                            self.assertFalse(overlaps(links, core["entities"] + found["entities"]))
                            underground = steam_row.buried_bridge(found, core["entities"])
                            if side == -1:  # the previous bank already owns three inlet pipes
                                self.assertIsNone(underground)
                                valid.append(layout["side"])
                                continue
                            self.assertIsNotNone(underground)
                            self.assertTrue(
                                water_connected(
                                    core["entities"] + underground["entities"],
                                    layout["old_boiler"],
                                    found["boiler"],
                                    underground["fluid_underground_pairs"],
                                )
                            )
                            self.assertIsNone(steam_row.buried_bridge(found, underground["entities"]))
                            valid.append(layout["side"])
                self.assertEqual(valid, [side] if side else [])

    @patch("factorio_agent.mine_trunk.tap_standing", return_value=True)
    def test_shared_demand_is_idempotent_and_capped(self, standing):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            tap = dict(trunk="coal", name="first", entities=[], built=True, demand_per_minute=27)
            mine_trunk.record_tap(root, "w", tap)
            for _ in range(2):
                self.assertIsNone(steam_row.register(root, {"world_id": "w"}, tap, "second", 27))
            trunk = mine_trunk.ledger(root, "w")["trunks"]["coal"]
            self.assertEqual(trunk["shared_boilers"], {"second": {"tap": "first", "rate": 27}})
            self.assertFalse(steam_row.available(trunk, tap, "third", mine_trunk.belt_rate() / 2 - 27))
            standing.return_value = False
            self.assertEqual(steam_row.register(root, {"world_id": "w"}, tap, "third", 27)["status"], "blocked")
