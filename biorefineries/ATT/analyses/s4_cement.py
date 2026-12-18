"""Run the six active ATT cases and export three tables.

Run with python -m biorefineries.ATT.analyses.s4_cement. Use
--compare-residue-use for the S4 on-site and off-site comparison.
"""

import argparse
import csv

import biosteam as bst

from biorefineries.ATT.analyses import avoided_emissions, industrial_whr, inventory, lca, paths, scenarios, tea
from biorefineries.ATT.analyses.s3_industrial import run as run_carbide
from biorefineries.ATT.system import create_att_cement_system
from biorefineries.ATT.units._cement import CEMENT, active_lime_supply_kgph


# The S4 flowsheet produces one mixed mineral output from each carbonation route.
_CAKES = {"C1": "caco3_cake", "SCRUB": "scrubber_cake", "RO1C": "roaster_capture_residue"}
_LIME = {"C1": "lime", "SCRUB": "scrubber_lime", "RO1C": "roaster_capture_lime"}


def allocate_cement_heat(system):
    """Allocate sensible exhaust heat to temperature-compatible leftover steam duties."""
    cfg = CEMENT["heat"]
    capacity_rate = cfg["exhaust_kg_per_h"] * cfg["exhaust_cp_kJ_per_kg_K"] / 3600.0
    hi, lo = cfg["exhaust_inlet_C"], cfg["exhaust_minimum_outlet_C"]
    gross = capacity_rate * (hi - lo)
    delivery = cfg["delivery_fraction"]
    overlap = cfg["operating_overlap"]
    source = dict(source="Clinker cooler exhaust", T_in_C=hi, T_out_C=lo, available_kW=gross * delivery)

    def purchased_steam(unit):
        return (hu for hu in unit.heat_utilities
                if hu.agent is not None and hu.agent.ID == "low_pressure_steam" and hu.duty > 0.0)

    def sink(unit_ID, hu, target_K):
        return dict(unit=unit_ID, eligible=True, purchased_kW=hu.unit_duty / 3600.0,
                    utility_kW=hu.duty / 3600.0, utility_usd_ph=hu.cost, T_out_C=target_K - 273.15)

    hxn = next(f for f in system.facilities if isinstance(f, bst.HeatExchangerNetwork))
    sinks, matched = [], set()
    for life in hxn.stream_life_cycles:
        original = hxn.original_heat_exchangers[life.index]
        if not any(purchased_steam(original)):
            continue
        owner = original.owner.ID
        matched.add(owner)
        for stage in life.life_cycle:
            hx = stage.unit
            if isinstance(hx, bst.HXutility):
                sinks.extend(sink(owner, hu, hx.outs[0].T) for hu in purchased_steam(hx))
    for unit in system.units:
        if unit is hxn or unit.ID in matched:
            continue
        for hu in purchased_steam(unit):
            # The positive utility outside HXN belongs to an auxiliary HXutility or a native heater.
            hx = hu.unit
            sinks.append(sink(unit.ID, hu, hx.outs[0].T if isinstance(hx, bst.HXutility)
                              else max(out.T for out in unit.outs)))

    utility_steam = industrial_whr.steam_duty_kW(system.heat_utilities)
    industrial_whr.check_steam_inventory(
        [dict(utility="low_pressure_steam", purchased_kW=s["utility_kW"]) for s in sinks], utility_steam)
    matches = industrial_whr.allocate([source], sinks, approach_C=cfg["approach_K"], effectiveness=1.0)
    left = cfg["maximum_process_kW"]
    allocations = []
    for row in matches["allocations"]:
        delivered = min(left, row["used_kW"])
        left -= delivered
        if delivered <= 0.0:
            break
        target = sinks[row["sink_index"]]
        fraction = delivered / target["purchased_kW"]
        allocations.append(dict(unit=row["unit"], sink_index=row["sink_index"],
                                interval_bottom_C=row["interval_bottom_C"], used_kW=delivered * overlap,
                                displaced_steam_kW=target["utility_kW"] * fraction * overlap,
                                saved_usd_ph=target["utility_usd_ph"] * fraction * overlap))
    used_kW = sum(a["used_kW"] for a in allocations)
    displaced = sum(a["displaced_steam_kW"] for a in allocations)
    fired = sum(hu.duty for hu in system.heat_utilities
                if hu.agent.ID == "natural_gas" and hu.duty > 0.0) / 3600.0
    extracted = used_kW / delivery
    return dict(sinks=sinks, allocations=allocations, gross_kW=gross, used_kW=used_kW,
                extracted_kW=extracted, lost_kW=extracted - used_kW, unused_gross_kW=gross - extracted,
                exhaust_outlet_C=hi - extracted / (capacity_rate * overlap),
                baseline_steam_kW=utility_steam, remaining_steam_kW=utility_steam - displaced,
                fired_kW=fired, displaced_steam_kW=displaced,
                saved_usd_ph=sum(a["saved_usd_ph"] for a in allocations),
                auxiliary_kW=used_kW * cfg["auxiliary_kW_per_kW"],
                installed_usd=used_kW / overlap * cfg["installed_usd_per_kW"])


