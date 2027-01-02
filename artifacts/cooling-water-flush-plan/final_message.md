The complete Tull Creek Data Hall PCW cleaning, flushing, passivation, and turnover package has been finalized, verified, and written to `output/submission.zip`. All 26 checks in `/tmp/ple_work/limits.py` — covering every task rule, register clause, cross-file reconciliation, hydraulic/chemical/discharge/water/power limit, and MOP governing-constraint format — pass with zero failures.

### Direct Answers & Key Engineering Basis

1. **Circuit Line Assignments, Volumes, Hydraulics, and Skid Selection** (`M-PID-101..104` Rev C, `M-ISO-201..204` Rev C, `M-601` Rev C, `M-602` Rev C, `M-603` Rev C, `23 25 16` cl. 3.2–3.3, `UFC 3-230-13` cl. 5-3.7, `DOE-HDBK-1012/3-92`, `VD-01`, `VD-02`, `VD-05`, `SW-04`/`E-701`, `C-101`):
   - `3.28 ft/s` (`UFC 3-230-13` cl. 5-3.7) governs over `2.0 ft/s` (`23 25 16` cl. 3.3.b) for non-PHE/non-cold-plate circuits (`C1, C7, C8`), while `4.00 ft/s` governs `C2, C3, C4, C5, C6`.
   - **C1** (`1041–1044`; `PMP-101`, `BT-101` in-path; `MER-1`, `150 kW` limit; `26 ft` lift; $V_f = V_s = 32,983.40\text{ gal}$; gov. `1043`, ID `6.065 in`, 4 legs): `FS-1200-A` (`75 kW`) at `1,240.0 gpm` (`v = 3.443 ft/s`, `Re = 161,107`, $H_{\text{req}} = 94.49 \le H_{\text{avail}} = 110.00\text{ ft}$).
   - **C2** (`2011–2013`; `HX-201A` bypassed; `MER-1`, `150 kW`; `22 ft` lift; $V_f = 5,596.03\text{ gal}$, $V_s = 7,946.03\text{ gal}$; gov. `2011`, ID `7.981 in`): uniform `1,000.0 gpm` (`v = 6.413 ft/s`, `Re = 394,937`) on `FS-1200-A` ($H_{\text{req}} = 89.19 \le 145.00\text{ ft}$) for `INITIAL_FLUSH`/`CHEM_CLEAN`/`FINAL_FILL` and `FS-600-A+FS-600-B` (`60 kW`, $H_{\text{req}} = 115.26 \le 129.33\text{ ft}$) for `DRAIN_RINSE`/`PASSIVATE`.
   - **C3** (`2021–2023`; `HX-201B` bypassed; `MER-2`, `95 kW`; `22 ft` lift; $V_f = 6,203.19\text{ gal}$, $V_s = 8,553.19\text{ gal}$; gov. `2023`, ID `6.065 in`, 2 legs): `FS-1200-A` (`75 kW`) at `1,140.0 gpm` (`v = 6.330 ft/s`, $H_{\text{req}} = 106.91 \le 125.40\text{ ft}$).
   - **C4** (`4021–4024`; `CDU-301`, `CP-311` bypassed; `L3-N`, `90 kW`; `48 ft` lift; $V_f = 5,956.64\text{ gal}$, $V_s = 8,536.64\text{ gal}$; gov. `4021`, ID `6.065 in`): single `FS-600` (`30 kW`) at `450.0 gpm` (`v = 4.997 ft/s`, $H_{\text{req}} = 126.57 \le 141.00\text{ ft}$).
   - **C5** (`4031–4034`; `CDU-302`, `CP-321` bypassed; `L3-S`, `90 kW`; `44 ft` lift; $V_f = 6,405.83\text{ gal}$, $V_s = 8,985.83\text{ gal}$; gov. `4033`, ID `4.026 in`, 3 legs): single `FS-600` (`30 kW`) at `480.0 gpm` (`v = 4.032 ft/s`, $H_{\text{req}} = 131.23 \le 134.00\text{ ft}$).
   - **C6** (`4041–4043`; `CP-331` bypassed; `L3-W`, `90 kW`; `48 ft` lift; $V_f = 4,227.15\text{ gal}$, $V_s = 5,677.15\text{ gal}$; gov. `4041`, ID `6.065 in`): `FS-600-A` (`30 kW`) at `450.0 gpm` (`v = 4.997 ft/s`, $H_{\text{req}} = 131.24 \le 141.00\text{ ft}$).
   - **C7** (`5011–5013`; `CL-401` bypassed; `ROOF`, `45 kW`; `72 ft` lift; $V_f = 4,085.96\text{ gal}$, $V_s = 6,035.96\text{ gal}$; gov. `5011`, ID `6.065 in`): `FS-600-A` (`30 kW`) at `410.0 gpm` (`v = 4.553 ft/s`, $H_{\text{req}} = 138.43 \le 146.87\text{ ft}$).
   - **C8** (`6011–6013`; `ST-601` in-path; `YARD`, `120 kW`; `14 ft` lift; $V_f = V_s = 5,790.75\text{ gal}$; gov. `6013`, ID `3.068 in`, 2 legs): `FS-600-A` (`30 kW`) at `235.0 gpm` (`v = 5.099 ft/s`, $H_{\text{req}} = 139.27 \le 168.63\text{ ft}$, `ST-601` drop `23.01 <= 25.0 ft w.c.`).

