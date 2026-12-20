"""One-time native intake circuit and a landing pad request for legacy surplus."""

from .orbital_cycle import _BOUND

CHECK = (
    _BOUND
    + r"""
local row=d.orbital_smelter
local record=d.orbital_return
if not row or not row.wired or not project or not project.wired or row.hub~=h.unit_number or not record
 or record.platform~=platform.index then return failure("intake_smelter_unbound")end
if row.intake then return success{status="succeeded"}end
local pad=game.surfaces.nauvis.find_entities_filtered{name="cargo-landing-pad",force=f}[1]
if not pad or pad.unit_number~=record.unit or not pad.valid or pad.force~=f or pad.name~="cargo-landing-pad" or pad.surface.name~="nauvis"then return failure("intake_pad_changed")end
local gc=collector.get_control_behavior()
if not gc or not gc.set_filter or gc.read_content then return failure("intake_source_changed")end
local metal="metallic-asteroid-chunk"
local request=store.count_empty_stacks()<8 and math.min(20,math.max(0,stock(metal)-8)) or 0
local function view()
 return success{status="ready",platform_index=platform.index,arm=arm.unit_number,unit=pad.unit_number,request=request}
end
"""
)
SURVEY = CHECK + "return view()"
BUILD = (
    CHECK
    + r"""
if x.platform_index~=platform.index or x.unit~=pad.unit_number or x.arm~=arm.unit_number or x.request~=request then return failure("intake_changed")end
local wire=defines.wire_connector_id.circuit_green
local source=collector.get_wire_connector(wire,false)
local input=arm.get_wire_connector(wire,true)
if not source or not input or not input.can_wire_reach(source) or #input.connections>0 then return failure("intake_wire_changed")end
local cb=arm.get_or_create_control_behavior()
if not input.connect_to(source,false,defines.wire_origin.player)then return failure("intake_wire_rejected")end
cb.circuit_read_hand_contents=false
cb.circuit_set_filters=true
row.intake={unit=arm.unit_number,tick=game.tick}
if request>0 then
 local sections=pad.get_logistic_sections()
 local section=sections and sections.add_section()
 if not section then return failure("intake_request_unavailable")end
 local index=section.set_slot(1,{value={type="item",name=metal,quality="normal",comparator="="},min=request})
 local slot=section.get_slot(index or 1)
 if not slot or not slot.value or slot.value.name~=metal or slot.min~=request then
  sections.remove_section(section.index)
  return failure("intake_request_rejected")
 end
 row.intake.section=section.index
 row.intake.request=request
end
return success{status="succeeded",reason="native_intake_circuit_connected"}
"""
)


def install(ex, obs):
    if obs["tick"] < getattr(ex, "next_intake_check", 0):
        return None
    ex.next_intake_check = obs["tick"] + 600
    q = ex.game.query(SURVEY)
    if (
        q.get("ok")
        and q.get("status") == "ready"
        and q["platform_index"] == (obs.get("launch") or {}).get("platform_index")
    ):
        return dict(
            type="orbital_intake",
            **{k: q[k] for k in ("platform_index", "arm", "unit", "request")},
            reason="bound native intake and return excess legacy chunks to the pad",
        )
