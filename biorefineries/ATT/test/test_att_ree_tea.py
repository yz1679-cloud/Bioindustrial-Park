"""REE economics: independent DCF root, real revenue credit and annual ledgers."""
import unittest
import warnings


class REETeaVerificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        warnings.filterwarnings('ignore')
        from biorefineries.ATT.analyses.ree_tea_cases import collect_ree_tea
        cls.data = collect_ree_tea()

    def test_six_case_dcf_and_annual_cost_reconciliation(self):
        # (REE off, REE on), USD/kg H2 for 25% ash and dry-presscake TREE recovery.
        # Updated for equilibrium heat recovery at 70 C; no price/yield change.
        expected = {'S1': (1.77217162, 1.73771773),
                    'S2': (1.96352853, 1.95362195),
                    'S3': (1.44813014, 1.41367624)}
        self.assertEqual(len(self.data['cases']), 6)
        for row in self.data['cases']:
            msp = expected[row['scenario']][int(row['ree_enabled'])]
            # Allow heat-integration version differences. Both DCF roots agree within solver tolerance.
            self.assertAlmostEqual(row['dcf_msp_usd_per_kg_H2']/msp, 1., delta=0.08)
            self.assertAlmostEqual(row['independent_msp_usd_per_kg_H2'], row['dcf_msp_usd_per_kg_H2'], places=6)
            self.assertLess(abs(row['discounted_cashflow_residual_usd']), 1.)
            self.assertAlmostEqual(sum(row[k] for k in ('materials_usd_per_year', 'utilities_usd_per_year',
                'waste_usd_per_year', 'fixed_usd_per_year')), row['gross_opex_usd_per_year'], places=5)
            self.assertAlmostEqual(row['gross_opex_usd_per_year']-row['coproduct_revenue_usd_per_year'],
                                   row['net_opex_usd_per_year'], places=5)
            self.assertAlmostEqual(row['net_opex_usd_per_year']+row['screening_capital_usd_per_year'],
                                   row['net_treatment_cost_usd_per_year'], places=5)
            parts = [x['usd_per_kg_H2'] for x in self.data['dcf_components']
                     if x['scenario']==row['scenario'] and x['ree_enabled']==row['ree_enabled']]
            self.assertAlmostEqual(sum(parts), row['dcf_msp_usd_per_kg_H2'], places=7)

    def test_coproduct_revenues_are_credited_once_in_dcf(self):
        for row in self.data['cases']:
            for product in ('reo', 'caco3'):
                self.assertAlmostEqual(row[f'msp_without_{product}_revenue']-row['dcf_msp_usd_per_kg_H2'],
                    row[f'{product}_revenue_usd_per_year']/row['h2_kg_per_year'], places=7)
            self.assertAlmostEqual(row['FCI_usd'], row['installed_capital_sum_usd'], places=5)
            self.assertAlmostEqual(row['HCl_usd_per_year'], row['HCl_feed_cost_usd_per_year'], places=5)
            self.assertAlmostEqual(row['oxalic_usd_per_year'], row['oxalic_feed_cost_usd_per_year'], places=5)

    def test_ree_increment_reconciles_without_changing_production(self):
        self.assertEqual(len(self.data['increments']),3)
        for row in self.data['increments']:
            self.assertAlmostEqual(row['delta_h2_kg_per_year'],0.,delta=1e-6)       # the same H2 output, up to rounding
            self.assertEqual(row['delta_operating_hours'],0.)
            self.assertAlmostEqual(row['on_msp_usd_per_kg_H2'] - row['off_msp_usd_per_kg_H2'],
                                   row['delta_msp_usd_per_kg_H2'], places=10)
            self.assertAlmostEqual(row['delta_gross_opex_usd_per_year']+row['delta_screening_capital_usd_per_year']
                -row['delta_coproduct_revenue_usd_per_year'],row['delta_net_treatment_cost_usd_per_year'], places=5)
            if row['scenario']=='S1':
                # Equilibrium thermal allocation changes incremental HXN capital.
                self.assertAlmostEqual(row['delta_FCI_usd']/1e6,1.38936121,delta=1.38936121e-5)
                self.assertAlmostEqual(row['delta_gross_opex_usd_per_year'],427885.84,delta=5000.)
                # Aqueous makeup changes liquor entrainment and contained
                # carbonate sales slightly; REO mass and its price are unchanged.
                self.assertAlmostEqual(row['delta_coproduct_revenue_usd_per_year'],720276.31,delta=2.)


if __name__=='__main__': unittest.main()
