The 95% construction document package for the condenser water heat rejection replacement at the Papago Federal Center (Phoenix, Arizona) is complete and delivered in `/filesystem/final_batch4__mechanical_task3_ct_heat_lcc__blind/output/submission.zip`.

---

### 1. Governing Criteria, Conflict Resolutions, and Engineering Determinations

* **Governing Document Hierarchy (`DC-02 Rev 3`, Paragraph 2; `RFI-031`)**:
  * `DC-02 Mechanical Design Criteria Memorandum Rev 3` (14 August 2026) governs project criteria, conventions, simulation coupling, and deliverable schemas.
  * `UFC 3-410-01` (28 July 2025, Change 1) governs outdoor design wet-bulb sizing (`2-4.2.4`) and mechanical code amendments (`3-2.8.2` / IMC 908.5 automatic blowdown and chemical feed).
  * `GSA PBS-P100` (2024) governs cooling robustness/redundancy (`5.1.3`), configuration, VFDs, equalizing lines, isolation valves, 4 ft minimum basin clearance (`5.3.2.3`), 25 ft minimum OAI separation (`5.3.3.2 Table 5.2`), and prohibition of galvanized steel on water-contact surfaces (`5.3.3.11`).
  * `UFM 3-230-13` (5 February 2026) and `WT-01` (Rev 1) govern water treatment, scaling indices (`PSI >= 5.60` at design `CWR_F` using the 2022-07-26 complete USGS WQP analysis), silica solubility (`150 ppm` `SiO2`), and the `LOSS-FACTOR` evaporation rule (`5-2.1.3`).
  * `10 CFR Part 431 Subpart B` (`§ 431.25(h) Table 5`, `§ 431.36(b)(1)(i)`) governs minimum nominal full-load fan motor efficiencies.
  * `10 CFR Part 436 Subpart A`, `EC-01 Rev 0`, and `NISTIR 85-3273-40` (2025 Annual Supplement to NIST Handbook 135) govern the life-cycle cost analysis.
  * `M-401 Rev C` and `S-401 Rev C` govern roof equipment zones, OAI locations, and framing zone allowable superimposed loads.
  * `PW-LTR-014` as amended by `PW-LTR-019` governs reclaimed water annual makeup allocations, peak-day makeup limits, and blowdown discharge limits.
  * `E-501 Rev C`, `E-601 Rev C`, and `RFI-034` govern MCC spare capacities (`528.00 kW` on MCC-R1, `590.00 kW` on MCC-R2, and `641.1372 kW` on MCC-R3 after deducting `18.8628 kW` for continuous exhaust fans EF-L7, EF-L8, and EF-L9).
  * `EnergyPlus` source files (`CondenserLoopTowers.cc`, `ChillerElectricEIR.cc`, `CurveManager.cc`, `Psychrometrics.cc/.hh`) and datasets (`Chillers.idf`, `PerfCurves.idf`) govern the thermal/hydraulic/psychrometric simulation.

* **Documented Conflict Resolutions (`DC-02` Paragraph 9.1)**:
  * `CONFLICT 1: ADOPTED UFC 3-410-01 Paragraph 2-4.2.4 | SET ASIDE GSA PBS-P100 Paragraph 5.3.1`
  * `CONFLICT 2: ADOPTED UFM 3-230-13 5 February 2026 | SET ASIDE UFC 3-230-13 2023`
  * `CONFLICT 3: ADOPTED M-401 Revision C | SET ASIDE M-401 Revision B`

