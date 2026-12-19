"""Compare ATT experimental-parameter runs using simulated streams and case ledgers."""

from chemicals.elements import periodic_table

from biorefineries.ATT.analyses import avoided_emissions, inventory
from biorefineries.ATT.units._att import _SARGASSUM_ASH_IDS
from biorefineries.ATT.utils import load_assumptions

_GAS_IDS = {"H2": "H2", "CH4": "Methane", "CO2": "CarbonDioxide", "CO": "CO"}
_ASSAY_ORIGIN = {
    "C": "Organic ratios and CHO formulas, including NLR-fitted OtherSolids",
    "H": "Organic ratios, structural carbohydrate formulas and OtherSolids",
    "N": "Protein formula and NLR-fitted nitrogen in OtherSolids",
    "S": "Protein is the only feed source. The fucoidan proxy omits sulfate substitution",
    "O": "Organic ratios and formulas for carbohydrates, mannitol, protein and OtherSolids",
    "Na": "Retained ash split and NaCl proxy. Raw-to-presscake salt retention is unknown",
    "K": "Retained ash split and KCl proxy. Raw-to-presscake salt retention is unknown",
    "Ca": "Native CaO equivalent bounded by the raw assay and available insoluble ash",
    "Mg": "Native magnesium is unrepresented in atomless Ash",
}


def process_snapshot(system):
    """Capture the property and design data needed in addition to the report ledgers."""
    feed = inventory._streams(system)["att_sargassum_feed"]
    return dict(
        chemistry=[dict(id=c.ID, formula=c.formula or "", mw=c.MW, atoms=dict(c.atoms))
                   for c in feed.chemicals],
        water=inventory.get_att_water_balance(system),
        sodium_calcium=inventory.get_att_sodium_calcium_ledger(system),
        equipment=inventory.get_att_equipment_inventory(system),
        equipment_design=[dict(unit=u.ID, item=key, value=value, unit_of_measure=u._units.get(key, ""))
                          for u in system.units for key, value in u.design_results.items()
                          if isinstance(value, (int, float))],
    )


def _stream(rows, name):
    return {r["component"]: r["kg_per_h"] for r in rows if r["stream"] == name}


def _element_mass(components, chemistry, element):
    return sum(mass / chemistry[ID]["mw"] * chemistry[ID]["atoms"].get(element, 0.0)
               for ID, mass in components.items()) * periodic_table[element].MW


def _feed(data):
    base = data["details"]["True"]["base"]
    feed = _stream(base["external"], "att_sargassum_feed")
    dry = feed.pop("TOTAL") - feed.pop("Water")
    chemistry = {row["id"]: row for row in base["audit"]["chemistry"]}
    ash = {ID: mass for ID, mass in feed.items() if ID in _SARGASSUM_ASH_IDS}
    organic = {ID: mass for ID, mass in feed.items() if ID not in ash}
    return dry, organic, ash, chemistry


def _assay_rows(old, new, elements, measured, organic):
    original_dry, original_organic, original_ash, original_chemistry = old
    updated_dry, updated_organic, updated_ash, updated_chemistry = new
    original_comp = original_organic if organic else original_ash
    updated_comp = updated_organic if organic else updated_ash
    original_daf = sum(original_organic.values())
    updated_daf = sum(updated_organic.values())
    rows = []
    for element in elements:
        prev_mass = _element_mass(original_comp, original_chemistry, element)
        new_mass = _element_mass(updated_comp, updated_chemistry, element)
        for basis, prev_denominator, new_denominator in (
            (("DAF", original_daf, updated_daf), ("total dry", original_dry, updated_dry))
            if organic else (("total dry", original_dry, updated_dry),)
        ):
            previous = 100 * prev_mass / prev_denominator
            updated = 100 * new_mass / new_denominator
            target = measured.get(element)
            if target is not None and organic and basis == "total dry":
                target *= updated_daf / updated_dry
            difference = updated - target if target is not None else None
            original_difference = previous - target if target is not None else None
            target_flow = target / 100 * new_denominator if target is not None else None
            rows.append(dict(
                element=element, basis=basis, original_modeled_wt_pct=previous,
                updated_modeled_wt_pct=updated, measured_wt_pct=target,
                measurement_basis=("DAF Sargassum" if basis == "DAF" else
                                   "DAF assay converted at the updated DAF fraction" if organic else
                                   "Raw Sargassum, total dry"),
                modeled_minus_measured_pp=difference,
                absolute_difference_pp=abs(difference) if difference is not None else None,
                relative_difference_pct=100 * difference / target if target else None,
                original_absolute_difference_pp=abs(original_difference) if target is not None else None,
                original_relative_difference_pct=100 * original_difference / target if target else None,
                original_modeled_kgph=prev_mass, updated_modeled_kgph=new_mass,
                target_kgph_at_updated_basis=target_flow,
                target_minus_model_kgph=target_flow - new_mass if target_flow is not None else None,
                origin_of_discrepancy=_ASSAY_ORIGIN[element],
                representation=(', '.join(ID for ID in updated_comp
                                          if updated_chemistry[ID]["atoms"].get(element))
                                or "Unresolved in lumped ash"),
            ))
    return rows


