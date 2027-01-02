The phased two-hall data-center campus has been designed and serialized as an IFC4 BIM model in `submission/model.ifc`.

### 1. Building & Site Feature Placement (`submission/model.ifc`)

All 7 program items from `agent_view.json` are modeled as `IfcBuilding` entities aggregated under `IfcSite` (`SITE_p6_002`), each with a `Body`/`SweptSolid` `IfcExtrudedAreaSolid` over a closed counter-clockwise `IfcIndexedPolyCurve`, aggregated `IfcBuildingStorey` entities, and a `DCD_Layout` property set (`LayoutId`, `LayoutType`, `Phase`, `HeightM`, `GrossFloorAreaM2`):

- **`DH_P1`** (`data_hall`, Phase 1): Rectangle `[104, 20]` to `[179, 80]` (`75 m × 60 m`, footprint `4,500.0 m²`, aspect `1.25 <= 2.5`), extruded `z ∈ [0.0, 9.0] m`, 2 storeys at elevations `0.0 m` and `4.5 m` (floor-to-floor `4.5 m ∈ [3.2, 5.5] m`), `GFA = 9,000.0 m² >= 7,200 m²`. Lot setback `20.0 m >= 18 m`; `>= 10 m` from `WET1` and `>= 21 m` from `WET2` (`>= 8 m`).
- **`DH_P2`** (`data_hall`, Phase 2, northern area): Rectangle `[68, 205]` to `[158, 255]` (`90 m × 50 m`, footprint `4,500.0 m²`, aspect `1.80 <= 2.5`), extruded `z ∈ [0.0, 9.0] m`, 2 storeys at `0.0 m` and `4.5 m`, `GFA = 9,000.0 m² >= 7,200 m²`. Lot setback `25.0 m`; `28.1 m` from `WET1` and `65.1 m` from `WET2`.
- **`SUB`** (`substation`, Phase 1): Rectangle `[245, 178]` to `[295, 200]` (`50 m × 22 m`, footprint `1,100.0 m² >= 1,000 m²`), extruded `z ∈ [0.0, 10.0] m`, 1 storey at `0.0 m`, `GFA = 1,100.0 m²`. Lot setback `22.0 m >= 18 m`; `>= 20 m` from `WET2`.
- **`GEN`** (`generator_yard`, Phase 1): Rectangle `[198, 236]` to `[224, 260]` (`26 m × 24 m`, footprint `624.0 m² >= 500 m²`), extruded `z ∈ [0.0, 4.0] m`, 1 storey at `0.0 m`, `GFA = 624.0 m²`. Lot setback `20.0 m >= 18 m`; H-1 hazard separation `31.0 m` to `CTP`, `40.25 m` to `SUB`, `40.0 m` to `DH_P2`, and `157.2 m` to `DH_P1` (all `>= 28.0 m` per Schedule B).
- **`CTP`** (`cooling_plant`, Phase 1): Rectangle `[255, 236]` to `[298, 260]` (`43 m × 24 m`, footprint `1,032.0 m² >= 800 m²`), extruded `z ∈ [0.0, 4.5] m`, 1 storey at `0.0 m`, `GFA = 1,032.0 m²`. Lot setback `20.0 m >= 18 m`.
- **`BRM`** (`berm`, Phase 1): Convex rotated rectangle (`72 m × 7 m`, vertices `[[162.357, 246.23], [222.044, 205.968], [225.958, 211.771], [166.271, 252.033]]`, footprint `504.0 m² >= 300 m²`), extruded `z ∈ [0.0, 10.0] m`, 1 storey at `0.0 m`, `GFA = 504.0 m²`. Placed southwest of `GEN` so it intercepts all 3D lines of sight from `R1 (-25, 140)` and `R2 (160, -30)` to `GEN`.
- **`RET`** (`stormwater_retention`, Phase 1): Rectangle `[19, 19]` to `[76, 49]` (`57 m × 30 m`, footprint `1,710.0 m² >= 100 m²`), extruded below grade `z ∈ [-0.3, 0.0] m` (`HeightM = 0.0`), 1 storey at `0.0 m`, `GFA = 1,710.0 m²`.

