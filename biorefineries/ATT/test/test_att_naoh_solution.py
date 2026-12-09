"""Physical and accounting checks for purchased 50 wt% NaOH solution."""
import unittest
import warnings

import biosteam as bst
import numpy as np

from biorefineries.ATT._chemicals import create_chemicals
from biorefineries.ATT.units._att import ATTReeLeach
from biorefineries.ATT.analyses import inventory, lca, scenarios, tea
from biorefineries.ATT.analyses import marine_tea, marine_lca
from biorefineries.ATT.analyses.s3_industrial import run as s3_run
from biorefineries.ATT.test.test_att_independent_checks import independent_cash_flow, npv_at


class LeachSolutionBalanceTests(unittest.TestCase):
    def test_neutralizing_solution_water_and_elements_are_conserved(self):
        create_chemicals(include_att=True)
        cake = bst.Stream(None, Char=1., units='kg/hr', phase='l')
        unit = ATTReeLeach(None, ins=(cake, bst.Stream(None), bst.Stream(None),
                                     bst.Stream(None), bst.Stream(None)),
            oxalate_water_demand=lambda cake, solids: 0., hcl_mol_per_kg_char=.5,
            leach_liquor_kg_per_kg_char=5., cake_moisture_wt_frac=.3,
            leach_tau_h=1., REO_per_TREE=1.169, REE_molar_mass=.14424,
            scale_reagents_with_REE=False, hcl_mol_per_mol_REE=3., reagent_excess=1.2)
        unit.run()
        solution = unit.ins[3]
        self.assertGreater(solution.imass['NaOH'], 0.)
        self.assertEqual(solution.phase, 'l')
        self.assertAlmostEqual(solution.imass['Water'], solution.imass['NaOH'], places=12)
        self.assertAlmostEqual(sum(s.F_mass for s in unit.ins), sum(s.F_mass for s in unit.outs), places=10)
        for element in ('C', 'H', 'O', 'Na', 'Cl'):
            self.assertAlmostEqual(sum(s.get_atomic_flow(element) for s in unit.ins),
                                   sum(s.get_atomic_flow(element) for s in unit.outs), places=10)
        # Purchased solution water replaces clean dilution water, rather than
        # being omitted or increasing the specified laboratory liquor charge.
        self.assertAlmostEqual(sum(s.F_mass for s in unit.ins[1:]) - solution.imass['NaOH'], 5., places=10)


class NaohSolutionScenarioAccountingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        warnings.filterwarnings('ignore')
        cls.systems = [scenarios.create(scenarios.ATT_S1, ree_recovery=enabled)
                       for enabled in (False, True)]

    def test_boundary_mass_elements_and_naoh_recycle_close(self):
        for system in self.systems:
            s=inventory._streams(system);u=inventory._units(system)
            self.assertAlmostEqual(sum(x.F_mass for x in system.feeds),
                                   sum(x.F_mass for x in system.products), delta=1e-5)
            for element in ('C','H','O','Na','Ca','Cl','K'):
                self.assertAlmostEqual(sum(x.get_atomic_flow(element) for x in system.feeds),
                                       sum(x.get_atomic_flow(element) for x in system.products), delta=1e-7)
            for ID in ('fresh_naoh_solid','leachate_naoh'):
                if ID not in s:continue
                self.assertEqual(s[ID].phase,'l')
                self.assertAlmostEqual(s[ID].imass['Water'],s[ID].imass['NaOH'],places=8)
            gross=u['M1']._required_gross_naoh_kgph
            self.assertAlmostEqual(s['naoh_recycle'].imass['NaOH']+s['fresh_naoh_solid'].imass['NaOH'],gross,places=6)
            self.assertAlmostEqual(u['U2'].ins[0].imass['NaOH'],gross,places=6)
            self.assertAlmostEqual(u['EC1'].outs[0].imass['Water']+s['fresh_naoh_solid'].imass['Water'],gross,places=6)

    def test_component_mass_closes_purchased_cost_and_impact_ledgers(self):
        for system in self.systems:
            result=tea.evaluate_att_tea(system)
            applied=lca.apply_att_gwp(system,overrides=scenarios.lca_overrides())
            s=inventory._streams(system)
            solution=[s[ID] for ID in ('fresh_naoh_solid','leachate_naoh') if ID in s]
            for st in solution:
                self.assertAlmostEqual(st.cost,.405*st.imass['NaOH'],places=8)
                # GREET1 2025 chemical inventory replaces the former 1.12
                # per-kg-solute proxy. Independently check purchased solution mass.
                self.assertAlmostEqual(st.get_impact(lca.KEY),.9509748034185509*st.F_mass,places=8)
            contributions=lca.get_att_gwp_contributions(system,applied)
            ledger=next(r for r in contributions if r['item']=='NaOH makeup')
            dry=inventory._dry_feed_kgph(system)
            self.assertAlmostEqual(ledger['activity_per_kg_dry']*dry,
                                   sum(st.imass['NaOH'] for st in solution),places=8)
            self.assertAlmostEqual(sum(r['GWP_kgCO2e_per_kg_H2'] for r in contributions if not r['item'].startswith('TOTAL')),
                system.get_net_impact(lca.KEY)/system.operating_hours/s['h2_product'].imass['H2'],places=8)
            self.assertAlmostEqual(npv_at(result['tea'],independent_cash_flow(result['tea'],result['tea'].sales))/result['tea'].FCI,
                                   0.,delta=1e-6)

    def test_solution_energy_balances_use_the_existing_aqueous_reference(self):
        for system in self.systems:
            for row in inventory.get_att_unit_energy_balance(system):
                if row['unit'] in ('M1','U2','LC1','EC1'):
                    self.assertAlmostEqual(row['unexplained_MJ_per_kg_dry'],0.,delta=1e-7,msg=row['unit'])

    def test_six_scenario_dcf_and_whr_energy_accounting(self):
        for system in self.systems:
            ref=marine_tea.s1_reference(system)
            row,whr=marine_tea.evaluate_case(system,ref,'S2')
            delta=marine_lca.whr_gwp_change(system,whr)
            self.assertTrue(np.isfinite(row['MSP_USD_per_kg_H2']))
            self.assertAlmostEqual(npv_at(system.TEA,independent_cash_flow(system.TEA,system.TEA.sales))/system.TEA.FCI,
                                   0.,delta=1e-6)
            self.assertAlmostEqual(delta['delta_kgCO2e_per_h'],delta['pump_electricity_kgCO2e_per_h']
                -delta['avoided_steam_kgCO2e_per_h']-delta['avoided_U2_gas_kgCO2e_per_h'],places=8)
            enabled=any(u.ID=='LC1' for u in system.units)
            result=s3_run(enable_ree_recovery=enabled,system=system)
            self.assertTrue(result['boundary_flows_unchanged'])
            self.assertAlmostEqual(result['baseline_steam_kW'],result['remaining_steam_average_kW']+result['used_average_kW'],places=7)
            self.assertAlmostEqual(result['source_extracted_overlap_kW'],result['useful_steam_overlap_kW']+result['transfer_loss_overlap_kW'],places=7)
            self.assertLess(result['hxn_enthalpy_audit']['max_lifecycle_error_kW'],1e-5)
            self.assertLess(result['hxn_enthalpy_audit']['max_exchanger_error_kW'],1e-5)
            self.assertAlmostEqual(npv_at(system.TEA,independent_cash_flow(system.TEA,system.TEA.sales))/system.TEA.FCI,
                                   0.,delta=1e-6)
