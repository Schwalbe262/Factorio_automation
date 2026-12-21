"""Closed loops of coal burners. Only the excess above a restart reserve is output."""

DRILL = "burner-mining-drill"
RESERVE = 6
SIZES = (2, 4, 6)


def layout(size):
    if size not in SIZES:
        raise ValueError("unsupported burner loop size")
    bottom = size - 2
    return [
        [0, 0, 4],
        *[[2, y, 8] for y in range(0, bottom, 2)],
        [2, bottom, 12],
        *[[0, y, 0] for y in range(bottom, 0, -2)],
    ]


SURVEY = """
if keepouts.loop then
 local function fits(x,y)
  local rows={}
  for i,q in ipairs(keepouts.loop) do
   local u,v=x+q[1],y+q[2]
   if keepout_hit(u-1,v-1,u+1,v+1) then return end
   local row={name="burner-mining-drill",position={x=u,y=v},direction=q[3]}
   if not s.can_place_entity{name=row.name,position=row.position,direction=row.direction,force=f} then return end
   local ores=s.find_entities_filtered{area={{u-.99,v-.99},{u+.99,v+.99}},type="resource"}
   if #ores~=4 then return end
   for _,ore in pairs(ores) do if ore.name~="coal" or ore.amount<10 then return end end
   rows[i]=row
  end
  return rows
 end
 local ores=s.find_entities_filtered{position={0,0},radius=384,name="coal",limit=2000}
 table.sort(ores,function(a,b)
  local p,q=a.position,b.position
  local u,v=p.x*p.x+p.y*p.y,q.x*q.x+q.y*q.y
  if u~=v then return u<v end
  if p.x~=q.x then return p.x<q.x end
  return p.y<q.y
 end)
 for i,ore in ipairs(ores) do
  if i>256 then break end
  local loop=fits(math.floor(ore.position.x),math.floor(ore.position.y))
  if loop then return {ok=true,loop=loop} end
 end
end
"""


def _point(e):
    p = e["position"]
    return p["x"], p["y"]


def mark_rings(cells):
    """The native survey already restricts these drills to a single live coal patch type."""
    drills = {
        _point(c["drill"]): c
        for c in cells
        if not c.get("direct_belt")
        and not c.get("receiver")
        and c.get("remaining", 0) > 0
        and c.get("drill", {}).get("name") == DRILL
        and c.get("drop_position")
    }
    for start in drills:
        path = []
        here = start
        while here in drills and here not in path and len(path) < max(SIZES):
            path.append(here)
            drop = drills[here]["drop_position"]
            here = next(
                (p for p in drills if p != here and abs(p[0] - drop["x"]) < 1 and abs(p[1] - drop["y"]) < 1), None
            )
        if here == start and len(path) in SIZES:
            drills[start]["coal_ring"] = [drills[p]["drill"] for p in path]
    return cells


def harvest(obs, cells, minimum):
    if not obs.get("world_id"):
        return None
    live = {_point(e): e for e in obs.get("entities", []) if e.get("name") == DRILL and e.get("unit_number")}
    best = None
    for cell in cells:
        ring = cell.get("coal_ring")
        if not ring or not all(_point(q) in live for q in ring):
            continue
        peers = [live[_point(q)] for q in ring]
        if any(e.get("direction") != q["direction"] for e, q in zip(peers, ring)):
            continue
        count = min(50, (peers[0].get("inventory") or {}).get("coal", 0) - RESERVE)
        if count < minimum or (best and best["count"] >= count):
            continue
        best = dict(
            type="take",
            name=DRILL,
            item="coal",
            inventory="fuel",
            count=count,
            world_id=obs["world_id"],
            position=peers[0]["position"],
            unit_number=peers[0]["unit_number"],
            coal_ring=[dict(position=e["position"], unit_number=e["unit_number"]) for e in peers],
            reason="collect surplus coal from a closed burner circuit",
        )
    return best


TAKE_GUARD = """
if x.coal_ring then
 local ring=x.coal_ring
 if not d or x.world_id~=d.world_id or x.inventory~="fuel" or x.item~="coal" or e.name~="burner-mining-drill"
  or (#ring~=2 and #ring~=4 and #ring~=6) or e.unit_number~=x.unit_number or ring[1].unit_number~=e.unit_number
  then return failure("coal_ring_source_changed") end
 local seen={}
 for i,q in ipairs(ring) do
  local drill=target(q.position,"burner-mining-drill")
  if not drill or drill.force~=f or drill.unit_number~=q.unit_number or seen[drill.unit_number]
   then return failure("coal_ring_drill_changed") end
  seen[drill.unit_number]=true
  local p=drill.drop_position
  local dest=ring[i%#ring+1].position
  if math.abs(p.x-dest.x)>=1 or math.abs(p.y-dest.y)>=1 then return failure("coal_ring_open") end
  local c=drill.position
  local ores=s.find_entities_filtered{area={{c.x-0.99,c.y-0.99},{c.x+0.99,c.y+0.99}},type="resource"}
  if #ores==0 then return failure("coal_ring_depleted") end
  for _,ore in pairs(ores) do if ore.name~="coal" then return failure("coal_ring_mixed") end end
 end
 local source=e.get_fuel_inventory()
 local n=math.min(x.count,50,inv.get_insertable_count("coal"),source.get_item_count{name="coal",quality="normal"}-%d)
 if n<1 then return success{status="waiting",moved=0} end
 local removed=source.remove{name="coal",quality="normal",count=n}
 local moved=inv.insert{name="coal",quality="normal",count=removed}
 if moved<removed then source.insert{name="coal",quality="normal",count=removed-moved} end
 return success{status=moved>0 and "succeeded" or "waiting",moved=moved}
end
""".replace("-%d", "-" + str(RESERVE))
