The electrical and fire-alarm device takeoff and priced bill of materials for Meridian Data Center — Phase 1, Data Hall 1 have been completed and delivered to `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/submission.zip`.

---

### Key Results and Sources

- **Total Scheduled Devices:** **242** across **15** active type marks (`R8` and `F6` carry **0** instances per `E-001` Legend Note 4 and Convention `C4`).
- **Basket Total (Work Required — Sum of Attribution Rows):** **`$17,676.19`** (`bom.csv`, priced per `product_data/price_list_2026Q2.md` at the quantity band each catalogue item's total required quantity earns, Clause `E-20`).
- **Purchase Total (Including 5% Owner Spare Stock & Whole-Carton Rounding):** **`$21,553.05`** (`bom.csv` `(PURCHASE)` / `(STOCK)` rows, per `project/OPR.md` Section 4 and Clauses `E-18`/`E-19`).

#### Device Takeoff Summary (`takeoff.csv`)

| Type Mark | Description (`E-002`) | Quantity | Sheets Counted From |
|---|---|---:|---|
| `R1` | RECEPTACLE, DUPLEX, 20 A, 125 V, WALL-MOUNTED | 51 | `E-201` (7), `E-202` (14), `E-203` (4), `E-204` (4), `E-231` (9), `E-232` (7), `E-233` (6) |
| `R2` | RECEPTACLE, QUADRAPLEX, 20 A, 125 V, WALL-MOUNTED | 8 | `E-201` (2 via `ADD-02`), `E-232` (3), `E-233` (3) |
| `R3` | RECEPTACLE, DUPLEX, GROUND-FAULT CIRCUIT INTERRUPTER, 20 A | 8 | `E-231` (3), `E-232` (3), `E-233` (2) |
| `R4` | RECEPTACLE, DUPLEX, ISOLATED GROUND, 20 A, 125 V | 6 | `E-202` (4), `E-233` (2) |
| `R5` | RECEPTACLE, DUPLEX, WEATHER-RESISTANT, WITH EXTRA-DUTY WHILE-IN-USE COVER | 32 | `E-201` (20: 4 drawn + 16 Keynote `<2>`), `E-202` (8 Keynote `<2>`), `E-203` (2 Keynote `<2>`), `E-204` (2 Keynote `<2>`) |
| `R6` | RECEPTACLE, DUPLEX, EMERGENCY BRANCH, 20 A, 125 V | 4 | `E-201` (1), `E-203` (1), `E-231` (1), `E-233` (1) |
| `R7` | BOX, OUTLET, FLOOR, TWO-GANG, IN ACCESS FLOOR | 6 | `E-202` (5 Keynote `<3>`), `E-204` (1 Keynote `<3>`) |
| `R8` | RECEPTACLE, SINGLE, 50 A, 250 V, WALL-MOUNTED | 0 | None (unused legend entry, Convention `C4` / `E-03`) |
| `J1` | BOX, JUNCTION, 100 MM SQUARE, CONCEALED | 38 | `E-201` (11), `E-202` (7), `E-203` (7), `E-204` (8), `E-231` (4), `E-232` (1) |
| `P1` | BOX, PULL, 300 X 300 X 150 MM, SURFACE | 7 | `E-201` (1), `E-202` (1), `E-203` (1), `E-231` (2), `E-232` (1), `E-233` (1) |
| `F1` | APPLIANCE, NOTIFICATION, VISIBLE, WALL-MOUNTED | 12 | `E-211` (8 Keynote `<1>` + 4 Keynote `<4>`) |
| `F2` | APPLIANCE, NOTIFICATION, AUDIBLE-VISIBLE, WALL-MOUNTED | 4 | `E-211` (1), `E-231` (2), `E-233` (1) |
| `F3` | STATION, MANUAL, FIRE ALARM, WALL-MOUNTED | 3 | `E-211` (2), `E-233` (1) |
| `F4` | DETECTOR, SMOKE, PHOTOELECTRIC, CEILING-MOUNTED | 6 | `E-211` (6) |
| `F5` | DETECTOR, SMOKE, PHOTOELECTRIC, IN ACCESS FLOOR | 30 | `E-211` (25), `E-232` (2), `E-233` (3) |
| `F6` | DETECTOR, SMOKE, PROJECTED BEAM, WALL-MOUNTED | 0 | None (unused legend entry, Convention `C4` / `E-03`) |
| `D1` | DETECTOR, SMOKE, DUCT, FURNISHED UNDER DIVISION 23 | 27 | `E-211` (25), `E-231` (1), `E-232` (1) |

#### Governing Issues, Addenda, Keynotes, and Unresolved Symbols

- **Governing Issue (`C6`, `E-07`):** Addendum No. 02 (`addenda/ADD-02_addendum_two.md`, dated **`2026-08-07`**) postdates all drawing Revision 2 blocks (`2026-07-27`) and IFC Rev 1 (`2026-07-24`). On `E-201` inside the Revision 2 cloud in Grid Bay `A1`, `ADD-02` Item 02-1 deletes the **4** standard duplex receptacles (`R1`) serving withdrawn cabinet positions and adds **2** quadraplex receptacles (`R2`) at the first and second deleted positions from the south (nearest South `P2` masonry wall -> `DRY-MASONRY`). Revision 2 (`2026-07-27 IN-ROW CRAH UNITS ADDED`) on `A-101`, `M-101`, `A-102`, `E-201`–`E-204`, and `E-211` governs the equipment census of **28 CRAH units** (4 perimeter `CRAH-01`–`CRAH-04` + 24 in-row `CRAH-A01`–`CRAH-F04`), superseding the unupdated `QTY 12` cell in `A-601` (`TILES: PER A-101`).
- **Keyed Notes (`C5`, `E-06`):**
  - `<1>` (`E-201`–`E-204` and `E-211`, counted once on `E-211` per `C1`): **8** `F1` (`DRY-MASONRY`, bays `A1`–`A4` on South `P2` and `D1`–`D4` on North `P2`).
  - `<2>` (`E-201`–`E-204`): **28** `R5` (4 perimeter CRAHs in `DAMP` aprons -> `DAMP`; 24 in-row CRAHs -> `DRY-STUD`).
  - `<3>` (`E-201`–`E-204`): **6** `R7` (`ACCESS-FLOOR`, 5 on `E-202` for `PDU-01`–`PDU-05`, 1 on `E-204` for `PDU-06`).
  - `<4>` (`E-211`): **4** `F1` at egress doors per `A-102` Door Schedule (`D-01` & `D-02` in `P3` -> `RATED-2HR`; `D-04` in `W-W` `P1` & `D-05` in `W-E` `P1` -> `DRY-STUD`; `D-03` is `EGRESS = NO`).
- **Unresolved Symbols (`C3`, `E-04`, `E-04b`):** Two instances of an unscheduled **diamond-inside-square** symbol (distinct from `R7`, which is a circle inside a square on `E-001`) appear on the enlarged PDU Gallery plans and carry **0** quantity in `takeoff.csv`, `locations.csv`, and `bom.csv`:
  1. Sheet `E-232` (`PDU GALLERY — 2 OF 7`), Grid Bay `A4`
  2. Sheet `E-233` (`PDU GALLERY — 6 OF 7`), Grid Bay `C4`
- **Specification Exclusions / Notes:**
  - **While-in-use extra-duty hood & gasketed wet-location plate (`E-13`, `26 20 00 2.3/2.5`, `26 05 33 2.5`):** Required for `DAMP` receptacles and `R5`, but not carried in `product_data/device_catalogue_2026.md`; documented in `basis.md` with no BOM line carried.
  - **Duct smoke detector material (`28 31 76 1.3`):** `D1` is furnished under Division 23; `bom.csv` carries installation labour `INS-DUCT-DET` only.
  - **Fire-rated wall box separation (`E-14`, `07 84 00 3.1`, `UFC 3-520-01 3-6.1`):** All boxes in `P3` (`RATED-2HR`) carry `ACC-FIRESTOP-PAD` and require minimum 300 mm (12 inch) separation between opposite-face boxes.
  - **Mounting heights (`E-15`, `E-002`, `UFGS 26 20 00 3.1.10`):** Receptacles `R1`–`R6` mounted at 460 mm AFF to centre; `F1`/`F2`/`F6` at 2286 mm AFF; `F3` at 1067 mm AFF; `J1`/`P1` at 2600 mm AFF.

---

### Deliverables & Verification

All five files are packaged in `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/submission.zip`:
- `takeoff.csv` — 17 type mark rows (`type_mark, description, quantity`)
- `locations.csv` — 143 aggregated rows (`sheet, type_mark, grid_bay, condition, count`) matching `takeoff.csv` and `bom.csv`
- `bom.csv` — 83 attribution rows + 18 `(PURCHASE)`/`(STOCK)` rows (`line_item, description, for_type_mark, condition, quantity, unit, unit_price, extended_price`)
- `register.csv` — 147 rows covering all 23 Section 5 clauses (`E-01`–`E-22` including `E-04b`) plus governing specifications, standards, and drawing/product-data inputs
- `basis.md` — full basis of estimate covering conventions, sheet sources, governing issue, unresolved symbols, condition split, chosen assemblies, while-in-use hood exclusion, mounting heights, spare-stock/carton method, and basket/purchase totals

Verification via `/tmp/ple_work/limits.py` ran **19** independent limit checks directly against `output/submission.zip` (covering all deliverables, schemas, exact counts, `ADD-02` governance, keynotes, assemblies, fire-rated separation, `F3` mounting rules, `P1` covers, `IG` conductors, 5% spare stock, whole cartons, band pricing, basket vs purchase totals, register, and basis) with **0 failures** and **0 left-out items**.