def evaluate_cement(system, *, on_site_residue_use=False):
    """Apply the existing DCF and GWP methods to the simulated S4 boundary."""
    heat = allocate_cement_heat(system)
    hours = system.operating_hours
    streams = inventory._streams(system)
    water = [s for s in system.feeds if s.ID.startswith("slaking_water_")]
    for stream in water:
        stream.price = tea._prices()["process_water"]
    mineral_cakes = [streams[ID] for ID in _CAKES.values() if ID in streams]
    mineral_tpy = sum(s.F_mass for s in mineral_cakes) * hours / 1e3
    use = CEMENT["beneficial_use"]
    distance_km = 0.0 if on_site_residue_use else use["haul_distance_km_one_way"]
    annual_transport = mineral_tpy * _transport_usd_per_wet_t(distance_km)
    annual_handling = mineral_tpy * use["handling_usd_per_wet_t"]
    # No separation in these three routes produces a commercial GCC stream.
    evaluated = tea.evaluate_att_tea(
        system, price_overrides={"CaOH2": 0.0}, caco3_sales=None, operating_hours=hours,
        product_prices={s.ID: 0.0 for s in mineral_cakes},
        extra_capital=[("Cement indirect heat recovery and delivery", heat["installed_usd"],
                        "S3 installed screening allowance; cement.yaml")],
        extra_voc=[("Cement heat recovery: avoided LP steam", -heat["saved_usd_ph"] * hours),
                   ("Cement heat recovery: auxiliary electricity", heat["auxiliary_kW"] * bst.PowerUtility.price * hours),
                   ("Mixed mineral residue haul", annual_transport),
                   ("Mixed mineral residue handling", annual_handling)])

    applied = lca.apply_att_gwp(system, overrides=scenarios.lca_overrides(), caco3_treatment="none",
                                beneficial_use_streams=tuple(s.ID for s in mineral_cakes))
    factors = applied["factors"]
    key = lca.KEY
    system.define_process_impact(key, "Cement mineral residue transport", "t km",
                                 lambda: mineral_tpy * distance_km,
                                 use["truck_kgCO2e_per_metric_t_km"])
    system.define_process_impact(key, "Cement mineral residue handling", "kWh",
                                 lambda: mineral_tpy * use["handling_kWh_per_wet_t"], factors["electricity"])
    system.define_process_impact(key, "Cement slaking and wash water", "m3",
                                 lambda: sum(s.F_mass for s in water) * hours / lca._LCA["water_density_kg_per_m3"],
                                 factors["water_supply"])
    boiler_efficiency = float(lca._LCA["natural_gas"]["boiler_efficiency"])
    boiler_factor = 3.6 * (factors["natural_gas_combustion"] + factors["natural_gas_upstream"]) / boiler_efficiency
    system.define_process_impact(key, "Cement heat recovery: avoided LP steam", "kWh",
                                 lambda: heat["displaced_steam_kW"] * hours, -boiler_factor)
    system.define_process_impact(key, "Cement heat recovery: auxiliary electricity", "kWh",
                                 lambda: heat["auxiliary_kW"] * hours, factors["electricity"])
    evaluated["residue_use"] = dict(
        wet_residue_t_per_year=mineral_tpy, off_site_haul_distance_km_one_way=distance_km,
        haul_USD_per_year=annual_transport, handling_USD_per_year=annual_handling,
        haul_kgCO2e_per_year=mineral_tpy * distance_km * use["truck_kgCO2e_per_metric_t_km"])
    return evaluated, applied, heat


