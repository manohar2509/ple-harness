The roof deck design for Building A of the DC-2 Helena Data Centre (Project No. `DC2-2026-014`) is complete and packaged in `/filesystem/final_batch4__structural_task7_roof_deck_design__blind/output/submission.zip`.

---

### 1. Governing Documents, Conflicts Resolved, and Audit Notes

- **Structural Design Criteria:** `EOR-DC-RD-01 Rev 2` (31 July 2026) governs in full (`T-118` Clause 3.3); `Rev 1` (15 May 2026) is superseded. Rev 2 requires unreduced roof live load on the deck `Lr = 20 psf` (Clause 4.2, 18 sq ft panel tributary area <= 200 sq ft), four-direction windward (`0.75 hd`) and leeward (`1.0 hd`) obstruction drifts plus windward parapet drifts (Clause 5.4), `20%` flat roof snow added to the seismic effective weight when `pf > 30 psf` (Clause 7.2), computed flexible/semi-rigid diaphragm classification (Clause 9.3), and perimeter/opening-edge attachment minimums `>= 36/7` support pattern and `>= 3` sidelap connectors per span (Clause 10.4).
- **Geometry of Record:** `DC2-A-STR_Roof_Structure_Model_RevC.ifc` governs where 2D drawings differ (`T-118` Clause 3.1; `DC2-A-STR_Model_Note.txt` Sec. 5; `A-201 Rev C` Note 5), coordinated with `A-201 Rev C`, `M-401 Rev C`, `S-101 Rev 3`, and `S-501 Rev 2`. `A-201 Rev B` (`SCR-N` at `y = 158 ft`) is superseded; `SCR-N` sits at `y = 164.0 ft` (`south face y = 163.67 ft`). Adjacent Building B units (`DC1-RTU-11`, `DC1-EF-3`) in `Rooftop_Equipment_Schedule.xlsx` are excluded.
- **Ground Snow & Seismic Maps:** `SNOW-2026-014 Rev 0` (accepted by the AHJ 28 April 2026) governs (`pg = 63 psf`, Risk Category II 50-year MRI basis per `UFC 3-301-01` para 2-4.5 / `IBC 1608.2.3`); `Met_Station_Records_Canyon_Ferry.csv` (3,830 ft) is only a supporting station record and does not represent the 4,880 ft site. `USGS_ASCE7-22_RC-III_SiteClass-D_46.6832_-111.9756.json` governs (`SDS = 0.44`, `SD1 = 0.24`, `SDC D`); the 2019 preliminary ASCE 7-16 RC-II Site Class C JSON is non-governing.
- **Procurement & Archive:** Under `OBD-DC2-A` Sec. 5 (9-week delivery allowance) and `Deck_Stock_Availability_2026-07.xlsx`, **16 gage** (14-week mill order) is unavailable and excluded; **22, 20, and 18 gage** G60 NORDECK B-36 panels are ex-stock (2–4 weeks). `Hall_A_Deck_Design_2019_Butte.pdf` is a non-governing archive reference.
- **Register Audit Notes:**
  - `NORDECK_B-36_Steel_Deck_Catalogue_2026.pdf` `5.4, Table 5-1 (745)` was intentionally replaced by `691 plf` because Zone `Z2` was changed from `22 ga 36/9 BP ns=4` (`Sn = 745 plf`) to `22 ga 36/9 BP ns=3` (`Sn = 691 plf`, `G' = 16.1 kip/in`) to widen the `S10` collector margin; `ns=4` is no longer used in the design.
  - `29 CFR 1910 Subpart D` (general-industry walking-working surfaces, superseded during erection by `29 CFR 1926 Subpart R`), `Met_Station_Records_Canyon_Ferry.csv` (supporting lower-elevation station record only), and `USGS_ASCE7-16_RC-II_SiteClass-C_46.6832_-111.9756_(2019_preliminary).json` (superseded 2019 preliminary map) do not govern the roof deck design and are excluded from the register.

---

### 2. Collector Margin (`S10`), Design Basis, Snow Drifts, and Diaphragm Results

- **Collector Margin (`S10`):** Assigning the North perimeter band (`x = 18..210 ft, y = 168..180 ft`) to `Z1` (`18 ga, 36/9, SCREW-10, 4/span`, `G' = 37.8 kip/in`) and softening the South band `Z2` (`x = 18..210 ft, y = 0..24 ft`) to `22 ga, 36/9, BP, 3/span` (`G' = 16.1 kip/in`) reduces `S10` amplified collector force from `56.86 kip` to **`55.89 kip`** (**3.64% margin** below the `58.0 kip` `W12x26` bolted splice capacity per `LAT-2026-003` Clause 6.2.1). Under the gross-panel `Fpx = 195.4315 kip` distribution, `S10` amplified collector force is `55.98 kip` (**3.48% margin**); under net-area `Fpx = 190.87 kip`, `54.58 kip` (**5.9% margin**).
- **DesignBasis (`deck_design.xlsx`):**
  - `PG_PSF = 63`, `CE = 0.9`, `CT = 1`, `IS = 1.1`, `PF_PSF = 43.66`, `GAMMA_PCF = 22.19`, `LR_PSF = 20`
  - `QH_PSF = 29.93`, `A_ZONE_FT = 12.8` (Zone 3 `-101.2 psf`, Zone 2 `-74.2 psf`, Zone 1 `-47.3 psf`, Zone 1-prime `-32.3 psf`)
  - `SDS = 0.44`, `IE = 1.25`, `R = 3.25`, `W_SEISMIC_PSF = 26.732`, `FPX_KIP = 195.43`, `WIND_X_KIP = 118`, `WIND_Y_KIP = 152`, `DIAPHRAGM_CLASS = SEMI-RIGID`.
