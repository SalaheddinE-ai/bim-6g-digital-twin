# ADR (M07) - Scenario management

- Status: Accepted (M07). Date: 2026-12-04.

1. **A scenario is a geometry version, stored as a modified copy of the M02 layout.** M04 reads it through an
   optional `geometry_dir`; no other module needs to know about scenarios. Alternative rejected: M04
   `exclude_global_ids` (cannot add elements, no lineage, no geometry version).
2. **Baseline = byte-identical snapshot of M02**, taken once. If M02 is rebuilt later, `ensure_baseline` refuses
   (`BaselineSourceChanged`) instead of silently rebinding existing scenarios to new geometry.
3. **Records are never deleted from geometry.json.** Removing a door or wall sets `include_in_radio_scene = False`
   with an M07 `excluded_reason`; GlobalIds, meshes and history remain. Closing a door restores the ORIGINAL baseline
   record, so open -> close returns exactly the baseline geometry hash (rollback check).
4. **Door open = the whole IfcDoor element leaves the radio scene.** In IFC the leaf and the frame are one mesh;
   M02 cannot separate them. The host wall's opening already exists in the M02 geometry (checked on the real
   building: 83/83 wall-hosted doors sit in voided walls). Baseline door state = as modelled (closed).
5. **Immutable scenarios with content hashes.** Creation is atomic (temporary directory + rename); every file has a
   SHA-256 in the record and `load` verifies them. Rollback = select (or derive from) an earlier version; the only
   mutable file is `active.json`.
6. **Determinism.** New GlobalIds derive from the parent geometry hash and the canonical operation; re-applying the
   same modifications reproduces the same geometry hash (`reproduce`). Scenario ids are unique (time + operations
   hash), so identical content created twice gives two versions with the same geometry version.
7. **Validation uses BIM facts, not guesses.** External/load-bearing status from `Pset_WallCommon`, hosted openings
   from M01 `hosted_in`, storeys from M01, materials from the radio mapping. Unknown properties are WARNINGs; any
   ERROR rejects the whole scenario.
8. **Comparisons are gated.** Only the geometry may differ between the two simulations; the receiver grid of the
   modified scene is pinned to the reference grid when the footprint changes. Uncertainty from the M05 repeats is
   combined conservatively. Associated simulations are found from M05 records, keeping scenario records immutable.
9. **Scope.** M01 building.json and the M03 spatial graph are NOT regenerated per scenario: scenario state is the
   geometry plus the record (open doors, added/removed elements). M08 must read both.