* **Climatic, Freeze Protection, and Evaporation Basis**:
  * **POR**: NCEI LCD Phoenix Sky Harbor International Airport (`2022–2024`), `FM-15` and `FM-16` observations only (`180` bins of `2 °F WB × 5 °F DB` scaled to `8760.0 h/yr`; mean station pressure `28.7221 in. Hg` = `97,264.1 Pa`). Records for Tucson (`LCD_72274023160_TUCSON_INTL_AP_AZ_2024.csv`) are excluded per `DC-02` para 5.1.
  * **Outdoor Wet-Bulb Basis**: Design/sizing uses `1.0%` annual POR wet-bulb (`75.0 °F`) + `5 °F` = **`80.0 °F`** (`UFC 3-410-01` para 2-4.2.4); redundancy check (one cell out of service) uses `0.4%` annual POR wet-bulb (`76.0 °F`) + `5 °F` = **`81.0 °F`** (`GSA PBS-P100` para 5.1.3; `RFI-031` Response 1).
  * **Freeze Protection (`DC-02` para 5.4)**: The `99.6%` annual dry-bulb temperature from the POR is **`41.0 °F`** (`> 32.0 °F`), so basin heaters and heat-traced makeup piping are **not required** (`BASINHEATER NO`).
  * **Evaporation Formulation (`DC-02` para 7; `EC-01` para 6)**: **`LOSS-FACTOR`** (`UFM 3-230-13` para 5-2.1.3c: `E = 0.001 · R_gpm · Range_F`) is declared and used consistently for `WaterBalance`, `OffDesign`, and `PW-LTR-014`/`PW-LTR-019` allocation checks (under `SATURATED-EXIT`, desert adiabatic humidification at `112 °F DB / 80 °F WB` drives peak-day makeup above the firm allocations for all compliant selections). Life-cycle economic water/sewer/treatment costs on `LifeCycleCost` are priced using `SATURATED-EXIT` quantities for both the proposed and basic designs as required by `EC-01` para 6.

* **Economic Basis (`EC-01`, `10 CFR 436`, `NISTIR 85-3273-40`)**:
  * Base date `1 October 2025`, `ConstructionPeriod_yr = 1`, `StudyPeriod_yr = 26` (`1 + 25 yr` service life of `SS-304`/`SS-316`), `DiscountRate = 0.03` (3.0% real DOE FEMP), implied long-term inflation `1.5%`, `UPVStarElectricity = 15.335223` (West / Mountain / Commercial / Electricity), `UPVStarWater = 21.777005` (`3.5%` nominal escalation restated at `1.5%` implied inflation), `UPVNonFuel = 16.905969`.

---

### 2. Selected Plant Designs, Key Results, and Governing Constraints

| Parameter | CUP | ANNEX | LAB |
|---|---|---|---|
| Selected Cells & Model | `4 × CTX-0600-S` | `4 × CTX-0900-S` | `3 × CTX-0900-H` |
| Material / Eliminator / Motor | `SS-304` / `DE-2` (0.002%) / `20 hp` (91.7%) | `SS-304` / `DE-2` (0.002%) / `30 hp` (93.6%) | `SS-304` / `DE-2` (0.002%) / `20 hp` (91.7%) |
| Design Flow (`CWFlow_gpm` / per cell) | `1,804.0 gpm` (`451.0 gpm`) | `2,850.0 gpm` (`712.5 gpm`) | `2,031.0 gpm` (`677.0 gpm`) |
| Reset Schedule (`CWSMIN` / `CWSOFFSET`) | `65.0 °F` / `11.5 °F` | `75.0 °F` / `9.1 °F` | `58.0 °F` / `8.8 °F` |
| `CWSDESIGN` / Achieved `CWS_F` | `85.45 °F` / `85.37 °F` | `84.50 °F` / `84.29 °F` | `86.20 °F` / `86.00 °F` |
| Redundancy (`81 °F` WB, N-1 cells) | `917.72 tons` (`87.83 °F <= 95 °F`) | `968.63 tons` (`86.23 °F <= 95 °F`) | `1,233.49 tons` (`90.11 °F <= 95 °F`) |
| `COC` / `MaxAllowableCOC` / `PSI` | `4.14` / `4.1443` / `5.6008` | `4.72` / `4.7212` / `5.6002` | `3.88` / `3.8826` / `5.6005` |
| `AnnualMakeup_kgal` / Limit (`loss-factor`) | `8,403.90` / `10,300` | `12,599.45` / `12,600` | `14,496.67` / `17,400` |
| `PeakDayMakeup_gal` / Limit (`loss-factor`) | `43,272.57` / `58,000` | `44,904.81` / `62,000` | `57,349.08` / `80,000` |
| `PeakCoincidentDemand_kW` / MCC Spare | `515.17 kW` / `528.00 kW` | `586.67 kW` / `590.00 kW` | `634.49 kW` / `641.14 kW` |
| `AnnualPlantEnergy_kWh` | `2,127,521.23 kWh` | `3,758,165.19 kWh` | `3,180,876.06 kWh` |
| `Investment_USD` | `$786,200.00` | `$988,000.00` | `$926,220.00` |
| `LCC_USD` | `$5,646,855.26` | `$8,094,801.93` | `$7,776,406.05` |
| `BasicDesignLCC_USD` | `$5,891,324.73` | `$7,900,807.95` | `$8,064,175.77` |
| **`NetSavings_USD`** | **`$244,469.47`** | **`-$193,993.98`** | **`$287,769.72`** |
| **Governing Constraint** | `tower capability` (`0.0150`) | `water allocation` (`0.0000`) | `electrical capacity` (`0.0104`) |