def _salt_equivalents(inorganic, feed):
    """Express raw ICP differences using the existing proxy molecular weights."""
    _, _, ash, chemistry = feed
    result = []
    for element, ID in (("Na", "NaCl"), ("K", "KCl")):
        row = next(r for r in inorganic if r["element"] == element)
        target = row["target_kgph_at_updated_basis"]
        if target is None:
            continue
        current = ash[ID]
        equivalent = target / _element_mass({ID: 1}, chemistry, element)
        result.append(dict(element=element, existing_model_proxy=ID,
                           current_presscake_input_kgph=current,
                           raw_assay_proxy_equivalent_kgph=equivalent,
                           conditional_ash_redistribution_kgph=equivalent - current,
                           basis="Raw dry ICP normalized to ATT dry throughput using the existing proxy. Pressing retention and chloride are unresolved."))
    return result


def _beach_assay_screen(data, organic_assay, chemistry):
    """Compare the elemental inputs to the existing Boyle calculation at fixed DAF."""
    rows = [r for r in organic_assay if r["basis"] == "DAF"]
    if any(r["target_kgph_at_updated_basis"] is None for r in rows):
        return []
    ref = next(r for r in data["avoided_emissions"]["rows"] if
               (r["scenario"], r["ree_enabled"], r["credit_case"], r["reference_case"], r["basis"]) ==
               ("S1", True, "main", True, "per_kg_h2"))
    h2 = data["details"]["True"]["base"]["products"]["h2_component_kgph"]
    measured_atoms = {r["element"]: r["target_kgph_at_updated_basis"] / periodic_table[r["element"]].MW
                      for r in rows}
    ch4 = (avoided_emissions.boyle_coefficients(measured_atoms)["CH4"] * chemistry["Methane"]["mw"]
           * ref["anaerobic_fraction"] * ref["anaerobic_biodegradability"] * ref["methane_realization"])
    basis = "Existing Boyle model at fixed updated DAF mass and pathway assumptions. Conditional input sensitivity only. Sulfur species and measured decomposition are unresolved."
    return [
        dict(quantity="Atmospheric CH4, kg/h", basis=basis,
             **_changes(ref["atmospheric_ch4_kg"] * h2, ch4)),
        dict(quantity="Potential decomposition credit, kg CO2e/h", basis=basis,
             **_changes(ref["methane_climate_impact_kgCO2e"] * h2, ch4 * ref["ch4_gwp100"])),
    ]


def _changes(original, updated):
    return dict(original=original, updated=updated, change=updated - original,
                change_pct=100 * (updated - original) / abs(original) if original else None)


def _ree_parameter(data, name):
    parameter = f"att.downstream.ree_recovery.{name}"
    return next(r["value"] for r in data["assumptions"] if r["parameter"] == parameter)


