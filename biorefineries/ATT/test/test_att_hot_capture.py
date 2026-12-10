"""Physical conservation checks for the wet-lime, hot gas-solid capture train."""
import unittest
import warnings

import biosteam as bst
from biorefineries.ATT._chemicals import create_chemicals
from biorefineries.ATT.units import ATTScrubber


class TestHotCaptureBalance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        warnings.filterwarnings('ignore')
        bst.settings.set_thermo(create_chemicals(include_att=True))
        cls.bed = ATTScrubber('capture_balance',
            ins=(bst.Stream(None, H2=8., CO2=4.4, Water=100., units='kg/hr',
                            T=773.15, phase='g'), bst.Stream(None)),
            outs=(bst.Stream(None),), T=773.15)
        cls.bed.simulate()

    def test_capture_first_law(self):
        u = self.bed
        enthalpy_change = sum(s.Hnet for s in u.outs)-sum(s.Hnet for s in u.ins)
        heat = sum(hu.unit_duty for hu in u.heat_utilities)
        self.assertAlmostEqual(heat, enthalpy_change, delta=1e-7*max(1., abs(enthalpy_change)))

    def test_diagnostic_heat_parts_close_to_net_duty(self):
        parts = [value for key, value in self.bed.design_results.items()
                 if key.endswith('heat') or key == 'Carbonation heat at bed temperature']
        self.assertAlmostEqual(sum(parts), self.bed.design_results['Net heat duty'], places=6)

    def test_carbonation_elements_and_mass(self):
        u = self.bed
        for element in ('C','H','O','Ca','Si'):
            self.assertAlmostEqual(sum(s.get_atomic_flow(element) for s in u.outs),
                                   sum(s.get_atomic_flow(element) for s in u.ins), places=10)
        self.assertAlmostEqual(sum(s.F_mass for s in u.ins), sum(s.F_mass for s in u.outs), places=8)

    def test_all_incoming_and_reaction_water_remains_vapor(self):
        u = self.bed
        expected = sum(s.imol['Water'] for s in u.ins) + u.ins[0].imol['CO2']*u.co2_capture
        vapor_water = sum(s.imol['Water'] if s.phase == 'g' else s.imol['g', 'Water']
                          for s in u.outs if 'g' in s.phases)
        self.assertAlmostEqual(vapor_water, expected, places=10)


if __name__ == '__main__':
    unittest.main()
