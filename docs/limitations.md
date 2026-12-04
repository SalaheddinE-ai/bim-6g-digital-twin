# Known limitations

1. **CUDA/OptiX on WSL2**: not available out of the box (`libnvoptix.so.1` missing). Mitsuba
   documents an unofficial workaround that copies files into a Windows system folder and may
   degrade performance. Deferred; everything runs on CPU (LLVM) meanwhile.
2. System Python is 3.14 in the WSL distro; the project uses uv-managed 3.12 (ADR-001).
3. The CPU backend is slower than GPU for large scenes; M00 only runs a tiny box scene.
4. (obsolete) a real IFC has been processed since M01.

## M01 limitations
5. Only walls, curtain walls, doors, windows, slabs, columns, spaces and the spatial hierarchy are extracted.
   Curtain walls, beams, roofs, stairs, furniture, etc. are not (yet).
6. Geometry is referenced, not tessellated (M02). Material layer thicknesses are not extracted.
7. Quantities (`Qto_*`) are kept in raw IFC project units, not converted.
8. Spatial-tree children are limited to extracted classes (no IfcFacility/IfcSpatialZone).
9. The fixture-based IfcOpenShell tests depend on IfcOpenShell 0.9.0.post1 API behaviour.
10. Space-to-element relations come from IfcRelSpaceBoundary only (no geometric containment test;
    that belongs to M03).

## M02 limitations

11. **Material classes are assumptions.** Name rules and category fallbacks only guess a radio class;
    nothing is verified. 154 of 476 radio-scene solids in the sample building carry several matching
    materials and are decided by rule priority, because layer thicknesses are not extracted yet
    (see M01 limitation 6). Confirmed facts go in `overrides` (by GlobalId).
12. Curtain walls (34 in the sample) have no own geometry; their door/window panels carry it. Whether
    glazing/mullion geometry is complete for curtain walls was not examined.
13. Walls keep their opening cut-outs; door/window meshes are separate fillers. M07 (open/close door)
    must handle that explicitly. A closed door = filler mesh present, an open door is NOT modelled yet.
14. Cleaning is lossless only (weld, degenerate and unreferenced removal, orientation fix). There is no
    decimation: not justified at 592 meshes / 2.9 MB, and it would alter wall thickness.
15. 221 of 592 sample meshes are not watertight (non-manifold edges). Reported as `info`; whether
    Sionna RT handles them well is checked in M04, not here.
16. Welding uses grid quantisation (`weld_tolerance_m`), so two vertices straddling a cell border may
    stay separate. Duplicate detection finds coincident identical geometry only, not partial overlaps.
17. The BIM-placement vs mesh cross-check is only meaningful for walls, doors and windows (slabs,
    columns and spaces are anchored elsewhere in Revit exports). Levels are checked against storey
    elevations in the acceptance test instead.
18. PLY files store float32 coordinates (micrometre-level error at building scale).
19. Never verified yet: loading these PLY files into Mitsuba/Sionna (M04), and the sample building was
    processed on a 1-CPU sandbox only; the same tests must be run on the user's machine.

## M03 limitations

20. **All room relations here are inferred from geometry** (the sample IFC has no IfcRelSpaceBoundary).
    They are probabilistic evidence-based inferences, not stated facts; a room whose boundary does not touch
    its walls (separation lines, non-room-bounding walls) may be missed. On the sample: 94/100 doors link
    two spaces, 6 lead to an unmodelled side (flagged `leads_to_unspaced`).
21. **Overlapping spaces.** The sample has 25 full-height "zone" spaces containing 91 rooms, plus 49 partially
    overlapping pairs (reported as `SPACE_PARTIAL_OVERLAP`). A point resolves to the smallest containing
    space. Which spaces are "real rooms" vs zones is decided only by geometry, never by name.
22. Door open/closed is not modelled: all doors count as traversable (connectivity) and as solid (obstruction).
    M07 must change this explicitly.
23. Probing assumes roughly planar, vertical, thin separating elements (a thin axis from PCA). Curved or
    L-shaped walls may produce wrong or missing sides. Floors/ceilings are not probed: no vertical
    adjacency between storeys.
24. `bounds_space` for very long walls depends on sampling density (`max_probes_per_element`): with 80 samples
    door/host-wall agreement was 76%, with 200 it is 99% (90/91). The remaining case is documented, not fixed.
25. Doors in curtain walls cannot be checked against their host (curtain walls have no geometry).
26. Obstruction uses straight segments and the radio-scene solids only (duplicates and volumes excluded);
    an odd crossing count (endpoint inside a solid, open mesh) is reported with `inside_length_m = None`.
27. Access points must be supplied by the user (the BIM has none); a position outside every space is allowed
    and flagged. Room details for a room with duplicate names need a GlobalId.
28. Reloaded graphs read float32 PLY meshes: distances can differ by ~2e-7 m from the in-memory build.

## M04 limitations

29. **Radio materials are assumptions twice over:** M02 guesses the class from IFC material names, M04 picks
    an ITU type and a thickness per class (`configs/radio_materials.yaml`). Thickness is per class, not per
    element (no layer thicknesses in M01). Composite walls (e.g. concrete block + plasterboard) take the
    M02 priority class only.
