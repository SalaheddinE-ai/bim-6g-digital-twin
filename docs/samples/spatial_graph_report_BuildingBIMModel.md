# Spatial graph report - bld_050081f9f7a6 (BuildingBIMModel.ifc)

- Source IFC SHA-256: `050081f9f7a6d374f8feebe111897e1039ee4b62505b8caab129da906232bf17`
- Room relations: **geometry (this IFC has no IfcRelSpaceBoundary)**

> Relations with provenance `geometry` are INFERRED from meshes (evidence in the edge attributes); provenance `ifc` is stated by the IFC file.

## Nodes

| Kind | Count |
|---|---|
| building | 1 |
| column | 176 |
| curtain_wall | 34 |
| door | 100 |
| project | 1 |
| site | 1 |
| slab | 30 |
| space | 116 |
| storey | 5 |
| wall | 146 |
| window | 24 |

## Edges (relation/provenance)

| Relation / provenance | Count |
|---|---|
| adjacent_to/geometry | 428 |
| aggregates/ifc | 140 |
| bounds_space/geometry | 813 |
| contains/ifc | 480 |
| door_connects/geometry | 116 |
| hosted_in/ifc | 124 |
| inside_space/geometry | 161 |
| nested_in/geometry | 90 |

## Issues

| Code | Severity | Count | Message |
|---|---|---|---|
| DANGLING_RELATIONSHIP | info | 13 | IFC relation points to an element not in the model |
| SPACE_PARTIAL_OVERLAP | info | 49 | two spaces overlap partially (neither nests in the other) |

## Example: room details for `123`

- Name / long name: 123 / Conference; storey 01 - Entry Level
- Volume 165.8 m3, floor area 41.5 m2, height 4.00 m
- Nested in: 2
- Bounding elements: {'wall': 6, 'door': 1, 'window': 4}
- Adjacent rooms: ['122', '125', '126', '127', '131']
- One door away: ['131']
- Reachable through doors: 30 spaces, by hops {1: 1, 2: 5, 3: 3, 4: 4, 5: 2, 6: 13, 7: 1, 8: 1}
