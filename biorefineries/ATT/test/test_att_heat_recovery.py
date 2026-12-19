"""Independent equilibrium, heat-conservation and temperature-feasibility checks."""
import unittest
import warnings

import numpy as np
from scipy.integrate import quad

from biorefineries.ATT.analyses import scenarios


class HeatRecoveryPhysicsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        warnings.filterwarnings('ignore')
        cls.systems = [scenarios.create(scenarios.ATT_S1, ree_recovery=ree)
                       for ree in (False, True)]

    def test_exchanger_states_and_countercurrent_temperature_profiles(self):
        for system in self.systems:
            hxn = system.facilities[0]
            for hx in hxn.new_HXs:
                hot = 0 if hx.outs[0].H < hx.ins[0].H else 1
                cold = 1 - hot
                qh = hx.ins[hot].H - hx.outs[hot].H
                qc = hx.outs[cold].H - hx.ins[cold].H
                self.assertAlmostEqual(qh, qc, delta=1e-5)
                for fraction in np.linspace(0., 1., 101):
                    hs, cs = hx.ins[hot].copy(), hx.ins[cold].copy()
                    hs.vle(H=hx.ins[hot].H - fraction * qh, P=hs.P)
                    cs.vle(H=hx.outs[cold].H - fraction * qc, P=cs.P)
                    self.assertGreaterEqual(hs.T - cs.T, hxn.T_min_app - 1e-6,
                                            (hx.ID, fraction, hs.T, cs.T))
                for stream in (*hx.ins, *hx.outs):
                    flashed = stream.copy()
                    flashed.vle(H=stream.H, P=stream.P)
                    self.assertAlmostEqual(flashed.T, stream.T, delta=1e-5,
                                           msg=hx.ID)

    def test_reo_on_dryer_recovers_heat_at_equal_target_temperatures(self):
        hxn = self.systems[1].facilities[0]
        dryer = next(life for life in hxn.stream_life_cycles
                     if hxn.original_heat_exchangers[life.index].owner.ID == 'D0')
        recovered_kW = sum(stage.unit.outs[stage.index].H - stage.unit.ins[stage.index].H
                           for stage in dryer.life_cycle if stage.unit in hxn.new_HXs) / 3600.
        # D0-first check of the saved adiabatic streams at the existing 10 K approach.
        self.assertAlmostEqual(recovered_kW, 2536.39, delta=3.)

    def test_residual_utility_preserves_original_loss_efficiency(self):
        for system in self.systems:
            hxn = system.facilities[0]
            for life in hxn.stream_life_cycles:
                original = hxn.original_heat_exchangers[life.index]
                if original.owner.ID != 'EC1' or original.outs[0].H < original.ins[0].H:
                    continue
                expected = original.heat_utilities[0].heat_transfer_efficiency
                remaining = [stage.unit for stage in life.life_cycle
                             if stage.unit in hxn.new_HX_utils]
                for hx in remaining:
                    for hu in hx.heat_utilities:
                        if hu.duty > 0:
                            self.assertAlmostEqual(hu.unit_duty / hu.duty, expected, places=12)

    def test_source_and_sink_lifecycles_conserve_enthalpy(self):
        for system in self.systems:
            hxn = system.facilities[0]
            recovered = {'hot': 0., 'cold': 0.}
            for life in hxn.stream_life_cycles:
                original = hxn.original_heat_exchangers[life.index]
                change = float(original.outs[0].H - original.ins[0].H)
                stages = sum(float(stage.unit.outs[stage.index].H -
                                   stage.unit.ins[stage.index].H)
                             for stage in life.life_cycle)
                self.assertAlmostEqual(stages, change, delta=1e-4)
                for stage in life.life_cycle:
                    if stage.unit in hxn.new_HXs:
                        q = float(stage.unit.outs[stage.index].H -
                                  stage.unit.ins[stage.index].H)
                        recovered['hot' if q < 0. else 'cold'] += abs(q)
            self.assertAlmostEqual(recovered['hot'], recovered['cold'], delta=1e-4)

    def test_ec1_sensible_heat_is_enthalpy_integral(self):
        for system in self.systems:
            ec = next(u for u in system.units if u.ID == 'EC1')
            feed = ec.ins[0]
            scratch = feed.copy()
            def heat_capacity(T):
                scratch.T = T
                return scratch.C
            sensible = quad(heat_capacity, feed.T, ec.T, epsabs=1e-6)[0]
            water = feed.chemicals.Water
            latent = ec._evaporated_water_kgph * (water.H('g', ec.T) - water.H('l', ec.T)) / water.MW
            self.assertAlmostEqual(ec._heat_duty_kJph, latent + sensible, delta=1e-5)

    def test_latent_carriers_are_isothermal(self):
        for system in self.systems:
            for unit in system.units:
                names = ('hxn_steam',) if unit.ID in ('D0', 'D2') else (
                    ('hxn_evaporator', 'hxn_condenser') if unit.ID == 'EC1' else ())
                for name in names:
                    hx = getattr(unit, name)
                    self.assertAlmostEqual(hx.ins[0].T, hx.outs[0].T, delta=1e-5,
                                           msg=unit.ID + '.' + name)

    def test_ec1_energy_explains_native_salt_phase_reference(self):
        for system in self.systems:
            ec = next(u for u in system.units if u.ID == 'EC1')
            change = sum(s.Hnet for s in ec.outs) - ec.ins[0].Hnet
            heat = sum(hu.unit_duty for hu in ec.heat_utilities)
            # Native solid/molten salt enthalpy is not a measured aqueous
            # crystallization heat. Reconcile this documented property-model
            # offset explicitly, rather than fitting a heater duty to it.
            salt = ec.ins[0].chemicals.Na2CO3
            crystals = ec.outs[0].imol['s', 'Na2CO3']
            phase_reference = crystals * (salt.H('s', ec.T) - salt.H('l', ec.T))
            self.assertAlmostEqual(change - heat, phase_reference, delta=1e-4)

    def test_wet_gas_heat_is_retained_with_an_equilibrium_outlet(self):
        for system in self.systems:
            hxn = system.facilities[0]
            recovered = 0.
            sink = {(id(stage.unit), stage.index):
                    hxn.original_heat_exchangers[life.index].owner.ID
                    for life in hxn.stream_life_cycles for stage in life.life_cycle}
            for life in hxn.stream_life_cycles:
                original = hxn.original_heat_exchangers[life.index]
                if original.owner.ID != 'U3HX':
                    continue
                for stage in life.life_cycle:
                    if stage.unit not in hxn.new_HXs:
                        continue
                    hx = stage.unit
                    recovered += hx.ins[stage.index].H - hx.outs[stage.index].H
                    if sink.get((id(hx), 1 - stage.index)) == 'D0':
                        target = hx.ins[stage.index].copy()
                        target.vle(T=343.15 + hxn.T_min_app, P=target.P)
                        available = hx.ins[stage.index].H - target.H
                        actual = hx.ins[stage.index].H - hx.outs[stage.index].H
                        self.assertLessEqual(actual, available + 1e-9 * abs(available))
                self.assertGreater(recovered, 0.)


if __name__ == '__main__':
    unittest.main()