def _physical_metrics(data, enabled):
    base = data["details"][str(enabled)]["base"]
    products = base["products"]
    boundary = base["external"]
    internal = base["unit_streams"]
    feed = _stream(boundary, "att_sargassum_feed")
    gas = _stream(internal, "att_gas")
    char = _stream(boundary, "att_char")
    coke = _stream(internal, "att_residue_to_D1")
    salt_cake = _stream(boundary, "salt_cake")
    chemistry = {r["id"]: r for r in base["audit"]["chemistry"]}
    organic = {ID: mass for ID, mass in feed.items()
               if ID not in (*_SARGASSUM_ASH_IDS, "TOTAL", "Water")}
    reo = float(products["reo_component_kgph"])
    feed_reo = feed.get("REO", 0.0)
    # Read the oxide conversion from each run so this view also works for
    # a reference taken before this update.
    factor = _ree_parameter(data, "REO_per_TREE")
    result = {
        "Wet presscake": feed["TOTAL"],
        "Dry presscake": feed["TOTAL"] - feed["Water"],
        "Inorganic feed (incl. REO)": sum(feed.get(ID, 0.0) for ID in _SARGASSUM_ASH_IDS),
        "Insoluble native mineral proxy": feed.get("Ash", 0.0) + feed.get("CaO", 0.0),
        "Organic carbon in feed": _element_mass(organic, chemistry, "C"),
        "H2 at U2 outlet": gas["H2"],
        "CH4 at U2 outlet": gas[_GAS_IDS["CH4"]],
        "CO2 at U2 outlet": gas[_GAS_IDS["CO2"]],
        "Water at U2 outlet": gas["Water"],
        "H2 component in product": products["h2_component_kgph"],
        "Total H2-rich product gas": products["h2_product_gas_kgph"],
        "Incoming TREE explicitly represented": feed_reo / factor,
        "Recovered TREE": reo / factor,
        "Residual TREE explicitly represented": char.get("REO", 0.0) / factor,
        "Contained REO in product": reo,
        "Total REO-containing product": products["reo_stream_kgph"],
        "CaCO3 component in cakes": products["caco3_component_kgph"],
        "Insoluble solids entering D1": sum(coke.get(ID, 0.0) for ID in
                                            ("Ash", "CaO", "REO", "Char", "CharN", "CharS")),
        "Organic char component": char["Char"],
        "Dry char cake": char["TOTAL"] - char["Water"],
        "Wet char cake": char["TOTAL"],
        "Native NaCl input": feed["NaCl"],
        "Native KCl input": feed["KCl"],
        "Native sodium in feed": _element_mass({"NaCl": feed["NaCl"]}, chemistry, "Na"),
        "Native potassium in feed": _element_mass({"KCl": feed["KCl"]}, chemistry, "K"),
        "Total salt cake": salt_cake["TOTAL"],
        "NaCl in salt cake": salt_cake.get("NaCl", 0.0),
        "KCl in salt cake": salt_cake.get("KCl", 0.0),
        "NaOH in reactor recycle": _stream(internal, "naoh_recycle")["NaOH"],
        "Fresh NaOH to reactor": products["fresh_naoh_kgph"],
        "Fresh NaOH to leach": _stream(boundary, "leachate_naoh").get("NaOH", 0.0),
        "Na2CO3 at U2 outlet": _stream(internal, "att_residue")["Na2CO3"],
        "Ca(OH)2 supplied": sum(r["pure_CaOH2_kgph"] for r in base["lime_inventory"]),
        "Fresh HCl solute": _stream(boundary, "fresh_hcl").get("HCl", 0.0),
        "Fresh oxalic acid": _stream(boundary, "fresh_oxalic_acid").get("OxalicAcid", 0.0),
        "RO1 vent CO2 (physical inventory)": _stream(boundary, "roaster_exhaust").get("CarbonDioxide", 0.0),
        "Unresolved residue": _stream(boundary, "att_residue_untracked")["TOTAL"],
    }
    result["Na2CO3 formed at U2"] = result["Na2CO3 at U2 outlet"] - _stream(
        internal, "att_feed").get("Na2CO3", 0.0)
    for row in base["audit"]["water"]:
        result[f'Water {row["group"]} / {row["item"]}'] = row["kg_per_kg_dry"] * result["Dry presscake"]
    for row in data["carbon"]:
        if row["ree_enabled"] == enabled and row["direction"] == "output":
            result[f'Carbon out / {row["stream"]}'] = row["kg_C_per_h_at_sim_basis"]
    return result