2. **Hydrostatic Testing** (`23 21 16` cl. 3.3, `01 91 13` cl. 1.3, `CX-02`):
   - `C1` (`TR-0412`), `C2` (`TR-0413`), `C4` (`TR-0415`), and `C8` (`TR-0419`) have signed charts on file and are accepted (not retested).
   - `C3` (`TR-0414`), `C5` (`TR-0416`), `C6` (`TR-0417`), and `C7` (`TR-0418`) lack chart evidence on file and are tested at `127.5 psig` (`<= 150 psig` temporary rating) for `2.0 h` (`120 min`) using the contractor's lump-sum test pump during hours `0–8` (prior to `TM-1 = 144 h` and chemical cleaning).

3. **Treatment Programme, Cleaning, Rinse Cascade, and Discharge** (`UFC 3-230-13`, `SW-02`, `SW-03 Rev B`, `VD-04`, `VD-06`, `C-101`):
   - `SW-02` `Cl + SO4 = 860 mg/L > 800 ppm` disqualifies `NB-700` (Nitrite-Azole, `6-2.2.2`) and Molybdate-Nitrite-Azole (`6-2.2.4`). Hardness `288 mg/L > 250 ppm` (`Table 6-1`, `6-2.1`) is managed via `SF-1` (`SV-2`, `88,000 grains/day` = `5,231 gal/day`), staggering `FINAL_FILL` across Days 23–25 (`<= 5,160 gal/day`) and blending `5,000 gal` via `SV-2` into `C1`/`C8` final rinses.
   - `CL-100` (`1.5 gal/1,000 gal V_s`) is used on `C1–C5, C7`; neutral `CL-210` (`2.0 gal/1,000 gal V_s`, `pH <= 8.5`) on `C6` (aluminium `CP-331`) and `C8` (galvanized), each with `PD-45` at `4.5 ppm` active polymer (`5-3.7`) circulated `24.0 occupied hours` (`5-7.3.2.2.b`).
   - Spent cleaner from `C4–C7` (copper pipe: `1.6–3.4 mg/L Cu > 1.0`) and `C8` (galvanized: `5.5 mg/L Zn > 1.0`) is hauled by vacuum tanker (`26,466.33 gal`); `C1–C3` go to `MH-14` (`SEWER`).
   - Rinse requires `n_r = 6` (`C1, C2, C3, C8`, $\eta = 0.62$) and `n_r = 8` (`C4, C5, C6, C7`, $\eta = 0.45$) to reach `C_n <= 669.24 <= 676.5 microS/cm`. The 7-step cascade chain **`C1 -> C5 -> C3 -> C4 -> C8 -> C2 -> C6 -> C7`** reduces sewer discharge from `534,549.7 gal` to **`496,284.08 gal`** (`<= 500,000 gal`, `0.74%` margin).
   - All circuits use **Polysilicate-Azole** (`PS-330` `40 ppm` passivation / `80 ppm` maintenance `SiO2`; `TA-90` `10 ppm` passivation / `12 ppm` maintenance `TTA` on `C4–C7`; `14-day` occupied hold per `Table 5-14`/`5-15`; `RETAIN_AND_TOP_UP` per `23 25 16` cl. 3.8).

