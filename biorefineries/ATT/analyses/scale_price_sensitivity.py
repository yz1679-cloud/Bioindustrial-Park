"""Production-scale and CaCO3-price sensitivity of S1, S3 and S4, REO On and Off.

Separate from the base case: no base-case input or result is changed.

Scale. Each level fixes one dry Sargassum feed for all six cases. It is the S4 REO On feed that uses the whole
active lime of that supply (system.create_att_cement_system), so S1, S3 and S4 share the feed, the H2 output
and, within the process response, the effective Ca(OH)2 dose. Levels: the Alabama plant alone (CBPD), the South
Carolina plant alone (CKD), both plants (the base case), and the previous 5,029.17 kg/h design (att.yaml att_s2),
which needs more cement-dust lime than the two plants supply (a hypothetical extra supply in the same CKD:CBPD
blend; the extra active Ca(OH)2 is reported). Equipment, capital, operating cost and utilities are re-simulated
at each feed. The waste heat of the carbide host (S3) and of the clinker cooler (S4) stays at its base limits.

CaCO3 price. At the base scale, the selling price of the sold CaCO3 takes the tea.yaml caco3_price_sensitivity
values; the disposal fee and the LCA, including the GCC displacement credit, are unchanged.

Run with python -m biorefineries.ATT.analyses.scale_price_sensitivity (writes results/sensitivity/).
"""
import csv

from biorefineries.ATT.analyses import avoided_emissions, inventory, lca, paths, scenarios, tea
from biorefineries.ATT.analyses.s3_industrial import run as run_carbide
from biorefineries.ATT.analyses.s4_cement import evaluate_cement
from biorefineries.ATT.system import create_att_cement_system
from biorefineries.ATT.units._cement import CEMENT, active_lime_supply_kgph, dust_supply_t_per_year
from biorefineries.ATT.utils import load_assumptions

__all__ = ("scale_levels", "price_cases", "run")

_LIME_STREAMS = ("lime", "scrubber_lime", "roaster_capture_lime")
_PREVIOUS_DESIGN_HEADROOM = 1.10      # hypothetical supply cap for the 5,029.17 kg/h level; the dose sets the use


def scale_levels():
    """Capacity levels: label, dust supply {source: active Ca(OH)2 t/yr} (None: cement.yaml) and fixed feed."""
    supply = dust_supply_t_per_year()
    host = {ID: CEMENT["dust"][ID]["host"] for ID in supply}
    previous = float(scenarios.dry_feed_kgph(scenarios.ATT_S2))
    base = float(scenarios.dry_feed_kgph(scenarios.ATT_S1))
    extra = _PREVIOUS_DESIGN_HEADROOM * previous / base
    return (
        dict(key="alabama", label=f"{host['CBPD']} (CBPD)", dust={"CBPD": supply["CBPD"]}, dry_feed_kgph=None),
        dict(key="south_carolina", label=f"{host['CKD']} (CKD)", dust={"CKD": supply["CKD"]}, dry_feed_kgph=None),
        dict(key="combined", label="Both plants (base case)", dust=None, dry_feed_kgph=None),
        dict(key="previous_design", label="Previous design (extra lime needed)",
             dust={ID: v * extra for ID, v in supply.items()}, dry_feed_kgph=previous),
    )


def price_cases():
    return [dict(case) for case in load_assumptions("tea.yaml")["caco3_price_sensitivity"]]


def _net_gwp(system, process_gwp):
    return avoided_emissions.calculate_avoided_emissions(
        system, original_ci=process_gwp, include_gcc=True, include_decomposition=False)["per_kg_h2"]["main_CI"]


def _byproduct_usd_per_year(result, hours):
    return sum(r["revenue_usd_ph"] - r["disposal_usd_ph"] for r in result["caco3_sales"].values()) * hours


def _row(level, scenario, ree, system, msp, fci, process_gwp, heat_used_kW, **extra):
    streams = inventory._streams(system)
    feed = streams["att_sargassum_feed"]
    dry = float(feed.F_mass - feed.imass["Water"])
    h2 = float(streams["h2_product"].imass["H2"])
    hours = float(system.operating_hours)
    return dict(scale=level["key"], scale_label=level["label"], scenario=scenario, REO="On" if ree else "Off",
                dry_feed_kg_per_h=dry, dry_feed_t_per_year=dry * hours / 1e3,
                wet_feed_t_per_year=float(feed.F_mass) * hours / 1e3,
                H2_kg_per_h=h2, H2_t_per_year=h2 * hours / 1e3,
                effective_CaOH2_kg_per_h=sum(float(streams[ID].imass["CaOH2"]) for ID in _LIME_STREAMS if ID in streams),
                waste_heat_used_kW=heat_used_kW, FCI_MUSD=fci / 1e6, MSP_USD_per_kg_H2=msp,
                process_GWP100_kgCO2e_per_kg_H2=process_gwp,
                net_GWP100_kgCO2e_per_kg_H2=_net_gwp(system, process_gwp), **extra)


