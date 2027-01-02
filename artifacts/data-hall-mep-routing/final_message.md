### Key Results, Design Comparison, and Verification Summary

#### 1. Cost Drivers & Quantitative Comparison of Alternative Designs
In the `193.746 m` design (`CT-1: 60.411 m`, `BW-1: 60.366 m`, `CHW-1: 72.969 m`), the total centerline length is driven by:
- **3 Hot-Aisle E–W Branches (`Y = 4500, 9900, 15300 mm`) × 3 services**: `~144.9 m` (~75% of total)
- **West N–S Trunks (`Y = 4500..15300 mm`) × 3 services**: `~32.4 m` (~17% of total)
- **`CHW-1` Perimeter CRAH Stubs (`CRAH-01..04`)**: `~12.6 m` (~6.5% of total)

Evaluating clearly different layouts against every task and code limit:

1. **6-Branch Per-Row Layout (`A, B, C, D, E, F`)**: **`~334.35 m`** — unnecessary because `"every row served along >= 80 % of its length by all three services (within 2500 mm across the row)"` permits adjacent rows within `<= 5000 mm` to share a branch.
2. **Previous 4-Branch Layout (`A, BC, DE, F` + full perimeter `CHW-1`)**: **`244.759 m`** (`CT-1: 78.918 m`, `BW-1: 78.850 m`, `CHW-1: 86.990 m`) — superseded by pairing across the three `3000 mm` hot aisles instead of only the two `2400 mm` cold aisles.
3. **4 N–S Branches across X (`X = 4000, 8800, 13600, 18000 mm`) + E–W Spine at `Y = 9900 mm`**: **`~231.6 m`** (`CT-1: 73.2 m`, `BW-1: 73.2 m`, `CHW-1: 85.2 m`) — `37.9 m` longer because spanning the `18.4 m` row width with `<= 2500 mm` reach requires 4 N–S branches instead of 3 E–W branches.
4. **All-Overhead 3-Hot-Aisle Wrap Layout (`CT-1` wrapped at East end `X = 18700`)**: **`~196.45 m`** (`CT-1: 63.30 m`, `BW-1: 60.24 m`, `CHW-1: 72.91 m`) — `2.7 m` longer than routing `CT-1` under-floor because `CT-1` (`127 mm` H) + `BW-1` (`147 mm` H) + `300 mm` separation (`E-101` Note 6) = `574 mm > 515 mm` overhead zone (`A-602` Detail 4: `2600..3115 mm`), forcing an East wrap to avoid crossing `BW-1`.
5. **3-Hot-Aisle Cross-Aisle Spine (`X = 10700 mm`)**: **`~193.7 m`** (`CT-1: 60.3 m`, `BW-1: 60.3 m`, `CHW-1: 73.1 m`) — breaks branches into extra segments, crosses containment aisles at `X = 10700`, bypasses `A-101` Keyed Note 2 (`WEST SERVICE STRIP KEEP CLEAR OF CABINETS; CARRIES THE SERVICE TRUNKS AND THEIR RISERS`), and does not improve on the West-spine design.
6. **Saved Optimal Design — 3-Hot-Aisle West-Spine (`X_trunk = 1400/1700 mm`) + Short `CHW-1` Stubs**: **`193.746 m`** (`CT-1: 60.411 m`, `BW-1: 60.366 m`, `CHW-1: 72.969 m`).
   - **Limiting constraints stopping further reduction**:
     - *Fewer than 3 E–W branches*: Stopped by `"within 2500 mm across the row"` (`Row A = 3000`, `Row D = 11400`, `Row F = 16800` cannot be spanned by `<= 2` lines of reach `<= 2500 mm`).
     - *Diagonal shortcuts (e.g., to `CRAH-04`)*: Stopped by `"straight axis-aligned segments"` (Goal 2).
     - *Moving `CHW-1` `AB` branch south toward `Y = 3700`*: Stopped by the two-way margin on `"within 2500 mm across the row"` (`Row B` far edge at `Y = 6600` would exceed `2500 mm`; at `Y = 4500`, even far edges are `<= 2100 mm`).
     - *Truncating branches closer to `80%`*: Preserving `>= 86.5%` full-span and `>= 83.1%` installed-cabinet coverage keeps safe margin under both interpretations of row length.

Because none of the alternatives beats the saved `193.746 m` design without sacrificing margins or violating drawing guidance, the files in `output/` are retained unchanged.

#### 2. Hall Background & Service Routing Summary
- **Background (`A-101`, `A-301`, `A-601`, `A-602`, `F-101`)**: `27000 × 21000 mm` access floor (`IfcCovering`/`FLOORING`, `z = -35..0 mm`), `6` structural columns (`600 × 600 × 3600 mm`, `IfcColumn`/`COLUMN`), `128` racks (`119 × C1`, `9 × N1`, `IfcFurniture`/`USERDEFINED`/`"Rack"` rotated about footprint centres), `22` CRAHs (`18` in-row + `4` perimeter, `IfcUnitaryEquipment`/`AIRHANDLER`), `6` PDUs (`IfcElectricDistributionBoard`/`DISTRIBUTIONBOARD`), `2` containment aisles (`4` roof panels `IfcPlate`/`SHEET` + `8` doors `IfcDoor`/`DOOR`), and `79` sprinklers (`63` ceiling at `+3575 mm` + `16` in-aisle at `+1890 mm`, `IfcFireSuppressionTerminal`/`SPRINKLER`).
- **Services**:
  - `CT-1` (`683 × 127 mm`, under-floor `z = -200..-73 mm`): `60.411 m`, 5 segments.
  - `BW-1` (`128 × 147 mm`, overhead `z = 2610..2757 mm`): `60.366 m`, 5 segments.
  - `CHW-1` (`168.3 mm` OD over insulation, overhead `z = 2930..3098.3 mm`): `72.969 m`, 8 segments.

#### 3. Verification Results (All Passed on Delivered Files)
- **Schema & Determinism**: `ifcopenshell.validate(..., express_rules=True)` = **0** errors; millimetre units (`MILLIMETRES`); 2D profile points only (`273` checked); deterministic SHA-256; headless runtime **`2.6 s`** (`< 300 s`).
- **Clash Check**: `python3 /tmp/ple_work/contacts.py output/solution.py` = **272 solids, 0 touching or overlapping pairs**.
- **Limits (`/tmp/ple_work/limits.py`)**: All **14** checks pass with `fails: []` (min row coverage `86.5%`, max CRAH dist `2288.2 mm`, min headroom `2610.0 mm`, max under-floor top `-73.0 mm`, min sprinkler clearance `476.8 mm`, `CT-1`/`BW-1` separation `2683.0 mm`, min PDU dedicated-space clearance `316.0 mm`, `0.0 mm` in `[0, 2600]` clear-height band, `output/reconciliation.json` consistent).

---

### Deliverables

- **`output/solution.py`**: Self-contained, deterministic Python script (`ifcopenshell==0.8.4` + `numpy` only) writing the IFC4 model to `sys.argv[1]` (default `output/model.ifc`).
- **`output/model.ifc`**: Generated IFC4 STEP file (`272` solids, `0` schema errors, `0` contacts, `193.746 m` total route length).
- **`output/reconciliation.json`**: Drawing-note reconciliation log listing numeric clearances, sizes, elevations, and spacings from all 7 drawing sheets and how each was applied.

### Optional Items Not Modelled

- Optional supports/hangers and optional service drops/terminations were omitted as permitted so no auxiliary proxy geometry intrudes into the `460 mm` sprinkler standoff zone.