4. **Schedule, Cost, Governing Constraints, and Register Scope**:
   - Campaign finishes at **`601.57 h`** (Day 25, ahead of `TM-4 = 1,128 h`), obeying `SI-05` (`FS-1200-A` from `48 h`), `SI-04` (reduced Days 2–3 metered water; Day 6 shutdown), and 2 crews (`25` shifts).
   - **Total Cost**: **`$53,523.18`** (Skids `$11,120.00`, Crews `$20,500.00`, Water `$5,729.77`, Effluent `$9,111.41`, Chemicals `$7,062.00`).
   - **Governing Constraints (`23 25 16` cl. 1.6)**: `DAILY_WATER_ALLOCATION` (`margin 0.0022`) binds `C1, C3, C4, C5`; `DISCHARGE_AUTHORIZATION_VOLUME` (`margin 0.0074`) binds `C2, C6, C7, C8`.
   - **Excluded Documents & Non-Applied Open Clauses**: `UFC 3-240-13FN` (cancelled), `M-PID-103 Rev A` (superseded), `SW-03 Rev A` (superseded volume), `40 CFR 122` (NPDES inapplicable to POTW), `Section 22 11 23` (domestic water), `VD-08` (comfort chiller), and `RFI-009` (roofing) are excluded from `constraint_register.csv` and documented in `MOP.md` Section 7; open boiler/cooling-tower/categorical-SIU/manufacturer-classification/unused-chemical clauses in `UFC 3-230-13`, `29 CFR 1910.1200`, `40 CFR 403`, `VD-06`, and `DOE-HDBK-1012/3-92` do not govern this scope and are omitted for register precision.

### Deliverables in `output/submission.zip`

- `flush_plan.csv` — 52 stage rows across `C1–C8` with Colebrook-White hydraulics, cascade sources, sewer/haul routing, bypass protection, and `RETAIN_AND_TOP_UP`.
- `chemistry_plan.csv` — 40 dosing rows (`CL-100`/`CL-210`, `PD-45`, `PS-330`, `TA-90`) on $V_s$ with whole-package rounding and pH band intersections.
- `acceptance_matrix.csv` — 168 gate rows (`RINSE`, `PASSIVATION`, `DISCHARGE`, `TURNOVER`) for all 8 circuits.
- `schedule.csv` — 55 activities (`0.0 h` to `601.57 h`) with zero skid/crew overlap and full cascade/milestone ordering.
- `resources.json` — `skid_assignment`, `water_profile`, `discharge_profile`, `power_check`, `chemical_orders`, and apportioned `cost` (`total_usd = 53523.18`).
- `constraint_register.csv` — 151 rows citing only current, adopted documents with printed titles, clauses, and plain-digit values (zero placeholders or banned citations).
- `MOP.md` — execution narrative, design basis, excluded scope (`cl. 3.10 f`), exact `GOVERNING CONSTRAINT` lines, conflict resolutions, document defects, rejected documents, and `29 CFR 1910.1200` / `VD-07` HazCom safety plan.