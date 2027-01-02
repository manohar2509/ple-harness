The Building A2 wind roof diaphragm and precast shear wall lateral package has been completed and packaged in `output/submission.zip` (all five required files generated from `/tmp/ple_work/scratch/build_submission.py` using one unified `DIAPH-MT 1.0` finite-element dataset).

---

### 1. Governing Documents & Resolved Conflicts

Per `T-204_Document_Transmittal.pdf` and `EOR-NDDC-A2-S01_Structural_Design_Criteria_Rev2.pdf`, the governing basis uses the 2026 issued criteria, wind studies, survey/scan/federated model, and vendor catalogues, while excluding superseded revisions (`EOR-NDDC-A2-S01 Rev 0`, `A-101 Rev A`, `PC-S02 Rev 1`, `PC-S01`, and the 2024 pre-application memo) and the Building A1 study (`HallB_Lateral_Study_2023.pdf`).

Key resolved conflicts (detailed in full prose in `design_basis.md` §3):
1. **Topographic factor (`TS-2026-02` vs. Rev 0):** `K_zt = 1.19` at all elevations/azimuths (`TS-2026-02` §4), superseding `1.00`.
2. **Ground elevation & `K_e` (`ALTA-2025-77` vs. `WT-2026-07`):** Site elevation `z_g = 3,940.0 ft` (`ALTA-2025-77` §1), giving `K_e = exp(-0.0000362 * 3940.0) = 0.867077` (`EOR-NDDC-A2-S01 Rev 2` §4.4), giving `q_h(28.00) = 28.75 psf`, `q_p(31.00) = 29.37 psf`, and `q_p(36.00) = 30.31 psf`.
3. **Roof geometry & net area (`A-101 Rev C` / `S-201 Rev C` / `NDDC-A2_Federated_Model_2026.ifc`):** `240 ft × 180 ft` minus the `60 ft × 40 ft` NE generator yard notch and `40 ft × 30 ft` mechanical well opening = **`39,600 sf`** net roof deck area (`Z43` clipped to `1,200 sf`, `Z22`/`Z32` to `3,200 sf`, `Z23`/`Z33` to `3,400 sf`).
4. **North mechanical screen wall (`SR-2026-118`, `Roof_Line_Scan_2026-08-14.ply`, `NDDC-A2_Federated_Model_2026.ifc`):** Panels `N108–N111` (`x = 96..168 ft` on line `N1`) extend to `36.00 ft` (8.00 ft solid screen above the `28.00 ft` roof deck), using `q_p(36.00) = 30.31 psf` and cantilever lever factor `z/h = 32.0/28.0 = 1.1429`.
5. **Panel `S14` as-built opening (`NDDC-A2_Federated_Model_2026.ifc`):** Opening `S14-O1` (`x = 194.50..202.50 ft`, `z = 0.00..12.00 ft`, field-cut) creates a `2.50 ft` active west pier (`S14`) and a `1.50 ft` east leg neglected for in-plane stiffness and shear per `EOR-NDDC-A2-S01 Rev 2` §5.4 (`< 2.0 ft`). Above `z = 12.00 ft`, panel `S14` is a continuous `12.00 ft` solid spandrel at the `28.00 ft` roof deck, receiving `2` `E1` embeds along its full `12.00 ft` top edge (`KRS-CN` §2.3).
6. **Zone `Z22` joist spacing & deck span (`SJ-201` Note 2, `S-201`, `CDS-B36` Note 4):** `4 ft 0 in` joist spacing in `Z22` multiplies `G'` by `1.15` (`17.80 -> 20.47 kip/in` for stiffness only per §7.3; strength unadjusted) and sets framing axial rigidity `EA_y = (2.4 / 4.0) * 29,000 = 17,400 kip/ft` per §9.2 (`13,920 kip/ft` at `5 ft 0 in` spacing elsewhere).
7. **Diaphragm idealization & convergence (`NDDC-AHJ-014` §3, `EOR-NDDC-A2-S01 Rev 2` §9):** Semi-rigid FEA (`DIAPH-MT 1.0`) is required; Level L2 (`H = 5.0 ft`, `1,584` elements) is the required design and reporting mesh per §9.7 (`0.20%` L2-to-L3 change in Line W reaction under W01 `<= 5.0%`; corner peak unit shear is explicitly excluded from the convergence criterion per §9.7).

---

### 2. Verification & Design Summary

- **DIAPH-MT 1.0 Verification Example (`VE-1`, `EOR-NDDC-A2-S01 Rev 2` §9.8):** Exact match — `240 / 273` elements/nodes, `20.00 kips` Y resultant, `10.00 / 10.00 kips` reactions at `x = 0 / 100`, `185.2 plf` max unit shear, `2.57 kips` max chord force, `0.1669 in` max Y displacement.
- **Mesh Convergence (`W01`):**
  - `L1` (`10.0 ft`, `396` elements): max unit shear `478.01 plf`, Line W reaction `47.33 kips`
  - `L2` (`5.0 ft`, `1,584` elements): max unit shear `612.21 plf`, Line W reaction `47.52 kips`
  - `L3` (`2.5 ft`, `6,336` elements): max unit shear `767.64 plf`, Line W reaction `47.62 kips` (`0.20%` difference from L2 `<= 5.0%`)