def _transport_usd_per_wet_t(distance_km):
    use = CEMENT["beneficial_use"]
    round_trip_miles = 2.0 * distance_km / 1.609344
    return round_trip_miles * use["truck_operating_usd_per_mile"] / use["payload_metric_t"]


def _capacity_row(system, heat, ree_on):
    streams = inventory._streams(system)
    units = inventory._units(system)
    wet = streams["att_sargassum_feed"].F_mass
    dry = wet - streams["att_sargassum_feed"].imass["Water"]
    h2 = streams["h2_product"].imass["H2"]
    doses, preexisting, formed, remaining = {}, 0.0, {}, 0.0
    for unit, cake_ID in _CAKES.items():
        cake = streams.get(cake_ID)
        if cake is None:
            formed[unit] = doses[unit] = 0.0
            continue
        lime = streams[_LIME[unit]]
        doses[unit] = lime.imass["CaOH2"]
        preexisting += lime.imass["CaCO3"]
        formed[unit] = cake.imass["CaCO3"] - lime.imass["CaCO3"]
        remaining += cake.imass["CaOH2"]
    reo = streams.get("ree_product")
    hours = system.operating_hours
    wastewater_IDs = lca._LCA["waste_management"]["wastewater_streams"]
    brines = [s for s in system.products if s.ID.startswith("cement_brine_")]
    capacity_loss = sum(s.imass["CaOH2"] for s in brines)
    prep_fresh = sum(s.F_mass for s in system.feeds if s.ID.startswith("slaking_water_"))
    prep_recycle = sum(s.F_mass for s in streams.values() if s.ID.startswith("condensate_to_cement_"))
    wash = units["W2"]
    cake_wash = sum(s.imass["Water"] for s in wash.ins[1:])
    entrained_alkali, lost_alkali = [
        (s.imol["NaOH"] + 2.0 * s.imol["Na2CO3"]) * s.chemicals.NaOH.MW
        for s in (wash.ins[0], wash.outs[0])
    ]
    c1_slurry = units["C1"].outs[0]
    dryer = units.get("D2")
    return dict(
        REO="On" if ree_on else "Off", operating_h_per_year=hours,
        wet_presscake_kg_per_h=wet, wet_presscake_t_per_year=wet * hours / 1e3,
        dry_presscake_kg_per_h=dry, dry_presscake_t_per_year=dry * hours / 1e3,
        H2_kg_per_h=h2, H2_t_per_year=h2 * hours / 1e3,
        lime_available_kg_per_h=active_lime_supply_kgph(),
        lime_available_t_per_year=active_lime_supply_kgph() * hours / 1e3,
        lime_dosed_C1_kg_per_h=doses["C1"], lime_dosed_SCRUB_kg_per_h=doses["SCRUB"],
        lime_dosed_RO1C_kg_per_h=doses["RO1C"], lime_dosed_kg_per_h=sum(doses.values()),
        lime_dosed_t_per_year=sum(doses.values()) * hours / 1e3,
        lime_reacted_kg_per_h=sum(doses.values()) - remaining,
        lime_pretreatment_loss_kg_per_h=capacity_loss,
        cement_pretreatment_fresh_water_kg_per_h=prep_fresh,
        cement_pretreatment_condensate_kg_per_h=prep_recycle,
        C1_lime_free_water_kg_per_h=streams["lime"].imass["Water"],
        C1_total_slurry_water_kg_per_h=c1_slurry.imass["Water"],
        F2_wash_water_kg_per_h=cake_wash,
        F2_fresh_wash_water_kg_per_h=streams["f2_wash_water"].F_mass,
        F2_alkali_recovery_fraction=1.0 - lost_alkali / entrained_alkali,
        F2_final_cake_NaOH_kg_per_h=wash.outs[0].imass["NaOH"],
        F2_final_cake_alkali_kg_NaOH_equivalent_per_h=lost_alkali,
        fresh_NaOH_kg_per_h=streams["fresh_naoh_solid"].imass["NaOH"],
        fresh_NaOH_kg_per_kg_H2=streams["fresh_naoh_solid"].imass["NaOH"] / h2,
        EC1_evaporation_kg_per_h=streams["ec1_condensate"].F_mass,
        EC1_gross_process_heat_MW=max(0.0, units["EC1"]._heat_duty_kJph) / 3.6e6,
        D2_process_heat_MW=sum(max(0., h.unit_duty) for h in dryer.heat_utilities) / 3.6e6 if dryer else 0.0,
        preexisting_CaCO3_kg_per_h=preexisting, new_C1_CaCO3_kg_per_h=formed["C1"],
        new_SCRUB_CaCO3_kg_per_h=formed["SCRUB"], new_RO1C_CaCO3_kg_per_h=formed["RO1C"],
        recovered_CaCO3_kg_per_h=preexisting + sum(formed.values()),
        REO_kg_per_h=reo.imass["REO"] if reo is not None else 0.0,
        REO_concentrate_kg_per_h=reo.F_mass if reo is not None else 0.0,
        wet_mineral_residue_kg_per_h=sum(streams[ID].F_mass for ID in _CAKES.values() if ID in streams),
        wastewater_kg_per_h=sum(s.F_mass for s in system.products if s.ID in wastewater_IDs),
        cement_brine_kg_per_h=sum(s.F_mass for s in brines),
        cement_brine_KCl_kg_per_h=sum(s.imass["KCl"] for s in brines),
        cement_heat_gross_MW=heat["gross_kW"] / 1e3, cement_heat_used_MW=heat["used_kW"] / 1e3,
        purchased_LP_steam_MW=heat["remaining_steam_kW"] / 1e3,
        purchased_direct_fired_MW=heat["fired_kW"] / 1e3,
        purchased_direct_fired_gas_MW_LHV=heat["fired_kW"] / 1e3 / lca._LCA["natural_gas"]["burner_efficiency"],
        purchased_heat_MW=(heat["remaining_steam_kW"] + heat["fired_kW"]) / 1e3,
    )


