"""Supplemental workbook results and independent carbon/cash-flow accounting.

The updated capture emission factor is 0.2428, replacing 0.35.
These pins come from the supplied revised
45V/45Q workbooks. Model-dependent MSP/GWP retain the project 8% tolerance;
workbook reproduction is checked separately by the generator at full precision.
The workbooks' 45V CI keeps the biogenic carbon storage credit, so these pins use
include_storage_credit_in_45v_ci=True (the model default adds it back).
"""
import unittest

from biorefineries.ATT.analyses import s3_ccs
from biorefineries.ATT.system import calculate_att_ccs_case


def cases():
    common = dict(ng=10.3171, efficiency=.9, capture_cost=80.,
                  transport_cost=1.5, storage_cost=15., capture_ef=.2428,
                  transport_storage_ef=.0157, h2_kgph=411.74, hours=7920.,
                  lifetime=20, discount_rate=.1)
    policies = {'45V': dict(duration=10, pwa=True),
                '45Q': dict(duration=12, pwa=True, base_rate=17.,
                            threshold=12500., other_eligibility=True)}
    return [calculate_att_ccs_case(dict(case=name, msp=msp, gwp=gwp,
                gcc=gcc, reo=reo, ci_adjustment=0.), common, policies,
                include_storage_credit_in_45v_ci=True)
            for name, msp, gwp, gcc, reo in (
                ('REO ON', 1.450060, 8.018795, .150270131707337, .1331),
                ('REO OFF', 1.484045, 7.722188, .150270131707337, 0.))]


class TestSupplementalCCS(unittest.TestCase):
    def test_revised_workbook_reported_results(self):
        for case, expected_msp, expected_gwp in zip(cases(),
                [(1.622918111, 1.714430252), (1.656903111, 1.748415252)],
                [1.133678315, .837071315]):
            for policy, expected in zip(('45V', '45Q'), expected_msp):
                self.assertAlmostEqual(case['policies'][policy]['msp']/expected, 1., delta=.08)
                self.assertAlmostEqual(case['policies'][policy]['gwp']/expected_gwp, 1., delta=.08)
            self.assertAlmostEqual(case['captured']/9.285390, 1., delta=1e-5)
            self.assertAlmostEqual(case['policies']['45Q']['annual_stored_t']/30279.478511,
                                   1., delta=1e-5)

    def test_carbon_and_cost_ledgers_close_without_policy_emissions(self):
        for case in cases():
            self.assertAlmostEqual(case['captured']+case['residual'], case['common']['ng'], places=12)
            self.assertEqual(case['captured'], case['transported'])
            self.assertEqual(case['captured'], case['stored'])
            self.assertAlmostEqual(case['captured'], case['avoided']+case['added_emissions'], places=12)
            self.assertAlmostEqual(case['gwp']+case['captured'],
                                   case['baseline']['gwp']+case['added_emissions'], places=12)
            self.assertAlmostEqual(case['msp']-case['baseline']['msp'],
                case['capture_increment']+case['transport_increment']+case['storage_increment'], places=12)
            for policy in ('45V', '45Q'):
                self.assertEqual(case['policies'][policy]['gwp'], case['gwp'])
                for metric, expected in (('msp', case['policies'][policy]['msp']), ('gwp', case['gwp'])):
                    rows = s3_ccs.waterfall_rows(case, policy, metric)
                    running = 0.
                    for row in rows:
                        if row['kind']=='total':
                            if row['step']:
                                self.assertAlmostEqual(running, row['value'], places=12)
                            running = row['value']
                        else:
                            running += row['value']
                    self.assertAlmostEqual(running, expected, places=12)

    def test_levelized_credit_preserves_independent_discounted_cashflows(self):
        for case in cases():
            common = case['common']
            production = common['h2_kgph']*common['hours']
            discounted_output = sum(production/(1+common['discount_rate'])**year
                                    for year in range(1, common['lifetime']+1))
            for policy in case['policies'].values():
                pv = sum(production*policy['annual_rate']/(1+common['discount_rate'])**year
                         for year in range(1, policy['duration']+1))
                self.assertAlmostEqual(policy['levelized'], pv/discounted_output, places=12)
                self.assertAlmostEqual(case['msp']-policy['msp'], pv/discounted_output, places=12)
            q = case['policies']['45Q']
            self.assertAlmostEqual(q['annual_total'], q['annual_stored_t']*q['rate'], places=8)


if __name__ == '__main__':
    unittest.main()