def _evaluate_level(level, prices=()):
    """Six cases at one feed; with prices, also the MSP of each case at those CaCO3 prices."""
    scale_rows, price_rows = [], []
    feed = level["dry_feed_kgph"]
    for ree in (True, False):
        cement = create_att_cement_system(ree, dust_t_per_year=level["dust"], dry_feed_kgph=feed)
        streams = inventory._streams(cement)
        if feed is None:                       # REO On sets the feed of the level
            f = streams["att_sargassum_feed"]
            feed = float(f.F_mass - f.imass["Water"])
        available = active_lime_supply_kgph(level["dust"])
        land = scenarios.create(ree_recovery=ree, dry_kgph=feed)
        hours = float(land.operating_hours)
        h2 = float(inventory._streams(land)["h2_product"].imass["H2"])
        r1 = tea.evaluate_att_tea(land)
        lca.apply_att_gwp(land, overrides=scenarios.lca_overrides())
        gwp1 = land.get_net_impact(lca.KEY) / (h2 * hours)
        scale_rows.append(_row(level, "S1", ree, land, r1["msp"], r1["tea"].FCI, gwp1, 0.0))
        c = run_carbide(system=land)
        scale_rows.append(_row(level, "S3", ree, land, c["s3_MSP_usd_per_kg_H2"], c["s3_FCI_usd"],
                               c["s3_GWP_kg_per_kg_H2"], c["used_average_kW"],
                               waste_heat_available_kW=c["available_kW"]))
        r4, _, heat = evaluate_cement(cement)
        h4 = float(streams["h2_product"].imass["H2"])
        gwp4 = cement.get_net_impact(lca.KEY) / (h4 * float(cement.operating_hours))
        used = sum(u.gross_active_kgph for u in cement.units if hasattr(u, "gross_active_kgph"))
        base_supply = active_lime_supply_kgph()
        scale_rows.append(_row(level, "S4", ree, cement, r4["msp"], r4["tea"].FCI, gwp4, heat["used_kW"],
                               waste_heat_available_kW=float(CEMENT["heat"]["maximum_process_kW"]),
                               S4_active_lime_used_kg_per_h=used, S4_active_lime_supply_kg_per_h=available,
                               S4_extra_lime_beyond_both_plants_t_per_year=max(0.0, used - base_supply) * hours / 1e3))
        for case in prices:
            price = float(case["price_usd_per_metric_ton"])
            r1p = tea.evaluate_att_tea(land, caco3_sales=scenarios.tea_config(caco3_price=price)["caco3_sales"])
            cp = run_carbide(system=land, return_tea=True, caco3_price=price)
            r4p = evaluate_cement(cement, caco3_price=price)[0]
            for scenario, msp, result, system in (("S1", r1p["msp"], r1p, land),
                                                  ("S3", cp["s3_MSP_usd_per_kg_H2"], cp["tea_result"], land),
                                                  ("S4", r4p["msp"], r4p, cement)):
                price_rows.append(dict(
                    scenario=scenario, REO="On" if ree else "Off", CaCO3_price_USD_per_t=price,
                    application=case["application"], MSP_USD_per_kg_H2=msp,
                    net_CaCO3_byproduct_MUSD_per_year=_byproduct_usd_per_year(result, system.operating_hours) / 1e6))
    return scale_rows, price_rows


def run():
    """Scale rows (all levels) and CaCO3-price rows (base scale)."""
    scale, price = [], []
    for level in scale_levels():
        rows, prices = _evaluate_level(level, price_cases() if level["key"] == "combined" else ())
        scale += rows
        price += prices
    return dict(scale=scale, price=price, levels=[dict(level) for level in scale_levels()],
                price_cases=price_cases())


def main():
    data = run()
    directory = paths.output_dir("sensitivity")
    directory.mkdir(parents=True, exist_ok=True)
    for name, rows in (("scale.csv", data["scale"]), ("caco3_price.csv", data["price"])):
        keys = list(dict.fromkeys(k for r in rows for k in r))
        with (directory / name).open("w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=keys)
            writer.writeheader()
            writer.writerows(rows)
    print(directory)


if __name__ == "__main__":
    main()