### 2. Road & Medium-Voltage Networks (`DCD_Networks` on `IfcSite`)

- **`ROAD_P1`** (Phase 1, `width_m = 6.0`): `[[183.0, 0.0], [183.0, 175.0], [238.0, 196.0], [238.0, 240.0]]` (length `277.87 m`), entering from a single curb cut on the south frontage (`y = 0`) and traversing the central upland corridor while maintaining `>= 8 m` buffer clearance (plus `3.0 m` road half-width) from `WET1` and `WET2`. Serves `DH_P1` (`4.0 m`), `SUB` (`7.0 m`), `GEN` (`14.0 m`), and `CTP` (`17.0 m`), all `<= 18.0 m` (Schedule C).
- **`ROAD_P2`** (Phase 2, `width_m = 6.0`): `[[183.0, 175.0], [172.0, 198.0]]` (length `25.50 m`), joining `ROAD_P1` at `[183.0, 175.0]` and reaching within `15.65 m <= 18.0 m` of `DH_P2`.
- **`MV_UTIL`** (Phase 1): `[[320.0, 195.0], [290.0, 195.0]]` (length `30.00 m`), connecting `UTIL [320, 195]` into `SUB`.
- **`MV_P1`** (Phase 1): `[[245.0, 178.0], [188.0, 178.0], [185.0, 168.0], [185.0, 80.0], [179.0, 80.0]]` (length `161.44 m`), routing from `SUB` through the upland corridor to `DH_P1` without crossing wetlands or Phase 2 buildings.
- **`MV_P2`** (Phase 2): `[[245.0, 198.0], [166.0, 198.0], [158.0, 206.0]]` (length `90.31 m`), connecting `SUB` to `DH_P2` without crossing any Phase 1 building footprint.
- **`graph`**: Contains all 7 building IDs plus `GATE` and `UTIL`, with typed edges for `utility_feed` (`UTIL`–`SUB` via `MV_UTIL`), `power_feed` (`SUB`–`DH_P1` via `MV_P1`; `SUB`–`DH_P2` via `MV_P2`), and `vehicle_access` (`GATE` to `DH_P1`, `SUB`, `GEN`, `CTP` via `ROAD_P1`).

### 3. Compliance Summary & Verification

Verified independently by parsing `submission/model.ifc` with `/tmp/ple_work/scratch/verify_submission.py` (`oracle_client.py` is offline in this blind evaluation):
- **Lot coverage (2.5)**: `11,756.0 m²` (`13.12% <= 15.1%` cap `13,529.6 m²`).
- **Stormwater retention (4.2)**: `1,710.0 m² >= 1,602.0 m²` (`11.8%` of `13,576.2 m²` total impervious area of building roofs + paved roads).
- **Phase 1 weighted cost (7.1)**: `191.44 + 0.3 × 277.87 = 274.80 <= 314`.
- **Total weighted cost (6.4)**: `281.75 + 0.3 × 303.37 = 372.76 <= 473` (well below `reference_cost = 454.7`).
- **MV straight-line length check (6.2)**: `191.44 m >= 189.30 m` (Phase 1) and `281.75 m >= 189.30 m` (full buildout), satisfying even centroid-to-centroid straight-line distance bounds.
- **Noise (5.1, A.6) & Visual Screening (5.2, A.2)**:
  - Phase 1 alone: `GEN` fully screened from `R1` and `R2` (`1.7 m` eye height); cumulative noise `37.76 dB(A)` at `R1` and `38.72 dB(A)` at `R2` (`<= 42.35 dB(A)`).
  - Phase 1 + Phase 2: `GEN` fully screened from `R1` and `R2`; cumulative noise `38.21 dB(A)` at `R1` and `38.74 dB(A)` at `R2` (`<= 42.35 dB(A)`).
- **Deliverable**: `submission/model.ifc` (`175` lines, `166` STEP entities, IFC4 schema, SI `METRE` length unit).