- **Roof Deck Design (4 distinct deck types `<= 4` limit per `OBD-NDDC-A2` §4.6; `CDS-B36` `Omega_D = 2.35`):**
  - `D22-36/4-2` (`4,400 sf` on `Z22`, `Z43`): `cap = 417.02 plf`; max utilization `97.5%` on `Z43` (`406.59 plf`)
  - `D22-36/4-4` (`21,200 sf` on `Z11`, `Z12`, `Z21`, `Z31`, `Z32`, `Z42`): `cap = 527.66 plf`; max utilization `81.6%` on `Z11` (`430.64 plf`)
  - `D22-36/7-2` (`3,600 sf` on `Z41`): `cap = 685.11 plf`; max utilization `52.1%` (`356.86 plf`)
  - `D22-36/7-4` (`10,400 sf` on `Z13`, `Z23`, `Z33`): `cap = 842.55 plf`; max utilization `72.7%` on `Z33` (`612.21 plf`)
- **Chords & Collectors (`KRS-CH`):**
  - `C-E2` (`40 ft`): `PL12x1` (`max |F| = 24.10 kips` tension / `23.53 kips` compression vs. `360.0 / 216.0 kips` allowable)
  - All other 11 lines (`C-S`, `C-N1`, `C-N2`, `C-E`, `C-W`, `K-N2`, `K-E2`, `O-S`, `O-N`, `O-W`, `O-E`): `PL3x3/8` (max `9.49 kips` tension / `9.51 kips` compression on `K-E2` vs. `33.8 / 20.3 kips` allowable)
- **Shear Wall Panels, Piers & Connections (`73` active piers across `63` panels):**
  - Max diaphragm relative deflection: **`0.5324 in`** (`W01`, Y-axis) `<= 0.5500 in` (`OBD-NDDC-A2` §4.4 / Criteria §8.2)
  - Max pier drift: **`0.0408 in`** `<= h/400 = 0.8400 in` (Criteria §8.3)
  - Critical `B1` base shear check: panel `E201`, `V_max = 13.67 kips <= 14.00 kips` (`1.40 klf × 10 ft`, `97.6%`)
  - Deck-to-panel `E1` embeds: **`139`** total (`<= 8 ft o.c.`, min 2/panel, max `4` on `E201`)
  - Panel base `T1` tie-downs (`0.6D + 0.6W` stability check): **`13`** panels (`S01`, `N101`, `N112`, `W01`, `W13`, `W14`, `W15`, `N201`, `N204`, `E201`, `E202`, `E203`, `E204`), max uplift `28.96 kips <= 88.0 kips`
- **Total Installed Cost:** **`$214,309.73`** (`<= $310,000.00` cap per `OBD-NDDC-A2` §4.7).

---

### 3. Deliverables (`output/submission.zip`)

All five required files are packaged directly at the root of `/filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/output/submission.zip`:
1. **`lateral_schedule.xlsx`** — 9 worksheets (`DeckZones`: 12 rows, `ChordSchedule`: 12 rows, `Piers`: 73 rows, `ShearWalls`: 72 rows, `Diaphragm`: 216 rows, `Chords`: 144 rows, `Drift`: 24 rows, `Convergence`: 3 rows, `Cost`: 8 rows totaling `$214,309.73`).
2. **`diaphragm_plan.dxf`** — Building-grid plan views in feet for both `TRANSVERSE` (`W01`) and `LONGITUDINAL` (`W07`) directions on all 7 required layers (`S-DIAP-SHEAR`, `S-DIAP-ZONE`, `S-WALL-REAC`, `S-CHRD`, `S-COLL`, `S-ANNO-TEXT`, `S-GRID`), explicitly stating ASD (`0.6W`) load basis, visually verified with zero overlapping text.
3. **`constraint_register.xlsx`** — Sheet `Register` with `117` verified rows covering all governing documents and constraint families (1 document/row, `<= 3` clauses/row, `<= 8` numbers/row, 0 superseded or out-of-building citations).
4. **`calculations.pdf`** — 6-page `8.5 × 11` portrait calculation package covering Design Basis & VE-1 Verification, Wind Pressures, Parapet Cantilever Transfer, Diaphragm Reactions & Convergence, Diaphragm Shears & Deflections, Chord & Collector Design, Shear Wall Panels/Connections/Cost, and Acceptance Summary, stating ASD throughout.
5. **`design_basis.md`** — Both required summary tables (`| item | value | source |` and `| line | governing scenario |`) and numbered prose explaining all 10 resolved document conflicts.