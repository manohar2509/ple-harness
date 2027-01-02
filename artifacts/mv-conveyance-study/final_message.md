The conveyance study package for Solicitation **FA4610-26-R-0031** (Project **PCSFA 24-0117**, Pacific Crest Space Force Annex 13.8 kV Site Distribution) has been completed, verified, and delivered to `output/submission.zip`.

---

### 1. Summary of Recommended Conveyances (`C01` – `C07`)

All seven medium-voltage circuits were evaluated across every conveyance type required by RFP Section 01 11 00 (Amendment 0002) paragraph 1.4 (`CEDB`, `UEDB`, `DBC`, `HDD`, `OH` for site circuits; `RMC`, `EMT`, `TRAY-EN`, `TRAY-LD` for interior circuit `C05`), sized for governing ampacity (`PCSFA-IEDS Rev 3` 2.2, 2.3, 4.6) and 0.5 s backup fault-clearing short-circuit withstand (`PCSFA-IEDS Rev 3` 2.4; `E-PDS-001 Rev D`), and designed to satisfy all physical, cable pulling, clearance, cover (`≥ 24 in` per `UFGS 31 00 00` 3.6.1.6 and `UFGS 33 71 02` 3.7.9), and OSHA excavation requirements:

| Item | Circuit | Recommended Type | Cable / Conductor | Sets | Design Current (A) | Governing Ampacity / Set (A) | Route Length (ft) | Total Project Cost ($) | Cost / LF ($/LF) |
|---|---|---|---|---:|---:|---:|---:|---:|---:|
| **C01** | SS1-F1 to MB1-ERA (`MSG-A`) | **CEDB** | 500 kcmil Al | 2 | 640 | 331.5 | 910.00 | $281,936.89 | $309.82 |
| **C02** | SS1-F2 to MB1-ERB (`MSG-B`) | **CEDB** | 500 kcmil Al | 2 | 560 | 331.5 | 1,210.00 | $386,194.87 | $319.17 |
| **C03** | SS1-F3 to CUP1-S (`SWG-C1`) | **CEDB** | 350 kcmil Al | 1 | 400 | 410.1 | 532.43 | $109,176.78 | $205.05 |
| **C04** | CUP1-E to `TX-LS2` | **CEDB** | 250 kcmil Al | 1 | 60 | 291.6 | 1,192.04 | $260,507.71 | $218.54 |
| **C05** | `MSG-A` to `USS-A1` (inside MB-1) | **RMC** | 250 kcmil Al | 2 | 200 | 160.0 | 400.00 | $208,772.41 | $521.93 |
| **C06** | SS1-F4 to `TX-GH1` | **OH** | 1/0 ACSR (250 kcmil UG risers) | 1 | 40 | 196.0 | 1,790.59 | $113,683.81 | $63.49 |
| **C07** | CUP1-N to `TX-W3` | **CEDB** | 250 kcmil Al | 1 | 120 | 291.6 | 697.69 | $112,647.09 | $161.46 |

- **Total Recommended Program Cost (all 7 circuits, including Contingency and SIOH):** **$1,472,919.56**.
- **Admissibility Decisions (RFP 1.4):**
  - `UEDB` and `DBC` are **not permitted** on any site item (`PCSFA-IEDS Rev 3` 4.2; `UFC 3-550-01` 3-11.2.1, 3-11.3.1; `UFGS 33 71 02` 3.7.9).
  - `HDD` as the method of the entire run is **not permitted** on any site item (`PCSFA-IEDS Rev 3` 4.3; `UFC 3-550-01` 3-11.4.1 — directional boring is authorized only for road/parking/channel/TPZ crossings extending ≤ 50 ft beyond edges).
  - `OH` is **permitted** only on `C06` (`SS1-F4` to `TX-GH1`), where short 24 in cover underground risers exit the congested industrial area (`y < 300`) and feed a 1,558.24 ft straight overhead `1/0 ACSR` line (87.0% OH, lowest cost). `OH` is **not permitted** on `C01`, `C03`, `C07` (inside congested industrial area / W-3 crane operating area per `PCSFA-IEDS` 4.1), `C04` (~960 ft inside congested area vs ≤ 250 ft outside, so OH cannot be predominant per RFP 1.4), or `C02` (560 A exceeds single-circuit 477 ACSR 40 °C ampacity of 532 A per `PCSFA-IEDS` 2.2, 4.6 and RFP 3.7).
  - For `C05`, `RMC` (`2 × RGS-5` with 2 sets of 250 kcmil to avoid 500 kcmil jamming at `D/d = 3.077`) is **permitted** (`PCSFA-IEDS` 5.1; `UFC 3-520-01` Table 3-1 Art. 344; `UFGS 26 20 00` 3.1.6.7). `EMT` is prohibited (`UFGS 26 20 00` 3.1.6.7, 3.1.6.2(c)); `TRAY-EN` and `TRAY-LD` are prohibited (`PCSFA-IEDS` 5.1 / `A-501` — 18 in headroom required vs ≤ 16 in available on every path clear of the 10 ft SCIF `IT-1` keep-out; `TRAY-LD` also barred by `UFC 3-520-01` Table 3-1 Art. 328).
