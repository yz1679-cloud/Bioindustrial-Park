"""
Headline results at the current common plant capacity and UCLA reagent doses.

The smaller plant changes treatment cost per tonne. The updated leachate
neutralization and fossil oxalate inventory also affect the GWP benchmarks.
Heat-integration release differences are covered by the result tolerances.

Historical reference, not asserted: the 2026-11-12 advisor package (email and S3 figures PDF) was at
5,029.17 kg dry/h with the earlier reagent and accounting basis (commit adb678b5 and earlier). It reported
12,536.38 kW S3 recovered heat, 8.30764049 kg CO2e/kg H2 S3 GWP, treatment costs of 32.609 (S1),
36.439 (S2) and 25.869 (S3) USD/t wet presscake, EROI 0.355702 (S1) and 0.595701 (S3), and S3 benchmark
treatment cost and GWP of -13.65 USD/t and -170.05 kg/t (gray), -54.59 and 304.80 (blue), and -382.07
and 542.22 (green).
"""
import unittest
import warnings

from biorefineries.ATT.analyses import headline_results as hr
from biorefineries.ATT.analyses.s3_industrial import run as s3_run
from biorefineries.ATT.analyses.ree_tea_cases import collect_ree_tea
from biorefineries.ATT.analyses.treatment_report import run as treatment_run


def close(test, value, expected, rtol, msg=""):
    test.assertAlmostEqual(value / expected, 1.0, delta=rtol, msg=f"{msg}: {value} vs {expected}")


class TestHeadlineResults(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        warnings.filterwarnings("ignore")
        cls.industrial = s3_run(enable_ree_recovery=True)
        cls.rows = treatment_run()[0]
        cls.eroi = hr.s3_energy_and_eroi(industrial=cls.industrial)
        cls.benchmarks = hr.benchmark_treatment(industrial=cls.industrial, ree_tea=collect_ree_tea())

    def test_s3_recovered_heat(self):
        # At the common 3136.74 kg/h dry feed the recovered heat covers all LP steam (the email's 12.54 MW was at 5029.17 kg/h).
        close(self, self.industrial["used_average_kW"], 10601.99, 5e-3, "recovered heat")

    def test_s3_net_gwp(self):
        # Process GWP before GCC and REO displacement.
        # RO1C fossil carbonate shares the storage assumption of the biogenic carbonate (2026-12-18).
        close(self, self.industrial["s3_GWP_kg_per_kg_H2"], 6.70064444, 0.08, "S3 GWP")

    def test_treatment_cost_per_tonne_wet_presscake(self):
        # 2026-12-18: untracked ATT residue disposed of as solid waste (40 USD/t), REE recovery calibrated to UCLA (60 % -> 39.4 %), common feed re-derived (3136.7957 kg/h dry).
        # 2026-12-18 (later): CaCO3 of every carbonate cake sold (RO1C residue added), disposal fee on dry non-CaCO3 solids only.
        expected = {"S1": 51.284, "S2": 55.044, "S3": 42.145}
        rows = {r["scenario"]: r for r in self.rows if r["basis"] == "per_tonne_wet" and r["ree_enabled"]}
        for scenario, value in expected.items():
            close(self, rows[scenario]["net_treatment_cost_usd"], value, 0.08, scenario)

    def test_eroi(self):
        close(self, self.eroi["h2_output_MJ_per_kg_dry"], 9.82439118, 1e-6, "H2 energy output")
        close(self, self.eroi["EROI_S1"], 0.351842, 0.10, "EROI S1")
        close(self, self.eroi["EROI_S3"], 0.765454, 0.10, "EROI S3")

    def test_hydrogen_benchmarks(self):
        # S3 treatment cost and GWP per dry tonne with the benchmark displacement credits.
        # GWP re-pinned 2026-12-18 for the RO1C fossil carbonate storage correction (-24.93 kg/t).
        # Costs re-pinned 2026-12-18 for residue disposal, the calibrated REE recovery and the CaCO3 accounting.
        expected = {"Gray": (55.02, -212.81), "Blue": (14.09, 262.04), "Green": (-313.39, 499.46)}
        for name, (cost, gwp) in expected.items():
            self.assertAlmostEqual(self.benchmarks[name]["treatment_cost_USD_per_t"], cost, delta=10.0, msg=name)
            self.assertAlmostEqual(self.benchmarks[name]["treatment_GWP_kg_per_t"], gwp, delta=100.0, msg=name)


if __name__ == "__main__":
    unittest.main()
