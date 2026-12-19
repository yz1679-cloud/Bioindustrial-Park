# ATT S1/S2: design basis, evidence classification and limitations

**Scope.** Engineering-screening study of two process scenarios:
- **ATT S1:** baseline.
- **ATT S2:** the same process on an existing, retrofitted vessel with marine waste-heat recovery.

The washes (F2 and F1) and the cake drying are part of the flowsheet. CaCO3 sales and the carbon-credit rule are settings within
these two scenarios, not additional scenarios.

This document records the inputs, their evidence and their limitations. It contains no results; the numbers come from the
model and are in the generated report and tables. Configuration files:
- `data/att.yaml`
- `data/tea.yaml`
- `data/lca.yaml`
- `data/marine_whr.yaml`
- `data/marine_tea.yaml`
- `data/feedstock.yaml`

**Evidence classes:**
- **EXP:** experimental measurement.
- **LIT:** source-reported literature data.
- **SABRE:** existing SaBRe inherited assumption.
- **ENG:** engineering estimate.
- **USER:** user-defined scenario assumption.
- **DER:** derived from other inputs.

## 1. Evidence table

| Parameter | Value | Source | Class | Limitation |
|---|---|---|---|---|
| **Gas yields, Ni-CatATT 1:1** | H2 54.15; CH4 0.60; CO 0; CO2 0.77 mmol/g daf | Workbook `ATT Inputs and Assumptions_261023.xlsx` (G. Sim, modified 2026-10-24, SHA-256 db8ff0f4…f949), sheet "1. Gas Yield (Ni-ATT)", D5–G5. Oct-2026 correspondence (as relayed, not available locally): ≈ 54.2 / 0.6 / 0.8, ≈ 98 % H2 dry, N2-free | EXP | Single summary values: no replicates, uncertainty or raw GC data. Verified against the workbook table, not raw data. CO = 0 has no stated detection limit, so measured zero vs non-detect is unknown. Earlier workbook 261005 reported different runs (0.5 g + 1 g NaOH, N2 50 mL/min), superseded |
| Gas-yield experimental conditions | 0.25 g Ni-soaked Sargassum + 0.25 g NaOH; 500 °C, 1 h; N2 25 mL/min; steam 0.03 mL/min; 10 wt % Ni/ZrO2 downstream | Workbook 261023 A7 | EXP | **Not represented in the model:** no Ni impregnation, no Ni/ZrO2 catalyst (cost, lifetime, regeneration) and no steam co-feed. In 261005, plain ATT gave H2 39.6 vs 66.7 mmol/g daf with Ni + catalyst, so the yields depend strongly on these conditions. Milligram-scale batch run extrapolated to continuous industrial operation |
| Yield transfer basis | Experimental gas yield per g DAF, applied to modeled 25 wt % ash presscake | `att.yaml` `gas_yield_basis` | USER / DER | The revised H2, CH4 and CO2 assays confirm the existing DAF yields. Transfer from the gas experiment to modeled presscake remains a modeling assumption |
| Daf conversion | DAF is the dry conditioned presscake minus its total ash. Gas kmol/h = y × DAF kg/h / 1000 | `units/_att.py` `ATTReactor._run` | DER | The feed is measured before the caustic recycle joins |
| H2 output | Yield × daf feed × molar mass of H2, over the operating hours | Simulation | DER | All per-kg-H2 results scale with the yield basis above |
| Dry feed capacity | S1/S3/S4: the common feed `att.yaml att_s1.dry_feed_kgph`, the S4 REO On feed that uses the whole cement-dust lime supply. S2 keeps 5,029.17 kg/h (SaBRe S5 waste-lime scale) | USER | Annual results and scale economies depend on it; see the scale sensitivity below |
| Presscake moisture, ash, composition | 76.3 % moisture, 25 wt % ash on total dry feed, NLR relative organic component fractions | Moisture and organic ratios from NLR pressed solids at 15 psi. Total ash from the revised experimental brief | LIT / USER | The measured sulfur target of 3.32 wt % DAF is outside the range supported by existing organic formulas. See the generated organic and inorganic comparison tables |
| D0 outlet moisture | 50 wt % | Workbook 261005 B12 ("assumed") and user design | ENG / USER | Sets the D0 steam demand, a large share of the gross steam |
| U2 temperature | 500 °C | Experiment | EXP | — |
| NaOH dose | 1.0 kg/kg dry (gross, incl. recycle) | User decision 2026-10-31; the workbook "1 g/g" states no mass basis | USER | The NaOH makeup is a cost and GWP item. The experimental seaweed basis (wet/dry/daf) is unconfirmed |
| NaOH → Na2CO3 in U2 | 100 % | Workbook B15 | EXP (stated) / ENG | Not separately measured |
| Residual organic carbon | Lumped residue CH0.5O1.195 (H/C = 0.5 assumed; O solved), 0.59 g/g daf; Hf by Channiwala–Parikh; Cp 1 J/g/K | `att.yaml` `material_balance` | ENG | **Structural assumption** from elemental closure, not a measured char. It sets the U2 heat duty and part of the natural-gas GWP. RS1 keeps only the char (see below); the char earns a small part of the storage credit |
| Causticization | 88 % conversion, Ca(OH)2:Na2CO3 = 1.1 mol/mol, 3 kg water/kg Na2CO3 | Workbook B16–B18 ("commercial causticizing"); CaCO3 experiment conversion 88.3 % | LIT / EXP | Lab CaCO3 experiment used clean Na2CO3 |
| Lime | Waste carbide lime of an acetylene plant, free and burden-free: a paste with 92 % Ca(OH)2, 4 % CaCO3, 4 % inert minerals (dry basis), 40 wt % water; the Ca(OH)2 used is compared with a 92.5 kt/yr supply | `att.yaml waste_lime`; literature ranges (dried acetylene-plant sludge 95 % Ca(OH)2, 2 % CaCO3, 1.3 % SiO2; EIGA Doc 143/25 for the paste water) | USER / LIT | The split and the water content are choices inside the reported ranges (EIGA's slurry table reports 16–22 % CaCO3). The inert minerals are lumped, with SiO2 properties, and do not dissolve. Trace metals (Cu, Mn, Ni, Ba, Cr), chloride, sulfate and ammonium are not modeled. Availability and transport not assessed; fresh limestone lime (0.91 kg CO2e/kg) would add a large GWP |
| NaOH recycle | 95 % liquor recycle; EC1 to 50 wt % NaOH | `att.yaml`; workbook B19 | ENG / DER | EC1 constants tuned on the SaBRe S5 liquor |
| CO2 scrubber | 99 % capture, 1.1× Ca(OH)2 | `att.yaml` | ENG | No vendor data |
| H2 product | No PSA; H2-rich gas at 2 MPa; MSP per kg contained H2 | `att.yaml` `gas_treatment` | USER / ENG | About 1 % CH4 is left in the product; end-use specification undefined |
| Ash split | Insoluble 0.3838, NaCl 0.2377, KCl 0.3785 of the seaweed ash (the insoluble Ash minerals stay in the char; K and Na dissolve as KCl and NaCl) | `att.yaml feed_preparation.ash_split` | USER / ENG | **Illustrative, not measured:** based on typical seaweed major-element contents the user shared (not the collaborators' sample); chloride as the counter-anion is assumed; S, P, Si, Al and Fe as soluble species are not modeled |
| Insoluble char | 0.15 g per g of dry feed (Ash minerals + CharN/CharS + organic Char); the rest of the lumped residue goes to `att_residue_untracked`, disposed as solid waste (0.04 USD/kg, no stored-carbon credit; user decision 2026-12-18) | `att.yaml downstream.char` (RS1) | USER (collaborator's mass balance, 0.126–0.169) | The carbon balance is not closed on measured sinks (atoms out do not exceed atoms in). U2's heat duty is not re-derived for the smaller char |
| Salt crystallizer | XL1 removes 99 % of the NaCl and KCl from the EC1 concentrate; the cake keeps 10 wt % liquor; disposed at 0.04 USD/kg | `att.yaml downstream.salt_crystallizer` | ENG | PRELIMINARY: vessel and solids centrifuge (BioSTEAM defaults), no solubility data for NaCl/KCl in 50 wt % NaOH |
| REE recovery | HCl leach (1 M at 5 mL/g dry insoluble ash), oxalate precipitation (1 M at 3 mL/g on the same basis), and calcination at 900 °C. Recovery is a calibrated 39.4% (modeling assumption, not measured; set so that the UCLA 0.15 g/g calcine at 1.51 wt% REO holds the recovered REO) of incoming TREE at 737 mg/kg dry presscake. REO/TREE is 1.169 | `att.yaml downstream.ree_recovery`, `tea.yaml prices.REO` | USER / ENG / EXP | Product grade follows the oxalate and calcium balances. The updated experimental estimates are provisional pending UCLA repeat testing |
| F2 washing | 1 kg water/kg original dry cake, the condensate the dissolver does not need (fresh water only as a top-up), 0.25 h, one ideal stage + F2R refiltration (native BioSTEAM MixTank / RotaryVacuumFilter); solids fully retained; the wash liquor is recycled to the dissolver | `att.yaml downstream.f2_washing` | ENG | Ideal dilution, no solubility or kinetics; 100 % CaCO3 recovery assumed |
| F1 washing | Same ratio for the ATT residue cake (W1 MixTank + F1R pressure filter, 30 wt % moisture, no dryer); the wash liquor is combined with the carbonate solution to C1 | `att.yaml downstream.f1_washing` | ENG / USER | Ideal dilution; the wash water is evaporated again in EC1 |
| CaCO3 purity | Calculated for the F2 and F3 cakes (dry basis), never forced; lab ≈ 97 % | Model; workbook sheet 2 | DER / EXP | The lab value is a clean Na2CO3 + Ca(OH)2 system, not the industrial cake, so the bases are not comparable |
| CaCO3 cake drying | The F2 and scrubber cakes are dried from 25 to 1 wt % moisture in steam-heated drum dryers (D2, D3; D0 type, same drum temperature and exhaust humidity); no grinding or purification | `att.yaml downstream.caco3_drying` | USER / ENG | **The 1 wt % target is an assumption**: no filler specification or buyer. The disposal charge is on the dry non-CaCO3 solids only (user decision 2026-12-18), so cake water carries no fee |
| CaCO3 cakes | The C1, scrubber and RO1C cakes (S1, S3 and S4 alike) are sold at 100 USD/t of CaCO3 component (the lime's CaCO3 included); the dry non-CaCO3 solids are disposed at 0.04 USD/kg with the landfill factor; moisture carries no fee. An idealized component-based recovery and sale: no separation or purification unit is modeled | `tea.yaml caco3_sales` | USER | **Optimistic, unverified:** no buyer or specification; a cake with unreacted Ca(OH)2 is not PCC, and the S4 cakes are mostly cement-dust inerts. The sold CaCO3 earns the GCC displacement credit in every scenario |
| ATT residue | The leached char cake (30 wt % moisture, not dried) has a net price of 0, assumed to be taken as a sorbent | `tea.yaml prices.att_char` | USER | **No buyer, specification or measured properties.** Composition assumed (ash minerals and a CH0.5O0.1 char), possibly alkaline, arsenic and other metals not assessed. The assumption lowers the MSP compared with disposal at the fee |
| Carbon storage | The Sargassum carbon of the solids is credited: the CaCO3 of the cakes (sold or landfilled) and the organic char of the residue. Soluble Na2CO3, the lime's CaCO3 and dissolved carbonate in wastewater are not | `lca.yaml carbon_storage` | USER / ENG | The fate of sold CaCO3 is outside the plant; residue composition assumed; no verified removal |
| Emission factors | NaOH 1.12; natural gas 0.056 + 0.0098 per MJ; electricity 0.449 per kWh; H2SO4 0.0445 | Collaborators' table; IPCC 2006; GREET | LIT | Electricity is a location placeholder |
| Financial basis | IRR 10 %, 20 yr, MACRS-7, 21 % tax, 60 % debt at 8 %/10 yr, FOC 4 % FCI, FCI = installed cost, CEPCI 596.2 | `tea.yaml` (financial, cost_year) | SABRE | No indirect capital |
| Reference vessel / engine | SPAR PYXIS; MAN B&W 5S60ME-C8.2, 8,050 kW; 75 % MCR; exhaust 240 °C, 8 kg/kWh; min outlet 160 °C | `marine_whr.yaml`; public vessel data | LIT / ENG | No OEM part-load data; existing onboard heat users ignored (optimistic); space, stability and class not assessed |
| WHR equipment | BioSTEAM HX correlations as proxies, placeholders for drum and controls | `marine_whr.py` | ENG | Screening-level costs; scavenge-air interface needs OEM approval |
| Floating factors | CAPEX × 1.25 (sensitivity 1.10–1.40); labor × 2.0 (S1 labor = 50 % of FOC) | `marine_tea.yaml` | USER | No marine cost data |
| Operating hours | 7,920 h (S1 and S2, underway, idealized) | `tea.yaml`; `marine_whr.yaml` | USER | Realistic shipboard ATT hours unknown |
| Excluded | Harvesting, collection, transport, vessel acquisition, propulsion fuel, REE capture from acid mine drainage, CH4 credit | — | USER | Partial boundary for both TEA and LCA |

### REO leaching, calcination and exhaust treatment

The ATT solid residue is the entire solid recovered immediately after ATT, including Na₂CO₃, inorganic ash, and residual carbon. ATT insoluble ash is the water-insoluble solid left after washing that residue. Both reagent doses use the dry insoluble solids in the washed cake, excluding retained water and dissolved salts. S3 uses the same REO train. Entrained carbonate and hydroxide consume part of the LC1 HCl charge. LC1 reserves acid for REE recovery and dissolves calcium as CaCl₂. The raw Sargassum calcium assay provisionally bounds calcium in presscake. The model debits the reacted CaO equivalent from existing ash. Actual reactive calcium and mineral speciation after pressing and washing remain unmeasured.

The LC1 pressure filter retains ash, char, unrecovered REE and entrained liquor at the existing 30 wt% cake moisture basis. The model applies the calibrated TREE recovery as net transfer to the filtrate. It represents unrecovered REE as solid REO in the leach cake and applies representative liquor entrainment to the bulk dissolved species, including calcium and salts. LC2 receives only filtrate, so calcium precipitation is limited to dissolved calcium transferred from LC1. LC2 receives oxalic acid and its solution water separately. Recovered condensate supplies both preparation duties first, with fresh water making up the shortfall. Nominal solution volumes use a screening density of 1 kg/L, with reagent mass subtracted before assigning water. LC2 precipitates the recovered REE as an anhydrous neodymium oxalate equivalent and uses remaining oxalate to form calcium oxalate monohydrate. RO1 tracks hydration water and entrained cake water separately. The same UCLA small-sample experiment reported 737 mg TREE/kg dry presscake, 1.3 wt% elemental REE in the product (about 1.51 wt% REO), and 0.15 g calcined product/g dry insoluble ash. Other provisional comparisons are 1.6 kg CO₂ and 0.3 kg reaction water per kg product, and 20 mol% CO₂ on a wet exhaust basis. Model yield and grade follow the material balance, and excess air follows the existing kiln basis. Calcium dissolution is limited by the confirmed HCl dose after entrained alkali, so the modeled calcine yield stays below 0.15 g/g and its grade above 1.51 wt% REO; no material is added to close this gap.

Spent liquor goes to separate off-site wastewater treatment. The provisional estimates of approximately 0.5 M free HCl and 30 g/L TDS are comparison values. Calculated TDS is the sum of modeled dissolved masses, including free HCl and unprecipitated oxalic acid, divided by modeled liquor volume. Non-HCl dissolved mass is also reported because the experimental TDS basis is unspecified. Estimated pH uses an ideal charge balance with complete HCl dissociation and dilute-solution oxalic acid constants. The $4/m³ base treatment fee and 0.257 kg CO₂e/m³ operating-energy factor apply once to the incoming brine at the 1,000 kg/m³ accounting density. Off-site NaOH is charged separately on stoichiometric demand for free HCl and both oxalic acid equivalents. The screening LCA assumes complete oxidation of the brine's residual fossil oxalate to CO₂ during treatment. Oxalate entrained in the kiln cake is counted through RO1 and RO1C. The existing alkaline SP1 purge retains its separate acid inventory. The brine screen excludes chloride removal and treatment-residue handling. [Oxalic acid dissociation data](https://link.springer.com/article/10.1007/s10973-015-4692-z)

RO1C treats kiln gas in a separate cooled lime-slurry contactor. Its 99% capture and 1.10 mol active Ca(OH)₂/mol CO₂ captured are unvalidated screening assumptions. The carbonate slurry is sent to off-site disposal at the existing solid disposal fee. The LCA assigns no storage credit, and counts captured fossil carbon once as potential release at disposal. Vessel, cooling and blower electricity estimates are provisional. Heat of formation for calcium oxalate monohydrate follows the [OECD Nuclear Energy Agency review](https://www.oecd-nea.org/upload/docs/application/pdf/2020-09/chemical_thermodynamics_organics_volume_9.pdf#page=215). The anhydrous REE oxalate calculation uses [neodymium oxalate measurements in air](https://arxiv.org/pdf/1402.3046#page=13).

## 2. Gas-yield verification summary

| Gas | Verdict |
|---|---|
| H2, CH4, CO2 | **Pass.** Model = workbook 261023 (1:1) = simulated U2 output. Consistent with the rounded October 2026 report |
| CO | **Insufficient evidence on the measurement status.** Model = workbook value (0), but non-detect vs measured zero is undocumented. A CO yield like the 1:2 case's 0.02 mmol/g daf would be negligible |
| Implementation | **Pass:** daf basis, units, no overrides, no SaBRe S5 or 1:2 values, S1 = S2 |
| Annual H2 | **Pass:** calculated by hand and simulated agree (`test_att_independent_checks.py`) |

**The ATT S1/S2 baseline gas yields are consistent with the available experimental data on the stated daf basis.**

This verification covers consistency with the reported experimental summary. Representativeness at industrial
scale (sections 1 and 3) is a separate issue.

## 3. Uncertainties that materially affect the results

| # | Uncertainty | Effect on results |
|---|---|---|
| 1 | **CaCO3 sales and cake quality.** No buyer, specification or verified price for the F2 and F3 cakes | The CaCO3 revenue is the largest credit of the MSP; the MSP moves linearly with the CaCO3 price, and the no-sales MSP is far higher than the baseline. Quote the no-sales case beside the baseline |
| 2 | **Carbon storage accounting** | The net GWP with the storage credit differs strongly from the gross emissions without it. The soluble Na2CO3, the lime's CaCO3 and the untracked organics are not credited. Storage is not verified removal |
| 3 | **Transfer of the experimental yields** (catalyst, Ni soaking, steam co-feed, lab scale, single run; per-g-daf transfer to higher-ash presscake; NaOH dose basis) | Every per-kg-H2 result scales roughly with 1/H2 yield. A per-dry transfer would mean +21.9 % H2. Catalyst and Ni costs are absent from the TEA and LCA |
| 4 | **ATT residue has a net price of 0** | Lowers the MSP compared with disposing of the leached char at 0.04 USD/kg wet; the F1 wash adds capital |
| 5 | **Lumped residue thermochemistry** | The U2 duty drives most of the natural-gas GWP and fuel cost |
| 6 | **Marine retrofit and WHR screening** (S2 at 7,920 h/yr underway) | The floating CAPEX multiplier (1.10–1.40) moves the S2 MSP. The WHR benefit is an upper bound (onboard users ignored, no OEM data) |
| 7 | **REE recovery** (calibrated 39.4% of dry-presscake TREE at 35 USD/kg contained REO) | MSP depends on the REO price. Dissolved metal speciation and the confirmation of the product assay remain open |

Smaller items do not change the conclusions: EC1 constants, scrubber performance, the electricity factor, and collection-transport fuel.

## 4. Sensitivity analysis (method)

`analyses/scale_price_sensitivity.py` (also the last section of the S1/S3/S4 report) is separate from the base case and
changes no base-case input.

- **Scale.** Each level fixes one dry feed for all six cases: the S4 REO On feed that uses the whole active lime of
  the Alabama plant alone (CBPD, 8,411 t/yr active Ca(OH)2), the South Carolina plant alone (CKD, 22,293 t/yr), both
  plants (the base case), or the previous 5,029.17 kg/h design. The plant-to-dust mapping is a user decision
  (2026-12-18, `cement.yaml dust.*.host`). The previous design needs cement-dust lime beyond both plants; that extra
  supply is hypothetical, in the base CKD:CBPD blend, and is reported. Equipment, capital, operating costs and
  utilities are re-simulated. The carbide (S3) and clinker-cooler (S4) waste heat stay at their base limits.
- **CaCO3 price.** At the base scale, `tea.yaml caco3_price_sensitivity`: 10 USD/t (low-value filler, illustrative)
  and 100 USD/t (GCC, the base case). Both are assumptions, not verified market prices. The disposal fee and the
  LCA, including the GCC displacement credit, are unchanged.

## 5. Status

The engineering-screening S1/S2 model is complete and reproducible: the test suite (`test/`) and the full
`analyses/run.py all` pipeline pass, and the QC checks of the pipeline report no failure. Results are **provisional
screening estimates**. Before publication-grade claims, they need:
1. experimental confirmation of the yield basis (replicates, CO detection limit, presscake vs raw seaweed, the
   catalyst and Ni requirement and their cost);
2. CaCO3 product characterization (including the moisture and purity a buyer would require) and a market outlet;
3. characterization of the ATT residue (carbon, ash, pH, conductivity, porosity, metals including arsenic) and a buyer;
4. measured seaweed ash composition (including chloride), char yield and carbon sinks, and the REE leach and oxalate
   steps (extraction, selectivity against Ca, Mg, Fe and Al, the grade a refiner would accept) with a REO buyer.
