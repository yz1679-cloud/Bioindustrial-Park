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


    def test_product_recovers_60_percent_of_dry_presscake_tree_at_the_target_grade(self):
        product, residue = self.s["ree_product"], self.s["att_char"]
        feed = self.s["att_sargassum_feed"]
        self.assertAlmostEqual(float(feed.imass["REO"]) / 1.169 / self.dry * 1e6, 737, places=8)
        self.assertAlmostEqual(float(product.imass["REO"]) / float(feed.imass["REO"]), 0.60, places=10)
        self.assertAlmostEqual(float(residue.imass["REO"]) / float(feed.imass["REO"]), 0.40, places=10)
        self.assertAlmostEqual(float(product.imass["REO"]), 2.59974, delta=2.6e-5)
        self.assertAlmostEqual(float(product.imass["REO"] / product.F_mass), 0.0131, places=6)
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
        for ID in ("D1", "LC1", "LC2"):
            with self.subTest(unit=ID):
                unit = self.u[ID]
                self.assertAlmostEqual(unit.mass_balance_error(), 0.0, delta=1e-6)
                for element, error in unit.atomic_balance_error().items():
                    self.assertAlmostEqual(error, 0.0, delta=1e-7, msg=element)

    def test_purchased_naoh_gwp_counts_all_boundary_feeds_once(self):
        overrides = scen.lca_overrides()
        lca.apply_att_gwp(self.sys, overrides={**overrides, "NaOH": 0.0})
        without_naoh = self.sys.get_net_impact(lca.KEY)
        applied = lca.apply_att_gwp(self.sys, overrides=overrides)
        purchased_kgph = sum(float(feed.imass["NaOH"]) for feed in self.sys.feeds)
        expected = purchased_kgph * self.sys.operating_hours * applied["factors"]["NaOH"]
        self.assertAlmostEqual(self.sys.get_net_impact(lca.KEY) - without_naoh, expected, delta=1e-6)

    def test_parallel_tanks_charge_full_flow_auxiliaries_once(self):
        units = inv._units(scen.create(ree_recovery=True))
        for ID in ("LC1", "LC2"):
            with self.subTest(unit=ID):
                unit = units[ID]
                unit.tau *= 12.0    # exceed BioSTEAM's 30 m³ vessel limit at the same stage throughput
                unit.simulate()
                auxiliaries = sum(aux.installed_cost for aux in unit.auxiliary_units)
                self.assertAlmostEqual(unit.installed_cost - unit.installed_costs["Tank"], auxiliaries, places=5)
                process_duty = sum(s.Hnet for s in unit.outs) - sum(s.Hnet for s in unit.ins)
                process_duty -= getattr(unit, "_aqueous_makeup_enthalpy_correction_kJph", 0.0)
                self.assertAlmostEqual(sum(h.unit_duty for h in unit.heat_utilities), process_duty, places=5)


if __name__ == "__main__":
    unittest.main()
