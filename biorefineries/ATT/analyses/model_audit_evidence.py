"""Experimental comparison and source register for the ATT audit workbook."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re

from openpyxl import load_workbook
import yaml

from biorefineries.ATT.system import get_att_feed_dry_composition

ROOT = Path(__file__).resolve().parents[1]
GAS_SHEET = "1. Gas Yield (Ni-ATT)"
REE_SHEET = "2. REE and CaCO3 Composition"
ENERGY_SHEET = "Assumptions for energy analysis"
PRESS_SOURCE = "Wiatrowski et al. (2026), Research Square, doi:10.21203/rs.3.rs-11088425/v1, Tables 1–2"
ASSAY_NOTE = "User-provided UCLA clarification summarized in comprehensive_report.py _scientific_notes; original correspondence/assay unavailable"
ALL = "S1–S3, both REO recovery settings"
GASES = ("H2", "CH4", "CO2", "CO")


def _read_config(filename):
    return yaml.safe_load((ROOT / "data" / filename).read_text(encoding="utf-8"))


def _source_261023(book, cfg):
    spec = cfg["data_sources"]["workbook"]
    path = ROOT / "reference_data" / spec["file_name"]
    areas = {
        GAS_SHEET: ("A3", "A5", "B5", "C5", "D5", "E5", "F5", "G5", "H5", "A6", "B6", "C6", "D6", "E6", "F6", "G6", "H6", "A7"),
        ENERGY_SHEET: tuple(f"{column}{i}" for i in (5, 6, 7, *range(11, 20)) for column in "ABCD"),
        REE_SHEET: ("A4", "B6", "D6", "F6", "H6", "J6", "B7", "B8", "B9", "B10", "A11", "A14", "B16", "C16", "D16", "F16", "A17", "A18", "B24", "A25"),
    }
    values = {}
    checksum = None
    if path.is_file():
        checksum = sha256(path.read_bytes()).hexdigest()
        source = load_workbook(path, read_only=True, data_only=True)
        try:
            for sheet, addresses in areas.items():
                if sheet in source.sheetnames:
                    values.update({(sheet, cell): source[sheet][cell].value for cell in addresses})
        finally:
            source.close()
    file_status = ("Missing" if checksum is None else "SHA-256 matches data/att.yaml"
                   if checksum == spec["sha256"] else "SHA-256 differs from data/att.yaml")
    rows = []
    for sheet, addresses in areas.items():
        for cell in addresses:
            value = values.get((sheet, cell))
            rows.append((sheet, cell, value, "Available" if value is not None else "No value available"))
    book.table("UCLA Source Cells", ("Worksheet", "Cell", "Original value or note", "Availability"), rows,
               note=f"{path.relative_to(ROOT).as_posix()} | Read-only original | {file_status}. Source provenance in Sources.")
    links = {(sheet, addr): f"'UCLA Source Cells'!C{i}" for i, (sheet, addr, *_rest) in enumerate(rows, 5)
             if values.get((sheet, addr)) is not None}
    return values, links, (path.relative_to(ROOT).as_posix(), file_status, checksum)


def _numeric_reference(values, links, sheet, cell, factor=1.0):
    if not isinstance(values.get((sheet, cell)), (int, float)):
        return None
    ref = links[sheet, cell]
    return f"={ref}" if factor == 1.0 else f"={ref}*{factor:g}"


def _parse_number(note, pattern, divisor=1.0):
    match = re.search(pattern, str(note))
    return float(match[1]) / divisor if match else None


def _component(rows, stream, species, unit=None):
    matches = [r for r in rows if r["stream"] == stream and (unit is None or r.get("unit") == unit)]
    if matches:
        return next((r["kg_per_h"] for r in matches if r["component"] == species), 0.0)
    return None


def _metadata(data):
    versions = data["provenance"]["versions"]
    return f"BioSTEAM {versions.get('biosteam', 'unknown')}; ThermoSTEAM {versions.get('thermosteam', 'unknown')}"


def _gas_sheets(book, data, pressed, case, cells, links):
    chemistry = {r["formula"]: r for r in data["audit_chemistry"] if r["formula"] in GASES}
    plant = next(r for r in data["functional"] if r["scenario"] == "S1" and r["ree_enabled"] and r["basis"] == "per_kg_h2")
    base = data["details"]["True"]["base"]
    stream = base["unit_streams"]
    original = {gas: _numeric_reference(cells, links, GAS_SHEET, cell)
                for gas, cell in zip(GASES, ("D5", "E5", "G5", "F5"))}
    yield_input = case["gas_yield_mmol_per_g_daf"]
    feed_rows = [
        ("Dry ash mass fraction", _numeric_reference(cells, links, ENERGY_SHEET, "B6", .01), .167,
         get_att_feed_dry_composition()["Ash"], "kg ash/kg dry", "261023 energy B6; illustrative case; revised experimental brief"),
        ("DAF mass fraction", '=IF(ISNUMBER(B5),1-B5,"")', "=1-C5", "=1-D5", "kg DAF/kg dry", "1 − dry ash mass fraction"),
        ("Wet reporting moisture (held constant)", "=$D$7", "=$D$7", pressed["moisture_frac"], "kg water/kg wet",
         "Same presscake reporting moisture in all three cases isolates ash on the wet basis. Laboratory presscake moisture is unavailable."),
        ("Dry fraction of wet reporting feed", "=1-B7", "=1-C7", "=1-D7", "kg dry/kg wet", "1 − moisture fraction"),
        ("Dry feed, common scale for illustration", "=$D$9", "=$D$9", plant["dry_feed_kgph"], "kg dry/h", "Active S1 design rate applied to both lab-basis arithmetic cases. Original gas assay was batch-scale."),
        ("Wet feed at reporting scale", "=B9/B8", "=C9/C8", "=D9/D8", "kg wet/h", "Dry feed divided by dry fraction"),
        ("DAF feed at reporting scale", '=IF(ISNUMBER(B6),B9*B6,"")', "=C9*C6", "=D9*D6", "kg DAF/h", "Dry feed multiplied by DAF fraction"),
        ("Uplift relative to active DAF feed", '=IF(ISNUMBER(B11),B11/D11-1,"")', "=C11/D11-1", "=D11/D11-1", "fraction", "At equal dry feed; applies to gases with a retained nonzero DAF yield. Format as percent."),
        ("Historical energy-case moisture", _numeric_reference(cells, links, ENERGY_SHEET, "B12", .01), None, None,
         "kg water/kg wet", "261023 B12 does not identify the stream or confirm moisture in the gas assay. Excluded from wet comparisons."),
        ("kg per metric tonne / mol per kmol", 1000, 1000, 1000, "kg/t or mol/kmol", "SI prefix and metric tonne definition"),
        ("Nomenclature conversion", 1, 1, 1, "(mol/kg)/(mmol/g)", "Numeric value is identical in mol/kg and mmol/g. User brief displays H2 as 54.2 after rounding; calculations use the original 54.15."),
    ]

    for gas in GASES:
        feed_rows.append((f"{gas} specified DAF gas yield", original[gas], None, yield_input[gas], "mol/kg DAF",
                          "261023 gas sheet row 5; data/att.yaml att.reactor.cases (active input)"))
    for i, gas in enumerate(GASES, 20):
        feed_rows.append((f"{gas} molecular weight", f"=$D${i}", f"=$D${i}", chemistry[gas]["mw"],
                          "kg/kmol", f"Compiled ThermoSTEAM chemical {chemistry[gas]['id']}; {_metadata(data)}"))
    for i, gas in enumerate(GASES, 16):
        # Comparison of ash alone holds the ORIGINAL gaseous yield fixed in the literature and brief cases.
        feed_rows[i-5] = (*feed_rows[i-5][:2], f'=IF(ISNUMBER(B{i}),B{i},"")', *feed_rows[i-5][3:])
    ws = book.table("Gas Basis Inputs", ("Parameter", "261023 ash case", "Requested 16.7% case", "Current model case", "Unit", "Source / treatment"),
                    feed_rows, note="The first two cases evaluate the assayed gas slate algebraically at a common reporting moisture and dry throughput. They are controlled calculations, not reactor simulations or measured plant outputs.")
    for column in "BCD":
        ws[f"{column}12"].number_format = "0.00%"

    rows = []
    gas_index = {}
    feed = "'Gas Basis Inputs'!"
    for i, gas in enumerate(GASES):
        result_rows = {}
        actual = _component(stream, "att_gas", chemistry[gas]["id"], "U2")
        dry = plant["dry_feed_kgph"]
        wet = plant["wet_feed_kgph"]
        daf = base["audit"]["reactor_daf_kgph"]
        mw = chemistry[gas]["mw"]
        cases = (
            ("DAF molar yield", "mol/kg DAF", lambda y, f, m, d, mw: y, actual * 1000 / mw / daf),
            ("DAF mass yield", "kg/kg DAF", lambda y, f, m, d, mw: f"{y}*{mw}/{feed}$D$14", actual / daf),
            ("Dry molar yield", "mol/kg dry", lambda y, f, m, d, mw: f"{y}*{f}", actual * 1000 / mw / dry),
            ("Dry mass yield", "kg/kg dry", lambda y, f, m, d, mw: f"{y}*{f}*{mw}/{feed}$D$14", actual / dry),
            ("Dry mass yield per tonne", "kg/t dry", lambda y, f, m, d, mw: f"{y}*{f}*{mw}", actual / dry * 1000),
            ("Wet mass yield per tonne", "kg/t wet presscake", lambda y, f, m, d, mw: f"{y}*{f}*{m}*{mw}", actual / wet * 1000),
            ("Total U2 flow", "kg/h", lambda y, f, m, d, mw: f"{y}*{f}*{mw}*{d}/{feed}$D$14", actual),
        )
        for metric, unit, expr, actual_value in cases:
            row = len(rows) + 5
            result_rows[metric] = row
            e = []
            for k in "BCD":
                ref = f"{feed}{k}{16+i}"
                daf_ref = f"{feed}{k}$6"
                expr_text = expr(ref, daf_ref, f"{feed}{k}$8", f"{feed}{k}$9", f"{feed}{k}{20+i}")
                e.append(f'=IF(COUNT({ref},{daf_ref})=2,{expr_text},"")' if k in "BC" else f"={expr_text}")
            # Current-vs-original is decomposed by changing ash first, then the gas input. Moisture and dry rate are held constant.
            ash_factor = f"{feed}$D$6/{feed}$B$6" if metric not in ("DAF molar yield", "DAF mass yield") else "1"
            rows.append((gas, metric, unit, *e, actual_value,
                         f"=F{row}-G{row}", 1e-5, f'=IF(ABS(H{row})<=I{row},"PASS","FAIL")',
                         f'=IF(ISNUMBER(D{row}),D{row}*({ash_factor}-1),"")',
                         f'=IF(ISNUMBER(D{row}),F{row}-D{row}-K{row},"")',
                         f'=IF(ISNUMBER(D{row}),ABS(F{row}-D{row}),"")',
                         f'=IF(AND(ISNUMBER(D{row}),D{row}<>0),(F{row}-D{row})/ABS(D{row}),"")',
                         "ATTReactor._run | att_gas at U2 outlet, before conditioning"))
        gas_index[gas] = result_rows
    ws = book.table("Gas Yield Calculations", ("Gas", "Quantity", "Unit", "261023 ash case", "Requested 16.7% case", "Current Excel",
                    "Actual U2 normalized", "Excel − U2", "Absolute tolerance", "Check", "Exact ash effect", "Exact yield-input effect",
                    "Absolute case difference", "Signed relative difference", "Implemented boundary"), rows,
                    note="Both reference cases share active dry feed and moisture. The exact comparison changes ash first, then DAF yield. Recycled NaCl/KCl enter the U2 dry and ash totals, canceling in DAF. Actual U2 yields use simulated gas mass and feed rates. Zero reference yields have no relative difference.")
    for row in range(5, ws.max_row + 1):
        ws[f"N{row}"].number_format = "0.00%"
    book.count_checks(ws, "J")

    stages = []
    for i, gas in enumerate(GASES):
        row = i + 5
        source_row = gas_index[gas]["Total U2 flow"]
        values = [_component(stream, name, chemistry[gas]["id"]) for name in ("att_gas", "u3_wet_gas", "u3_dry_gas", "h2_product")]
        stages.append((gas, *values, f"=C{row}-B{row}", f"=D{row}-C{row}", f"=E{row}-D{row}",
                       f"=E{row}-B{row}", f"='Gas Yield Calculations'!F{source_row}", f"=E{row}-J{row}", "kg/h",
                       "U3C condensate, SCRUB scrubbing and U3D drying, then product compression; no PSA"))
    book.table("Gas Conditioning", ("Gas", "U2 att_gas", "After U3C", "After SCR1 and U3D", "At plant gate", "Cooling/condensation delta",
               "Scrubbing/drying delta", "Compression/product delta", "Total process delta", "Excel U2 prediction", "Plant gate minus Excel U2", "Unit", "Active pathway"),
               stages, note="Process deltas use simulated stages. Phase-equilibrium and scrubber outlets require the process model. CH4 and other retained dry gases are part of the product gas but do not count as contained H2.")
    return gas_index


def _write_experimental(book, comparisons):
    rows = []
    for row, c in enumerate(comparisons, 5):
        matched_basis = c.b in ("B1", "B2", "B3") or c.parameter.startswith(tuple(f"{gas} " for gas in GASES))
        if c.original is None:
            unchanged = "—" if c.b != "B2" else "No (operation omitted)"
        elif c.current is None:
            unchanged = "No (operation omitted)" if c.b == "B2" else "—"
        elif matched_basis:
            unchanged = f'=IF(AND(ISNUMBER(B{row}),ISNUMBER(C{row})),IF(ABS(C{row}-B{row})<=AA{row},"Yes","No"),IF(B{row}=C{row},"Yes","No"))'
        else:
            unchanged = "Basis differs"
        attr_input = c.input_change.format(row=row) if isinstance(c.input_change, str) else c.input_change
        attr_process = c.process_change.format(row=row) if isinstance(c.process_change, str) else c.process_change
        output_diff = f'=IF(COUNT(G{row}:H{row})=2,H{row}-G{row},"")' if c.comparable_output else None
        if c.comparable_output and attr_input is None and c.c == "C3":
            attr_input = f'=IF(ISNUMBER(K{row}),K{row},"")'
            attr_process = 0
        elif c.comparable_output and attr_input is None and c.parameter == "Dry ash-free fraction":
            attr_input = f'=IF(ISNUMBER(K{row}),K{row},"")'
            attr_process = 0
        elif c.comparable_output and attr_input is None and c.c == "C1":
            attr_input = 0
            attr_process = 0
        residual = f'=IF(COUNT(K{row},N{row},O{row})=3,K{row}-N{row}-O{row},"")' if attr_input is not None and attr_process is not None else None
        status = {"B1": "Original input matched", "B2": "Intentional input modification", "B3": "Input retained; derived output changes",
                  "B4": "Industrial assumption", "B5": "Derived quantity", "B6": "Different basis or boundary", "B7": "Original value unavailable"}[c.b]
        if c.original is None and c.b in ("B1", "B3"):
            status = "Original value unavailable"
        if c.b == "B1" and matched_basis and c.original is not None:
            status = f'=IF(E{row}="Yes","Original input matched","Input comparison needs review")'
        rows.append((c.parameter, c.original, c.current, c.parameter_basis, unchanged, c.upstream,
                     c.original_output, c.model_output, c.original_basis, c.current_basis, output_diff,
                     f'=IF(ISNUMBER(K{row}),ABS(K{row}),"")' if output_diff else None,
                     f'=IF(AND(ISNUMBER(K{row}),G{row}<>0),K{row}/ABS(G{row}),"")' if output_diff else None,
                     attr_input, attr_process, residual, c.c, c.a, c.b, c.source, c.location, status, c.explanation,
                     f'=IF(COUNT(B{row}:C{row})=2,ABS(C{row}-B{row}),"")' if matched_basis else None,
                     f'=IF(AND(COUNT(B{row}:C{row})=2,B{row}<>0),(C{row}-B{row})/ABS(B{row}),"")' if matched_basis else None,
                     c.output_basis if c.output_basis != "—" else c.current_basis, 1e-9 if matched_basis else None))
    ws = book.table("Experimental Design vs Model", (
        "Original experimental parameter", "Original experimental value", "Current model value of parameter", "Parameter unit / basis", "Parameter unchanged?", "Other modified upstream inputs",
        "Original experimental output or projection", "Current model output", "Original reporting basis", "Current reporting basis", "Signed output difference", "Absolute output difference", "Relative output difference",
        "Difference from input changes", "Difference from process transformations", "Unexplained residual difference", "C", "A", "B", "Original and adopted sources", "Calculation formula or code location",
        "Status", "Explanation", "Absolute input difference", "Relative input difference", "Output difference unit", "Input tolerance (absolute)"), rows,
        note="S1 process values with REO Recovery On. A, B and C are independent codes. Formula-defined differences use aligned units and boundaries, including explicitly projected rather than measured lab outputs. Unavailable data are blank. See Gas Yield Calculations for measured inputs and controlled ash attribution.")
    for row in range(5, ws.max_row + 1):
        for column in "MY":
            ws[f"{column}{row}"].number_format = "0.00%"


def _scope_and_consumer(filename, key):
    if filename == "tea.yaml":
        return "TEA", ALL, "analyses/tea.py _apply_prices, ATTTEA and caco3_sales_accounting", "TEA; coproduct accounting in LCA"
    if filename == "marine_tea.yaml":
        return "TEA", "S2", "analyses/marine_tea.py evaluate_case", "TEA"
    if filename == "marine_whr.yaml":
        if any(k in key for k in (".equipment.", ".buffer_tank.")):
            return "TEA", "S2", "analyses/marine_whr.py evaluate_whr", "Energy; TEA"
        return "Mass Balance", "S2", "analyses/marine_whr.py s1_heat_sinks and evaluate_whr", "Energy; TEA; LCA"
    if filename == "lca.yaml":
        consumer = "analyses/avoided_emissions.py calculate_avoided_emissions" if "avoided_emissions." in key else "analyses/lca.py apply_att_gwp"
        scope = "Counterfactual" if "avoided_sargassum_decomposition_emissions." in key else ALL
        return "LCA", scope, consumer, "LCA"
    if filename == "feedstock.yaml":
        return "Mass Balance", ALL, "system.py create_att_system; _chemicals.py create_chemicals", "Mass; energy; TEA; LCA"
    if filename == "S3":
        category = "TEA" if any(word in key for word in ("capex", "usd", "fixed_opex")) else "LCA" if "burden" in key else "Mass Balance"
        return category, "S3", "analyses/s3_industrial.py run; analyses/industrial_whr.py", "Energy; TEA; LCA"
    if any(tag in key for tag in (".equipment_sizing.", "_refractory_factor", "_area_m2_per_") ):
        return "TEA", ALL, "units/_att.py unit _design and _cost methods", "TEA"
    if ".inventory.lca." in key:
        return "LCA", ALL, "analyses/lca.py apply_att_gwp; analyses/inventory.py", "LCA"
    if ".downstream.ree_recovery." in key:
        return "Mass Balance", "REO On", "system.py LC1 and RO1; units/_att.py ATTReeLeach and ATTReeRoaster", "Mass; energy; TEA; LCA"
    if ".reactor." in key:
        return "Mass Balance", ALL, "system.py U2 setup; units/_att.py ATTReactor", "Mass; energy; TEA; LCA"
    return "Mass Balance", ALL, "system.py create_att_system; units/_att.py", "Mass; energy; TEA; LCA"


def _generic_source(filename, key, source, version):
    """Classify provenance using named evidence, never a source keyword alone."""
    literature_lca = ("natural_gas_combustion", "natural_gas_upstream", "electricity", "water_supply", "wastewater_treatment", "H2SO4", "HCl_31", "oxalic_acid")
    if filename == "feedstock.yaml":
        if ".dry_composition.OtherSolids" in key:
            return "A6", "Unidentified remainder mapped to a fitted surrogate. " + PRESS_SOURCE
        return "A5", PRESS_SOURCE
    if filename == "lca.yaml":
        if any(f".emission_factors.{name}.value" in key for name in literature_lca) or key.endswith((".ch4_gwp100", ".anaerobic_biodegradability")) or ".anaerobic_biodegradability_species." in key:
            return "A5", source
        if key.endswith(".emission_factor") and ".avoided_emissions." in key:
            return "A5", source
        if key.endswith((".emission_factors.NaOH.value", ".emission_factors.CaOH2_limestone.value")):
            return "A9", "Secondary attribution to 261005. Underlying inventory authority and original workbook unavailable. " + source
        if key.endswith(".natural_gas.boiler_efficiency"):
            return "A6", "Explicit project value. Repository identifies BioSTEAM BoilerTurbogenerator default as its basis. " + version
    if filename == "tea.yaml":
        if key in ("prices.CaOH2.value", "prices.process_water.value", "cost_year.reference_CE"):
            return "A5", "USGS MCS hydrated lime; Humbird et al. (2011) process water; Chemical Engineering annual CEPCI, respectively." if source == "See configuration and review" else source
    if filename == "marine_whr.yaml":
        if ".vessel." in key:
            return "A5", "scenario_docs/ATT_S2_REFERENCES.md R-V1/R-V2, operator and vessel particulars"
        if key.endswith(".hx_bare_module_factor"):
            return "A6", "Project specifies 3.17 based on BioSTEAM HXutility bare-module factor (Seider et al.). " + version
    if filename == "S3" and any(key.endswith("."+field) for field in ("T_in_C", "T_out_C")):
        return "A5", "Wang et al. (2025), PSEP 199, 107306; see H3 ambiguity in ATT_S3_DESIGN_BASIS.md"
    if filename == "S3" and key.endswith(".available_kW"):
        return "A8", "Wang et al. (2025) source duty and industrial_whr.py host capacity scaling. Availability is hypothetical."
    if filename == "att.yaml":
        if key.endswith((".heat_loss_fraction", ".burner_efficiency")) and ".ree_recovery." not in key:
            return "A9", "Project attributes this to historical workbook 261005, unavailable locally. " + source
        if key.endswith((".ec1_boiling_point_elevation_K", ".ec1_na2co3_dissolved_fraction", ".naoh_heat_of_solution_kJ_per_kg")):
            return "A5", "Olsson et al. (1997) Int. J. Thermophys. 18, 779; Wu et al. (2020) ACS Omega 5, 4875; NBS/OxyChem Caustic Soda Handbook. See att.yaml annotations."
        if key.endswith(".emission_factor_kgCO2e_per_MJ_fuel"):
            return "A5", "IPCC 2006 Guidelines Vol. 2, Ch. 2, natural gas stationary combustion (LHV)."
    if source == "See configuration and review":
        source = "Explicit project setting in the configuration or scenario code. No direct external validation located."
    return "A6", source


def _audit_number(value):
    if isinstance(value, (dict, list, tuple)):
        return str(value)
    return value


def _master_register(book, data, cfg, comparisons):
    rows = []
    version = _metadata(data)

    def add(category, parameter, original, original_unit, input_value, output, unit, a, b, c, scope, role, source, location, note, affects, followup=""):
        prefix = {"Mass Balance": "MB", "TEA": "TEA", "LCA": "LCA"}[category]
        rows.append((f"{prefix}-{len(rows)+1:03d}", category, parameter, original, original_unit,
                     _audit_number(input_value), output, unit, a, b, c, scope, role, source, location, note, affects, followup))

    for r, c in enumerate(comparisons, 5):
        refs = "'Experimental Design vs Model'!"
        scope = "REO On" if any(s in c.parameter for s in ("REE", "LC1", "RO1", "Nd")) else ALL
        if "High-grade Nd" in c.parameter or "16.7 wt%" in c.parameter:
            scope = "Reference only"
        role = "Calculated output" if c.a == "A8" else "Input / output comparison"
        source = c.source
        add("Mass Balance", c.parameter, f"={refs}B{r}" if c.original is not None else None, c.parameter_basis,
            f"={refs}C{r}" if c.current is not None else None, f"={refs}H{r}" if c.model_output is not None else None,
            c.parameter_basis if c.model_output is None else f"Parameter: {c.parameter_basis} | Output: {c.current_basis}",
            c.a, c.b if c.original is not None or c.b in ("B4", "B5", "B6", "B7") else "B7", c.c, scope, role, source, c.location,
            c.explanation, "Mass; energy; TEA; LCA", "Issues and Follow-up")

    # Parameters already covered by the experimental comparison are indexed there at the actual physical basis.
    mapped = {
        "att.reactor.target_temperature_K", "att.reactor.material_balance.naoh_to_na2co3_conversion",
        "att.reactor.energy_basis.feed_HHV_MJ_per_kg_daf", "att.scenarios.att_s1.dry_feed_kgph",
        "att.feed_preparation.att_sargassum_moisture_wt_frac", "att.inventory.equipment_sizing.U2_vessel.tau_h",
        "att.downstream.causticization_conversion", "att.downstream.lime_equiv", "att.downstream.dissolution_water_kg_per_kg_Na2CO3",
        "att.downstream.whole_liquor_recycle_fraction", "att.downstream.recycle_naoh_wt_frac", "att.downstream.filtration_solids_recovery",
        "att.downstream.f1_cake_moisture_wt_frac", "att.downstream.f2_cake_moisture_wt_frac", "att.downstream.char.yield_g_per_g_dry_feed",
        "att.downstream.ree_recovery.hcl_mol_per_kg_char", "att.downstream.ree_recovery.oxalic_mol_per_kg_char",
        "att.downstream.ree_recovery.roaster_temperature_K", "att.downstream.ree_recovery.overall_recovery", "att.downstream.ree_recovery.product_REO_wt_frac",
        f"att.reactor.cases.{cfg['reactor']['baseline_case']}.naoh_kg_per_kg_dry",
        *(f"att.reactor.cases.{cfg['reactor']['baseline_case']}.gas_yield_mmol_per_g_daf.{gas}" for gas in GASES),
    }
    press_path = f"feedstock_type.{cfg['feed_preparation']['presscake_feedstock_type']}"
    mapped.update({f"{press_path}.moisture_frac", f"{press_path}.ash_wt_frac_dry", f"{press_path}.vs_ts"})
    mapped.update(f"{press_path}.dry_composition.{k}" for k in ("Ash", "Glucan", "Fucoidan", "Mannitol", "Alginate", "Protein", "OtherSolids"))
    unused = list(data["inactive_parameters"])
    for d in data["assumptions"]:
        key = d["parameter"]
        if key in mapped:
            continue
        reference = d["reference"]
        filename = "S3" if key.startswith("S3.") else reference.split(" : ",1)[0].split("/")[-1]
        inactive = (
            key.startswith("lca.coproduct.") or "feed_energy_reference" in key or ".sensitivities." in key or
            key.endswith(("_sensitivity", ".CaOH2_limestone.value", ".cost_year.comparison_CE")) or
            (filename == "feedstock.yaml" and key.startswith("feedstock_type.nlr_fresh.") and ".moisture_frac" not in key)
        )
        if inactive:
            unused.append(dict(d, status="Reference, alternative or sensitivity setting outside baseline process inventory"))
            continue
        category, scope, consumer, affects = _scope_and_consumer(filename, key)
        source = d["source"]
        code, evidence = _generic_source(filename, key, str(source), version)
        source = evidence
        b = "B5" if code == "A8" else "B7" if code == "A9" else "B4"
        role = "Calculated intermediate" if code == "A8" else "Direct modeling input"
        if key.startswith("lca.avoided_emissions.") and "decomposition" in key:
            role = "Counterfactual setting or factor"
        add(category, key, None, "No matched original", d["value"] if code != "A8" else None,
            d["value"] if code == "A8" else None, d["unit"], code, b, "C5", scope, role, source, reference + " | " + consumer,
            d["status"], affects, "Verify original source" if code == "A9" else "")

    tea = _read_config("tea.yaml")
    for key in ("construction_schedule", "duration", "depreciation"):
        add("TEA", f"financial.{key}", None, None, tea["financial"][key], None,
            {"construction_schedule":"Fraction of FCI per construction year", "duration":"Year boundaries", "depreciation":"Schedule ID"}[key],
            "A6", "B4", "C5", ALL, "Project cash-flow input", "data/tea.yaml financial; ATT team convention",
            "analyses/tea.py ATTTEA setup; BioSTEAM TEA cash-flow methods", "Explicit configuration. MACRS7 schedule fractions are handled by BioSTEAM.", "DCF MSP")

    library = (
        ("Mass Balance", "Cooling and flash vapor–liquid equilibrium", "Class method", "BioSTEAM HXutility and Flash _run; ThermoSTEAM MultiStream.vle", "system.py U3HX/U3C", "Thermodynamic packages calculate phase split for cooled gas. T, P and exchanger coefficient are explicit project overrides."),
        ("Mass Balance", "Enthalpy and chemical molecular weights", "ThermoSTEAM property methods", "ThermoSTEAM Stream.H and Hnet, Chemical.MW", "_chemicals.py create_chemicals; units/_att.py ATTReactor._design and CausticizationReactor._design", "H/Hnet include library properties and project-specific feed HHV, pseudo-components and aqueous corrections."),
        ("Mass Balance", "Process heat exchanger network", "Network matching and residual utilities", "BioSTEAM HeatExchangerNetwork", "system.py HXNetwork configuration; analyses/industrial_whr.py audit_hxn_enthalpy", "ATT explicitly sets the minimum approach and exclude U2 fired heat. Utility duties and temperature feasibility require live simulation."),
        ("TEA", "Native equipment correlations and installation", "Unit cost estimates", "BioSTEAM Unit._load_costs; DrumDryer, PressureFilter, RotaryVacuumFilter, MixTank, MolecularSieve, IsothermalCompressor, HXutility", "system.py; units/_att.py; equipment cost ledger", "ATT overrides CEPCI and some classes/parameters. Native molecular-sieve equipment is an ethanol-water analog."),
        ("TEA", "Steam and cooling utility economics", "Utility-agent charge", "BioSTEAM HeatUtility heating and cooling agent registry", "analyses/tea.py ATTTEA utility cost and utility ledgers", "Steam price incorporates generation, so the TEA does not separately price steam boiler fuel."),
        ("TEA", "Electricity tariff basis", "USD/kWh", "BioSTEAM PowerUtility.price", "analyses/tea.py ATTTEA utility cost", "Library price basis differs from configured equipment cost year."),
        ("TEA", "Income tax, loss carryforward, financing and price solve", "Year-by-year DCF internals", "BioSTEAM TEA.get_cashflow_table, _fill_tax_and_incentives, solve_price", "analyses/tea.py ATTTEA; analyses/ree_tea_cases.py", "Project sets rate, finance terms, MACRS class and startup. The installed library subtracts full loan payments when building taxable cash flow. The audit reproduces that implementation."),
        ("TEA", "Marine pump and motor efficiency", "Flow/load-dependent efficiency", "BioSTEAM Pump._design and design_tools pump/motor efficiency", "analyses/marine_whr.py _pump", "The fixed marine_whr.yaml 0.70 value is a diagnostic reference."),
    )
    for category, parameter, unit, method, consumer, note in library:
        add(category, parameter, None, None, method, None, unit, "A7", "B4", "C5", "S2" if parameter.startswith("Marine") else ALL,
            "Library method", version, consumer, note, "Mass; energy; TEA; LCA", "Verify method and overrides after upgrades")

    results = {
        "Mass Balance": (("h2_component_kgph", "Contained H2", "kg/h"), ("wet_feed_kgph", "Wet presscake", "kg/h"), ("dry_feed_kgph", "Dry presscake", "kg/h"),
                         ("caco3_component_kgph", "Contained CaCO3", "kg/h"), ("reo_component_kgph", "Contained REO", "kg/h"),
                         ("fresh_naoh_kgph", "NaOH makeup", "kg/h"), ("waste_heat_delivered_kW", "Delivered WHR heat", "kW")),
        "TEA": (("fci_usd", "Fixed capital investment", "USD"), ("net_annual_opex_usd", "Net annual operating cost", "USD/year"),
                ("annual_coproduct_revenue_usd", "Coproduct revenue", "USD/year"), ("net_treatment_cost_usd", "Screening treatment cost", "USD/t wet"),
                ("hydrogen_msp_usd_per_kg", "DCF hydrogen MSP", "USD/kg contained H2")),
        "LCA": (("gross_gwp_kg_co2e", "Gross process GWP100", "kg CO2e/t wet"), ("gcc_credit", "GCC displacement", "kg CO2e/t wet"),
                ("reo_credit", "Potential REO displacement", "kg CO2e/t wet"), ("net_gwp_kg_co2e", "Reported net GWP100", "kg CO2e/t wet")),
    }
    for scenario in data["tables"]["scenario_comparison"]:
        scope = f"{scenario['scenario']} REO {'On' if scenario['ree_enabled'] else 'Off'}"
        for category, result_items in results.items():
            for key, item, unit in result_items:
                if key in scenario:
                    add(category, item, None, "Plant output", None, scenario[key], unit, "A8", "B5", "C5", scope, "Report output",
                        "Live comprehensive_report.collect and tables for this workbook", "analyses/comprehensive_report.py tables; see specialist audit tabs",
                        "Read the relevant audit worksheet for inputs, Excel reconstruction or the required simulation method.", category)

    book.table("Master Register", ("ID", "Category", "Parameter", "Original Value", "Original Unit or Basis", "Current Input", "Model Output", "Current Unit or Basis",
                                     "A", "B", "C", "Scope", "Role", "Source", "Model Location", "Evidence or Comparison Note", "Affects", "Follow-up"),
               rows, note="One row per reviewed assumption or output comparison. Evidence of origin (A), relationship to original design (B) and change attribution (C) are independent. Support from analogous literature is indicated for engineering selections. Historical alternatives are in Reference Parameters.")
    book.table("Reference Parameters", ("Parameter", "Value", "Unit", "Source", "Location", "Reason historical / inactive"),
               ((r["parameter"],r["value"],r["unit"],r["source"],r["reference"],r["status"]) for r in unused),
               note="Historical, optional and diagnostic entries identified from the current code. The main model result is recomputed, independent of prior reports.")

@dataclass
class Comparison:
    parameter: str
    original: object
    current: object
    parameter_basis: str
    a: str
    b: str
    c: str
    source: str
    location: str
    explanation: str
    original_output: object = None
    model_output: object = None
    original_basis: str = "—"
    current_basis: str = "—"
    upstream: str = "—"
    input_change: object = None
    process_change: object = None
    comparable_output: bool = False
    output_basis: str = "—"


def _experimental_comparisons(data, cfg, feedstocks, case, cells, links, gas_index):
    def n(sheet, cell, factor=1.0):
        return _numeric_reference(cells, links, sheet, cell, factor)

    pressed = feedstocks[cfg["feed_preparation"]["presscake_feedstock_type"]]
    active_composition = get_att_feed_dry_composition()
    fresh = feedstocks[cfg["feed_preparation"]["feedstock_type"]]
    reactor = cfg["reactor"]
    downstream = cfg["downstream"]
    ree = downstream["ree_recovery"]
    d = data["details"]["True"]["base"]
    products = d["products"]
    streams = d["unit_streams"]
    chem_ledger = {x["item"]: x["kg_per_h_at_sim_basis"] for x in d["chemicals"]}
    cake = next(x for x in d["caco3_cakes"] if x["stream"] == "caco3_cake")
    note = cells.get((GAS_SHEET, "A7"))
    reg = cells.get((REE_SHEET, "A25"))
    pressure = next(r["P_kPa"] for r in streams if r["stream"] == "att_gas" and r["component"] == "TOTAL")
    ratio = case["naoh_kg_per_kg_dry"]
    rows = [
        Comparison("Harvested Sargassum moisture reference", n(ENERGY_SHEET,"B5",.01), fresh["moisture_frac"], "kg water/kg wet", "A5", "B2", "C3",
                   "261023 energy B5; " + PRESS_SOURCE, "data/feedstock.yaml nlr_fresh.moisture_frac",
                   "Different harvested-feed references. The ATT plant starts at presscake, downstream of pressing."),
        Comparison("Presscake dry ash fraction", n(ENERGY_SHEET,"B6",.01), active_composition["Ash"], "kg ash/kg dry", "A5", "B2", "C3",
                   "261023 energy B6; revised experimental brief", "data/att.yaml presscake_ash_wt_frac_dry; system.py get_att_feed_dry_composition",
                   "The revised experimental brief specifies dry-presscake ash. The relative NLR organic composition is retained.",
                   n(ENERGY_SHEET,"B6",.01), active_composition["Ash"], "kg ash/kg dry", "kg ash/kg dry", comparable_output=True),
        Comparison("16.7 wt% ash alternative", .167, active_composition["Ash"], "kg ash/kg dry", "A5", "B6", "C3",
                   "User audit follow-up; 261023 energy B6 separately records 17.2 wt%; " + PRESS_SOURCE,
                   "Gas Basis Inputs; data/feedstock.yaml", "Controlled comparison requested by the user. Independent primary basis for the 16.7% value is unavailable."),
        Comparison("Dry ash-free fraction", "='Gas Basis Inputs'!B6", "='Gas Basis Inputs'!D6", "kg DAF/kg dry", "A8", "B5", "C2",
                   "261023 energy B6; " + PRESS_SOURCE, "Gas Basis Inputs; ATTReactor._run",
                   "The DAF fraction is the complement of dry ash. Changes in DAF gas output are propagated from this conversion.",
                   "='Gas Basis Inputs'!B6", "='Gas Basis Inputs'!D6", "kg DAF/kg dry", "kg DAF/kg dry", "Dry ash", comparable_output=True),
        Comparison("Pressed feed moisture / dry mass fraction", None, pressed["moisture_frac"], "kg water/kg wet", "A5", "B7", "C5",
                   PRESS_SOURCE + "; 261023 B12 does not identify the stream", "data/feedstock.yaml nlr_pressed.moisture_frac; system.py D0",
                   "Original wet assay material is not described. Active presscake wet basis uses measured solids in the NLR experiment.",
                   None, "='Gas Basis Inputs'!D8", "Unavailable", "kg dry/kg wet", "Moisture; throughput"),
        Comparison("Prepared feed moisture before caustic mixing", n(ENERGY_SHEET,"B12",.01), cfg["feed_preparation"]["att_sargassum_moisture_wt_frac"], "kg water/kg wet", "A6", "B6", "C4",
                   "261023 energy B12; data/att.yaml basis_discrepancies", "system.py D0; data/att.yaml feed_preparation",
                   "UCLA's 75% design moisture has an unspecified stream basis. The 50% industrial target applies to D0 outlet before adding caustic liquor.",
                   None, cfg["feed_preparation"]["att_sargassum_moisture_wt_frac"], "Unspecified 261023 feed", "D0 product before M1", "Presscake moisture; D0 water evaporation"),
        Comparison("Lab batch seaweed charge", n(GAS_SHEET,"B5"), cfg["scenarios"]["att_s1"]["dry_feed_kgph"], "g/batch versus kg dry/h", "A6", "B6", "C5",
                   "261023 gas B5; data/att.yaml scenarios.att_s1", "analyses/scenarios.py scale",
                   "Batch charge and continuous design throughput are different quantities. The lab seaweed dry denominator is documented in project notes."),
        Comparison("ATT reactor temperature", _parse_number(note,r"([\d.]+)\s*C"), reactor["target_temperature_K"] - 273.15, "°C", "A1", "B1", "C1",
                   "261023 gas A7 and energy B13", "data/att.yaml reactor.target_temperature_K; ATTReactor._run",
                   "Reported experimental condition and current reactor target agree.",
                   _parse_number(note,r"([\d.]+)\s*C"), next(r["T_C"] for r in streams if r["stream"] == "att_gas" and r["component"] == "TOTAL"), "Reaction °C", "U2 outlet °C", comparable_output=True),
        Comparison("ATT holding time / vessel sizing time", _parse_number(note,r"([\d.]+)\s*h hold"), cfg["inventory"]["equipment_sizing"]["U2_vessel"]["tau_h"], "h", "A1", "B6", "C4",
                   "261023 gas A7", "data/att.yaml inventory.equipment_sizing.U2_vessel; ATTReactor._design",
                   "The one-hour lab hold is reused as a vessel sizing input. U2 does not calculate a kinetic residence-time effect."),
        Comparison("Reactor pressure", None, pressure, "kPa", "A6", "B7", "C5", "261023 gas A7 gives no pressure; system.py construction",
                   "system.py create_att_system; ATTReactor._run", "Approaching a laboratory pressure comparison requires the original run record."),
        Comparison("Lab nitrogen sweep", _parse_number(note,r"N2\s*([\d.]+)\s*mL/min"), 0., "mL/min", "A6", "B2", "C3",
                   "261023 gas A7", "system.py U2 inlets", "The continuous flowsheet omits laboratory nitrogen sweep. No N2 dilution or downstream sweep handling is costed."),
        Comparison("Lab steam sweep", _parse_number(note,r"steam\s*([\d.]+)\s*mL/min"), 0., "mL/min", "A6", "B2", "C3",
                   "261023 gas A7", "system.py M1 and U2; ATTReactor._run",
                   "Model water comes from feed moisture and recycle; no separate steam sweep. Resolve liquid feed rate, duration and 3.6 g total before comparing water/feed ratios."),
        Comparison("Ni-soaked feed pretreatment", "Ni-soaked Sargassum" if note else None, "Omitted", "Text", "A6", "B2", "C3",
                   "261023 gas H5 and A7", "system.py create_att_system; ATTReactor._run", "Pilot feed pretreatment is absent from the current industrial model and inventories."),
        Comparison("Ex-situ Ni/ZrO2 catalyst", _parse_number(note,r"([\d.]+)\s*wt\s*% Ni",100), None, "kg Ni/kg catalyst", "A6", "B2", "C3",
                   "261023 gas A7", "system.py U2–U3; ATTReactor._run", "There is no corresponding industrial catalyst loading or spend. An omitted catalyst stage has no catalyst weight-percent input."),
        Comparison("Gross NaOH dose", n(ENERGY_SHEET,"B14"), ratio, "kg NaOH/kg dry", "A1", "B1", "C1",
                   "261023 energy B14 and gas B5:C5; user-reported dry-basis clarification 2026-11-06 in data/att.yaml",
                   "system.py M1/U2 gross NaOH feedback; data/att.yaml reactor.cases", "Assay ratio carried to the gross model dose. Original clarification message unavailable; fresh makeup and recycling have separate rows.",
                   None, chem_ledger["NaOH entering U2 (gross)"], "Lab batch ratio", "kg pure NaOH/h", "Dry feed; recycle concentration"),
        Comparison("NaOH-to-carbonate conversion", n(ENERGY_SHEET,"B15",.01), reactor["material_balance"]["naoh_to_na2co3_conversion"], "fraction", "A2", "B1", "C1",
                   "261023 energy B15", "units/_att.py ATTReactor._run", "UCLA design conversion, with no independent measured plant verification. U2 computes carbonate from NaOH plus circulating carbonate sodium, excluding NaCl.",
                   None, _component(streams,"att_residue","Na2CO3","U2"), "Design conversion", "kg Na2CO3/h at U2 outlet", "Gross NaOH; recycle carbonate"),
        Comparison("Feed HHV used for reactor enthalpy", n(ENERGY_SHEET,"B7"), reactor["energy_basis"]["feed_HHV_MJ_per_kg_daf"], "MJ/kg DAF", "A2", "B1", "C1",
                   "261023 energy B7:D7", "units/_att.py ATTReactor._run; data/att.yaml reactor.energy_basis",
                   "The workbook calls this a literature reference and supplies a range without a primary citation. U2 uses it to re-reference feed formation enthalpy, independent of the specified gas yields."),
    ]
    for component, share in active_composition.items():
        if component != "Ash":
            rows.append(Comparison(f"Dry composition: {component}", None, share, "kg component/kg dry", "A5" if component != "OtherSolids" else "A6", "B7", "C5",
                                   PRESS_SOURCE + "; data/feedstock.yaml presscake pseudo-component mapping", "utils.py make_sargassum_feed; _chemicals.py create_chemicals",
                                   "Original gas-assay-proximate and ultimate analyses not available for this comparison. OtherSolids represents the uncharacterized remainder and is fitted to the dataset CHN."))

    for i, gas in enumerate(GASES):
        cell = f"{'DEGF'[i]}5"
        original = n(GAS_SHEET,cell)
        current = case["gas_yield_mmol_per_g_daf"][gas]
        where = "units/_att.py ATTReactor._run and close_att_u2_balance"
        source = f"261023 {GAS_SHEET}!{cell}; Gas Yield Calculations"
        for metric, label, output_unit in (
            ("DAF molar yield", "DAF yield", "mol/kg DAF (= mmol/g DAF)"),
            ("Dry mass yield per tonne", "yield per tonne dry", "kg/t dry"),
            ("Wet mass yield per tonne", "yield per tonne wet", "kg/t wet, common moisture"),
            ("Total U2 flow", "production at common plant scale", "kg/h, common scale"),
        ):
            direct = metric == "DAF molar yield"
            r = gas_index[gas][metric]
            ref = "'Gas Yield Calculations'!"
            zero = current == 0 and cells.get((GAS_SHEET,cell)) == 0
            rows.append(Comparison(f"{gas} {label}", original, current, "mmol/g DAF", "A1" if direct else "A8", "B1" if direct else "B5" if zero else "B3", "C1" if direct or zero else "C2",
                                   source, where,
                                   "Retained DAF-specific yield. Raw GC, replicates and detection limits are unavailable." if direct else
                                   "Zero reported and specified yield gives zero across these basis conversions." if zero else
                                   "Original case outputs on these industrial bases are algebraic projections. Changing dry ash changes the DAF per unit feed, with common wet reference moisture and dry plant throughput.",
                                   f"={ref}D{r}" if original else None, f"={ref}G{r}",
                                   "Measured yield" if direct else "261023 ash-case calculation", "Simulated U2 output on same basis",
                                   "Assay DAF yield; dry ash; molecular weight; common moisture and dry scale where relevant", f"={ref}K{r}+{ref}L{r}" if original else None,
                                   0, True, output_unit))
        stage = i + 5
        r = gas_index[gas]["Total U2 flow"]
        rows.append(Comparison(f"{gas} in final product gas", original, current, "mmol/g DAF", "A8", "B6", "C4", source,
                               "system.py U3HX, U3C, SCRUB, U3D, U3K; Gas Conditioning",
                               "The laboratory measurement is raw gas. Compare plant-gate output with the ash-normalized U2 projection to separate front-end normalization from gas conditioning.",
                               f"='Gas Yield Calculations'!D{r}" if original else None, f"='Gas Conditioning'!E{stage}", "Raw gas projected to common dry scale", "Dry compressed product after scrubbing",
                               "Ash; component yield; flash; lime-based CO2 capture; dryer pass fraction; PSA off", f"='Gas Yield Calculations'!K{r}+'Gas Yield Calculations'!L{r}" if original else None,
                               f"='Gas Conditioning'!I{stage}", bool(original), "kg/h, calculated pathway"))

    rows.extend(_downstream_comparisons(data, cfg, cells, links, chem_ledger, reg, cake, products, streams))
    return rows


def _downstream_comparisons(data, cfg, cells, links, chem, reg, cake, products, streams):
    ds = cfg["downstream"]
    ree = ds["ree_recovery"]
    ca = _parse_number(reg, r"([\d.]+)\s*g Ca\(OH\)2")
    carbonate = _parse_number(reg, r"([\d.]+)\s*g Na2CO3")
    conversion = _parse_number(reg, r"Conversion is\s*([\d.]+)%", 100)
    purity = _parse_number(reg, r"purity\s*~?([\d.]+)%", 100)
    nd_purity = _parse_number(cells.get((REE_SHEET,"A17")), r"purity\s*([\d.]+)%", 100)
    nd_recovery = _parse_number(cells.get((REE_SHEET,"A18")), r"is\s*([\d.]+)%", 100)
    mw = {r["id"]: r["mw"] for r in data["audit_chemistry"]}
    from_energy = lambda cell, factor=1.: _numeric_reference(cells, links, ENERGY_SHEET, cell, factor)
    report_lime = chem["Ca(OH)2 input"]
    own_streams = data["details"]["True"]["base"]["external"]
    return [
        Comparison("Dissolution water target", from_energy("B18"), ds["dissolution_water_kg_per_kg_Na2CO3"], "kg water/kg Na2CO3", "A2", "B1", "C1",
                   "261023 energy B18 (commercial design); separate lab test in REE A25", "system.py D1 water and condensate specifications",
                   "Fresh water differs from the gross design loading because internal condensate and wash/leach liquors contribute.",
                   None, _component(own_streams,"dissolution_water","Water"), "Gross design requirement", "kg fresh water/h", "Carbonate in residue; internal condensate, F2 wash and REE leach returns"),
        Comparison("Lime dosage vs commercial design", from_energy("B16"), ds["lime_equiv"], "mol Ca(OH)2/mol Na2CO3 to C1", "A2", "B1", "C1",
                   "261023 energy B16", "units/_att.py CausticizationReactor._run and _set_lime_stream", "Commercial design ratio retained. Ash and slurry feed characteristics govern the actual lime flow.",
                   None, report_lime, "Commercial design dose ratio", "kg pure Ca(OH)2/h in C1 lime feed", "C1 influent carbonate, lime excess and lime assay"),
        Comparison("Lime dosage vs lab causticization", ca / mw["CaOH2"] / (carbonate / mw["Na2CO3"]) if ca and carbonate else None, ds["lime_equiv"],
                   "mol Ca(OH)2/mol Na2CO3 to C1", "A2", "B2", "C3", "261023 REE A25 and energy B16", "units/_att.py CausticizationReactor._run",
                   "Original batch used 3.49 g lime and 5 g carbonate. The industrial dose is the 1.1 mol/mol commercial design ratio, with excess remaining in cake.",
                   None, report_lime, "Lab charge ratio converted using compiled molecular weights", "kg pure Ca(OH)2/h in C1 lime feed", "Carbonate to C1; industrial lime dose; paste composition"),
        Comparison("Causticization conversion vs commercial design", from_energy("B17",.01), ds["causticization_conversion"], "mol converted/mol Na2CO3 to C1", "A2", "B1", "C1",
                   "261023 energy B17", "units/_att.py CausticizationReactor.reaction", "Current model retains the design conversion. The adjacent assay comparison has a separately reported 88.3% value."),
        Comparison("Causticization conversion vs lab result", conversion, ds["causticization_conversion"], "mol converted/mol Na2CO3 to C1", "A2", "B2", "C3",
                   "261023 REE A25 vs energy B17", "units/_att.py CausticizationReactor.reaction", "Model uses commercial design 88%, compared with 88.3% reported for the lab charge.",
                   conversion, ds["causticization_conversion"], "Batch conversion", "Single-pass fraction imposed at C1", "C1 reaction extent", comparable_output=True),
        Comparison("CaCO3 formed by causticization", conversion, ds["causticization_conversion"], "mol converted/mol Na2CO3 to C1", "A8", "B5", "C5",
                   "261023 REE A25 conversion; workbook mass of isolated CaCO3 unavailable", "units/_att.py CausticizationReactor.reaction; C1 carbonate throughput",
                   "Compare exact stoichiometric formation per mole of entering carbonate. CaCO3 entering with industrial lime, F2 losses, and SCRUB generation are separate from C1 reaction extent.",
                   conversion, ds["causticization_conversion"], "Stoichiometric formation, mol/mol by conversion", "C1 stoichiometric formation, mol/mol",
                   "C1 conversion and carbonate input", "=C{row}-B{row}" if conversion is not None else None, 0, True, "mol generated/mol Na2CO3 to C1"),
        Comparison("CaCO3 product purity, causticization cake", purity, None, "kg CaCO3/kg cake", "A8", "B6", "C4",
                   "261023 REE B24 and A25", "analyses/tea.py caco3_sales_accounting; system.py F2, W2, F2R, D3",
                   "Lab material had about 97% CaCO3 with unconfirmed analytical moisture basis. The industrial dry-cake value is from actual cake composition; no experimental purity is imposed.",
                   purity, cake["caco3_kgph"] / cake["dry_kgph"], "Clean-lab reported purity, moisture basis unconfirmed", "Dry F2 market cake", "Excess waste lime; CaCO3 in lime; wash; entrained soluble species and inert solids"),
        Comparison("Insoluble residue yield", "10–20% reported range", ds["char"]["yield_g_per_g_dry_feed"], "kg solids/kg dry feed", "A6", "B6", "C5",
                   "Project summary of collaborator residue measurements; original lab records unavailable", "data/att.yaml downstream.char; units/_att.py ATTResidueSplitter",
                   "Intermediate 15% selected for RS1 mineral, N/S and organic char retention. Original material basis and sample-preparation conditions are pending.",
                   None, _component(own_streams,"att_residue_untracked","TOTAL"), "Unresolved organics not characterized", "kg/h untracked residue", "Insoluble mass target; mineral split; atom closure; gas and carbonate outputs"),
        Comparison("Whole-liquor recycle", "95% NaOH recycling (reported)", ds["whole_liquor_recycle_fraction"], "kg liquor recycled/kg liquor split", "A9", "B6", "C5",
                   "data/att.yaml downstream.whole_liquor_recycle_fraction; original 95% source unavailable", "system.py SP1, EC1, M1",
                   "The model recycles whole liquor. Sodium recovery depends on conversion, entrainment, purge and makeup and uses a separate balance.",
                   None, chem["NaOH in recycle liquor to U2 (after makeup)"] / chem["NaOH entering U2 (gross)"], "Unspecified definition for 95%", "Recycled NaOH / gross NaOH to U2", "C1 conversion; whole-liquor split; wash and cake losses; salt removal; EC1"),
        Comparison("Fresh NaOH makeup", None, None, "kg NaOH/h", "A8", "B5", "C4", "data/att.yaml reactor and downstream; gross-dose comparison",
                   "system.py M1 fresh_naoh_solid feedback; analyses/inventory.py get_att_chemical_ledger",
                   "Fresh NaOH is gross target less recycled NaOH. NaOH also circulates as Na2CO3, reported separately.",
                   None, products["fresh_naoh_kgph"], "Single batch with no steady-state recycle", "kg fresh pure NaOH/h", "Gross dosage; C1 conversion; liquor purge; salt-cake and ash losses"),
        Comparison("Recycle concentration target", from_energy("B19",.01), ds["recycle_naoh_wt_frac"], "mass fraction", "A6", "B6", "C4",
                   "261023 energy B19; data/att.yaml basis_discrepancies", "units/_att.py NaOHEvaporator._run; system.py EC1",
                   "Original estimated water fraction differs in definition from the industrial minimum NaOH/(NaOH + H2O) after fresh makeup. Carbonate is excluded from the target."),
        Comparison("F1 suspended solids retention", None, ds["filtration_solids_recovery"], "fraction", "A6", "B4", "C5",
                   "data/att.yaml downstream filtration", "system.py F1 and F1R", "Ideal capture with proportional mother liquor entrainment. Cake moisture and solute losses are separate assumptions."),
        Comparison("F1 cake moisture", None, ds["f1_cake_moisture_wt_frac"], "kg water/kg wet cake", "A6", "B4", "C5",
                   ds["f1_cake_moisture_wt_frac_source"], "system.py F1 and F1R", "ATT engineering selection informed by fly ash analog; no ATT assay."),
        Comparison("F2 cake moisture", None, ds["f2_cake_moisture_wt_frac"], "kg water/kg wet cake", "A6", "B4", "C5",
                   ds["f2_cake_moisture_wt_frac_source"], "system.py F2, F2R and F3", "ATT engineering selection informed by PCC analog; model subsequently dries the market cakes."),
        Comparison("LC1 reference HCl dose", .5, ree["hcl_mol_per_kg_char"], "mol/kg insoluble residue or char", "A1", "B6", "C4",
                   ASSAY_NOTE, "units/_att.py ATTReeLeach._run and water_demand_kgph", "5 mL of 0.1 M per g lab insoluble residue converts to 0.5 mol/kg. Model applies to char solids and adds 2 mol HCl/mol carried-in carbonate.",
                   None, _component(own_streams,"fresh_hcl","TOTAL"), "Lab dose per insoluble residue mass", "kg/h fresh HCl solution", "Char solids; entrained carbonate; HCl solution strength"),
        Comparison("LC1 reference oxalic acid dose", .042, ree["oxalic_mol_per_kg_char"], "mol/kg insoluble residue or char", "A1", "B6", "C4",
                   ASSAY_NOTE, "units/_att.py ATTReeLeach._run", "0.42 mL of 0.1 M per g insoluble residue converts to 0.042 mol/kg. REE-driven dose scaling is disabled.",
                   None, _component(own_streams,"fresh_oxalic_acid","TOTAL"), "Lab dose per insoluble residue mass", "kg/h modeled oxalic acid reagent", "Char solid mass; precipitation stoichiometric ceiling"),
        Comparison("Overall TREE recovery", nd_recovery, ree["overall_recovery"], "fraction of incoming TREE", "A6", "B6", "C5",
                   "Revised experimental brief; historical Nd assay in 261023 REE A18", "units/_att.py ATTReePrecipitation._run", "The baseline recovery applies to 737 mg TREE/kg dry presscake. The existing oxalate dose is checked for sufficiency.",
                   nd_recovery, products["reo_component_kgph"], "Historical Nd run", "kg contained REO/h (REO On)", "Dry-presscake TREE concentration, recovery and REO/TREE"),
        Comparison("Low-grade REO coproduct grade", .013, ree["product_REO_wt_frac"], "kg TREE or REO/kg product", "A6", "B6", "C5",
                   ASSAY_NOTE, "units/_att.py ATTReeLeach._run and ATTReeRoaster; data/att.yaml downstream.ree_recovery",
                   "Low-concentration lab grade is stated as elemental TREE. Modeled grade uses oxide equivalent; the TREE-equivalent result assumes the model's 1.169 conversion.",
                   .013, products["reo_component_kgph"] / products["reo_stream_kgph"] / ree["REO_per_TREE"], "kg elemental TREE/kg lab product (approximate)", "kg equivalent TREE/kg modeled product", "REO grade target and REO/TREE factor", comparable_output=True, output_basis="kg TREE/kg product (approximate comparison)"),
        Comparison("High-grade Nd2O3 assay", nd_purity, None, "kg Nd2O3/kg assay product", "A1", "B6", "C5",
                   "261023 REE A17 and B16", "data/att.yaml downstream.ree_recovery.nd_soak_data; analyses/ree_sensitivity.py",
                   "Reference-only high-Nd test, excluded from the mixed dilute-REE baseline assay and product-grade assumption."),
        Comparison("RO1 roaster temperature and efficiency", None, ree["roaster_temperature_K"]-273.15, "°C (roaster target)", "A6", "B7", "C5",
                   "data/att.yaml downstream.ree_recovery", "units/_att.py ATTReeRoaster._run and _design", "Current roaster heats precipitate to the target with an independent 45% heat-loss assumption; the low-grade assay operating protocol was unavailable."),
    ]


def _write_sources(book, data, original):
    path, status, checksum = original
    rows = [
        ("UCLA-261023", "UCLA ATT collaborators", path, status,
         "Gas A3:A7; REE cells A17:A18 and A24:A25; energy B5:B19. Unpublished read-only source. See UCLA Source Cells.", checksum),
        ("UCLA-261005", "Historical UCLA summary as cited in data/att.yaml", "ATT Inputs and Assumptions_261005.xlsx", "Original unavailable in ATT working tree",
         "B20 heat loss and B25:B30 factors/efficiencies are secondary attributions. Underlying authority and exact context need verification.", None),
        ("UCLA-ASSAY", "Project record of user-provided UCLA clarification", "analyses/comprehensive_report.py _scientific_notes and data/att.yaml data_sources", "Secondary documentation only",
         "Dry NaOH denominator, LC1 doses, low-grade TREE assay and insoluble-residue basis. Original messages, assay files and run protocols unavailable.", None),
        ("USER-ASH", "User audit follow-up", "Attached audit instruction on unchanged gas yields", "User-reported comparison value",
         "16.7 wt% ash is a separate requested arithmetic case from 17.2 wt% dry in the original energy-analysis workbook.", None),
        ("LAB-GAS-RAW", "Original UCLA gas run analytical records", "Sample assay, replicate/uncertainty, calibration and GC records", "Unavailable",
         "261023 is a summary. It does not establish replicate dispersion, CO detection limit or independent industrial-feed validity.", None),
        ("LAB-RESIDUE", "Original UCLA process phase inventory and characterization", "Stream masses, TOC, COD and matched CHNS-O for 1:1 gas experiment and wash/leach steps", "Unavailable",
         "Essential for validating organic and carbon partitioning or selecting disposal burdens.", None),
        ("NLR", "Wiatrowski et al. (2026), Research Square preprint", "https://doi.org/10.21203/rs.3.rs-11088425/v1", "Cited by data/feedstock.yaml",
         "Tables 1–2 and S-5/S-6, Puerto Rico Sargassum. Tables 1–2 on 15 psi pressed solids supply ash, composition and moisture. Pseudo-component mapping is an ATT choice.", None),
        ("F1-ANALOG", "Kinnarinen, Huhtanen, Penttilä and Häkkinen (2013), Waste Management & Research 31(2), 178–186",
         "https://doi.org/10.1177/0734242X12471098", "Publisher abstract verified",
         "Vertical filter press fly-ash residual moisture of 22–35 wt%. Supports range for analogy to F1; require ATT pilot characterization.", None),
        ("F2-ANALOG", "Teir, Auvinen, Said, Kotiranta and Peltola (2016), Frontiers in Energy Research 4:6",
         "https://doi.org/10.3389/fenrg.2016.00006", "Cited by data/att.yaml",
         "PCC from steel-slag carbonation; Abstract, Discussion and Table 6. Applied to F2 by engineering analogy.", None),
        ("LIME", "European Industrial Gases Association, EIGA Doc 143/25", "data/att.yaml downstream.waste_lime.source", "Cited in configuration",
         "Sections 4.5–4.6.2 inform assumed paste moisture; dry assay and supply follow independent project assumptions.", None),
        ("S2-SOURCES", "Ship and marine references R-V1/R-V2, R-Z2020/R-Z2020E and R-AL2", "scenario_docs/ATT_S2_REFERENCES.md", "Repository source register",
         "Reference ship particulars and published technical analogues are distinguished from assumptions of independent mission, load and heat delivered to ATT.", None),
        ("S3-WANG", "Wang et al. (2025), Process Safety and Environmental Protection 199, 107306", "https://doi.org/10.1016/j.psep.2025.107306", "Prior supplied-PDF review documented in ATT_S3_DESIGN_BASIS.md",
         "H3 temperature inconsistency between Table 4 and Table 1/Figure 10/text. The industrial study is a capacity and temperature source, with host-surplus transfer requiring separate evidence.", None),
        ("GCC-EPD", "Lafarge Granulats (2026), Ground Calcium Carbonate EPD, EPD-IES-0031144:001", "https://www.environdec.com/library/epd31144", "Cited by data/lca.yaml",
         "A1–A3 GCC GWP total. Conventional GCC factor is distinct from carbonate storage and does not establish the recovered cake's market equivalence.", None),
        ("REO-EF", "Wan, Zhou and Xue (2022), Processes 10(7), 1354, Table 4", "https://doi.org/10.3390/pr10071354", "Cited by data/lca.yaml",
         "Southern China mixed ionic-clay REO product. Applied to contained REO as a reporting proxy, without product equivalence/upgrading validation.", None),
        ("BEACH-BI", "Milledge et al. (2020), Energies 13(6), 1523, Table 11", "https://doi.org/10.3390/en13061523", "Cited by data/lca.yaml",
         "Methane-potential biodegradability indices from three Sargassum samples. Aerobic transfer and field methane realization are scenario assumptions.", None),
        ("BEACH-GWP", "IPCC AR6 WGI corrections, 7 October 2025, p. 3, Table 7.15", "https://www.ipcc.ch/report/ar6/wg1/downloads/report/IPCC_AR6_WGI_Errata.pdf", "Cited by data/lca.yaml",
         "Corrected non-fossil methane factor for separate hypothetical beach-decomposition indicator.", None),
        ("LIBRARIES", "Installed BioSTEAM and ThermoSTEAM", _metadata(data), "Live installed versions",
         "Library property, flowsheet and DCF methods in the Master Register. ATT overrides and exported model outputs are identified along their calculation paths.", None),
    ]
    book.table("Sources", ("ID", "Reference", "File, location or URL", "Evidence state", "Scope and limitations", "SHA-256 if available"), rows,
               note="Citations characterize the evidence used in the current model. Original UCLA confirmations require explicit documentation. Repository paths and workbook coordinates are shown as text to keep the workbook portable.")


def _write_issues(book):
    issues = [
        ("Critical", "UCLA", "U2 gas yields and exact feed basis", "261023 Gas row 5/A7 and revised experimental brief", "H2, CH4, CO and CO2 DAF data applied to 25% ash presscake.",
         "Changes H2 production, cost and LCA denominator. Unknown whether presscake, gross alkali per DAF and catalyst omission change DAF-specific yields.",
         "Provide matched lab ash measurements, replicates, dry/DAF normalization, CHONS, GC detection limits, run conditions and presscake gas yields."),
        ("Critical", "UCLA", "Unresolved organic and carbon fate", "261023 gas yields; no complete measured phase inventory", "ATTReactor closes atoms with ResidueCH and ResidueCHO; RS1 sends surplus organics to att_residue_untracked without baseline fee, burden or credit.",
         "Dissolved organic load, residue handling, storage credit and reactor enthalpy depend on physical phase/fate.", "Provide product/phase yields, CHONS, soluble TOC/COD and solid characterization at matched conditions."),
        ("High", "UCLA", "NaOH recovery versus liquor recycle", "261023 REE A25 and energy B14:B19; 95% source not located", "C1 converts 88% of its carbonate; SP1 recycles 95% of liquid; EC1 concentration plus cake/salt/purge losses set fresh makeup.",
         "Steady-state fresh caustic, salt buildup, VOC and GWP are sensitive to actual selective recovery and wash balances.", "Share original 95% recovery measurement or proposed denominator, liquid analyses, wash losses and recycle concentration basis."),
        ("High", "UCLA", "Lab co-feed and catalyst", "261023 Gas A7", "U2 does not impose nitrogen, steam sweep, Ni soak or the ex-situ reforming catalyst.",
         "Catalyst and sweep effects on yield, equipment, costs, catalyst waste and GWP are unresolved.", "Confirm steam volumetric rate and duration behind 3.6 g, nitrogen and gas assay boundary, catalyst and adsorption conditions, and sensitivity without each treatment."),
        ("High", "UCLA", "CaCO3 assay and lab lime basis", "261023 REE A25 and energy B16:B18", "C1 uses commercial 1.1 mol lime/mol carbonate and 88% conversion; model cakes use waste-lime impurities and washing/drying.",
         "Laboratory approximately 97% cannot be imposed or quantified as a like-for-like gap until moisture and contaminant bases are established.", "Request CaCO3 mass yield and analytical basis, wet/dry test, impurities, dose purity and repeat results."),
        ("High", "UCLA", "REE feed, recovery and grade", "261023 REE A17:A18 and secondary UCLA clarification in comprehensive report", "LC1 applies the reference doses per model char, adds HCl for carbonate, transfers Nd recovery to a dilute mixed feed, and uses a 1.31% REO product.",
         "REO revenue and potential avoided conventional mixed REO production emissions require the correct assay basis and performance. Many concentrations and cleanup requirements remain uncertain.",
         "Request original low-concentration assay, dry solids dose basis, original insoluble-residue characterization, any corrected reagent recipe, pH, capture and leach yields, and TREE or REO basis."),
        ("High", "Advisor", "Mass/energy and cost boundaries", "ATT_S1_S2_DESIGN_BASIS_AND_LIMITATIONS.md and current complete audit", "The ATT plant receives delivered presscake and omits cultivation, upstream pressing, collection, catalyst system and any untracked-residue treatment.",
         "Defines whether reported MSP/GWP describe a gate-level study or a whole management chain.", "Agree which exclusions belong in the main reported boundary and which sensitivity cases the analysis should present."),
        ("High", "Advisor", "Recovery-product saleability and storage", "data/tea.yaml caco3_sales and prices.REO; data/lca.yaml carbon_storage and avoided_emissions", "Revenue uses contained saleable CaCO3 and REO; storage applies to eligible feed-derived solid carbon; GCC and REO reporting credits are separate.",
         "Product grade, market substitution, upgrading and permanence assumptions materially change MSP and net GWP.", "Agree evidence thresholds and sensitivity ranges for treatment-only, saleability, displacement and carbon storage."),
        ("High", "Independent literature verification", "H3 temperature and host surplus", "Wang et al. (2025) PSEP 199, 107306; ATT_S3_DESIGN_BASIS.md", "800→40 °C interpreted from Table 1/Fig. 10/text over inconsistent Table 4. H1/H3 scaled to an ideal host and treated as additive.",
         "Utilized heat and displaced direct and upstream fuel emissions depend on available source temperatures and host-side competing duties.", "Confirm paper interpretation, plant source simultaneity and actual surplus, host throughput and units, and effective approaches with measured data."),
        ("High", "Independent literature verification", "Caustic, acid, grid and fuel emissions factors", "data/lca.yaml emission_factors; 261005 historical reference", "S1–S3 use factors per consumption, with WHR removing combustion and upstream natural gas and adding auxiliary electricity.",
         "Geography, selected product form, allocation and vintage influence baseline and WHR contrasts.", "Verify originating LCIs, update site-specific power/fuel/reagent data, and keep direct and upstream burdens separate."),
        ("High", "Internal engineering and modeling", "Waste-lime transport, assay, supply and handling", "EIGA Doc 143/25; data/att.yaml downstream.waste_lime", "Model uses 40% moisture and 92% Ca(OH)2 on dry waste-lime solids; same paste basis in C1 and SCRUB, with zero price and upstream burden.",
         "Wet lime use, excess solids, cake quality, logistics and both cost and GWP depend on actual plant scale and cut-off choice.", "Get supply agreement, wet and dry assays, carriage and handling estimates, trace contaminants and actual carbonation."),
        ("High", "Internal engineering and modeling", "Feed moisture and measured drying duty", "261023 energy B5/B12, Wiatrowski et al. and data/att.yaml dryer", "76.3% inlet drives D0 to 50% before mixing with caustic; steam duty is an ideal heat balance with simulated utility recovery.",
         "Water evaporation dominates consumptive heat, fuel and displaced WHR. The experimental 75% design moisture stream is unidentified.", "Confirm feed variability, dryer and waste heat interface performance and compare against site-specific evaporation and exhaust measurements."),
        ("High", "BioSTEAM verification", "Native vessel, dryer, filter and gas-treatment correlations", "units/_att.py auxiliaries; system.py native unit configuration", "Native correlations, installed module factors and ThermoSTEAM properties are used with project overrides. U2 vessel is a placeholder and U3D native equipment analog is ethanol/water.",
         "Capital, utilities and conditioning gaps can shift MSP even with exact material reconciliation.", "Check version, capacity bounds, materials, default factors, exchanger accounting and vendor estimates at design conditions."),
        ("Medium", "BioSTEAM verification", "HXN, VLE and cash-flow internals", "system.py HXNetwork; U3C and ATTTEA; analyses/ree_tea_cases.py", "HXN dispatch and flash partition use native methods. DCF includes selected financing, startup, MACRS7 details and tax/carry-forward conventions.",
         "Dependency version changes can shift HXN allocations or MSP independently of feeds. Prior report runtime values are not current pins.", "Review formula checks and version metadata after dependency updates; verify HXN closure and DCF annual ledger independently."),
        ("High", "Advisor", "Financing treatment in the DCF taxable base", "Installed BioSTEAM _tea.py: TEA.get_cashflow_table and taxable_and_nontaxable_cashflows", "Taxable cash flow subtracts full loan payment, including both principal and interest. The workbook reproduces the library convention.",
         "Tax timing and discounted MSP depend on the selected financing convention.", "Confirm whether the current library convention is suitable for publication. Document separately any decision to test an alternative tax treatment."),
        ("Medium", "Internal engineering and modeling", "Older report annotation for CO2 and PSA", "analyses/inventory.py _component_basis and get_att_gas_accounting vs units/_att.py close_att_u2_balance", "Current U2 passes the specified CO2 unchanged and puts residual carbon in pseudo-components; SCRUB changes downstream CO2. PSA is off in all six cases.",
         "Older descriptive labels can imply added CO2 at U2 or PSA tail gases with no corresponding flow.", "Update historical narrative and labels in a separate reporting maintenance task after checking impacted outputs."),
        ("Medium", "Internal engineering and modeling", "H2 purity, delivery specification and lifetime", "data/att.yaml gas_treatment; system.py U3", "Product gas is dried and compressed after SCRUB. Contained H2 is the economic and GWP functional unit.",
         "Gas purity/Cu or contaminant compatibility may change marketability and require purification or new conditioning duty.", "Validate actual gas blend, impurities, pressure, suitable end use and compression specifications before sale assumptions."),
    ]
    book.table("Issues and Follow-up", ("Priority", "Owner", "Parameter", "Source", "Current Implementation", "Why It Matters", "Action"), issues,
               note="Open items grouped by evidence owner and prioritized by impact on material closure, cost or GWP. Formula reconciliation establishes arithmetic agreement with the stated model.")


def _write_classifications(book):
    rows = (
        ("A1", "UCLA experimental data", "Measured or reported values and actual run conditions. Secondary evidence is identified in the source note."),
        ("A2", "UCLA experimental design / proposed condition", "Specified design conditions without demonstrated experimental verification."),
        ("A3", "UCLA-confirmed modeling assumption", "Explicit documented UCLA review and agreement with the modeling decision."),
        ("A4", "UCLA-suggested, pending confirmation", "Documented suggestion with implementation validation pending."),
        ("A5", "Literature-based assumption", "Published or otherwise identifiable reference for the adopted parameter."),
        ("A6", "Independent engineering assumption", "Industrial project choice. Source notes indicate analogical support or evidence gaps."),
        ("A7", "BioSTEAM / ThermoSTEAM internal", "Inherited library methods, correlations or defaults."),
        ("A8", "Model-calculated result", "Model output or derived intermediate."),
        ("A9", "Unknown or insufficiently documented", "Authority or original supporting evidence unavailable."),
        ("B1", "Consistent with original design", "Current input agrees on an aligned basis within the stated tolerance."),
        ("B2", "Modified from original design", "Different current input or deliberate omission compared with the original condition."),
        ("B3", "Original input retained, output different", "The adopted input is unchanged while a modeled or projected output differs."),
        ("B4", "New industrial-scale assumption", "Industrial parameter has no laboratory-scale counterpart for the same operating function."),
        ("B5", "Derived parameter", "Intermediate or output follows from other inputs or simulation."),
        ("B6", "Not directly comparable", "The quantities, bases, physical definitions or boundaries differ."),
        ("B7", "Original value unavailable", "The historical comparison parameter is unidentified or unsupported by an available record."),
        ("C1", "Directly adopted experimental result", "The assay value or explicitly identified design reference is directly adopted on the original basis."),
        ("C2", "Experimental parameter retained, derived output changed", "Another assumption or normalization step changes the output."),
        ("C3", "Experimental parameter directly modified", "A current model input replaces or changes the original parameter."),
        ("C4", "Additional industrial process transformation", "Drying, reactions, separation or other downstream process steps change the quantity."),
        ("C5", "Independently assumed or calculated", "The model quantity has no direct experimental counterpart."),
        ("C6", "Unexplained model–experiment difference", "Comparable discrepancy remains after checking upstream inputs and transformations."),
    )
    book.table("Classification Guide", ("Code", "Classification", "Meaning"), rows,
               note="A describes provenance, B describes relationship to the original design and C attributes changes. A3 and A4 require primary documentary evidence. C6 applies only where a comparable discrepancy remains unexplained.")


def write_evidence(book, data):
    """Add source cells, gas checks, the experimental comparison and provenance."""
    cfg = _read_config("att.yaml")["att"]
    stocks = _read_config("feedstock.yaml")["feedstock_type"]
    pressed = stocks[cfg["feed_preparation"]["presscake_feedstock_type"]]
    case = cfg["reactor"]["cases"][cfg["reactor"]["baseline_case"]]
    cells, links, original = _source_261023(book, cfg)
    gas_index = _gas_sheets(book, data, pressed, case, cells, links)
    comparisons = _experimental_comparisons(data, cfg, stocks, case, cells, links, gas_index)
    _write_experimental(book, comparisons)
    _master_register(book, data, cfg, comparisons)
    _write_sources(book, data, original)
    _write_issues(book)
    _write_classifications(book)
