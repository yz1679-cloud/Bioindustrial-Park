"""The REO grade sensitivity limits calcium precipitation at fixed REE recovery."""
import unittest

from biorefineries.ATT.analyses import ree_sensitivity as rs


class TestREEGrade(unittest.TestCase):


    def test_grade_sensitivity_calcium_and_reo_balance(self):
        df = rs.get_att_ree_grade_sensitivity(grades=(0.0131, 0.98), prices=(65.0,))
        on = df[df["REE_recovery"]]
        base = on[(on["REO_grade"] == 0.0131) & (on["REO_price_usd_per_kg"] == 35.0)].iloc[0]
        high = on[(on["REO_grade"] == 0.98) & (on["REO_price_usd_per_kg"] == 35.0)].iloc[0]
        self.assertAlmostEqual(high["REO_kgph"], base["REO_kgph"], places=8)
        self.assertLess(high["CaO_kgph"], base["CaO_kgph"])
        self.assertGreater(high["actual_REO_grade"], base["actual_REO_grade"])
        for row in (base, high):
            self.assertAlmostEqual(row["actual_REO_grade"] * row["product_kgph"], row["REO_kgph"], places=8)


if __name__ == "__main__":
    unittest.main()