- **Shared Trenching / Manholes & Crossings:**
  - `C04` and `C07` share a 325 ft corridor (`x = 700..1025, y = 1065`), including a shared 50 ft `MISSION-DR` HDD bore (84 in cover clearing `W-12` at 56 in top / 68.75 in bottom by 15.25 in ≥ 12 in) and shared manhole `MH-J1` `(1025, 1065)` allocated 50/50 per RFP 3.7, avoiding `RR-SPUR-2` (`x = 0..1002`), `T-203`, and `T-204`.
  - `C03` routes west of `P-1` and `G-4` (`(240,700) -> (210,730) -> MH-C03-1 (210,930) -> (470,930) -> (470,960)`), remaining in `B-1`/`B-6` (`rho ≤ 90`), qualifying 1 set of 350 kcmil (`410.1 A ≥ 400 A`) and avoiding `P-1` saw-cutting, rebar, and `G-4` dipping.
  - `C02` routes south of `SS-1` along `x = 280` (west of `T-2` starting at `x = 300`) to `y = 390`, avoiding both `T-2` (`y = 430`) and `SS-8` (`y = 330`).

---

### 2. Estimating Basis, Rates, and Markups

- **Wage Determination (`29 CFR 1.6(c)(2)(ii)(A)`):** General Decision `CA20260022` **Modification 5** (`2026-08-06`, issued 63 days before the `2026-10-08` sealed bid opening) governs. Loaded labor rates range from **$70.83/hr** (`GROUNDMAN`) to **$109.18/hr** (`LINEMAN`) with statutory burden (`11.65%`) + California WC (`7538`: 8.74%; `5190`: 4.12%; `6218`: 7.35%) applied to base wages only.
- **Equipment Rates (`EP 1110-1-8` paras 3.9–3.10 + `FSI-0826-2207` + `RQ-26-0419`):** Region VII owned rates adjusted for jobsite off-road diesel (`$4.38/gal` vs `$2.26/gal`) and gasoline (`$5.12/gal` vs `$2.49/gal`), e.g., `H25CA040` = `$58.68/hr`, `L50CA001` = `$30.98/hr`, `C80TE008` = `$61.06/hr`.
- **Material Indexing (`Q-2608-114` Note 3 + `BLS PPI WPU102603`):** Conductors marked `(I)` adjusted by `494.096 / 482.612 = 1.023796` (Aug 2026 / Jul 2026), plus recommended waste and `9.5%` sales tax.
- **Markups (RFP 3.6):** `jooh_pct = 9.5%`, `hooh_pct = 4.5%`, `profit_pct = 7.9494%` (`UFC 3-740-05` 11-2.2 weighted guidelines), `bond_rate_pct = 1.2704%` (Sierra Surety Class B + 3% >12-month surcharge on `$1,285,561.02` recommended sum), `escalation_factor = 1.019388` (`UFS 3-701-01` Table 4-2 daily linear interpolation from `2026-09-15` to `2027-08-18`), `contingency_pct = 5.0%`, `sioh_pct = 5.7%`, and `area_cost_factor_applied = 1` (`UFS 3-701-01` 4-1.1).

---

### 3. Register Coverage & Non-Applicable Documents

The `Register` sheet contains **186 rows**, each citing **one requirement, one governing document with `[filename]`, and one clause**, with the `value` column holding **only the exact values set by that clause in that document** (plain digits without thousands commas in all cells) and an additional `computed_result` column holding the project's computed/applied result.

The following workspace files were intentionally **not** cited as governing in `Register`:
- **`10_criteria/reference/FAA_AC_150_5370-10H.pdf`**: Airfield construction specification; PCSFA has no aircraft aprons, runways, or taxiways (`C-101`).
- **`30_geotech/NRCS_SSURGO_mukey_2478607.json`**: Generalized soil map-unit data explicitly subordinated to site borings (`GEO-24-0117` Sec 2; `PCSFA-IEDS` 1.3(6)).
- **`00_admin/Attachment_J-3_Wage_Determination_CA20260022_Mod2.txt`**: Superseded by `CA20260022_Mod5_2026-08-06.txt` under `29 CFR 1.6(c)(2)(ii)(A)` (documented in `Findings` `F-07`).
- **`50_cost/Government_Estimate_Template_PCSFA_FY26.xlsx`**: Defective template applying `ACF = 1.16` contrary to `RFP 3.1` and `UFS 3-701-01` 4-1.1 (documented in `Findings` `F-06`).
- **Superseded files** (`Amd0001_SUPERSEDED`, `PCSFA-IEDS Rev2_SUPERSEDED`, `Protective_Device_Settings_Schedule_RevC_SUPERSEDED`): Superseded per `Transmittal_T-0117-09.pdf`.