* **ANNEX Negative Net Savings Explanation**: `PW-LTR-019` reduced ANNEX's firm annual allocation from `13,300` to `12,600 kgal/yr`. Under `12,600 kgal/yr`, `4 × CTX-0600-S` (`~13,055 kgal/yr` minimum at its `4.17` max COC) cannot comply, and `2`-cell configurations fail the redundancy flow envelope (`2 × 0.75 · Q_nom > 1.2 · Q_nom`). The only compliant family is `4 × CTX-0900-S` at `>= 2,850 gpm` (`4.72` COC, `12,599.45 kgal/yr`), which brings design `CWR` down to `92.91 °F`. Because the `EC-01` Paragraph 5 basic design (`3 × CTX-0900-S` at `2,100 gpm`, `COC = 3.0`, `13,733 kgal/yr` SE / `15,043 kgal/yr` LF) is non-compliant with `PW-LTR-019`, the mandatory 4-cell `2,850 gpm` plant has negative net savings (`-$193,993.98`), which is the maximum net savings (lowest LCC, `$8,094,801.93`) achievable among all compliant ANNEX designs.

---

### 3. Deliverables in `/filesystem/final_batch4__mechanical_task3_ct_heat_lcc__blind/output/submission.zip`

* `CT_SCHEDULE_CUP.dxf`, `CT_SCHEDULE_ANNEX.dxf`, `CT_SCHEDULE_LAB.dxf`: Schedule sheets and roof layouts in `M-401 Rev C` coordinates (`M-CTWR-SCHD`, `M-CTWR-PLAN`, and `G-TBLK` carrying `REVISION C`), visually verified for legibility and zero overlap.
* `CT_CALC_CUP.xlsx`, `CT_CALC_ANNEX.xlsx`, `CT_CALC_LAB.xlsx`: Five-sheet workbooks (`DesignPoint`, `OffDesign` with 180 bins totaling `8760.0 h`, `WaterBalance`, `Energy`, `LifeCycleCost`), all generated from a single deterministic script (`/tmp/ple_work/scratch/build_all.py`) so every number agrees internally across DXF, XLSX, and `design_basis.md`.
* `constraint_register.csv`: 176-row register (`id, document, clause, requirement, value, items_bound`) citing only governing documents and data inputs, with zero superseded/cancelled authorities.
* `design_basis.md`: Governing criteria, conflict resolutions, weather/freeze/evaporation determinations, governing constraints, and calculation methodology.

---

### 4. Independent Limits Verification

`/tmp/ple_work/limits.py` opens `output/submission.zip` alongside all workspace reference files (`E-501`, `E-601`, `M-401 Rev C`, `S-401 Rev C`, `M-601`, `VD-02`, `VD-05`, `EnergyPlus_datasets_Chillers.idf`, `EnergyPlus_datasets_PerfCurves.idf`, `EnergyPlus_src_*.cc/.hh`, `LCD_*.csv`) and checks 33 limit suites covering package completeness, cross-deliverable consistency, POR bin scaling, freeze protection, chiller staging, redundancy, electrical spare capacity, water chemistry/allocations, motor efficiencies, drift, sound, materials, siting/clearances/framing/OAI separation, and Federal LCC methodology. All 33 checks passed with zero failures (`fails: []`, total package `NetSavings_USD = $338,245.21`).