def _coproduct_rows(system, ree_on, process_gwp):
    streams = inventory._streams(system)
    headings = {
        **{ID: "Mixed mineral residue, beneficial use" for ID in _CAKES.values()},
        "ree_product": "Saleable REO concentrate",
        "salt_cake": "Solid waste",
        "att_char": "Char outlet at zero price",
    }
    headings.update(dict.fromkeys(lca._LCA["waste_management"]["wastewater_streams"], "Wastewater treatment"))
    preexisting = {ID: streams[_LIME[route]].imass["CaCO3"] for route, ID in _CAKES.items() if ID in streams}
    fossil_cake = _CAKES["RO1C"]
    hours = system.operating_hours
    h2 = streams["h2_product"].imass["H2"]
    reo_credit = avoided_emissions.calculate_avoided_emissions(
        system, original_ci=process_gwp, include_gcc=False, include_decomposition=False
    )["per_kg_h2"]["avoided_reo_production_emissions"] * h2
    use = CEMENT["beneficial_use"]
    transport = _transport_usd_per_wet_t(use["haul_distance_km_one_way"]) + use["handling_usd_per_wet_t"]
    stored = lca._LCA["carbon_storage"]["credit_stored_carbon"]
    for stream in system.products:
        ID = stream.ID
        if ID not in headings or not stream.F_mass:
            continue
        wet = stream.F_mass
        dry = wet - stream.imass["Water"]
        carbonate = stream.imass["CaCO3"]
        pre = preexisting.get(ID, 0.0)
        new = carbonate - pre
        annual_wet_t = wet * hours / 1e3
        yield dict(
            REO="On" if ree_on else "Off", stream=ID, classification=headings[ID],
            wet_kg_per_h=wet, dry_kg_per_h=dry, contained_CaCO3_kg_per_h=carbonate,
            CaCO3_wt_pct_dry=100.0 * carbonate / dry if dry else 0.0,
            preexisting_CaCO3_kg_per_h=pre,
            new_biogenic_CaCO3_kg_per_h=new if ID in preexisting and ID != fossil_cake else 0.0,
            new_fossil_CaCO3_kg_per_h=new if ID == fossil_cake else 0.0,
            contained_REO_kg_per_h=stream.imass["REO"] if ID == "ree_product" else 0.0,
            selling_price_USD_per_kg_REO=tea._prices()["REO"] if ID == "ree_product" else 0.0,
            selling_price_USD_per_wet_t=max(stream.price, 0.0) * 1e3,
            disposal_fee_USD_per_wet_t=max(-stream.price, 0.0) * 1e3,
            annual_revenue_USD=max(stream.price, 0.0) * wet * hours,
            annual_disposal_USD=max(-stream.price, 0.0) * wet * hours,
            annual_haul_and_handling_USD=transport * annual_wet_t if ID in preexisting else 0.0,
            storage_credit_kgCO2e_per_h=(
                -lca._stored_carbon_kgph(system, (ID,)) * 44.0095 / 12.011
                if stored and ID in lca._LCA["waste_management"]["landfill_streams"] else 0.0),
            RO1C_fossil_release_kgCO2e_per_h=new / stream.chemicals.CaCO3.MW * stream.chemicals.CO2.MW if ID == fossil_cake else 0.0,
            displacement_credit_kgCO2e_per_h=-reo_credit if ID == "ree_product" else 0.0)


