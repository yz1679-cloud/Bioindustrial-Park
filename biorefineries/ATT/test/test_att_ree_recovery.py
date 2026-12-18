"""REE recovery from washed ATT char by HCl leaching (LC1), oxalate precipitation (LC2), and roasting (RO1)."""
import unittest
import warnings
from unittest.mock import patch

from biorefineries.ATT.analyses import avoided_emissions, inventory as inv, lca, tea
from biorefineries.ATT.analyses import scenarios as scen
from biorefineries.ATT import system as att_system


class TestREERecovery(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        warnings.filterwarnings("ignore")
        cls.sys = scen.create(ree_recovery=True)
        cls.u, cls.s = inv._units(cls.sys), inv._streams(cls.sys)
        cls.dry = inv._dry_feed_kgph(cls.sys)


    def test_product_recovers_60_percent_of_dry_presscake_tree(self):
        product, residue = self.s["ree_product"], self.s["att_char"]
        feed = self.s["att_sargassum_feed"]
        self.assertAlmostEqual(float(feed.imass["REO"]) / 1.169 / self.dry * 1e6, 737, places=8)
        self.assertAlmostEqual(float(product.imass["REO"]) / float(feed.imass["REO"]), 0.60, places=10)
        self.assertAlmostEqual(float(residue.imass["REO"]) / float(feed.imass["REO"]), 0.40, places=10)
        self.assertAlmostEqual(float(product.imass["REO"]), 2.59974, delta=2.6e-5)
        # Only calcium carried by the LC1 filtrate can precipitate in LC2.
        self.assertAlmostEqual(float(product.imass["REO"] / product.F_mass), 0.03174065, delta=3.18e-7)
        self.assertLess(0.6, self.u["LC2"]._stoich_ceiling)                              # the oxalate dose does not limit it
        cake_reo = float(self.u["LC1"].ins[0].imass["REO"])
        self.assertAlmostEqual(float(product.imass["REO"] + residue.imass["REO"]), cake_reo, places=9)    # the rest stays in the leached char
        self.assertEqual(float(self.s["spent_leachate"].imass["REO"]), 0.0)

    def test_legacy_wastewater_loading_cannot_change_production_revenue_or_lca(self):
        def results(system):
            evaluated = tea.evaluate_att_tea(system, **scen.tea_config(scen.ATT_S1))
            product = inv._streams(system)["ree_product"]
            lca.apply_att_gwp(system, overrides=scen.lca_overrides())
            ci = avoided_emissions.calculate_avoided_emissions(system)["per_kg_h2"]
            return (float(product.imass["REO"]), float(product.F_mass), float(product.cost),
                    evaluated["msp"], *ci.values())

        active = att_system._ATT_DOWNSTREAM["ree_recovery"]
        clean = {key: value for key, value in active.items()
                 if key not in ("wastewater_TREE_mg_per_L", "seaweed_dose_g_per_L")}
        with patch.dict(active, clean, clear=True):
            without_legacy = results(scen.create(ree_recovery=True))
        with patch.dict(active, dict(clean, wastewater_TREE_mg_per_L=0.0123,
                                    seaweed_dose_g_per_L=987.0), clear=True):
            with_legacy = results(scen.create(ree_recovery=True))
        for changed, original in zip(with_legacy, without_legacy):
            self.assertAlmostEqual(changed, original, delta=1e-10 * max(1.0, abs(original)))

    def test_modified_units_conserve_mass_and_elements(self):
        water_balance = inv.get_att_water_balance(self.sys)[-1]
        self.assertAlmostEqual(water_balance["kg_per_kg_dry"], 0.0, delta=1e-8)
        for ID in ("D1", "LC1", "LC2", "RO1", "RO1C"):
            with self.subTest(unit=ID):
                unit = self.u[ID]
                self.assertAlmostEqual(unit.mass_balance_error(), 0.0, delta=1e-6)
                errors = unit.atomic_balance_error()
                if ID == "LC1":
                    # Infer the CaO-equivalent from the measured Ash stream
                    # difference. Ash and REO are mass-only upstream lumps.
                    cao = (unit.ins[0].imass["Ash"] - sum(s.imass["Ash"] for s in unit.outs)) / unit.chemicals.CaO.MW
                    errors["Ca"] = errors.get("Ca", 0.0) - cao
                    errors["O"] = errors.get("O", 0.0) - cao
                    reo = unit.ins[0].imol["REO"] - sum(s.imol["REO"] for s in unit.outs)
                    errors["O"] -= 3.0 * reo
                    errors["Nd"] -= 2.0 * reo
                elif ID == "RO1":
                    reo = unit.outs[0].imol["REO"]
                    errors["Nd"] += 2.0 * reo
                    errors["O"] += 3.0 * reo
                for element, error in errors.items():
                    self.assertAlmostEqual(error, 0.0, delta=1e-7, msg=element)

        # The LC1 cake retains undissolved solids and a share of dissolved Ca.
        filtrate = self.u["LC2"].ins[0]
        residue = self.s["att_char"]
        self.assertAlmostEqual(filtrate.get_atomic_flow("Ca") + residue.get_atomic_flow("Ca"),
                               self.u["LC1"].calcium_dissolved_kmolph, places=9)
        self.assertGreater(residue.get_atomic_flow("Ca"), 0.0)
        self.assertAlmostEqual(filtrate.get_atomic_flow("Ca"), self.u["RO1"].outs[0].get_atomic_flow("Ca"), places=9)
        self.assertAlmostEqual(filtrate.imass["Ash"] + filtrate.imass["Char"] + filtrate.imass["REO"], 0.0, places=9)

    def test_naoh_gwp_counts_process_makeup_and_brine_neutralization_once(self):
        overrides = scen.lca_overrides()
        lca.apply_att_gwp(self.sys, overrides={**overrides, "NaOH": 0.0})
        without_naoh = self.sys.get_net_impact(lca.KEY)
        applied = lca.apply_att_gwp(self.sys, overrides=overrides)
        purchased_kgph = sum(float(feed.imass["NaOH"]) for feed in self.sys.feeds)
        brine = self.s["spent_leachate"]
        neutralizer = (brine.imol["HCl"] + 2.0 * brine.imol["OxalicAcid"]) * brine.chemicals.NaOH.MW
        expected = (purchased_kgph + neutralizer) * self.sys.operating_hours * applied["factors"]["NaOH"]
        self.assertAlmostEqual(self.sys.get_net_impact(lca.KEY) - without_naoh, expected, delta=1e-6)

    def test_oxalate_fossil_carbon_enters_lca_once(self):
        exhaust = self.s['roaster_exhaust']
        carbonate = self.s['roaster_capture_residue'].imol['CaCO3'] - self.s['roaster_capture_lime'].imol['CaCO3']
        captured = carbonate * exhaust.chemicals['CO2'].MW
        vent = self.s['roaster_capture_vent'].imass['CO2']
        self.assertAlmostEqual(vent + captured, exhaust.imass['CO2'], places=9)
        applied = lca.apply_att_gwp(self.sys, overrides=scen.lca_overrides())
        rows = lca.get_att_gwp_contributions(self.sys, applied)
        fossil = {row['item']: row['GWP_kgCO2e_per_kg_H2'] for row in rows}
        h2 = self.s['h2_product'].imass['H2']
        self.assertAlmostEqual(fossil['Fossil oxalate CO2 (RO1)'] * h2, vent, places=9)
        self.assertAlmostEqual(fossil['Fossil CO2 from roaster capture residue disposal'] * h2,
                               captured, places=9)
        wastewater = fossil['Fossil oxalate CO2 from wastewater treatment'] * h2
        self.assertGreater(wastewater, 0.0)
        # The incoming oxalate is the sole fossil carbon source in the REE train.
        supplied_carbon = self.s['fresh_oxalic_acid'].get_atomic_flow('C')
        self.assertAlmostEqual((vent + captured + wastewater) / exhaust.chemicals.CO2.MW,
                               supplied_carbon, places=9)
        self.assertAlmostEqual(sum(row['GWP_kgCO2e_per_kg_H2'] for row in rows[:-1]),
                               rows[-1]['GWP_kgCO2e_per_kg_H2'], places=9)

    def test_parallel_tanks_charge_full_flow_auxiliaries_once(self):
        units = inv._units(scen.create(ree_recovery=True))
        for ID in ("LC1", "LC2", "RO1C"):
            with self.subTest(unit=ID):
                unit = units[ID]
                if ID != "RO1C":
                    unit.tau *= 12.0    # exceed BioSTEAM's 30 m³ vessel limit
                    unit.simulate()
                auxiliaries = sum(aux.installed_cost for aux in unit.auxiliary_units)
                self.assertAlmostEqual(unit.installed_cost - unit.installed_costs["Tank"], auxiliaries, places=5)
                process_duty = sum(s.Hnet for s in unit.outs) - sum(s.Hnet for s in unit.ins)
                process_duty += getattr(unit, "enthalpy_reference_correction_kJph", 0.0)
                self.assertAlmostEqual(sum(h.unit_duty for h in unit.heat_utilities), process_duty, places=5)


if __name__ == "__main__":
    unittest.main()