30. **Solid walls, thin-slab model:** Sionna RT treats each surface as a slab of the configured thickness;
    M02 solids have two faces per wall, so through-wall loss is applied twice. Not corrected in M04; to be
    quantified in M05 (single-wall solid vs single-plane test) before any absolute power claim.
31. Receiver plane: one horizontal plane over the whole-building bbox (73 x 55.5 m on the sample), not masked
    to the footprint/rooms; one storey per scene build.
32. Exact transmitter containment only for watertight meshes (255/476 on the sample); others use a bbox
    heuristic.
33. Coordinates (TX, grid) are in the M02 **mesh frame**; M03 queries default to the **world frame**. Identical
    on the sample (origin_offset_m = 0) but must be converted when M02 recentres a building.
34. Sionna load/smoke tests run only on the user's machine (the development sandbox has no Sionna). First run
    (r2): 3 FAIL, fixed in r3 ($ in mesh paths, backend selection); r3 results must be recorded from that machine.
35. Scenes copy their meshes (~2 MB for the sample building per scene); M07 scenario variants multiply this.

## M05 limitations

36. Results are simulations on assumed materials, uncalibrated against measurements (M06 adds measurements).
37. Monte-Carlo radio maps: cells far behind several walls may receive no ray at the configured depth/samples; they
    are reported as "no signal", which is not the same as "no coverage". Check `indoor_signal_fraction`, use
    `repeats >= 3` to get a per-cell standard error and a coverage interval (Monte-Carlo noise only).
38. Solid-wall double counting (#30) measured as exactly 2.0x and corrected in M04 r4 by a calibrated per-face
    thickness (exact at normal incidence only). Results produced before r4 (`wall_model: full`) overestimate wall loss.
39. Only the M04 receiver plane (one storey, one height); no 3D/volumetric maps, no per-receiver CIR, no SINR model
    beyond what Sionna reports.
40. Diffraction is off by default (scene config); enabling it changes results and must be part of the validation.
41. GPU on WSL2 relies on an unofficial NVIDIA path (OptiX libraries from a Linux driver package); results must match
    LLVM statistically (`compare_backends.py`); WSL2 timings are not benchmarks. Verified on one machine only
    (RTX 4060 Laptop, WSL UMD 615.78.05 + OptiX from 615.78.08); a Windows driver update changes the WSL user-mode
    version and may require re-running `setup_optix_wsl.sh` (then `auto` falls back to LLVM until fixed).
42. Sionna RT shares one name space between objects, radio materials and devices; M04 guards scene XML and
    transmitter ids, but any hand-written scene must respect it too (validation scenes do).
43. Calibrated wall model: residual transmission error grows with incidence angle (45 deg: up to 1.8 dB, 60 deg: up to
    3.4 dB for glass at 5 GHz, TE); reflection from solids is not validated; calibration assumes single-material walls
    (composite walls use the M02 priority class only).
44. Depth converged on the sample building (12/16/20: 89.8/90.8/90.9 %); other buildings/APs need their own sweep.
45. The coverage interval of the reference (88.2..93.2 % at -82 dBm) is dominated by near-threshold cells (SE p90
    0.85 dB); it narrows only as 1/sqrt(rays). It excludes material/geometry/model error, which is larger.

## M06 limitations

46. Reconstruction is evaluated only against SIMULATED references (assumed materials); no real measurement campaign
    exists yet, so no real-world accuracy can be claimed.
47. Laplacian smoothing in dB flattens peaks (e.g. near the AP) and cannot model wall loss; `cut` leaves rooms without
    measurements unobservable, `weak`/`plain` smooth across walls. Physics-informed or learned methods are future work.
48. Measurements are mapped to the 2-D receiver plane of one storey; z offsets are only flagged; one transmitter per set.
49. Synthetic noise is i.i.d. Gaussian in dB - real measurement error is spatially correlated (fading, body loss).

## M07 limitations

50. "Door open" removes the whole IfcDoor element (leaf AND frame: one IFC mesh). Partly open doors, leaf angles and
    door swing are not modelled; the frame's small contribution disappears with the leaf.
51. Baseline door state is assumed CLOSED (as modelled in the IFC); IFC has no reliable open/closed property.
52. Added partitions are straight vertical boxes; their radio loss uses the material slab thickness of
    `radio_materials.yaml` (M04 wall model), not the geometric thickness. Materials are assumptions.
53. Overlap checks are exact only for watertight solids; for open meshes (most real walls) only a bounding-box
    WARNING is possible. End points touching walls are not checked (0.15 m trimmed at each end).
54. Scenarios change M02 geometry only: M01 building.json and the M03 spatial graph are not regenerated; space
    adjacency through an opened door or a removed wall is therefore not updated in M03.
55. Each scenario stores a full geometry copy (~4 MB for the sample building); no deduplication.
56. Before/after uncertainty combines the two runs' standard errors as if independent, although both use the same
    seeds. Weak cells (about -90 dBm and below) are reached by few ray paths: their errors are heavy-tailed and a
    few repeats underestimate them, so isolated large changes there must be confirmed with independent seeds
    (`--seed`) before being interpreted. A difference below k SE is "not significant", not "no effect".
57. If the M02 export is rebuilt, existing scenario trees stay bound to the old snapshot; a new tree requires archiving
    `storage/scenarios/<building_id>`.