---

### 4. Findings in Government-Furnished Documents (`Findings` Sheet)

1. **`F-01` (`E-001 Rev B` vs `E-PDS-001 Rev D`):** `E-001` shows `F1` pickup `560 A`, whereas `E-PDS-001 Rev D` states `640 A`; used `640 A` per `PCSFA-IEDS` 1.3(4).
2. **`F-02` (`C-101 Rev 4` vs `SUE-24-0117`):** `C-101` shows `W-12` top depth `72 in`, whereas SUE test holes `TH-1`/`TH-2` measured `56 in`; used `56 in` per `PCSFA-IEDS` 1.3(5) and `C-101` Note 2.
3. **`F-03` (`C-101 Rev 4` vs `TS-24-0117`):** Tree `T-208` `(170, 395, 14 in DBH, retain)` is omitted from `C-101`, and all retained tree circles on `C-101` are drawn at `0.8 ft/in` DBH instead of `1.0 ft/in` DBH; enforced `T-208` and `1.0 ft/in` DBH per `PCSFA-IEDS` 1.3(7), 4.14.
4. **`F-04` (`GEO-24-0117` Table 2 vs Appendix A / `B-07.csv`, `B-10.csv`):** Table 2 classifies `B-7` and `B-10` as OSHA Type `B`, ignoring `SP`/`SM` granular strata and groundwater (`4.0 ft` at `B-7`, `3.0 ft` at `B-10`); classified as OSHA Type `C` per `29 CFR 1926 Subpart P` Appendix A and `PCSFA-IEDS` 1.3(6), 4.12.
5. **`F-05` (`TD-15AL-133 Rev 3` vs `SUB-33 71 02-07`):** General datasheet states `1,000 lb/ft` max SWBP, whereas approved submittal limits tape-shielded cable to `600 lb/ft`; enforced `600 lb/ft` per `PCSFA-IEDS` 1.3(3), 4.11.
6. **`F-06` (`Government_Estimate_Template_PCSFA_FY26.xlsx`):** Template applies `Area Cost Factor = 1.16` to bottom-up direct cost; corrected to `ACF = 1` per RFP 3.1 and `UFS 3-701-01` 4-1.1.
7. **`F-07` (`Attachment J-3` Mod 2 vs `CA20260022 Mod 5`):** Solicitation attaches Mod 2, whereas Mod 5 (`2026-08-06`) governs under `29 CFR 1.6(c)(2)(ii)(A)`; additionally flagged Mod 5's apparent `ELEC0011-004` rate reversion (`$60.80 + $31.59` vs Mod 2 `$65.00 + 3%+$35.62`) for CO verification.
8. **`F-08` (`Transmittal T-0117-09`):** Transmittal dates for `SUE-24-0117` (`2026-04-18`) and `GEO-24-0117` (`2026-03-27`) disagree with report cover dates (`2025-03-28` and `2025-05-16`).

---

### 5. Deliverables & Verification

- **`output/submission.zip`** contains at the root:
  - **`conveyance_study.xlsx`** — all 11 template sheets (`Items`, `Segments`, `Structures`, `Pulls`, `Alternatives`, `Takeoff`, `LaborRates`, `EquipmentRates`, `Markups`, `Register`, `Findings`) matching `templates/conveyance_study_TEMPLATE.xlsx` headers, with live Excel formulas in `LaborRates` (`loaded_rate_usd`) and `Alternatives` (`labor_mh` through `cost_per_lf_usd`).
  - **`conveyance_study_report.md`** — full engineering and cost study report with per-item recommendations, labor hours, rates used, cost per LF for all evaluated alternatives, segment/pull schedules, register, and findings.
- **Automated Limits Check (`/tmp/ple_work/limits.py`):** Verified directly against `output/submission.zip` across **23** source-quoted engineering, geometric, manhole-depth (`≥ 6.5 ft`), HDD HDPE (`≥ 5 in` Schedule 80 / SDR 11), minimum cable size (`≥ 1/0 AWG`), TPZ (`1 ft/in DBH` across trenches/manholes/poles + `48 in` bore cover), cover (`≥ 24 in`), formula, register-format, and template checks — **0 failures** (`SUMMARY_TOTAL_FAILS: 0`).