def _scenario_metrics(data, row):
    scenario, enabled = row["scenario"], row["ree_enabled"]
    costs = next(r for r in data["ree_tea"]["cases"]
                 if (r["scenario"], r["ree_enabled"]) == (scenario, enabled))
    detail = data["details"][str(enabled)]
    main = [r for r in data["avoided_emissions"]["rows"] if
            (r["scenario"], r["ree_enabled"], r["credit_case"], r["reference_case"])
            == (scenario, enabled, "main", True)]
    main_h2 = next(r for r in main if r["basis"] == "per_kg_h2")
    annual_h2 = costs["h2_kg_per_year"]
    metrics = {
        "Annual H2 component (kg/year)": annual_h2,
        "Gross annual emissions (kg CO2e/year)": row["gross_gwp_kg_co2e"] * annual_h2,
        "Storage credit (kg CO2e/year)": -row["credit_gwp_kg_co2e"] * annual_h2,
        "GCC displacement (kg CO2e/year)": main_h2["avoided_gcc_production_emissions"] * annual_h2,
        "REO displacement (kg CO2e/year)": main_h2["avoided_reo_production_emissions"] * annual_h2,
        "Net excluding beach (kg CO2e/year)": main_h2["main_CI"] * annual_h2,
        "Net including beach (kg CO2e/year)": main_h2["potential_CI"] * annual_h2,
        "Beach decomposition (kg CO2e/year)": main_h2["methane_climate_impact_kgCO2e"] * annual_h2,
        "DCF H2 MSP (USD/kg H2)": row["hydrogen_msp_usd_per_kg"],
        "FCI (USD)": row["fci_usd"],
        "S1 shared purchased heat before WHR (kW)": detail["industrial"]["heating_before_kW"],
        "External WHR (kW)": {"S1": 0.0, "S2": detail["marine_whr"]["utilized_kW"],
                              "S3": detail["industrial"]["used_average_kW"]}[scenario],
    }
    metrics["Purchased heat after WHR (kW)"] = (
        metrics["S1 shared purchased heat before WHR (kW)"] - metrics["External WHR (kW)"])
    hours = costs["operating_hours"]
    base = detail["base"]
    for name in ("Chemical supply", "Onsite fuel combustion", "Purchased electricity",
                 "Natural gas supply chain", "Waste management", "Water supply"):
        metrics[f"Shared process {name} (kg CO2e/year)"] = sum(
            r["kgCO2e_per_kg_H2"] for r in base["gwp"] if r["stage"] == name) * annual_h2
    whr_gwp = {"S1": 0.0, "S2": detail["marine"]["GWP_WHR_change_kgCO2e_per_kg_H2"],
               "S3": detail["industrial"]["GWP_change_kg_per_kg_H2"]}[scenario]
    metrics["External WHR net emissions adjustment (kg CO2e/year)"] = whr_gwp * annual_h2
    for utility in base["utilities"]:
        item, unit = utility["item"], utility["unit"]
        # Older saved snapshots use the U2 label for the same aggregate duty.
        item = item.replace("U2 natural gas:", "Direct-fired natural gas:", 1)
        if item in ("Direct-fired natural gas: process heat", "Cooling water: heat removed"):
            metrics[f"{item} ({unit})"] = utility["per_kg_dry"]
        elif item in ("Direct-fired natural gas: fuel input (LHV)", "LP steam: mass", "Cooling water: circulation"):
            annual_unit = unit.split("/")[0]
            metrics[f"Shared process {item} ({annual_unit}/year)"] = (
                utility["per_kg_dry"] * row["dry_feed_kgph"] * hours)
        elif item == "Electricity: total":
            auxiliary_kW = {"S1": 0.0, "S2": detail["marine_whr"]["pump_kW"],
                            "S3": detail["industrial"]["auxiliary_average_kW"]}[scenario]
            metrics["Total electricity (kWh/year)"] = (
                utility["per_kg_dry"] * row["dry_feed_kgph"] + auxiliary_kW) * hours
    metrics["Internal HXN heating utility reduced (kW)"] = -sum(
        r["utility_duty_MJ_per_kg_dry"] for r in base["unit_energy"]
        if r["unit"] == "HXN" and r["agent"] in ("natural_gas", "low_pressure_steam",
                                                "medium_pressure_steam", "high_pressure_steam")
    ) * row["dry_feed_kgph"] / 3.6
    for key in ("materials", "utilities", "waste", "fixed", "gross_opex", "net_opex",
                "caco3_revenue", "reo_revenue", "coproduct_revenue", "net_treatment_cost"):
        metrics[f"{key} (USD/year)"] = costs[f"{key}_usd_per_year"]
    for r in main:
        unit = dict(per_kg_h2="kg H2", per_tonne_wet_presscake="t wet presscake",
                    per_tonne_dry="t dry Sargassum")[r["basis"]]
        metrics[f"Net excluding beach (kg CO2e/{unit})"] = r["main_CI"]
        metrics[f"Net including beach (kg CO2e/{unit})"] = r["potential_CI"]
        metrics[f"Beach decomposition (kg CO2e/{unit})"] = r["methane_climate_impact_kgCO2e"]
    return metrics