def _comparison_row(name, ree_on, system, msp, process_gwp, include_gcc):
    net = avoided_emissions.calculate_avoided_emissions(
        system, original_ci=process_gwp, include_gcc=include_gcc, include_decomposition=False)
    return dict(model=name, REO="On" if ree_on else "Off", MSP_USD_per_kg_H2=msp,
                process_GWP100_kgCO2e_per_kg_H2=process_gwp,
                GWP100_with_displacement_kgCO2e_per_kg_H2=net["per_kg_h2"]["main_CI"])


def run_comparison():
    """Evaluate the fixed references and the independently sized S4 cases."""
    capacity, coproducts = [], []
    cases = {name: [] for name in ("S1 Basic Onshore", "S3 Carbide Plant", "S4 Cement Plant")}
    for ree_on in (True, False):
        land = scenarios.create(ree_recovery=ree_on)
        msp = tea.evaluate_att_tea(land)["msp"]
        lca.apply_att_gwp(land, overrides=scenarios.lca_overrides())
        h2_annual = inventory._streams(land)["h2_product"].imass["H2"] * land.operating_hours
        gwp = land.get_net_impact(lca.KEY) / h2_annual
        carbide = run_carbide(system=land)
        cement = create_att_cement_system(ree_recovery=ree_on)
        result, _, heat = evaluate_cement(cement)
        process = _capacity_row(cement, heat, ree_on)
        capacity.append(process)
        gwp_cement = cement.get_net_impact(lca.KEY) / (process["H2_t_per_year"] * 1e3)
        coproducts.extend(_coproduct_rows(cement, ree_on, gwp_cement))
        rows = ((land, msp, gwp, True),
                (land, carbide["s3_MSP_usd_per_kg_H2"], carbide["s3_GWP_kg_per_kg_H2"], True),
                (cement, result["msp"], gwp_cement, False))
        for name, (system, msp, gwp, gcc) in zip(cases, rows):
            cases[name].append(_comparison_row(name, ree_on, system, msp, gwp, gcc))
    return capacity, coproducts, [row for rows in cases.values() for row in rows]


def run_residue_use_comparison():
    """Compare S4 residue outlets using the same solved process for each REO case."""
    rows = []
    for ree_on in (True, False):
        cement = create_att_cement_system(ree_recovery=ree_on)
        h2_annual = inventory._streams(cement)["h2_product"].imass["H2"] * cement.operating_hours
        for on_site in (False, True):
            result, _, _ = evaluate_cement(cement, on_site_residue_use=on_site)
            ci = cement.get_net_impact(lca.KEY) / h2_annual
            row = _comparison_row("S4 Cement Plant", ree_on, cement, result["msp"], ci, include_gcc=False)
            rows.append(dict(row, residue_outlet="On-site" if on_site else "Off-site",
                             **result["residue_use"]))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare-residue-use", action="store_true", help="Compare S4 residue outlets only.")
    args = parser.parse_args()
    if args.compare_residue_use:
        tables = (("residue_use_comparison.csv", run_residue_use_comparison()),)
    else:
        capacity, coproducts, comparison = run_comparison()
        tables = (("capacity_and_process.csv", capacity), ("coproducts_and_waste.csv", coproducts),
                  ("tea_lca_comparison.csv", comparison))
    directory = paths.output_dir("s4_cement")
    directory.mkdir(parents=True, exist_ok=True)
    for name, rows in tables:
        with (directory / name).open("w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=rows[0])
            writer.writeheader()
            writer.writerows(rows)
    print(directory)


if __name__ == "__main__":
    main()
