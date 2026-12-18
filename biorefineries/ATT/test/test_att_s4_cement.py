"""Physical and accounting checks for both cement capacity cases."""

import pytest

from biorefineries.ATT.analyses import industrial_whr, inventory, lca
from biorefineries.ATT.analyses.ree_tea_cases import _root
from biorefineries.ATT.analyses.s4_cement import _coproduct_rows, evaluate_cement
from biorefineries.ATT.system import create_att_cement_system
from biorefineries.ATT.units._cement import CementLimePreparation


@pytest.fixture(scope="module", params=(True, False), ids=("REO-on", "REO-off"))
def cement(request):
    system = create_att_cement_system(request.param)
    return system, evaluate_cement(system)


def test_lime_supply_and_balances(cement):
    system, _ = cement
    slakers = [u for u in system.units if isinstance(u, CementLimePreparation)]
    effective = sum(u.outs[0].imass["CaOH2"] for u in slakers)
    loss = sum(u.outs[1].imass["CaOH2"] for u in slakers)
    assert loss > 0.0
    assert effective + loss == pytest.approx(3876.7676767677, abs=1e-5)
    for index, annual_t in enumerate((22293, 8411)):
        oxide = sum(u.ins[index].imol["CementCaO"] for u in slakers)
        active_t = oxide * slakers[0].chemicals.CaOH2.MW * system.operating_hours / 1e3
        assert active_t == pytest.approx(annual_t, rel=1e-8)
    for u in slakers:
        cbpd_water = u.cbpd_water.F_mass
        assert cbpd_water == pytest.approx(3.5 * u.ins[1].F_mass, abs=1e-7)
        assert sum(s.imass["Water"] for s in u.ins) == pytest.approx(
            u.design_results["Hydration water"] + sum(s.imass["Water"] for s in u.outs), abs=1e-7)
        assert sum(s.F_mass for s in u.ins) == pytest.approx(sum(s.F_mass for s in u.outs), abs=1e-7)
        for e in ("C", "Ca", "H", "O", "K", "Cl", "Si", "S"):
            assert sum(s.get_atomic_flow(e) for s in u.ins) == pytest.approx(
                sum(s.get_atomic_flow(e) for s in u.outs), abs=1e-9)
        assert sum(hu.unit_duty for hu in u.heat_utilities) == pytest.approx(
            sum(s.Hnet for s in u.outs) - sum(s.Hnet for s in u.ins), abs=1e-5)
    balance = inventory.check_att_inventory(system)
    assert abs(balance["mass_relative_error"]) < 1e-8
    assert max(abs(value) for value in balance["element_relative_error"].values()) < 1e-8
    for e in ("K", "Cl", "Si", "S"):
        assert sum(s.get_atomic_flow(e) for s in system.feeds) == pytest.approx(
            sum(s.get_atomic_flow(e) for s in system.products), abs=1e-7)


def test_cake_wash_and_coproduct_fate(cement):
    system, (_, _, _) = cement
    streams = inventory._streams(system)
    wash = inventory._units(system)["W2"]
    cake, liquor = wash.outs
    for ID in ("Water", "NaOH", "Na2CO3", "KCl", "K2SO4"):
        assert sum(s.imass[ID] for s in wash.ins) == pytest.approx(
            cake.imass[ID] + liquor.imass[ID], abs=1e-7)
    for i, (mixer, separator) in enumerate(wash.wash_stages):
        upstream = wash.wash_stages[i - 1][1].outs[0] if i else wash.ins[0]
        if i + 1 == len(wash.wash_stages):
            wash_feeds = wash.ins[1:]
        else:
            wash_feeds = (wash.wash_stages[i + 1][1].outs[1],)
        for ID in ("Water", "NaOH", "Na2CO3", "KCl", "K2SO4"):
            entering = upstream.imass[ID] + sum(s.imass[ID] for s in wash_feeds)
            assert entering == pytest.approx(mixer.ins[0].imass[ID], abs=1e-7)
            assert entering == pytest.approx(sum(s.imass[ID] for s in separator.outs), abs=1e-7)
    assert cake.imass["Water"] == pytest.approx(wash.ins[0].imass["Water"], abs=1e-7)
    assert cake in system.products
    assert cake.price == 0.0
    gwp = system.get_net_impact(lca.KEY) / (streams["h2_product"].imass["H2"] * system.operating_hours)
    rows = list(_coproduct_rows(system, "ree_product" in streams, gwp))
    products = [r for r in rows if r["contained_CaCO3_kg_per_h"] > 0.0]
    for r in products:
        assert r["contained_CaCO3_kg_per_h"] == pytest.approx(
            r["preexisting_CaCO3_kg_per_h"] + r["new_biogenic_CaCO3_kg_per_h"] + r["new_fossil_CaCO3_kg_per_h"])
        assert r["storage_credit_kgCO2e_per_h"] == pytest.approx(
            -r["new_biogenic_CaCO3_kg_per_h"] * streams["lime"].chemicals.CO2.MW / streams["lime"].chemicals.CaCO3.MW,
            abs=1e-4)
        assert r["annual_disposal_USD"] == r["annual_revenue_USD"] == r["displacement_credit_kgCO2e_per_h"] == 0.0
        assert r["annual_haul_and_handling_USD"] > 0.0
    assert streams["salt_cake"].price < 0.0