def compare(baseline, updated):
    """Build the report tables from the frozen and updated simulations."""
    cfg = load_assumptions("att.yaml")["att"]
    old, new = _feed(baseline), _feed(updated)
    prep = cfg["feed_preparation"]
    organic = _assay_rows(old, new, ("C", "H", "N", "S", "O"),
                          prep.get("organic_element_assay_wt_pct_daf", {}), organic=True)
    inorganic = _assay_rows(old, new, ("Ca", "K", "Na", "Mg"),
                            prep.get("raw_ash_cation_assay_wt_pct_dry", {}), organic=False)
    dry_old, dry_new = old[0], new[0]
    case = updated["details"]["True"]["base"]
    gas_old = _stream(baseline["details"]["True"]["base"]["unit_streams"], "att_gas")
    gas_new = _stream(case["unit_streams"], "att_gas")
    chemistry = new[3]
    gases = []
    old_wet = _stream(baseline["details"]["True"]["base"]["external"], "att_sargassum_feed")["TOTAL"]
    wet_mass = _stream(case["external"], "att_sargassum_feed")["TOTAL"]
    for label, ID in _GAS_IDS.items():
        for dataset, mass, dry, wet, organics in (("Original", gas_old, dry_old, old_wet, old[1]),
                                                  ("Updated", gas_new, dry_new, wet_mass, new[1])):
            kgph = mass.get(ID, 0.0)
            mol_per_h = 1e3 * kgph / chemistry[ID]["mw"]
            gases.append(dict(gas=label, simulation=dataset, kgph=kgph,
                              mmol_per_g_DAF=mol_per_h / sum(organics.values()),
                              mmol_per_g_dry=mol_per_h / dry,
                              g_per_g_dry=kgph / dry,
                              kg_per_1000_kg_wet=kgph * 1000 / wet))
    parameters = [
        ("Total ash", sum(old[2].values()) / dry_old, sum(new[2].values()) / dry_new,
         "kg/kg total dry presscake", "Revised experimental brief", "data/att.yaml, system.py, U2"),
        ("DAF", sum(old[1].values()) / dry_old, sum(new[1].values()) / dry_new,
         "kg/kg total dry presscake", "Organic mass remaining within the dry feed", "system.py, U2"),
        ("Incoming TREE concentration", _ree_parameter(baseline, "seaweed_TREE_ppm"),
         _ree_parameter(updated, "seaweed_TREE_ppm"),
         "mg TREE/kg total dry presscake", "Revised experimental brief", "data/att.yaml, system.py"),
        ("Effective TREE recovery (REE On)",
         baseline["details"]["True"]["base"]["products"]["reo_component_kgph"] / old[2]["REO"],
         case["products"]["reo_component_kgph"] / new[2]["REO"],
         "kg TREE/kg incoming TREE", "Calibrated to the UCLA calcine yield and grade (att.yaml overall_recovery)", "LC2, RO1, TEA, avoided REO credit"),
        ("REO/TREE", _ree_parameter(baseline, "REO_per_TREE"), _ree_parameter(updated, "REO_per_TREE"),
         "kg oxide equivalent/kg TREE", "Existing oxide-equivalent factor", "data/att.yaml, system.py, LC2"),
    ]
    for ID in ("H2", "CH4", "CO2", "CO"):
        original, revised = [r for r in gases if r["gas"] == ID]
        source = "Existing configured CO yield" if ID == "CO" else "Revised experimental table, confirms the existing DAF value"
        parameters.append((f"{ID} gas yield", original["mmol_per_g_DAF"], revised["mmol_per_g_DAF"],
                           "mmol/g DAF", source,
                           "data/att.yaml, U2, gas treatment, TEA and LCA"))
    physical = []
    for enabled in (True, False):
        prev, now = (_physical_metrics(data, enabled) for data in (baseline, updated))
        for metric in dict.fromkeys((*prev, *now)):
            physical.append(dict(ree_enabled=enabled, quantity=metric, unit="kg/h",
                                 **_changes(prev.get(metric, 0.0), now.get(metric, 0.0))))
        old_product = baseline["details"][str(enabled)]["base"]["products"]
        new_product = updated["details"][str(enabled)]["base"]["products"]
        if enabled:
            physical.append(dict(ree_enabled=True, quantity="REO product grade", unit="wt%",
                                 **_changes(*(100 * p["reo_component_kgph"] / p["reo_stream_kgph"]
                                              for p in (old_product, new_product)))))
    cases = []
    for row in updated["functional"]:
        if row["basis"] != "per_kg_h2":
            continue
        previous = next(r for r in baseline["functional"] if
                        (r["scenario"], r["ree_enabled"], r["basis"]) ==
                        (row["scenario"], row["ree_enabled"], row["basis"]))
        old_case, new_case = _scenario_metrics(baseline, previous), _scenario_metrics(updated, row)
        for key in old_case:
            cases.append(dict(scenario=row["scenario"], ree_enabled=row["ree_enabled"], quantity=key,
                              **_changes(old_case[key], new_case[key])))
        label = "Annual H2 component (kg/year)"
        ratio = old_case[label] / new_case[label]
        for key in ("DCF H2 MSP (USD/kg H2)", "Net excluding beach (kg CO2e/kg H2)",
                    "Net including beach (kg CO2e/kg H2)"):
            cases.append(dict(scenario=row["scenario"], ree_enabled=row["ree_enabled"],
                              quantity=f"{key}, denominator effect at original numerator",
                              **_changes(old_case[key], old_case[key] * ratio)))
    formula_rows = [dict(component=ID, formula=chemistry[ID]["formula"],
                         wt_pct_DAF=100 * mass / sum(new[1].values()),
                         sulfur_wt_pct_of_component=100 * _element_mass({ID: 1}, chemistry, "S"))
                    for ID, mass in new[1].items()]
    physical_values = _physical_metrics(updated, True)
    benchmark = dict(
        dry_presscake=dry_new, water=wet_mass - dry_new, DAF=sum(new[1].values()),
        total_ash=sum(new[2].values()),
        **{item: physical_values[item] for item in (
            "H2 at U2 outlet", "CH4 at U2 outlet", "CO2 at U2 outlet",
            "Incoming TREE explicitly represented", "Recovered TREE",
            "Residual TREE explicitly represented", "Contained REO in product", "Total REO-containing product",
        )},
    )
    design, water, sodium_calcium = [], [], []
    for enabled in (True, False):
        audit = updated["details"][str(enabled)]["base"]["audit"]
        design.extend(dict(ree_enabled=enabled, **r) for r in audit["equipment_design"])
        water.extend(dict(ree_enabled=enabled, **r) for r in audit["water"])
        sodium_calcium.extend(dict(ree_enabled=enabled, **r) for r in audit["sodium_calcium"])
    return dict(
        experimental_parameter_changes=[dict(zip(
            ("parameter", "original", "updated", "basis", "source", "affected_calculations"), p))
            for p in parameters],
        organic_element_comparison=organic,
        organic_component_formulas=formula_rows,
        ash_cation_comparison=inorganic,
        raw_icp_salt_equivalents=_salt_equivalents(inorganic, new),
        beach_elemental_assay_screen=_beach_assay_screen(updated, organic, chemistry),
        reactor_gas_yields=gases,
        experimental_material_changes=physical,
        experimental_scenario_changes=cases,
        experimental_presscake_benchmark=[dict(quantity=key, kg_per_1000_kg_wet=value / wet_mass * 1000)
                                          for key, value in benchmark.items()],
        equipment_design_capacities=design,
        experimental_water_balance=water,
        experimental_sodium_calcium_ledger=sodium_calcium,
    )