- **Drifts (`deck_design.xlsx`):**
  - `MEP-PH-1` face `W`: `peak_surcharge_psf = 104.28`, `band_from_ft = 60`, `band_to_ft = 41.2`
  - `SCR-N` face `S`: `peak_surcharge_psf = 89.46`, `band_from_ft = 163.67`, `band_to_ft = 147.54`
  - `PARAPET` face `N`: `peak_surcharge_psf = 34.00`, `band_from_ft = 179.33`, `band_to_ft = 167.07`
  - `RTU-1` face `E`: `peak_surcharge_psf = 98.17`, `band_from_ft = 36`, `band_to_ft = 53.7`
- **Diaphragm FEA (`LAT-2026-003` model at zoned `G'`, regularisation `0.0386% <= 2%`):**
  - `S05` (X): `max_shear = 376.0 plf`, `max_defl = 0.495 in`, `chord = 10.71 kip`, `collector = 14.97 kip`, `SEMI-RIGID`
  - `S06` (Y): `max_shear = 705.2 plf`, `max_defl = 1.036 in`, `chord = 26.16 kip`, `collector = 16.47 kip`, `SEMI-RIGID`
  - `S07` (X): `max_shear = 626.9 plf`, `max_defl = 0.815 in`, `chord = 17.26 kip`, `collector = 27.95 kip`, `SEMI-RIGID`
  - `S08` (Y): `max_shear = 956.8 plf`, `max_defl = 1.340 in` (`<= 1.60 in`), `chord = 34.29 kip` (`<= 38.0 kip`), `collector = 21.58 kip`, `SEMI-RIGID`
  - `S10` (X w/ `Omega_0 = 2.0`): `collector = 55.89 kip` (`<= 58.0 kip`), `SEMI-RIGID`

---

### 3. Roof Deck Zoning, BOM, and Installed Cost

Using NORDECK B-36 1.5 in Type B deck (3-span continuous across 26K9 joists at 6 ft-0 in o.c.), with 28 cells (`1,008 sf`) voided at framed openings `RO-1`, `RO-2`, and `RO-3` (`y = 60..84 ft` touched by `30 x 20 ft` opening) and `1,172` decked cells (`42,192 sf`):

- **Z1** (`18 ga`, `36/9`, `SCREW-10`, `4/span` — 3 rectangles: West `0..18, 0..180`, East `210..240, 0..180`, North `18..210, 168..180`; governing `S08`): covers all four Zone 3 corners, `SCR-E` drifts, North stiffness transfer, and `956.8 plf` East-wall shear (`phi_d Sn = 1039.5 plf`, `G' = 37.8 kip/in`).
- **Z2** (`22 ga`, `36/9`, `BP`, `3/span` — 1 rectangle: South `18..210, 0..24`; governing `S07`): satisfies Zone 2 uplift (`68.71 <= 74.50 psf`), shear (`470.9 <= 483.7 plf`), and `D + S` (`98.18 <= 106 psf`) while moderating South collector stiffness (`G' = 16.1 kip/in`).
- **Z3** (`18 ga`, `36/7`, `SCREW-10`, `3/span` — 8 rectangles tiled around `RO-1`, `RO-2`, `RO-3`, and `Z4`; governing `S02`): carries all `MEP-PH-1`, `SCR-N`, and `RTU-1..12` drifts (`160.94 <= 177 psf`, max deflection `0.272 in <= 0.30 in`) and provides `G' = 26.8 kip/in` (`S08` deflection `1.340 in <= 1.60 in`).
- **Z4** (`22 ga`, `36/7`, `SCREW-10`, `3/span` — 1 rectangle: `66..180, 60..120`; governing `S04`): low-snow `MEP-PH-1` interior satisfying Clause 10.4 opening-edge minimums (`36/7, ns=3`).

**Constructability & BOM:** `2` gages (`18, 22`), `3` attachment patterns, `4` zones, `13` rectangles (`<= 14`).  
`BOM`: `deck area 18 gage = 30,744 sf`, `deck area 22 gage = 11,448 sf`, `support fasteners = 18,136 ea`, `sidelap connectors = 7,640 ea`.  
**Total Installed Cost (`CP-RD-2026`):** **$224,217.04** (Direct `$203,437.04` + Indirect `$20,780.00`).

---

### 4. Deliverables and Limits Verification

Written at the root of `/filesystem/final_batch4__structural_task7_roof_deck_design__blind/output/submission.zip`:
1. `deck_design.xlsx` — `Zones`, `DesignBasis`, `Drifts`, `CalcSummary`, `Diaphragm`, and `BOM` sheets populated from the unified model.
2. `roof_deck_plan.dxf` — roof deck plan in feet (`$INSUNITS = 2`) with closed `LWPOLYLINE` zone rectangles on `S-DECK-ZONE`, `zone_id` `TEXT` labels inside rectangles on `S-DECK-TEXT`, framing on `S-FRAMING`, openings on `S-OPENING`, gridlines, and schedule.
3. `constraint_register.xlsx` — `Register` sheet with 143 verified rows citing only governing documents and exact stated clauses/values.
4. `design_basis.md` — full engineering narrative dynamically generated from the same FEA/cost script so every number matches `deck_design.xlsx` identically.

All 27 independent limit checks in `/tmp/ple_work/limits.py` pass with zero failures.