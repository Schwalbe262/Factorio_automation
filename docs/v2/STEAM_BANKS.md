# Extending coal power on Nauvis

Each column is a repeatable pair of 1.8 MW units. Start with one side
and leave the end of the coal belt clear. The diagram is schematic.

```text
               engine    engine    engine
               engine    engine    engine
water ----+--- boiler -- boiler -- boiler ---->
          |    arm       arm       arm
coal  === | =================================>
          |    arm       arm       arm
          +--- boiler -- boiler -- boiler ---->
               engine    engine    engine
               engine    engine    engine
```

The vertical water branch crosses under the belt. Along a row, adjacent
boiler water ports connect directly. A one-tile gap for a pole needs a
pipe in the water line. Steam goes straight out to each pair of engines.

## References and sizing

- [Player discussion of mirrored rows](https://www.reddit.com/r/factorio/comments/c7bn9o)
  describes feeding both sides from one belt. The example predates 2.0.
- [Starter Steam 18 MW](https://factorio.menzies.io/prints/codex-493)
  repeats a 10-boiler, 20-engine block. This is a sizing example.
- The [boiler](https://wiki.factorio.com/Boiler) passes water through its ends.
  At full load it produces 60 steam/s for two [900 kW engines](https://wiki.factorio.com/Steam_engine).
  With 4 MJ coal, each boiler needs 27 coal/min before inserter fuel.

The controller budgets one belt lane per feed, 450 items/min on yellow.
Ten boilers need 270 coal/min. Twenty need 540, so check both lane supply
and mine deliveries before doubling a ten-boiler row. Keep a margin for
burner arms and competing taps. Transport capacity alone cannot prove supply.

## Controller

See `steam_row.candidates`. A commissioned row with a standing tap can
gain a mirrored boiler without extending its belt. The compact alternative
extends along the water line with alternating four- and three-tile spacing.
The planner checks existing hardware and district boundaries for either
choice. Inspect `core.layout.kind`, `shared_coal_from` and the commissioning
samples in the stage file to distinguish a proposal from operating power.