def test_heat_budget(cement):
    system, (_, _, heat) = cement
    assert heat["used_kW"] <= 12100.0 + 1e-7
    assert heat["remaining_steam_kW"] == pytest.approx(0.0, abs=1e-6)
    assert heat["exhaust_outlet_C"] >= 150.0 - 1e-7
    assert heat["gross_kW"] == pytest.approx(348100.0 * 1.03 * (285.0 - 150.0) / 3600.0)
    assert heat["used_kW"] == pytest.approx(0.90 * heat["extracted_kW"])
    assert heat["gross_kW"] == pytest.approx(heat["unused_gross_kW"] + heat["lost_kW"] + heat["used_kW"])
    assert heat["baseline_steam_kW"] == pytest.approx(heat["remaining_steam_kW"] + heat["displaced_steam_kW"])
    assert heat["baseline_steam_kW"] == pytest.approx(industrial_whr.steam_duty_kW(system.heat_utilities))
    for i, sink in enumerate(heat["sinks"]):
        matches = [x for x in heat["allocations"] if x["sink_index"] == i]
        assert sum(a["used_kW"] for a in matches) <= sink["purchased_kW"] + 1e-7
        assert all(a["interval_bottom_C"] >= sink["T_out_C"] + 20.0 - 1e-7 for a in matches)
    hxn = next(f for f in system.facilities if f.ID == "HXN")
    audit = industrial_whr.audit_hxn_enthalpy(hxn)
    assert audit["max_lifecycle_error_kW"] < 1e-4
    assert audit["max_exchanger_error_kW"] < 1e-4


def test_tea_lca_reconciliation(cement):
    system, (result, applied, _) = cement
    gas = inventory._streams(system)["h2_product"]
    assert result["msp"] == pytest.approx(_root(result["tea"], gas, gas.imass["H2"] / gas.F_mass), abs=1e-6)
    assert result["tea"].FCI == pytest.approx(
        sum(u.installed_cost for u in system.units) + sum(row[1] for row in result["capital_items"]))
    rows = lca.get_att_gwp_contributions(system, applied)
    assert sum(r["GWP_kgCO2e_per_kg_H2"] for r in rows[:-1]) == pytest.approx(
        rows[-1]["GWP_kgCO2e_per_kg_H2"], abs=1e-8)


def test_on_site_residue_removes_only_transport(cement):
    system, (off_site, _, _) = cement
    old_net = system.get_net_impact(lca.KEY)
    boundary = [(s.ID, s.F_mass) for s in (*system.feeds, *system.products)]
    on_site, _, _ = evaluate_cement(system, on_site_residue_use=True)
    try:
        off = off_site["residue_use"]
        on = on_site["residue_use"]
        assert off["haul_USD_per_year"] > 0.0
        assert on["haul_USD_per_year"] == on["haul_kgCO2e_per_year"] == 0.0
        assert on["handling_USD_per_year"] == pytest.approx(off["handling_USD_per_year"])
        assert off_site["tea"].VOC - on_site["tea"].VOC == pytest.approx(off["haul_USD_per_year"])
        assert old_net - system.get_net_impact(lca.KEY) == pytest.approx(off["haul_kgCO2e_per_year"])
        assert [(s.ID, s.F_mass) for s in (*system.feeds, *system.products)] == boundary
    finally:
        evaluate_cement(system)
