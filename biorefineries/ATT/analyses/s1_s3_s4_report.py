# Bioindustrial-Park: BioSTEAM's Premier Biorefinery Models and Results
# Copyright (C) 2026-, Yu Zhou,
#                      Yalin Li <mailto.yalin.li@gmail.com>
#
# This module is under the UIUC open-source license. See
# github.com/BioSTEAMDevelopmentGroup/biosteam/blob/master/LICENSE.txt
# for license details.

"""
ATT S1 / S3 / S4 comprehensive report: final results, figures and the CCS + 45V/45Q screening, REO On and Off.

Run:  python -m biorefineries.ATT.analyses.s1_s3_s4_report --ccs-45v-workbook V.xlsx --ccs-45q-workbook Q.xlsx
Output (paths.output_dir('comprehensive_report'), replaced in place):
    ATT_S1_S3_S4_Comprehensive_Report.html   the report, figures embedded
    figures/<figure>.svg, .png (300 dpi), .pdf, .csv   every figure and its data
    diagrams/<case>.svg, .png, .pdf          BioSTEAM System.diagram of the S1 and S4 flowsheets
    report_values.json, validation.csv       the values shown and the reconciliation checks

Every number is computed here from the model of this checkout through the existing calculations, which are called and
not changed: S1 = scenarios.create + tea.evaluate_att_tea + lca.apply_att_gwp; S3 = s3_industrial.run on the S1
system; S4 = system.create_att_cement_system + s4_cement.evaluate_cement; discounted MSP components =
ree_tea_cases._snapshot; net GWP100 = avoided_emissions.calculate_avoided_emissions (main CI, beach decomposition
excluded); CCS and credits = s3_ccs.current_cases. S2 is not part of this report.
"""
import argparse
import base64
import csv
import json
import math
import shutil
from collections import defaultdict
from html import escape
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.colors import to_hex, to_rgb
from matplotlib.lines import Line2D
from matplotlib.patches import Patch, Rectangle

from biorefineries.ATT.analyses.paths import output_dir
from biorefineries.ATT.utils import load_assumptions

__all__ = ('collect', 'write_report', 'REPORT_NAME')

REPORT_NAME = 'ATT_S1_S3_S4_Comprehensive_Report.html'
MJ_PER_KWH = 3.6

# Display names: internal keys (S1, S3, S4) stay in code and file names only; every user-facing text uses 'name'.
SCENARIOS = {
    'S1': dict(name='Land-based ATT', short='Land-based\nATT', color='#0072B2',
               heat='No external waste heat'),
    'S3': dict(name='Calcium carbide industry', short='Calcium carbide\nindustry', color='#009E73',
               heat='Carbide-plant waste heat delivered as LP steam'),
    'S4': dict(name='Cement industry', short='Cement\nindustry', color='#D55E00',
               heat='Cement clinker-cooler heat; cement-dust lime'),
}
REO = (True, False)


def reo_label(ree):
    return 'REO On' if ree else 'REO Off'


def name(s):
    return SCENARIOS[s]['name']


# REO Off is hatched in every figure; REO On is solid. The hatch is a soft, semi-transparent white so the bar colour
# stays readable; the bar outline stays opaque white.
OFF_HATCH = '///'
OFF_HATCH_COLOR = (1.0, 1.0, 1.0, 0.35)
EDGE = 'white'
# Colours are those of the old S3 figures (analyses/s3_figures.py: energy_page_values, contribution_values and COL).
INK, MUTED, GRID = '#233746', '#5E6C76', '#D8E0E5'     # s3_figures COL ink, muted, line
KEY_GREY = INK                  # legend key for the hatch only; no data series uses it

# One colour per cost / GWP component in every figure. The same item keeps its colour in the MSP and GWP breakdowns
# (NaOH, other chemicals, natural gas, electricity, waste, CaCO3, REO).
COLORS = {
    'NaOH makeup': '#0072B2',                       # raw materials / chemicals; NaOH input
    'Other chemicals & water': '#66A8C7',           # COL whr; second shade of the raw-materials blue
    'Natural gas & steam': '#D55E00',               # heating / natural gas
    'Natural gas combustion': '#D55E00',            # natural gas combustion
    'Natural gas upstream supply': '#7B3294',       # upstream natural gas
    'Electricity & cooling': '#E6AB02',             # electricity / cooling; purchased electricity
    'Waste treatment & disposal': '#8C564B',        # waste treatment / disposal
    'Fixed operating costs': '#CC79A7',             # fixed operating costs
    'Capital, financing & taxes': '#5E3C99',        # capital / net financing
    'Waste-heat host burden': '#717B83',            # other costs / other emissions
    'CaCO3 revenue': '#00875A',                     # CaCO3 revenue
    'Avoided GCC production (CaCO3)': '#00875A',
    'REO revenue': '#A4AD39',                       # REO revenue
    'Avoided REO production': '#A4AD39',
    'Biogenic carbon storage': '#337766',           # COL storage
}
MSP_ORDER = ('NaOH makeup', 'Other chemicals & water', 'Natural gas & steam', 'Electricity & cooling',
             'Waste treatment & disposal', 'Fixed operating costs', 'Capital, financing & taxes',
             'CaCO3 revenue', 'REO revenue')
GWP_ORDER = ('NaOH makeup', 'Other chemicals & water', 'Natural gas combustion', 'Natural gas upstream supply',
             'Electricity & cooling', 'Waste treatment & disposal', 'Waste-heat host burden',
             'Biogenic carbon storage', 'Avoided GCC production (CaCO3)', 'Avoided REO production')
DEMAND = {'Drying (D0, D2)': '#0072B2', 'ATT reactor (U2)': '#8C564B', 'NaOH evaporation (EC1)': '#7B3294',
          'Other process heat': '#A7C7A3', 'Electricity': '#717B83'}
SUPPLY = {'Direct-fired natural-gas heat': '#D55E00', 'Boiler steam (natural gas)': '#CC79A7',
          'Internal heat recovery (HXN)': '#66A8C7', 'Waste heat': '#009E73', 'Electricity': '#E6AB02'}
ENERGY_LABEL = {('demand', 'Electricity'): 'Electricity (demand)', ('supply', 'Electricity'): 'Purchased electricity'}

plt.rcParams.update({
    'font.family': 'DejaVu Sans', 'font.size': 9.5, 'axes.labelsize': 9.5, 'axes.titlesize': 10.5,
    'axes.titleweight': 'bold', 'axes.edgecolor': GRID, 'axes.labelcolor': INK, 'text.color': INK,
    'xtick.color': INK, 'ytick.color': MUTED, 'axes.spines.top': False, 'axes.spines.right': False,
    'axes.spines.left': False, 'pdf.fonttype': 42, 'svg.fonttype': 'path', 'savefig.facecolor': 'white',
    'figure.facecolor': 'white', 'hatch.linewidth': 0.7, 'legend.frameon': False, 'legend.fontsize': 8.5})


# ---------------------------------------------------------------------------------------------------------------
# Model results
# ---------------------------------------------------------------------------------------------------------------

def _dcf_category(component, group):
    """Category of a discounted DCF component (ree_tea_cases._dcf_components rows)."""
    if component == 'REE product sales':
        return 'REO revenue'
    if component.startswith('CaCO3 sales:'):
        return 'CaCO3 revenue'
    if component == 'NaOH makeup':
        return 'NaOH makeup'
    if group == 'materials':
        return 'Other chemicals & water'
    if group == 'utilities':
        if (component in ('Utility: natural_gas', 'Utility: low_pressure_steam', 'Industrial WHR: avoided heat',
                          'Industrial WHR: heat purchase', 'Cement heat recovery: avoided LP steam')
                or component.startswith('Natural gas:')):
            return 'Natural gas & steam'
        if component in ('Utility: cooling_water', 'Utility: chilled_water', 'Electricity: modeled units',
                         'Industrial WHR: auxiliary electricity', 'Cement heat recovery: auxiliary electricity'):
            return 'Electricity & cooling'
    if group == 'waste':
        return 'Waste treatment & disposal'
    if group == 'fixed':
        return 'Fixed operating costs'
    if group in ('capital', 'financing', 'working_capital', 'tax'):
        return 'Capital, financing & taxes'
    raise ValueError(f'Unmapped DCF component {component!r} ({group})')


def _gwp_category(item):
    """Category of a GWP contribution (lca.get_att_gwp_contributions items); None for the total row."""
    if item.startswith('TOTAL'):
        return None
    if item == 'NaOH makeup':
        return 'NaOH makeup'
    if item in ('Ca(OH)2', 'Process water (D1)', 'HCl (31% solution)', 'Oxalic acid', 'Fossil oxalate CO2 (RO1)',
                'Cement slaking and wash water'):
        return 'Other chemicals & water'
    if item.endswith(': combustion'):
        return 'Natural gas combustion'
    if item.endswith(': upstream supply'):
        return 'Natural gas upstream supply'
    if item.startswith('Electricity:') or item == 'Cement heat recovery: auxiliary electricity':
        return 'Electricity & cooling'
    if item in ('Wastewater treatment', 'Landfill: solid residues', 'Purge neutralization (H2SO4)',
                'Leachate neutralization (NaOH)', 'Fossil oxalate CO2 from wastewater treatment',
                'Fossil CO2 from roaster capture residue disposal'):
        return 'Waste treatment & disposal'
    if item.startswith('Biogenic carbon stored'):
        return 'Biogenic carbon storage'
    if item == 'Cement heat recovery: avoided LP steam':
        return 'avoided boiler natural gas'
    raise ValueError(f'Unmapped GWP contribution {item!r}')


def _demand_group(unit):
    if unit in ('D0', 'D2'):
        return 'Drying (D0, D2)'
    if unit == 'U2':
        return 'ATT reactor (U2)'
    if unit == 'EC1':
        return 'NaOH evaporation (EC1)'
    return 'Other process heat'


def _energy(system, h2, auxiliary_kW, waste_process_kW, displaced_steam_kW):
    """Process-heat demand and its supply [MJ/kg dry], and the external energy of the EROI."""
    from biorefineries.ATT.analyses import inventory
    dry = inventory._dry_feed_kgph(system)
    U = {r['item']: r['per_kg_dry'] for r in inventory.get_att_purchased_utilities(system)}
    rows = inventory.get_att_unit_energy(system)
    demand = dict.fromkeys(DEMAND, 0.)
    other_units = set()
    for r in rows:
        if r['unit'] != 'HXN' and r['kind'] == 'heating':
            group = _demand_group(r['unit'])
            demand[group] += r['process_duty_MJ_per_kg_dry']
            if group == 'Other process heat':
                other_units.add(r['unit'])
    heat_demand = sum(demand.values())
    hxn = -sum(r['process_duty_MJ_per_kg_dry'] for r in rows
               if r['unit'] == 'HXN' and r['agent'] == 'low_pressure_steam')
    electricity = U['Electricity: total'] * MJ_PER_KWH + auxiliary_kW * MJ_PER_KWH / dry
    demand['Electricity'] = electricity
    waste = waste_process_kW * MJ_PER_KWH / dry
    steam_process = U['LP steam: process heat']
    if waste > steam_process * (1 + 1e-9) + 1e-12:
        raise ValueError('Waste heat delivered exceeds the LP steam process heat it replaces')
    supply = {'Direct-fired natural-gas heat': U['Direct-fired natural gas: process heat'],
              'Boiler steam (natural gas)': max(steam_process - waste, 0.),
              'Internal heat recovery (HXN)': hxn, 'Waste heat': waste, 'Electricity': electricity}
    eta_burner = float(inventory._NG['burner_efficiency'])
    eta_boiler = float(inventory._LCA['steam_boiler_efficiency'])
    fired_fuel = U['Direct-fired natural gas: fuel input (LHV)']
    steam_utility_kW = U['LP steam: utility heat incl. 5 % loss'] * dry / MJ_PER_KWH
    remaining = steam_utility_kW - displaced_steam_kW
    if remaining < -1e-6 * max(1., steam_utility_kW):
        raise ValueError('Displaced LP steam exceeds the purchased LP steam')
    boiler_fuel = max(remaining, 0.) / eta_boiler * MJ_PER_KWH / dry
    h2_lhv = 120.0 * h2 / dry       # headline_results.H2_LHV_MJ_PER_KG
    external = fired_fuel + boiler_fuel + electricity
    return dict(dry_kgph=dry, demand=demand, supply=supply, other_units=sorted(other_units),
                heat_demand=heat_demand, heat_supply=sum(v for k, v in supply.items() if k != 'Electricity'),
                fired_fuel=fired_fuel, boiler_fuel=boiler_fuel, electricity=electricity, external=external,
                h2_lhv=h2_lhv, eroi=h2_lhv / external, waste_heat=waste, hxn=hxn,
                burner_efficiency=eta_burner, boiler_efficiency=eta_boiler,
                fired_fuel_kW=fired_fuel * dry / MJ_PER_KWH, boiler_fuel_kW=boiler_fuel * dry / MJ_PER_KWH,
                electricity_kW=electricity * dry / MJ_PER_KWH, waste_heat_kW=waste_process_kW)


def _gwp(contributions, factors, h2, increments=()):
    """Process GWP100 by category [kg CO2e/kg H2]; avoided boiler fuel is netted into natural gas once."""
    parts = defaultdict(float)
    avoided = 0.
    for r in contributions:
        category = _gwp_category(r['item'])
        if category == 'avoided boiler natural gas':
            avoided -= r['GWP_kgCO2e_per_kg_H2']
        elif category:
            parts[category] += r['GWP_kgCO2e_per_kg_H2']
    for category, value in increments:
        if category == 'avoided boiler natural gas':
            avoided += value
        else:
            parts[category] += value
    share = factors['natural_gas_combustion'] / (factors['natural_gas_combustion'] + factors['natural_gas_upstream'])
    parts['Natural gas combustion'] -= avoided * share
    parts['Natural gas upstream supply'] -= avoided * (1 - share)
    return dict(parts), avoided


def _case(scenario, ree, system, msp, tea_result, dcf_rows, process_gwp, gwp_parts, credits, energy, h2, **extra):
    from biorefineries.ATT.analyses import inventory, lca
    streams = inventory._streams(system)
    extra['residue_kgph'] = streams['att_residue_untracked'].F_mass
    # Stored-carbon credit by landfill stream [kg CO2e/kg H2]; lca.apply_att_gwp credits their sum.
    credit = 1.0 if lca._LCA['carbon_storage']['credit_stored_carbon'] else 0.0
    extra['storage_by_stream'] = {
        ID: -credit * lca._stored_carbon_kgph(system, (ID,)) * 44.0095 / 12.011 / h2
        for ID in lca._LCA['waste_management']['landfill_streams']}
    if ree:
        units = inventory._units(system)
        leach = units['LC1']
        ash = sum(leach._solids(leach.ins[0]).values())
        product = streams['ree_product']
        extra['reo_balance'] = dict(
            ash_kgph=ash, product_kgph=product.F_mass, reo_kgph=product.imass['REO'],
            cao_kgph=product.imass['CaO'], dissolved_ca_kmolph=leach.calcium_dissolved_kmolph,
            precipitated_ca_kmolph=units['LC2'].calcium_precipitated_kmolph)
    msp_parts = defaultdict(float)
    for r in dcf_rows:
        msp_parts[_dcf_category(r['component'], r['group'])] += r['usd_per_kg_H2']
    gwp_parts = dict(gwp_parts)
    gwp_parts['Avoided GCC production (CaCO3)'] = -credits['avoided_gcc_production_emissions']
    gwp_parts['Avoided REO production'] = -credits['avoided_reo_production_emissions']
    t = tea_result['tea']
    return dict(scenario=scenario, ree=ree, dry_kgph=inventory._dry_feed_kgph(system), h2_kgph=h2,
                operating_hours=float(system.operating_hours), msp=msp, msp_parts=dict(msp_parts),
                msp_parts_sum=sum(msp_parts.values()), process_gwp=process_gwp, net_gwp=credits['main_CI'],
                gcc_credit=credits['avoided_gcc_production_emissions'],
                reo_credit=credits['avoided_reo_production_emissions'], gwp_parts=gwp_parts,
                gwp_parts_sum=sum(gwp_parts.values()), energy=energy, eroi=energy['eroi'],
                FCI_usd=float(t.FCI), AOC_usd_per_year=float(t.AOC),
                tea_settings=dict(IRR=t.IRR, duration=list(t.duration), income_tax=t.income_tax,
                                  depreciation=str(t.depreciation), finance_fraction=t.finance_fraction,
                                  finance_interest=t.finance_interest, finance_years=t.finance_years), **extra)


def _unlisted_feed_rows(system, result, h2, prefix, label):
    """Discounted DCF row for priced feeds that tea._opex_table does not list (S4 slaking water, priced by
    s4_cement.evaluate_cement and included in the TEA, hence in the MSP)."""
    from biorefineries.ATT.analyses.ree_tea_cases import _dcf_components
    hours = float(system.operating_hours)
    annual = sum(float(s.cost) for s in system.feeds if s.ID.startswith(prefix)) * hours
    if not annual:
        return []
    ledger = [dict(item=label, category='materials', cost_group='materials', USD_per_yr=annual)]
    rows, _, _ = _dcf_components(result['tea'], ledger, h2 * hours)
    return [r for r in rows if r['component'] == label]


def _diagram(system, stem):
    stem.parent.mkdir(parents=True, exist_ok=True)
    for fmt in ('svg', 'png', 'pdf'):
        system.diagram(kind='cluster', file=str(stem), format=fmt, display=False)
    return stem.with_suffix('.svg')


def collect(workbook_v, workbook_q, diagram_dir=None):
    """Run S1, S3 and S4 (REO On and Off) and the CCS + 45V/45Q screening; return the report values."""
    from biorefineries.ATT.analyses import avoided_emissions, inventory, lca, scenarios, tea, s3_ccs
    from biorefineries.ATT.analyses.ree_tea_cases import _snapshot
    from biorefineries.ATT.analyses.s3_industrial import run as s3_run
    from biorefineries.ATT.analyses.s4_cement import _capacity_row, evaluate_cement
    from biorefineries.ATT.system import create_att_cement_system
    from biorefineries.ATT.units._cement import CEMENT, CementLimePreparation, active_lime_supply_kgph

    def credits_of(system, gwp, gcc):
        return avoided_emissions.calculate_avoided_emissions(
            system, original_ci=gwp, include_gcc=gcc, include_decomposition=False)['per_kg_h2']

    cases, diagrams = {}, {}
    for ree in REO:
        tag = 'reo_on' if ree else 'reo_off'
        # S1: the land-based process without external waste heat.
        land = scenarios.create(ree_recovery=ree)
        hours = float(land.operating_hours)
        h2 = float(inventory._streams(land)['h2_product'].imass['H2'])
        r1 = tea.evaluate_att_tea(land)
        dcf1 = _snapshot(land, r1, 'S1', ree)[3]
        applied = lca.apply_att_gwp(land, overrides=scenarios.lca_overrides())
        contributions = lca.get_att_gwp_contributions(land, applied)
        gwp1 = land.get_net_impact(lca.KEY) / (h2 * hours)
        parts1, _ = _gwp(contributions, applied['factors'], h2)
        cases['S1', ree] = _case('S1', ree, land, r1['msp'], r1, dcf1, gwp1, parts1, credits_of(land, gwp1, True),
                                 _energy(land, h2, 0., 0., 0.), h2)
        if diagram_dir is not None:
            diagrams['S1', ree] = _diagram(land, Path(diagram_dir) / f'S1_land_{tag}')
        # S3: the same process; carbide-plant heat replaces purchased LP steam (accounting layer).
        c = s3_run(system=land, return_tea=True)
        r3 = c['tea_result']
        dcf3 = _snapshot(land, r3, 'S3', ree)[3]
        gwp3 = c['s3_GWP_kg_per_kg_H2']
        parts3, _ = _gwp(contributions, applied['factors'], h2, increments=(
            ('avoided boiler natural gas', c['avoided_emissions_kg_per_hour'] / h2),
            ('Electricity & cooling', c['auxiliary_emissions_kg_per_hour'] / h2),
            ('Waste-heat host burden', c['heat_burden_kg_per_hour'] / h2)))
        cases['S3', ree] = _case(
            'S3', ree, land, c['s3_MSP_usd_per_kg_H2'], r3, dcf3, gwp3, parts3, credits_of(land, gwp3, True),
            _energy(land, h2, c['auxiliary_average_kW'], c['process_heat_equivalent_average_kW'],
                    c['used_average_kW']), h2,
            heat=dict(available_kW=c['available_kW'], feasible_kW=c['feasible_overlap_kW'],
                      extracted_kW=c['source_extracted_overlap_kW'], loss_kW=c['transfer_loss_overlap_kW'],
                      delivered_overlap_kW=c['useful_steam_overlap_kW'], overlap=c['overlap_fraction'],
                      effectiveness=c['configuration']['effectiveness'], approach_K=c['configuration']['approach_C'],
                      process_kW=c['process_heat_equivalent_average_kW'],
                      used_steam_kW=c['used_average_kW'], unused_kW=c['unused_overlap_kW'],
                      baseline_steam_kW=c['baseline_steam_kW'], remaining_steam_kW=c['remaining_steam_average_kW'],
                      auxiliary_kW=c['auxiliary_average_kW']))
        # S4: the cement-plant flowsheet.
        cement = create_att_cement_system(ree_recovery=ree)
        r4, applied4, heat = evaluate_cement(cement)
        h4 = float(inventory._streams(cement)['h2_product'].imass['H2'])
        dcf4 = _snapshot(cement, r4, 'S4', ree)[3] + _unlisted_feed_rows(
            cement, r4, h4, 'slaking_water_', 'Cement slaking and wash water')
        gwp4 = cement.get_net_impact(lca.KEY) / (h4 * float(cement.operating_hours))
        contributions = lca.get_att_gwp_contributions(cement, applied4)
        parts4, _ = _gwp(contributions, applied4['factors'], h4)
        cap = _capacity_row(cement, heat, ree)
        formed = cap['new_C1_CaCO3_kg_per_h'] + cap['new_SCRUB_CaCO3_kg_per_h']
        chems = inventory._streams(cement)['lime'].chemicals
        stored = 1.0 if lca._LCA['carbon_storage']['credit_stored_carbon'] else 0.0
        storage = (-stored * lca._stored_carbon_kgph(cement, ('caco3_cake', 'scrubber_cake'))      # C1 and SCRUB cakes
                   * 44.0095 / 12.011 / h4)
        lime_used = sum(u.gross_active_kgph for u in cement.units if isinstance(u, CementLimePreparation))
        cases['S4', ree] = _case(
            'S4', ree, cement, r4['msp'], r4, dcf4, gwp4, parts4, credits_of(cement, gwp4, True),
            _energy(cement, h4, heat['auxiliary_kW'], heat['used_kW'], heat['displaced_steam_kW']), h4,
            heat=dict(used_kW=heat['used_kW'], cap_kW=float(CEMENT['heat']['maximum_process_kW']),
                      delivered_available_kW=heat['gross_kW'] * float(CEMENT['heat']['delivery_fraction']),
                      displaced_steam_kW=heat['displaced_steam_kW'], remaining_steam_kW=heat['remaining_steam_kW'],
                      auxiliary_kW=heat['auxiliary_kW']),
            mineral_storage=storage, biogenic_carbonate_kgph=formed,
            mineral_co2_kgph=formed * chems.CO2.MW / chems.CaCO3.MW,
            brine_kgph=cap['cement_brine_kg_per_h'], kcl_kgph=cap['cement_brine_KCl_kg_per_h'],
            lime=dict(used_kgph=lime_used, available_kgph=active_lime_supply_kgph(),
                      unused_kgph=active_lime_supply_kgph() - lime_used))
        if diagram_dir is not None:
            diagrams['S4', ree] = _diagram(cement, Path(diagram_dir) / f'S4_cement_{tag}')

    raw = s3_ccs.current_cases(workbook_v, workbook_q, scenarios=tuple(SCENARIOS))
    ccs, method = {}, None
    for scenario, rows in raw.items():
        for r in rows:
            ree = r['case'].strip().upper().endswith(' ON')
            v, q = r['policies']['45V'], r['policies']['45Q']
            ccs[scenario, ree] = dict(
                baseline_msp=r['baseline']['msp'], baseline_gwp=r['baseline']['gwp'],
                gcc=r['baseline']['gcc'], reo=r['baseline']['reo'], ng_co2=r['common']['ng'],
                captured=r['captured'], ccs_msp=r['msp'], ccs_gwp=r['gwp'], added_cost=r['added_cost'],
                storage_added_back=v['storage_added_back'], ci_adjustment=r['baseline']['ci_adjustment'],
                ci=v['ci'], tier=v['tier'], v_base_rate=v['base_rate'], v_annual_rate=v['annual_rate'],
                v_levelized=v['levelized'], v_msp=v['msp'], q_t=q['annual_stored_t'],
                q_threshold=q['threshold'], q_met=bool(q['threshold_met']), q_levelized=q['levelized'],
                q_msp=q['msp'], lower='45V' if v['msp'] < q['msp'] else '45Q')
            c = r['common']
            method = dict(efficiency=c['efficiency'], capture_cost=c['capture_cost'],
                          transport_cost=c['transport_cost'], storage_cost=c['storage_cost'],
                          capture_ef=c['capture_ef'], transport_storage_ef=c['transport_storage_ef'],
                          discount_rate=c['discount_rate'], lifetime=c['lifetime'],
                          v_duration=v['duration'], q_duration=q['duration'], pwa=bool(v['pwa'] and q['pwa']),
                          multiplier=v['multiplier'], q_base_rate=q['base_rate'], q_threshold=q['threshold'])
    # Sensitivity analysis: separate cases, built after the main results; nothing above depends on it.
    from biorefineries.ATT.analyses import scale_price_sensitivity
    return dict(cases=cases, ccs=ccs, ccs_method=method, diagrams=diagrams,
                ash_fraction=float(load_assumptions('att.yaml')['att']['feed_preparation']['presscake_ash_wt_frac_dry']),
                sensitivity=scale_price_sensitivity.run())


# ---------------------------------------------------------------------------------------------------------------
# Reconciliation
# ---------------------------------------------------------------------------------------------------------------

def validate(data):
    """Reconcile every shown value with its source; raise on any failure."""
    checks = []

    def check(name, actual, expected, atol=1e-9, rtol=1e-9):
        ok = math.isclose(actual, expected, abs_tol=atol, rel_tol=rtol)
        checks.append(dict(check=name, actual=actual, expected=expected, difference=actual - expected,
                           status='PASS' if ok else 'FAIL'))

    cases, ccs = data['cases'], data['ccs']
    first = cases['S1', True]
    for (s, ree), c in cases.items():
        label = f'{name(s)} {reo_label(ree)}'
        check(f'{label}: dry feed equals the common feed', c['dry_kgph'], first['dry_kgph'], rtol=1e-9)
        check(f'{label}: H2 equals the common H2 output', c['h2_kgph'], first['h2_kgph'], rtol=1e-8)
        check(f'{label}: discounted MSP components sum to the MSP', c['msp_parts_sum'], c['msp'], atol=1e-7, rtol=0)
        check(f'{label}: storage credit by landfill stream sums to the GWP100 storage component',
              sum(c['storage_by_stream'].values()), c['gwp_parts']['Biogenic carbon storage'], atol=1e-9, rtol=0)
        if s == 'S4':
            check(f'{label}: storage from new biogenic carbonate', c['mineral_storage'],
                  -c['mineral_co2_kgph'] / c['h2_kgph'])
            check(f'{label}: C1 and SCRUB cake storage = storage from new biogenic carbonate',
                  c['storage_by_stream']['caco3_cake'] + c['storage_by_stream']['scrubber_cake'], c['mineral_storage'],
                  atol=1e-9, rtol=0)
        if s == 'S3':
            h = c['heat']
            check(f'{label}: waste heat unused = available - extracted', h['unused_kW'],
                  h['available_kW'] - h['extracted_kW'], atol=1e-9, rtol=1e-9)
            check(f'{label}: waste heat delivered = extracted - transfer loss', h['delivered_overlap_kW'],
                  h['extracted_kW'] - h['loss_kW'], atol=1e-9, rtol=1e-9)
            check(f'{label}: waste heat transfer loss = (1 - effectiveness) x extracted', h['loss_kW'],
                  (1 - h['effectiveness']) * h['extracted_kW'], atol=1e-9, rtol=1e-9)
            check(f'{label}: extracted waste heat within the temperature-feasible heat',
                  min(h['feasible_kW'] - h['extracted_kW'], 0.), 0., atol=1e-9, rtol=0)
            check(f'{label}: LP steam delivered (ATT-hour average) = delivered during overlap x overlap',
                  h['used_steam_kW'], h['delivered_overlap_kW'] * h['overlap'], atol=1e-9, rtol=1e-9)
            check(f'{label}: waste heat in the energy figure = process-heat equivalent of the LP steam delivered',
                  c['energy']['waste_heat_kW'], h['process_kW'], atol=1e-9, rtol=1e-9)
        check(f'{label}: GWP100 components sum to net GWP100 (main CI)', c['gwp_parts_sum'], c['net_gwp'],
              atol=1e-9, rtol=0)
        check(f'{label}: net GWP100 = process GWP100 - GCC - REO credits', c['net_gwp'],
              c['process_gwp'] - c['gcc_credit'] - c['reo_credit'], atol=1e-9, rtol=0)
        e = c['energy']
        check(f'{label}: process heat demand = heat supply', e['heat_supply'], e['heat_demand'], atol=1e-9, rtol=1e-9)
        check(f'{label}: CCS baseline MSP = report MSP', ccs[s, ree]['baseline_msp'], c['msp'], atol=1e-6, rtol=0)
        check(f'{label}: CCS baseline GWP100 = report net GWP100', ccs[s, ree]['baseline_gwp'], c['net_gwp'],
              atol=1e-6, rtol=0)
        k = ccs[s, ree]
        check(f'{label}: 45V storage add-back', k['storage_added_back'], -c['gwp_parts']['Biogenic carbon storage'])
        check(f'{label}: 45V screening CI', k['ci'],
              k['ccs_gwp'] + k['gcc'] + k['reo'] + k['storage_added_back'] + k['ci_adjustment'])
    sens = data['sensitivity']
    for level in sens['levels']:
        rows = [r for r in sens['scale'] if r['scale'] == level['key']]
        for r in rows:
            label = f"Sensitivity {level['label']}: {name(r['scenario'])} REO {r['REO']}"
            check(f'{label}: dry feed equals the level feed', r['dry_feed_kg_per_h'], rows[0]['dry_feed_kg_per_h'])
            check(f'{label}: H2 equals the level H2 output', r['H2_kg_per_h'], rows[0]['H2_kg_per_h'], rtol=1e-8)
            if level['key'] == 'combined':
                c = cases[r['scenario'], r['REO'] == 'On']
                check(f'{label}: reproduces the main MSP', r['MSP_USD_per_kg_H2'], c['msp'], atol=1e-6, rtol=0)
                check(f'{label}: reproduces the main net GWP100', r['net_GWP100_kgCO2e_per_kg_H2'], c['net_gwp'],
                      atol=1e-6, rtol=0)
    base_price = float(load_assumptions('tea.yaml')['caco3_sales']['price_usd_per_metric_ton'])
    for r in sens['price']:
        if r['CaCO3_price_USD_per_t'] == base_price:
            check(f"Sensitivity price {base_price:g} USD/t: {name(r['scenario'])} REO {r['REO']} reproduces the main MSP",
                  r['MSP_USD_per_kg_H2'], cases[r['scenario'], r['REO'] == 'On']['msp'], atol=1e-6, rtol=0)
    failed = [x for x in checks if x['status'] != 'PASS']
    if failed:
        raise ValueError(f'Report reconciliation failed: {failed}')
    return checks


# ---------------------------------------------------------------------------------------------------------------
# Figures
# ---------------------------------------------------------------------------------------------------------------

def _num(v, digits=2):
    return f'{v:,.{digits}f}'.replace('-', '−')


def _bar_style(ree, color):
    return dict(color=color, edgecolor=EDGE, linewidth=0.6, hatch=None if ree else OFF_HATCH,
                hatchcolor=OFF_HATCH_COLOR, zorder=3)


def _text_color(color):
    r, g, b = to_rgb(color)
    return 'white' if 0.2126 * r + 0.7152 * g + 0.0722 * b < 0.5 else INK


def _inbar(ax, x, y, text, color, fontsize=8):
    """Value label inside a bar segment, on a solid patch of the bar colour so it stays legible over the hatch."""
    ax.text(x, y, text, ha='center', va='center', fontsize=fontsize, color=_text_color(color), weight='bold',
            zorder=4, bbox=dict(boxstyle='square,pad=0.12', facecolor=color, edgecolor='none'))


def _display(label):
    return label.replace('CaCO3', 'CaCO₃')


def _off_key():
    return Patch(facecolor=KEY_GREY, edgecolor=EDGE, hatch=OFF_HATCH, hatchcolor=OFF_HATCH_COLOR,
                 label='REO Off (hatched)')


def _case_handles(scenarios=tuple(SCENARIOS)):
    return [Patch(facecolor=SCENARIOS[s]['color'], edgecolor=EDGE, linewidth=0.6, hatch=None if ree else OFF_HATCH,
                  hatchcolor=OFF_HATCH_COLOR, label=f"{name(s)} {reo_label(ree)}") for s in scenarios for ree in REO]


def _style_axis(ax, ylabel):
    ax.set_ylabel(ylabel)
    ax.axhline(0, color=MUTED, lw=0.8, zorder=2)
    ax.yaxis.grid(True, color=GRID, lw=0.6, zorder=0)
    ax.set_axisbelow(True)
    ax.tick_params(axis='both', length=0)


def _check_legend(fig, handles):
    """Every bar fill and hatch, and every marker, is in the legend, and every legend entry is in the figure."""
    bars = [p for ax in fig.axes for p in ax.patches if isinstance(p, Rectangle) and p.get_visible()
            and abs(p.get_height()) > 0 and abs(p.get_width()) > 0]
    used_fill = {to_hex(p.get_facecolor()) for p in bars}
    used_hatch = {p.get_hatch() or '' for p in bars}
    used_hatch_color = {to_hex(p.get_hatchcolor(), keep_alpha=True) for p in bars if p.get_hatch()}
    patches = [h for h in handles if isinstance(h, Patch)]
    legend_fill = {to_hex(h.get_facecolor()) for h in patches} - {KEY_GREY}
    legend_hatch = {h.get_hatch() or '' for h in patches}
    legend_hatch_color = {to_hex(h.get_hatchcolor(), keep_alpha=True) for h in patches if h.get_hatch()}
    problems = []
    if used_fill - legend_fill:
        problems.append(f'fills missing from legend: {sorted(used_fill - legend_fill)}')
    if legend_fill - used_fill:
        problems.append(f'legend fills not in figure: {sorted(legend_fill - used_fill)}')
    if used_hatch - legend_hatch - {''}:
        problems.append(f'hatches missing from legend: {used_hatch - legend_hatch}')
    if legend_hatch - used_hatch - {''}:
        problems.append(f'legend hatches not in figure: {legend_hatch - used_hatch}')
    if used_hatch_color != legend_hatch_color and (used_hatch_color or legend_hatch_color):
        problems.append(f'hatch colours differ: {used_hatch_color} vs {legend_hatch_color}')
    lines = [l for ax in fig.axes for l in ax.get_lines() if l.get_visible()]
    used_marks = {(l.get_marker(), l.get_linestyle() if l.get_marker() in ('None', None, '') else 'None',
                   to_hex(l.get_color())) for l in lines if l.get_label() and not l.get_label().startswith('_')}
    legend_marks = {(h.get_marker(), h.get_linestyle() if h.get_marker() in ('None', None, '') else 'None',
                     to_hex(h.get_color())) for h in handles if isinstance(h, Line2D)}
    if used_marks != legend_marks:
        problems.append(f'markers/lines differ: figure {used_marks} vs legend {legend_marks}')
    if problems:
        raise AssertionError('; '.join(problems))


class Figures:
    """Draw, check and export the report figures with their data."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.items = {}
        self.count = 0

    def save(self, fig, handles, slug, title, subtitle, rows, notes=()):
        _check_legend(fig, handles)
        self.count += 1
        name = f'fig{self.count:02d}_{slug}'
        for fmt, kw in (('svg', {}), ('png', dict(dpi=300)), ('pdf', {})):
            fig.savefig(self.directory / f'{name}.{fmt}', bbox_inches='tight', **kw)
        plt.close(fig)
        keys = list(dict.fromkeys(k for r in rows for k in r))
        with (self.directory / f'{name}.csv').open('w', newline='', encoding='utf-8') as file:
            writer = csv.DictWriter(file, fieldnames=keys)
            writer.writeheader()
            writer.writerows(rows)
        item = dict(name=name, number=self.count, title=title, subtitle=subtitle, notes=list(notes))
        self.items[slug] = item
        return item


def fig_overview(F, data, key, slug, title, subtitle, ylabel, digits, notes):
    cases = data['cases']
    fig, ax = plt.subplots(figsize=(6.2, 3.7))
    rows = []
    values = [cases[s, ree][key] for s in SCENARIOS for ree in REO]
    span = max(values) - min(0., min(values))
    for i, s in enumerate(SCENARIOS):
        for j, ree in enumerate(REO):
            v = cases[s, ree][key]
            x = i + (-0.2 if ree else 0.2)
            ax.bar(x, v, 0.38, **_bar_style(ree, SCENARIOS[s]['color']))
            ax.text(x, v + (0.015 * span if v >= 0 else -0.015 * span), _num(v, digits), ha='center',
                    va='bottom' if v >= 0 else 'top', fontsize=8.5, color=INK)
            rows.append(dict(scenario=SCENARIOS[s]['name'], reo=reo_label(ree), value=v, unit=ylabel))
    ax.set_xticks(range(len(SCENARIOS)), [SCENARIOS[s]['short'] for s in SCENARIOS])
    ax.set_xlim(-0.6, len(SCENARIOS) - 0.4)
    ax.set_ylim(min(0., min(values)) * 1.15, max(values) * 1.14)
    _style_axis(ax, ylabel)
    handles = _case_handles()
    ax.legend(handles=handles, ncol=3, loc='upper center', bbox_to_anchor=(0.5, -0.2), fontsize=8)
    return F.save(fig, handles, slug, title, subtitle, rows, notes)


def fig_breakdown(F, data, s, kind):
    """Discounted MSP (kind='msp') or GWP100 (kind='gwp') components of one scenario, REO On and Off."""
    cases = data['cases']
    order = MSP_ORDER if kind == 'msp' else GWP_ORDER
    parts_key, net_key = ('msp_parts', 'msp') if kind == 'msp' else ('gwp_parts', 'net_gwp')
    unit = 'USD/kg H₂' if kind == 'msp' else 'kg CO₂e/kg H₂'
    shown = [k for k in order if any(abs(cases[s, ree][parts_key].get(k, 0.)) > 1e-9 for ree in REO)]
    for ree in REO:
        unknown = set(cases[s, ree][parts_key]) - set(order)
        if unknown:
            raise ValueError(f'Components without a colour: {unknown}')
    fig, ax = plt.subplots(figsize=(7.2, 4.6))
    span = max(sum(v for v in cases[s, ree][parts_key].values() if v > 0)
               - sum(v for v in cases[s, ree][parts_key].values() if v < 0) for ree in REO)
    rows = []
    for x, ree in enumerate(REO):
        c = cases[s, ree]
        pos = neg = 0.
        for k in shown:
            v = c[parts_key].get(k, 0.)
            if abs(v) <= 1e-9:
                continue
            bottom = pos if v > 0 else neg
            ax.bar(x, v, 0.5, bottom=bottom, **_bar_style(ree, COLORS[k]))
            if abs(v) >= 0.045 * span:
                _inbar(ax, x, bottom + v / 2, _num(v), COLORS[k])
            if v > 0:
                pos += v
            else:
                neg += v
            rows.append(dict(scenario=SCENARIOS[s]['name'], reo=reo_label(ree), component=k, value=v, unit=unit))
        net = c[net_key]
        ax.plot([x + 0.36], [net], marker='D', ms=7, color=INK, ls='none', zorder=5, label='Net')
        ax.plot([x + 0.25, x + 0.36], [net, net], color=INK, lw=1, zorder=5)
        ax.text(x + 0.43, net, f'Net {_num(net, 3)}', va='center', fontsize=8.5, weight='bold')
        ax.text(x, pos + 0.02 * span, f'+{_num(pos)}', ha='center', va='bottom', fontsize=8, color=MUTED)
        if neg < 0:
            ax.text(x, neg - 0.02 * span, _num(neg), ha='center', va='top', fontsize=8, color=MUTED)
        rows.append(dict(scenario=SCENARIOS[s]['name'], reo=reo_label(ree), component='Net (model value)',
                         value=net, unit=unit))
        rows.append(dict(scenario=SCENARIOS[s]['name'], reo=reo_label(ree), component='Sum of components',
                         value=c[parts_key + '_sum'], unit=unit))
    ax.set_xticks([0, 1], [reo_label(r) for r in REO])
    ax.set_xlim(-0.5, 1.95)
    lo = min(sum(v for v in cases[s, ree][parts_key].values() if v < 0) for ree in REO)
    hi = max(sum(v for v in cases[s, ree][parts_key].values() if v > 0) for ree in REO)
    ax.set_ylim(lo - 0.1 * span, hi + 0.1 * span)
    _style_axis(ax, unit)
    handles = ([Patch(facecolor=COLORS[k], edgecolor=EDGE, label=_display(k)) for k in shown] + [_off_key()]
               + [Line2D([], [], marker='D', ms=7, color=INK, ls='none',
                         label='Net MSP' if kind == 'msp' else 'Net GWP100')])
    # The connector line is a pointer to the label, not a data series.
    for line in ax.get_lines():
        if line.get_marker() in ('None', None, ''):
            line.set_label('_connector')
    ax.legend(handles=handles, loc='center left', bbox_to_anchor=(1.0, 0.5))
    if kind == 'msp':
        title = 'Discounted cash-flow MSP breakdown'
        subtitle = 'Costs positive, coproduct revenues negative; the diamond is the MSP'
        slug = f'{s}_msp_breakdown'
    else:
        title = 'GWP100 breakdown'
        subtitle = 'Burdens positive, credits negative; the diamond is the net GWP100 (main CI)'
        slug = f'{s}_gwp_breakdown'
    return F.save(fig, handles, slug, title, subtitle, rows)


def fig_energy(F, data, s):
    cases = data['cases']
    fig, axes = plt.subplots(1, 2, figsize=(10.2, 4.6))
    rows = []
    for ax, (basis, unit) in zip(axes, (('h2', 'MJ/kg H₂'), ('dry', 'MJ/kg dry Sargassum'))):
        totals = []
        for i, ree in enumerate(REO):
            e = cases[s, ree]['energy']
            factor = e['dry_kgph'] / cases[s, ree]['h2_kgph'] if basis == 'h2' else 1.
            for j, (side, groups, palette) in enumerate((('Demand', e['demand'], DEMAND),
                                                         ('Supply', e['supply'], SUPPLY))):
                x = 2.2 * i + 0.85 * j
                bottom = 0.
                total = sum(groups.values()) * factor
                totals.append(total)
                for k, color in palette.items():
                    v = groups[k] * factor
                    if v <= 1e-9:
                        continue
                    ax.bar(x, v, 0.72, bottom=bottom, **_bar_style(ree, color))
                    if v >= 0.06 * total:
                        _inbar(ax, x, bottom + v / 2, _num(v, 1), color, fontsize=7.5)
                    bottom += v
                    rows.append(dict(scenario=SCENARIOS[s]['name'], reo=reo_label(ree), basis=unit, side=side,
                                     item=k, value=v))
                ax.text(x, total * 1.01, _num(total, 1), ha='center', va='bottom', fontsize=8, weight='bold')
        ax.set_xticks([0, 0.85, 2.2, 3.05], ['Demand', 'Supply', 'Demand', 'Supply'])
        for i, ree in enumerate(REO):
            ax.text(2.2 * i + 0.425, -0.105, reo_label(ree), transform=ax.get_xaxis_transform(), ha='center',
                    va='top', fontsize=9, weight='bold')
        ax.set_ylim(0, max(totals) * 1.12)
        ax.set_title(('A  Hydrogen basis' if basis == 'h2' else 'B  Dry Sargassum basis'), loc='left')
        _style_axis(ax, unit)
    handles = ([Patch(facecolor=c, edgecolor=EDGE, label=ENERGY_LABEL.get(('demand', k), k)) for k, c in DEMAND.items()]
               + [Patch(facecolor=c, edgecolor=EDGE, label=ENERGY_LABEL.get(('supply', k), k)) for k, c in SUPPLY.items()]
               + [_off_key()])
    used = {to_hex(p.get_facecolor()) for ax in axes for p in ax.patches}
    handles = [h for h in handles if to_hex(h.get_facecolor()) in used or h.get_hatch()]
    fig.legend(handles=handles, loc='upper center', ncol=4, bbox_to_anchor=(0.5, -0.02))
    fig.subplots_adjust(wspace=0.28)
    e0 = cases[s, True]['energy']
    other = ', '.join(e0['other_units']) or 'none'
    return F.save(fig, handles, f'{s}_energy', 'Heat duty and energy supply',
                  'Process heat demand by unit, plus electricity, against the energy that supplies it',
                  rows, notes=(f'Other process heat: {other}.',))


def fig_ccs_msp(F, data):
    ccs = data['ccs']
    stages = (('Baseline', 'baseline_msp'), ('+ CCS', 'ccs_msp'), ('+ CCS\n+ 45V', 'v_msp'), ('+ CCS\n+ 45Q', 'q_msp'))
    fig, axes = plt.subplots(1, 3, figsize=(11.5, 4.4), sharey=True)
    values = [ccs[s, ree][k] for s in SCENARIOS for ree in REO for _, k in stages]
    lo, hi = min(0., min(values)), max(values)
    span = hi - lo
    rows = []
    for ax, s in zip(axes, SCENARIOS):
        for i, (stage, key) in enumerate(stages):
            for ree in REO:
                k = ccs[s, ree]
                v = k[key]
                x = i + (-0.19 if ree else 0.19)
                ax.bar(x, v, 0.36, **_bar_style(ree, SCENARIOS[s]['color']))
                ax.text(x, v + (0.012 * span if v >= 0 else -0.012 * span), _num(v),
                        ha='center', va='bottom' if v >= 0 else 'top', fontsize=7.2, color=INK, rotation=90)
                if key in ('v_msp', 'q_msp') and k['lower'] == ('45V' if key == 'v_msp' else '45Q'):
                    ax.plot([x], [max(v, 0.) + (0.155 if v >= 0 else 0.04) * span], marker='*', ms=10, color=INK,
                            ls='none', zorder=5, label='Lower')
                rows.append(dict(scenario=SCENARIOS[s]['name'], reo=reo_label(ree), stage=stage.replace('\n', ' '),
                                 msp_usd_per_kg_H2=v,
                                 lower_msp_credit=k['lower'] if key in ('v_msp', 'q_msp') else ''))
        ax.set_xticks(range(len(stages)), [st for st, _ in stages])
        ax.set_title(SCENARIOS[s]['name'], color=INK)
        _style_axis(ax, 'MSP (USD/kg H₂)' if s == 'S1' else '')
        if s != 'S1':
            ax.set_ylabel('')
    axes[0].set_ylim(lo - 0.17 * span, hi + 0.2 * span)
    handles = _case_handles() + [Line2D([], [], marker='*', ms=10, color=INK, ls='none',
                                         label='Lower MSP of 45V and 45Q (mutually exclusive)')]
    fig.legend(handles=handles, loc='lower center', ncol=4, bbox_to_anchor=(0.5, -0.12))
    fig.subplots_adjust(wspace=0.08)
    negative = [f"{name(s)} {reo_label(ree)} + CCS + {p}" for s in SCENARIOS for ree in REO
                for p, key in (('45V', 'v_msp'), ('45Q', 'q_msp')) if ccs[s, ree][key] < 0]
    notes = [f"Negative values are shown as calculated, not clipped: {', '.join(negative)} (the levelized credit "
             "exceeds the CCS MSP)."] if negative else []
    none = [f"{name(s)} {reo_label(ree)}" for s in SCENARIOS for ree in REO if not ccs[s, ree]['v_annual_rate']]
    if none:
        notes.append(f"No 45V credit for {', '.join(none)}: the CI after CCS is above 4.0 kg CO₂e/kg H₂, so "
                     "+ CCS + 45V equals + CCS.")
    return F.save(fig, handles, 'ccs_msp', 'MSP from baseline to CCS and credits',
                  'Baseline → + CCS → + CCS + 45V or + CCS + 45Q; the star marks the lower-MSP credit', rows, notes)


def fig_ccs_gwp(F, data):
    ccs = data['ccs']
    stages = (('Baseline', 'baseline_gwp'), ('+ CCS', 'ccs_gwp'))
    fig, axes = plt.subplots(1, 3, figsize=(9.6, 4.0), sharey=True)
    values = [ccs[s, ree][k] for s in SCENARIOS for ree in REO for _, k in stages]
    lo, hi = min(0., min(values)), max(values)
    span = hi - lo
    rows = []
    for ax, s in zip(axes, SCENARIOS):
        for i, (stage, key) in enumerate(stages):
            for ree in REO:
                v = ccs[s, ree][key]
                x = i + (-0.19 if ree else 0.19)
                ax.bar(x, v, 0.36, **_bar_style(ree, SCENARIOS[s]['color']))
                ax.text(x, v + (0.012 * span if v >= 0 else -0.012 * span), _num(v), ha='center',
                        va='bottom' if v >= 0 else 'top', fontsize=8, color=INK)
                rows.append(dict(scenario=SCENARIOS[s]['name'], reo=reo_label(ree), stage=stage,
                                 net_gwp100_kgCO2e_per_kg_H2=v))
        ax.set_xticks(range(len(stages)), [st for st, _ in stages])
        ax.set_xlim(-0.6, 1.6)
        ax.set_title(SCENARIOS[s]['name'])
        _style_axis(ax, 'Net GWP100 (kg CO₂e/kg H₂)' if s == 'S1' else '')
        if s != 'S1':
            ax.set_ylabel('')
    axes[0].set_ylim(lo - 0.1 * span, hi + 0.12 * span)
    handles = _case_handles()
    fig.legend(handles=handles, loc='lower center', ncol=6, bbox_to_anchor=(0.5, -0.1), fontsize=8)
    fig.subplots_adjust(wspace=0.08)
    return F.save(fig, handles, 'ccs_gwp', 'Net GWP100 before and after CCS',
                  '45V and 45Q are financial credits; they do not change GWP100', rows)


def fig_45v(F, data):
    ccs = data['ccs']
    order = [(s, ree) for s in SCENARIOS for ree in REO]
    fig, ax = plt.subplots(figsize=(11.0, 4.6))
    rows = []
    cis = [ccs[c]['ci'] for c in order]
    lo, hi = min(0., min(cis)) - 0.35, max(max(cis), 4.0) * 1.35 + 1.0
    for y, (s, ree) in enumerate(order):
        k = ccs[s, ree]
        ax.barh(y, k['ci'], 0.62, **_bar_style(ree, SCENARIOS[s]['color']))
        credit = k['v_annual_rate']
        text = (f"CI {_num(k['ci'], 3)}  →  {_num(credit)} USD/kg H₂ credit (tier {k['tier']:g})" if credit
                else f"CI {_num(k['ci'], 3)}  →  no credit")
        if k['tier'] == 1.0:
            text += f";  {_num(0.45 - k['ci'], 3)} below 0.45"
        ax.text(max(k['ci'], 0.) + 0.08, y, text, va='center', fontsize=8, zorder=6,
                bbox=dict(boxstyle='square,pad=0.15', facecolor='white', edgecolor='none'))
        rows.append(dict(scenario=SCENARIOS[s]['name'], reo=reo_label(ree), ci_kgCO2e_per_kg_H2=k['ci'],
                         tier=k['tier'], base_rate_usd_per_kg=k['v_base_rate'],
                         annual_rate_usd_per_kg=k['v_annual_rate']))
    edges = [0.45, 1.5, 2.5, 4.0]
    for x in edges:
        ax.axvline(x, color=MUTED, ls='--', lw=1, zorder=2, label='45V tier boundary')
        ax.text(x, 1.01, f'{x:g}', ha='center', va='bottom', fontsize=8,
                color=MUTED, transform=ax.get_xaxis_transform())
    ax.axvline(0, color=INK, lw=0.8, zorder=2)
    ax.set_yticks(range(len(order)), [f"{name(s)} · {reo_label(ree)}" for s, ree in order])
    ax.set_xlim(lo, hi)
    ax.set_ylim(len(order) - 0.5, -0.5)
    ax.set_xlabel('45V carbon intensity after CCS (kg CO₂e/kg H₂)')
    ax.xaxis.grid(False)
    ax.tick_params(length=0)
    ax.spines['bottom'].set_color(GRID)
    # One legend entry for the four tier boundaries.
    lines = [l for l in ax.get_lines() if l.get_label() == '45V tier boundary']
    for l in lines[1:]:
        l.set_label('_boundary')
    for l in ax.get_lines():
        if l.get_linestyle() == '-' and l.get_label() not in ('45V tier boundary',):
            l.set_label('_zero')
    handles = _case_handles() + [Line2D([], [], color=MUTED, ls='--', lw=1, label='45V tier boundary')]
    ax.legend(handles=handles, loc='center left', bbox_to_anchor=(1.0, 0.5), fontsize=8)
    return F.save(fig, handles, 'ccs_45v_ci', '45V carbon intensity against the tier boundaries',
                  'Screening CI after CCS; annual credit after the PWA multiplier', rows)


def fig_45q(F, data):
    ccs = data['ccs']
    order = [(s, ree) for s in SCENARIOS for ree in REO]
    fig, ax = plt.subplots(figsize=(8.4, 3.9))
    rows = []
    threshold = data['ccs_method']['q_threshold']
    top = max(ccs[c]['q_t'] for c in order)
    for y, (s, ree) in enumerate(order):
        k = ccs[s, ree]
        ax.barh(y, k['q_t'] / 1e3, 0.62, **_bar_style(ree, SCENARIOS[s]['color']))
        margin = k['q_t'] / threshold - 1
        ax.text(k['q_t'] / 1e3 + top / 1e3 * 0.012, y,
                f"{k['q_t']:,.0f} t/yr  ·  {'+' if margin >= 0 else '−'}{abs(margin):.1%} vs threshold",
                va='center', fontsize=8)
        rows.append(dict(scenario=SCENARIOS[s]['name'], reo=reo_label(ree), stored_co2_t_per_yr=k['q_t'],
                         threshold_t_per_yr=threshold, margin_fraction=margin, eligible=k['q_met']))
    ax.axvline(threshold / 1e3, color=INK, ls='--', lw=1.2, zorder=4, label='threshold')
    ax.set_yticks(range(len(order)), [f"{name(s)} · {reo_label(ree)}" for s, ree in order])
    ax.invert_yaxis()
    ax.set_xlim(0, top / 1e3 * 1.45)
    ax.set_xlabel('CO₂ captured and stored (kt/yr)')
    ax.tick_params(length=0)
    handles = _case_handles() + [Line2D([], [], color=INK, ls='--', lw=1.2,
                                         label=f'45Q minimum ({threshold:,.0f} t/yr)')]
    ax.legend(handles=handles, loc='lower right', fontsize=8)
    return F.save(fig, handles, 'ccs_45q_tonnage', '45Q: annual stored CO₂ against the eligibility threshold',
                  'Captured natural-gas combustion CO₂ at the common feed', rows)


# ---------------------------------------------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------------------------------------------

CSS = """
:root{--ink:#1E2A32;--muted:#5C6870;--line:#E2E6E9;--wash:#F5F7F8;--accent:#0B5D7A}
*{box-sizing:border-box}body{margin:0;font:14px/1.5 Inter,Segoe UI,Helvetica,Arial,sans-serif;color:var(--ink);background:#fff}
.wrap{max-width:1200px;margin:auto;padding:24px 24px 64px}
header h1{font-size:26px;letter-spacing:-.02em;margin:0 0 4px}header p{margin:0;color:var(--muted)}
nav{position:sticky;top:0;z-index:5;background:#fffffff2;border-bottom:1px solid var(--line);padding:12px 0;margin:16px 0 20px;display:flex;gap:8px;flex-wrap:wrap}
nav button{border:1px solid var(--line);background:#fff;border-radius:99px;padding:7px 14px;font:600 13px inherit;color:var(--ink);cursor:pointer}
nav button[aria-selected=true]{background:var(--ink);color:#fff;border-color:var(--ink)}
.dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px;vertical-align:0}
h2{font-size:19px;margin:28px 0 10px}h3{font-size:15px;margin:0 0 2px}
.cards{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin:12px 0}
.card{border:1px solid var(--line);border-radius:10px;padding:12px 14px;background:var(--wash)}
.card label{display:block;font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.06em}
.card .v{display:flex;gap:18px;margin-top:4px}.card b{font-size:22px}.card small{display:block;color:var(--muted);font-size:12px}
.basis{border-left:4px solid var(--accent);background:var(--wash);padding:10px 14px;border-radius:6px;margin:12px 0}
.caveat{border-left:4px solid #B5524D;background:#FBF3F2;padding:10px 14px;border-radius:6px;margin:12px 0}
.caveat ul,.basis ul{margin:4px 0 0 18px;padding:0}
figure{margin:18px 0;border:1px solid var(--line);border-radius:10px;padding:14px 16px}
figure img{display:block;max-width:100%;height:auto;margin:10px auto}
figcaption p{margin:0;color:var(--muted);font-size:13px}.note{font-size:12.5px;color:var(--muted);margin:6px 0 0}
.dl{font-size:12px;margin:6px 0 0}.dl a{color:var(--accent)}
.stack figure img{max-width:720px}
table{border-collapse:collapse;width:100%;font-size:13px;margin:8px 0}th,td{padding:6px 8px;border-bottom:1px solid var(--line);text-align:right}
th:first-child,td:first-child{text-align:left}thead th{background:var(--wash);font-weight:600}
td.flag{color:#B5524D;font-weight:600}
ol.conclusions li{margin:6px 0}details{margin:16px 0}summary{cursor:pointer;font-weight:600}
@media(max-width:900px){.cards{grid-template-columns:1fr}}
"""

JS = """
const tabs=[...document.querySelectorAll('nav button')];
function show(id){if(!document.getElementById(id))id=tabs[0].dataset.tab;
 for(const t of tabs){const on=t.dataset.tab===id;t.setAttribute('aria-selected',on);document.getElementById(t.dataset.tab).hidden=!on;}
 history.replaceState(null,'','#'+id);}
for(const t of tabs)t.addEventListener('click',()=>show(t.dataset.tab));
show(location.hash.slice(1));
"""


REO_MARKER = {'On': 'o', 'Off': 's'}       # sensitivity line plots: REO On solid with circles, Off dashed with squares
REO_LINE = {'On': '-', 'Off': '--'}
SCALE_TICK = {'alabama': 'Alabama', 'south_carolina': 'South\nCarolina', 'combined': 'Both\nplants',
              'previous_design': 'Previous\ndesign'}
PRICE_STEP_COLOR = '#C3CCD2'                # added MSP when the CaCO3 price falls; no other series uses it


def _sensitivity_handles():
    return [Line2D([], [], color=SCENARIOS[s]['color'], marker=REO_MARKER[r], linestyle=REO_LINE[r],
                   label=f'{name(s)} REO {r}') for s in SCENARIOS for r in ('On', 'Off')]


def _sensitivity_lines(ax, rows, x_key, y_key):
    for s in SCENARIOS:
        for r in ('On', 'Off'):
            sel = sorted((x for x in rows if x['scenario'] == s and x['REO'] == r), key=lambda x: x[x_key])
            ax.plot([x[x_key] for x in sel], [x[y_key] for x in sel], color=SCENARIOS[s]['color'],
                    marker=REO_MARKER[r], ms=5, linestyle=REO_LINE[r], lw=1.4, label=f'{name(s)} REO {r}', zorder=3)


def _price_pair(rows, s, r, prices):
    """MSP and net CaCO3 byproduct of one case at the low and the high price."""
    sel = {x['CaCO3_price_USD_per_t']: x for x in rows if x['scenario'] == s and x['REO'] == r}
    return [sel[p] for p in prices]


def fig_scale(F, data):
    rows = data['sensitivity']['scale']
    fig, axes = plt.subplots(1, 2, figsize=(9.6, 3.9))
    ticks = {r['scale']: r['dry_feed_t_per_year'] for r in rows}
    base = ticks['combined']
    for ax, letter, key, label in ((axes[0], 'A  MSP', 'MSP_USD_per_kg_H2', 'MSP (USD/kg H₂)'),
                                   (axes[1], 'B  Net GWP100', 'net_GWP100_kgCO2e_per_kg_H2',
                                    'Net GWP100 (kg CO₂e/kg H₂)')):
        ax.axvline(base, color=MUTED, ls=':', lw=1.1, zorder=1, label='_base case')
        ax.text(base, 1.0, 'Base case', transform=ax.get_xaxis_transform(), ha='center', va='bottom', fontsize=8,
                color=MUTED)
        _sensitivity_lines(ax, rows, 'dry_feed_t_per_year', key)
        # Single-line names go on the bottom line so every capacity value sits on the same row.
        ax.set_xticks(list(ticks.values()), [('' if '\n' in SCALE_TICK[k] else '\n') + f"{SCALE_TICK[k]}\n{_num(v, 0)}"
                                             for k, v in ticks.items()], fontsize=7.5)
        ax.set_xlabel('Dry Sargassum processing capacity (t/yr)')
        ax.set_title(letter, loc='left', pad=14)
        _style_axis(ax, label)
        ax.set_ylim(0, max(x[key] for x in rows) * 1.12)
    handles = _sensitivity_handles()
    fig.legend(handles=handles, ncol=3, loc='upper center', bbox_to_anchor=(0.5, -0.1), fontsize=8)
    fig.subplots_adjust(wspace=0.28)
    data_rows = [dict(scale=r['scale_label'], scenario=name(r['scenario']), reo=r['REO'],
                      dry_feed_kg_per_h=r['dry_feed_kg_per_h'], dry_capacity_t_per_year=r['dry_feed_t_per_year'],
                      H2_t_per_year=r['H2_t_per_year'], MSP_USD_per_kg_H2=r['MSP_USD_per_kg_H2'],
                      net_GWP100_kgCO2e_per_kg_H2=r['net_GWP100_kgCO2e_per_kg_H2']) for r in rows]
    return F.save(fig, handles, 'sensitivity_scale', 'MSP and net GWP100 versus dry Sargassum processing capacity',
                  'All six cases share the dry feed and H₂ output of each level; host waste heat stays at its base '
                  'limit; the dotted line marks the base case', data_rows,
                  ('The previous-design level needs hypothetical additional effective Ca(OH)₂ (Ca(OH)₂ equivalent, '
                   'not total cement-dust mass) beyond the two plants (see the table).',))


def fig_price(F, data):
    sens = data['sensitivity']
    rows = sens['price']
    p_low, p_high = sorted({r['CaCO3_price_USD_per_t'] for r in rows})
    fig, ax = plt.subplots(figsize=(6.2, 3.7))
    tops = []
    data_rows = []
    for i, s in enumerate(SCENARIOS):
        for ree in REO:
            r = 'On' if ree else 'Off'
            low, high = _price_pair(rows, s, r, (p_low, p_high))
            base, step = high['MSP_USD_per_kg_H2'], low['MSP_USD_per_kg_H2'] - high['MSP_USD_per_kg_H2']
            if step < 0:
                raise ValueError('MSP falls with a lower CaCO3 price; revise the price figure')
            x = i + (-0.2 if ree else 0.2)
            ax.bar(x, base, 0.38, **_bar_style(ree, SCENARIOS[s]['color']))
            ax.bar(x, step, 0.38, bottom=base, **_bar_style(ree, PRICE_STEP_COLOR))
            _inbar(ax, x, base / 2, _num(base, 2), SCENARIOS[s]['color'], fontsize=7.5)
            _inbar(ax, x, base + step / 2, f'+{_num(step, 2)}', PRICE_STEP_COLOR, fontsize=7.5)
            tops.append(base + step)
            ax.text(x, base + step + 0.06, _num(base + step, 2), ha='center', va='bottom', fontsize=8, color=INK,
                    weight='bold')
            for x_ in (high, low):
                data_rows.append(dict(scenario=name(s), reo=r, CaCO3_price_USD_per_t=x_['CaCO3_price_USD_per_t'],
                                      application=x_['application'], MSP_USD_per_kg_H2=x_['MSP_USD_per_kg_H2'],
                                      net_CaCO3_byproduct_MUSD_per_year=x_['net_CaCO3_byproduct_MUSD_per_year']))
    ax.set_xticks(range(len(SCENARIOS)), [SCENARIOS[s]['short'] for s in SCENARIOS])
    ax.set_xlim(-0.6, len(SCENARIOS) - 0.4)
    ax.set_ylim(0, max(tops) * 1.12)
    _style_axis(ax, 'MSP (USD/kg H₂)')
    handles = _case_handles() + [Patch(facecolor=PRICE_STEP_COLOR, edgecolor=EDGE,
                                       label=f'Added MSP at {p_low:g} USD/t CaCO₃')]
    ax.legend(handles=handles, ncol=4, loc='upper center', bbox_to_anchor=(0.5, -0.2), fontsize=8)
    return F.save(fig, handles, 'sensitivity_caco3_price', 'MSP at the two CaCO₃ selling prices',
                  f'Coloured bar: MSP at {p_high:g} USD/t (base case); grey segment: added MSP at {p_low:g} USD/t; '
                  'bar top: MSP at the low price', data_rows,
                  ('Base scale; only the CaCO₃ price changes. The disposal fee and the LCA, including the GCC '
                   'displacement credit, are unchanged, so net GWP100 does not change with the price.',))


def _group_head(first, groups, names):
    """Two-row table head: single columns (rowspan 2) and groups spanning one column per scenario."""
    top = ''.join(f'<th rowspan="2">{h}</th>' for h in first)
    top += ''.join(f'<th colspan="{len(names)}" style="text-align:center">{g}</th>' for g in groups)
    sub = ''.join(f'<th>{escape(n)}</th>' for _ in groups for n in names)
    return f'<table><thead><tr>{top}</tr><tr>{sub}</tr></thead><tbody>'


def _sensitivity_section(F, data, figs):
    sens = data['sensitivity']
    rows = sens['scale']
    levels = sens['levels']
    names = [name(s) for s in SCENARIOS]

    def get(level, s, r, key):
        return next(x[key] for x in rows if x['scale'] == level and x['scenario'] == s and x['REO'] == r)

    head = _group_head(('Scale level', 'Dry Sargassum capacity<br>kg/h (t/yr)', 'H₂<br>t/yr',
                        f'Effective Ca(OH)₂, kg/h<br>{escape(name("S1"))} / {escape(name("S4"))}',
                        'Additional effective Ca(OH)₂ beyond both plants<br>t/yr Ca(OH)₂ equivalent (REO On)'),
                       ('MSP, USD/kg H₂ · REO On / Off', 'Net GWP100, kg CO₂e/kg H₂ · REO On / Off'), names)
    body = ''
    for level in levels:
        sel = {(r['scenario'], r['REO']): r for r in rows if r['scale'] == level['key']}
        first = sel['S1', 'On']
        body += (f"<tr><td>{escape(level['label'])}</td><td>{_num(first['dry_feed_kg_per_h'], 1)} "
                 f"({_num(first['dry_feed_t_per_year'], 0)})</td><td>{_num(first['H2_t_per_year'], 0)}</td>"
                 f"<td>{_num(first['effective_CaOH2_kg_per_h'], 0)} / {_num(sel['S4', 'On']['effective_CaOH2_kg_per_h'], 0)}</td>"
                 f"<td>{_num(sel['S4', 'On']['S4_extra_lime_beyond_both_plants_t_per_year'], 0)}</td>"
                 + ''.join(f"<td>{_num(sel[s, 'On']['MSP_USD_per_kg_H2'], 3)} / {_num(sel[s, 'Off']['MSP_USD_per_kg_H2'], 3)}</td>"
                           for s in SCENARIOS)
                 + ''.join(f"<td>{_num(sel[s, 'On']['net_GWP100_kgCO2e_per_kg_H2'], 2)} / "
                           f"{_num(sel[s, 'Off']['net_GWP100_kgCO2e_per_kg_H2'], 2)}</td>" for s in SCENARIOS) + '</tr>')
    scale_table = head + body + '</tbody></table>'

    price_rows = sens['price']
    phead = _group_head(('CaCO₃ price<br>USD/t (assumed)', 'Application basis'),
                        ('MSP, USD/kg H₂ · REO On / Off', 'Net CaCO₃ byproduct, M USD/yr · REO On / Off'), names)
    pbody = ''
    for case in sens['price_cases']:
        price = float(case['price_usd_per_metric_ton'])
        sel = {(r['scenario'], r['REO']): r for r in price_rows if r['CaCO3_price_USD_per_t'] == price}
        pbody += (f"<tr><td>{price:g}</td><td>{escape(case['application'])}</td>"
                  + ''.join(f"<td>{_num(sel[s, 'On']['MSP_USD_per_kg_H2'], 3)} / {_num(sel[s, 'Off']['MSP_USD_per_kg_H2'], 3)}</td>"
                            for s in SCENARIOS)
                  + ''.join(f"<td>{_num(sel[s, 'On']['net_CaCO3_byproduct_MUSD_per_year'], 2)} / "
                            f"{_num(sel[s, 'Off']['net_CaCO3_byproduct_MUSD_per_year'], 2)}</td>" for s in SCENARIOS) + '</tr>')
    price_table = phead + pbody + '</tbody></table>'

    # Scale notes; every number comes from the sensitivity rows or the inputs.
    small, base, large = levels[0]['key'], 'combined', levels[-1]['key']
    land, carbide, cement = (name(s) for s in SCENARIOS)
    fci = {s: [get(k, s, 'On', 'FCI_MUSD') * 1e6 / get(k, s, 'On', 'dry_feed_t_per_year') for k in (small, large)]
           for s in SCENARIOS}
    if not all(a > b for a, b in fci.values()):
        raise ValueError('Capital cost per unit capacity no longer falls with scale; revise the scale notes')
    heat = {k: get(k, 'S3', 'On', 'waste_heat_used_kW') for k in (base, large)}
    available = get(base, 'S3', 'On', 'waste_heat_available_kW')
    s4_heat = [x for x in rows if x['scenario'] == 'S4']
    s4_gwp = [x['net_GWP100_kgCO2e_per_kg_H2'] for x in s4_heat if x['REO'] == 'On']
    s4_below = all(x['waste_heat_used_kW'] < x['waste_heat_available_kW'] for x in s4_heat)
    dust = load_assumptions('cement.yaml')['dust']
    host = {ID: dust[ID]['host'] for ID in dust}
    frac = {ID: dust[ID]['dry_mass_fractions'] for ID in dust}
    extra = {r: get(large, 'S4', r, 'S4_extra_lime_beyond_both_plants_t_per_year') for r in ('On', 'Off')}
    scale_notes = [
        "Economies of scale: the capital cost grows less than in proportion to capacity. From the "
        f"smallest to the largest level the fixed capital investment per t/yr of dry capacity falls from "
        + ', '.join(f"{_num(fci[s][0], 0)} to {_num(fci[s][1], 0)} USD ({name(s)})" for s in SCENARIOS)
        + ", and the REO On MSP falls from "
        + ', '.join(f"{_num(get(small, s, 'On', 'MSP_USD_per_kg_H2'), 2)} to "
                    f"{_num(get(large, s, 'On', 'MSP_USD_per_kg_H2'), 2)} ({name(s)})" for s in SCENARIOS)
        + " USD/kg H₂."
        + (" Most of the gain is below the base case." if all(
            get(small, s, 'On', 'MSP_USD_per_kg_H2') - get(base, s, 'On', 'MSP_USD_per_kg_H2')
            > get(base, s, 'On', 'MSP_USD_per_kg_H2') - get(large, s, 'On', 'MSP_USD_per_kg_H2') for s in SCENARIOS)
           else ""),
        f"Waste-heat limitation: the host heat is held at its base-case limit and does not grow with the plant. The "
        f"{carbide} case uses {_num(heat[base] / 1e3, 1)} MW of the {_num(available / 1e3, 1)} MW carbide heat "
        f"at the base case ({heat[base] / available:.0%}) and {_num(heat[large] / 1e3, 1)} MW at the previous design, "
        f"so beyond {_num((heat[large] - heat[base]) / 1e3, 1)} MW of extra usable carbide heat, the added heat demand "
        "of the larger plant is met with purchased natural-gas steam. Its REO On net "
        f"GWP100 rises from {_num(get(base, 'S3', 'On', 'net_GWP100_kgCO2e_per_kg_H2'), 2)} to "
        f"{_num(get(large, 'S3', 'On', 'net_GWP100_kgCO2e_per_kg_H2'), 2)} kg CO₂e/kg H₂ and its MSP stops falling "
        f"({_num(get(base, 'S3', 'On', 'MSP_USD_per_kg_H2'), 2)} to "
        f"{_num(get(large, 'S3', 'On', 'MSP_USD_per_kg_H2'), 2)} USD/kg H₂). "
        + (f"The {cement} case stays below the clinker-cooler limit at every level (its heat use is set by "
           "the temperature-compatible duties), so its REO On net GWP100 changes little "
           f"({_num(min(s4_gwp), 2)}–{_num(max(s4_gwp), 2)} kg CO₂e/kg H₂)." if s4_below else
           f"The {cement} case reaches the clinker-cooler limit at the larger levels."),
        f"Hypothetical extra lime: the previous {_num(get(large, 'S1', 'On', 'dry_feed_kg_per_h'), 2)} kg/h design "
        f"needs {_num(extra['On'], 0)} t/yr (REO On) and {_num(extra['Off'], 0)} t/yr (REO Off) of additional "
        "effective Ca(OH)₂ beyond what the two plants supply. These are Ca(OH)₂-equivalent quantities, not total "
        "cement-dust mass. This supply is hypothetical, "
        "assumed in the same CKD:CBPD blend as the base case; the other levels use only the supply of the named plants.",
        f"Waste-lime composition: the two single-plant levels differ in lime chemistry as well as size. The "
        f"{host['CBPD']} supplies CBPD ({frac['CBPD']['CementCaO']:.0%} free CaO, {frac['CBPD']['KCl']:.0%} KCl, dry "
        f"basis); the {host['CKD']} supplies CKD ({frac['CKD']['CementCaO']:.0%} free CaO, "
        f"{frac['CKD']['LimeInerts']:.0%} inert minerals). The {cement} results at these two points therefore "
        f"also reflect the dust composition; the {land} and {carbide} cases use only the feed rate of each level.",
    ]

    # Price notes: the CaCO3 sold follows from the linear change of the net byproduct with the price.
    p_low, p_high = (float(c['price_usd_per_metric_ton']) for c in (sens['price_cases'][0], sens['price_cases'][-1]))
    if p_low > p_high:
        p_low, p_high = p_high, p_low
    pair = {s: _price_pair(price_rows, s, 'On', (p_low, p_high)) for s in SCENARIOS}
    d_msp = {s: pair[s][0]['MSP_USD_per_kg_H2'] - pair[s][1]['MSP_USD_per_kg_H2'] for s in SCENARIOS}
    sold = {s: (pair[s][1]['net_CaCO3_byproduct_MUSD_per_year'] - pair[s][0]['net_CaCO3_byproduct_MUSD_per_year'])
            * 1e6 / (p_high - p_low) / get(base, s, 'On', 'H2_t_per_year') for s in SCENARIOS}     # kg CaCO3/kg H2
    net_low = {s: pair[s][0]['net_CaCO3_byproduct_MUSD_per_year'] for s in SCENARIOS}
    disposal = {s: sold[s] * get(base, s, 'On', 'H2_t_per_year') * p_high / 1e6
                - pair[s][1]['net_CaCO3_byproduct_MUSD_per_year'] for s in SCENARIOS}       # M USD/yr, price-independent
    price_notes = [
        f"Lowering the CaCO₃ price from {p_high:g} to {p_low:g} USD/t raises the REO On MSP by "
        + ', '.join(f"{_num(d_msp[s], 2)} ({name(s)})" for s in SCENARIOS)
        + " USD/kg H₂. "
        + ("The MSP ranking of the three cases does not change."
           if sorted(SCENARIOS, key=lambda s: pair[s][0]['MSP_USD_per_kg_H2'])
           == sorted(SCENARIOS, key=lambda s: pair[s][1]['MSP_USD_per_kg_H2'])
           else "The MSP ranking of the three cases changes."),
        f"Why the {cement} case is more price-sensitive: it sells {_num(sold['S4'], 1)} kg CaCO₃ per kg H₂, "
        f"against {_num(sold['S1'], 1)} in the {land} and {carbide} cases, because the carbonate already in "
        "the cement dust is sold with the newly formed carbonate. Each USD/t of price therefore moves its MSP about "
        f"{d_msp['S4'] / d_msp['S1']:.1f} times as much. Its cakes also carry the non-CaCO₃ dust solids, whose "
        f"disposal ({_num(disposal['S4'], 2)} M USD/yr, against {_num(disposal['S1'], 2)} for the {land} case) does "
        f"not fall with the price: at {p_low:g} USD/t its net CaCO₃ byproduct is "
        f"{_num(net_low['S4'], 2)} M USD/yr (REO On)"
        + (", a net cost" if net_low['S4'] < 0 else "")
        + f", against {_num(net_low['S1'], 2)} M USD/yr for the {land} case.",
    ]
    intro = ('<div class="basis"><b>Sensitivity analysis (separate from the main results)</b><ul>'
             '<li>Scale: each level fixes one dry Sargassum feed for all six cases, the '
             f'{escape(cement)} REO On feed that uses the whole active lime of that supply. Equipment, '
             'capital, operating costs and utilities are re-simulated; host waste heat stays at its base limit (no '
             'extra heat at larger scales).</li>'
             '<li>The previous design needs additional effective Ca(OH)₂ beyond the two plants, reported as '
             'Ca(OH)₂ equivalent, not total cement-dust mass; this extra supply is hypothetical, in the same CKD:CBPD '
             'blend, and is shown in the table.</li>'
             '<li>CaCO₃ price: base scale; both prices are application-based assumptions, not verified market prices. '
             'Only the selling price changes: the disposal fee and the LCA, including the GCC displacement credit, '
             'are unchanged.</li></ul></div>')
    return (f'<section id="sensitivity" role="tabpanel" hidden><h2>Sensitivity analysis</h2>{intro}'
            f'<h3>Production scale</h3>{scale_table}{_figure_html(F, figs[0])}'
            '<ul>' + ''.join(f'<li>{escape(n)}</li>' for n in scale_notes) + '</ul>'
            f'<h3>CaCO₃ selling price</h3>{price_table}{_figure_html(F, figs[1])}'
            '<ul>' + ''.join(f'<li>{escape(n)}</li>' for n in price_notes) + '</ul></section>')


def _img(path):
    data = base64.b64encode(Path(path).read_bytes()).decode()
    return f'data:image/svg+xml;base64,{data}'


def _figure_html(F, item, wide=True):
    d = F.directory.name
    links = ' · '.join(f'<a href="{d}/{item["name"]}.{ext}">{label}</a>'
                       for ext, label in (('svg', 'SVG'), ('png', 'PNG'), ('pdf', 'PDF'), ('csv', 'data (CSV)')))
    notes = ''.join(f'<p class="note">{escape(n)}</p>' for n in item['notes'])
    return (f'<figure><figcaption><h3>Figure {item["number"]} · {escape(item["title"])}</h3>'
            f'<p>{escape(item["subtitle"])}</p></figcaption>'
            f'<img src="{_img(F.directory / (item["name"] + ".svg"))}" alt="{escape(item["title"])}">'
            f'{notes}<p class="dl">Download: {links}</p></figure>')


def _cards(c_on, c_off):
    def card(label, key, digits, unit):
        return (f'<div class="card"><label>{label}</label><div class="v">'
                f'<div><b>{_num(c_on[key], digits)}</b><small>REO On</small></div>'
                f'<div><b>{_num(c_off[key], digits)}</b><small>REO Off</small></div></div>'
                f'<small>{unit}</small></div>')
    return ('<div class="cards">' + card('Hydrogen MSP', 'msp', 3, 'USD/kg H₂ · discounted cash flow')
            + card('Net GWP100', 'net_gwp', 3, 'kg CO₂e/kg H₂ · main CI, beach decomposition excluded')
            + card('External-energy EROI', 'eroi', 3, 'H₂ LHV / (fuel LHV + delivered electricity)') + '</div>')


def _energy_table(c_on, c_off):
    rows = (('Direct-fired natural gas (fuel LHV)', 'fired_fuel'), ('Boiler natural gas (fuel LHV)', 'boiler_fuel'),
            ('Purchased electricity (delivered)', 'electricity'), ('External energy: EROI denominator', 'external'),
            ('H₂ output (LHV, 120 MJ/kg)', 'h2_lhv'), ('Waste heat to process (zero burden; not in denominator)',
                                                       'waste_heat'),
            ('Internal heat recovery, HXN (not in denominator)', 'hxn'),
            ('Process heat demand', 'heat_demand'))
    head = ('<table><thead><tr><th>Energy item</th><th>REO On<br>MJ/kg H₂</th><th>REO On<br>MJ/kg dry</th>'
            '<th>REO Off<br>MJ/kg H₂</th><th>REO Off<br>MJ/kg dry</th></tr></thead><tbody>')
    body = ''
    for label, key in rows:
        cells = ''
        for c in (c_on, c_off):
            e = c['energy']
            cells += f'<td>{_num(e[key] * e["dry_kgph"] / c["h2_kgph"], 2)}</td><td>{_num(e[key], 3)}</td>'
        body += f'<tr><td>{label}</td>{cells}</tr>'
    body += (f'<tr><td><b>External-energy EROI</b></td><td colspan="2"><b>{_num(c_on["eroi"], 3)}</b></td>'
             f'<td colspan="2"><b>{_num(c_off["eroi"], 3)}</b></td></tr>')
    return head + body + '</tbody></table>'


def _dry_basis(data):
    return (f'Dry Sargassum basis: presscake at 0 wt% moisture, total dry mass including ash '
            f'({data["ash_fraction"]:.0%} ash); not ash-free.')


def _conclusions(data):
    """Main conclusions; each statement is checked against the values before it is written."""
    c, k = data['cases'], data['ccs']
    msp = {key: v['msp'] for key, v in c.items()}
    gwp = {key: v['net_gwp'] for key, v in c.items()}
    for ree in REO:
        if not msp['S3', ree] < msp['S1', ree] < msp['S4', ree]:
            raise ValueError('MSP ranking changed; revise the conclusions')
        if not gwp['S3', ree] < gwp['S4', ree] < gwp['S1', ree]:
            raise ValueError('GWP ranking changed; revise the conclusions')
        if not (c['S1', ree]['eroi'] < 1 and c['S3', ree]['eroi'] < 1 and c['S4', ree]['eroi'] < 1):
            raise ValueError('EROI above 1; revise the conclusions')
    if not all(msp[s, True] > msp[s, False] and gwp[s, True] > gwp[s, False] for s in SCENARIOS):
        raise ValueError('REO effect changed sign; revise the conclusions')
    caco3 = {s: -c[s, True]['msp_parts'].get('CaCO3 revenue', 0.) for s in ('S1', 'S4')}
    d_msp = [msp[s, True] - msp[s, False] for s in SCENARIOS]
    d_gwp = [gwp[s, True] - gwp[s, False] for s in SCENARIOS]
    best = min(((key, min(v['v_msp'], v['q_msp'])) for key, v in k.items()), key=lambda x: x[1])
    cut = sorted(1 - gwp[s, ree] / gwp['S1', ree] for s in ('S3', 'S4') for ree in REO)[::3]
    items = [
        f"The {name('S3')} case (carbide-plant heat) has the lowest MSP: {_num(msp['S3', True], 3)} / "
        f"{_num(msp['S3', False], 3)} USD/kg H₂ (REO On / Off), against {_num(msp['S1', True], 3)} / "
        f"{_num(msp['S1', False], 3)} for {name('S1')}. "
        f"The {name('S4')} case has the highest MSP ({_num(msp['S4', True], 3)} / {_num(msp['S4', False], 3)}) "
        f"although it also uses "
        f"waste heat: its carbonate cakes are mostly cement-dust inerts, so the disposal of their non-CaCO₃ solids "
        f"offsets much of the CaCO₃ revenue ({_num(caco3['S4'], 2)} USD/kg H₂ gross, against "
        f"{_num(caco3['S1'], 2)} in the {name('S1')} and {name('S3')} cases, REO On), and its flowsheet "
        f"differs.",
        f"The {name('S3')} and {name('S4')} cases cut the net GWP100 by {cut[0]:.0%}–{cut[1]:.0%} "
        f"against {name('S1')}, mainly because waste heat replaces boiler natural gas: "
        f"{name('S1')} {_num(gwp['S1', True], 2)} / {_num(gwp['S1', False], 2)}, "
        f"{name('S3')} {_num(gwp['S3', True], 2)} / {_num(gwp['S3', False], 2)}, "
        f"{name('S4')} {_num(gwp['S4', True], 2)} / "
        f"{_num(gwp['S4', False], 2)} kg CO₂e/kg H₂ (REO On / Off). Every value keeps the biogenic carbon-storage "
        f"credit, whose permanence is assumed.",
        f"REO recovery raises the MSP by {_num(min(d_msp), 2)}–{_num(max(d_msp), 2)} USD/kg H₂ and the net GWP100 "
        f"by {_num(min(d_gwp), 2)}–{_num(max(d_gwp), 2)} kg CO₂e/kg H₂ in every case: the REO revenue and "
        f"avoided-REO credit do not cover the leaching chemicals, neutralization and equipment.",
        f"External-energy EROI stays below 1 in every case: {_num(c['S1', True]['eroi'], 3)} for {name('S1')}, "
        f"rising to "
        f"{_num(min(c['S3', True]['eroi'], c['S4', True]['eroi']), 3)}–"
        f"{_num(max(c['S3', False]['eroi'], c['S4', False]['eroi']), 3)} with waste heat. The process uses more "
        f"external fuel and electricity than the H₂ LHV it delivers.",
        f"With CCS and the better of 45V or 45Q, the lowest MSP is {_num(best[1], 3)} USD/kg H₂ "
        f"({name(best[0][0])} {reo_label(best[0][1])}, {k[best[0]]['lower']}). The 45V screening CI ranges from "
        f"{min(v['ci'] for v in k.values()):.2f} to {max(v['ci'] for v in k.values()):.2f} kg CO₂e/kg H₂ "
        f"after adding back biogenic storage and product displacement credits.",
    ]
    return '<ol class="conclusions">' + ''.join(f'<li>{escape(x)}</li>' for x in items) + '</ol>'


def write_report(out, data, checks):
    out = Path(out)
    F = Figures(out / 'figures')
    cases, ccs, method = data['cases'], data['ccs'], data['ccs_method']
    gwp_note = ('Net GWP100 = process GWP100 − avoided GCC production − avoided REO production (main CI); it '
                'includes the biogenic carbon-storage credit and excludes beach decomposition.')
    eroi_note = ('EROI = H₂ LHV / (natural-gas fuel LHV + delivered electricity). Waste heat has zero energy burden; '
                 'embodied chemical and construction energy are excluded.')
    figs = dict(
        msp=fig_overview(F, data, 'msp', 'overview_msp', 'Hydrogen MSP', 'Discounted cash flow, USD/kg H₂',
                         'MSP (USD/kg H₂)', 3, ()),
        gwp=fig_overview(F, data, 'net_gwp', 'overview_gwp', 'Net GWP100', 'Main CI, kg CO₂e/kg H₂',
                         'Net GWP100 (kg CO₂e/kg H₂)', 2, (gwp_note,)),
        eroi=fig_overview(F, data, 'eroi', 'overview_eroi', 'External-energy EROI', 'H₂ LHV / external energy',
                          'EROI (–)', 3, (eroi_note,)))
    per = {}
    for s in SCENARIOS:
        per[s] = (fig_energy(F, data, s), fig_breakdown(F, data, s, 'msp'), fig_breakdown(F, data, s, 'gwp'))
    ccs_figs = (fig_ccs_msp(F, data), fig_ccs_gwp(F, data), fig_45v(F, data), fig_45q(F, data))
    sensitivity_figs = (fig_scale(F, data), fig_price(F, data))

    first = cases['S1', True]
    t = first['tea_settings']
    dcf_note = (f"DCF: {t['IRR']:.0%} IRR; {t['duration'][1] - t['duration'][0]} operating years; "
                f"{t['income_tax']:.0%} income tax; {t['depreciation']} depreciation; {t['finance_fraction']:.0%} debt "
                f"at {t['finance_interest']:.0%} for {t['finance_years']} years.")

    def scenario_tab(s):
        on, off = cases[s, True], cases[s, False]
        energy, msp_fig, gwp_fig = per[s]
        heat_note = (' Natural gas & steam is net of the waste-heat saving (counted once).' if s != 'S1' else '')
        msp_fig['notes'] = [dcf_note + heat_note, f"Sum of components minus solver MSP: "
                            f"{_num(on['msp_parts_sum'] - on['msp'], 7)} (On), "
                            f"{_num(off['msp_parts_sum'] - off['msp'], 7)} (Off) USD/kg H₂ (price-solver tolerance)."]
        gwp_fig['notes'] = [gwp_note, 'Natural gas is the fuel actually purchased: the waste-heat saving is netted '
                            'into natural-gas combustion and upstream supply once. Other chemicals & water includes '
                            'HCl, oxalic acid, vented kiln CO₂, lime and water. Waste treatment includes leachate '
                            'neutralization with NaOH and wastewater oxalate oxidation. Fossil CO₂ captured in kiln '
                            'carbonate shares the storage assumption of the biogenic carbonate: not released, not credited.']
        energy['notes'] = [_dry_basis(data), eroi_note] + energy['notes'][-1:]
        b = on['reo_balance']
        ref = load_assumptions('att.yaml')['att']['downstream']['ree_recovery']
        target = ref['validation']['product_yield_kg_per_kg_insoluble_ash']
        grade = ref['product_REO_wt_frac']
        required = b['reo_kgph'] / grade
        caveats = [
            f"At {ref['overall_recovery']:.2%} TREE recovery (calibrated so that the UCLA {target:g} g/g calcine at "
            f"{grade:.2%} REO holds the recovered REO; a modeling assumption, not a measured recovery), "
            f"{b['ash_kgph']:.2f} kg/h insoluble ash yields "
            f"{b['product_kgph']:.2f} kg/h calcine ({b['product_kgph']/b['ash_kgph']:.3f} g/g), including "
            f"{b['reo_kgph']:.3f} kg/h REO ({b['reo_kgph']/b['product_kgph']:.2%}) and {b['cao_kgph']:.2f} kg/h CaO. "
            f"LC1 dissolves {b['dissolved_ca_kmolph']:.3f} kmol Ca/h after neutralizing entrained alkali. "
            f"LC2 precipitates {b['precipitated_ca_kmolph']:.3f} kmol/h after LC1 cake liquor losses.",
            f"Both UCLA targets need {required:.2f} kg/h calcine ({required/b['ash_kgph']:.3f} g/g); the model forms "
            f"{required - b['product_kgph']:.2f} kg/h less. The calcine is mostly CaO, and calcium dissolution is limited by "
            "the confirmed 5 mol HCl/kg insoluble ash after entrained alkali, so the modeled grade stays above the UCLA grade. "
            "No calcium or other material is added to close the gap.",
            f"RS1 separates {on['residue_kgph']:,.1f} kg/h of uncharacterized C/H/O material from the char. "
            "It is disposed as solid waste at the solid-waste fee and landfill factor, with no stored-carbon credit. "
            "Its composition and any CH₄ from degradation are unresolved."]
        if s == 'S3':
            h = on['heat']
            full = all(cases['S3', r]['heat']['remaining_steam_kW'] <= 1e-6 * cases['S3', r]['heat']['baseline_steam_kW']
                       for r in REO)
            unused = [cases['S3', r]['heat']['unused_kW'] / 1e3 for r in REO]
            caveats.append(
                (f"At this feed the carbide-plant waste heat covers all LP steam demand (boiler natural gas = 0). "
                 if full else "The carbide-plant waste heat covers part of the LP steam demand. ")
                + "About " + (_num(min(unused), 1) if _num(min(unused), 1) == _num(max(unused), 1)
                              else f"{_num(min(unused), 1)}–{_num(max(unused), 1)}")
                + " MW of available waste heat is unused.")
            mw = lambda x: _num(x / 1e3, 2)
            hoff = cases['S3', False]['heat']
            caveats.append(
                f"Carbide-plant heat balance (REO On, MW): {mw(h['available_kW'])} available; "
                f"{mw(h['feasible_kW'])} temperature-feasible (hot enough to raise LP steam with a "
                f"{h['approach_K']:g} K approach; {mw(h['available_kW'] - h['feasible_kW'])} is too cold); "
                f"{mw(h['extracted_kW'])} extracted from the host; {mw(h['loss_kW'])} lost in heat transfer "
                f"({h['effectiveness']:.0%} effectiveness); {mw(h['delivered_overlap_kW'])} delivered as LP steam, "
                "which replaces the same purchased LP steam utility duty (utilized). That steam supplies "
                f"{mw(h['process_kW'])} of process heat after the "
                f"{1 - h['process_kW'] / h['used_steam_kW']:.0%} steam-utility loss; this is the waste heat in the "
                f"energy figure. Unused = available − extracted = {mw(h['unused_kW'])}: "
                f"{mw(h['available_kW'] - h['feasible_kW'])} too cold plus "
                f"{mw(h['feasible_kW'] - h['extracted_kW'])} temperature-feasible but not needed, because the LP "
                f"steam demand is already met. REO Off: {mw(hoff['delivered_overlap_kW'])} delivered, "
                f"{mw(hoff['unused_kW'])} unused."
                + ("" if h['overlap'] == 1 else
                   f" Host heat is available {h['overlap']:.0%} of the ATT operating hours; the delivered heat is "
                   "averaged over all ATT hours in the results."))
            caveats.append(f"The {name('S3')} case uses the {name('S1')} flowsheet; the waste heat is an "
                           "accounting layer that replaces purchased LP steam. The flowsheet diagram is on the "
                           f"{name('S1')} tab.")
        if s == 'S4':
            others = f"the {name('S1')} and {name('S3')} cases"
            caveats.append(f"The {name('S4')} cakes follow the CaCO₃ accounting of {others} as an idealized "
                           'component-based recovery and sale: the contained CaCO₃ is sold and the dry non-CaCO₃ solids '
                           'are disposed; no separation or purification is modeled. The GCC displacement credit uses '
                           f'the factor of {others} and the sold CaCO₃ mass; it is separate from the storage credit for '
                           'newly mineralized carbon. It is also a different flowsheet (cement-dust lime preparation, '
                           f'three-stage cake wash, no D2 dryer), so the comparison with {others} is not only a '
                           'difference in heat source.')
            by = on['storage_by_stream']
            other = {ID: v for ID, v in by.items() if ID not in ('caco3_cake', 'scrubber_cake') and abs(v) > 1e-9}
            part_label = {'att_char': 'Sargassum carbon in the landfilled ATT char (att_char), credited as in the '
                                 f"{name('S1')} case", 'salt_cake': 'carbon in the landfilled salt cake'}
            caveats.append(
                f"The biogenic carbon-storage credit in the GWP100 breakdown, "
                f"{_num(on['gwp_parts']['Biogenic carbon storage'], 3)} kg CO₂e/kg H₂ (REO On), is the sum of "
                f"{len(other) + 1} parts: {_num(on['mineral_storage'], 3)} from the new carbonate formed in C1 and SCRUB "
                f"({on['biogenic_carbonate_kgph']:,.1f} kg/h CaCO₃), assuming permanent retention in the sold CaCO₃ "
                "and the disposed solids; "
                + '; '.join(f"{_num(v, 3)} from the {part_label.get(ID, ID)}" for ID, v in other.items())
                + ". The incoming dust carbonate, the fossil carbonate formed in RO1C (kiln carbon) and the "
                "uncharacterized RS1 residue earn no credit.")
            caveats.append(f"Wash brine totals {on['brine_kgph']:,.1f} kg/h including {on['kcl_kgph']:.1f} kg/h KCl "
                           f"(REO On). It is charged the high-salinity brine disposal fee of "
                           f"{-1000 * load_assumptions('tea.yaml')['prices']['disposal_high_salinity_brine']['value']:g} "
                           "USD/m³ (IEAGHG, 2020: 1.89–12.58 USD/m³) instead of the generic wastewater fee. "
                           "H₂SO₄ neutralization is a separate reagent cost; no brine treatment unit is modeled.")
            caveats.append('Residue haul and handling are outside the system boundary (no cost, no emissions).')
            caveats.append(f"Cement heat used: {_num(on['heat']['used_kW'] / 1e3, 2)} MW (REO On) and "
                           f"{_num(off['heat']['used_kW'] / 1e3, 2)} MW (REO Off), within the "
                           f"{_num(on['heat']['cap_kW'] / 1e3, 2)} MW cap; it covers all LP steam. Lime: REO On "
                           f"uses the whole active supply ({_num(on['lime']['available_kgph'], 1)} kg/h Ca(OH)₂) and "
                           f"sets the common feed; REO Off leaves {_num(off['lime']['unused_kgph'], 1)} kg/h "
                           f"({_num(off['lime']['unused_kgph'] * off['operating_hours'] / 1e3, 0)} t/yr) unused.")
        caveat_html = ('<div class="caveat"><b>Read with these caveats</b><ul>'
                       + ''.join(f'<li>{escape(x)}</li>' for x in caveats) + '</ul></div>') if caveats else ''
        diagram = ''
        source = 'S1' if s == 'S3' else s
        if (source, True) in data['diagrams'] and s != 'S3':
            parts = ''.join(f'<p class="note">{reo_label(r)}</p><img src="{_img(data["diagrams"][source, r])}" '
                            f'alt="{name(source)} flowsheet, {reo_label(r)}">' for r in REO)
            diagram = (f'<details><summary>Process flowsheet (BioSTEAM System.diagram)</summary>{parts}'
                       f'<p class="dl">Files: ' + ' · '.join(
                           f'<a href="diagrams/{data["diagrams"][source, r].stem}.{ext}">{reo_label(r)} {ext.upper()}</a>'
                           for r in REO for ext in ('svg', 'png', 'pdf')) + '</p></details>')
        return (f'<section id="{s}" role="tabpanel" hidden><h2>{SCENARIOS[s]["name"]}</h2>'
                f'<p>{escape(SCENARIOS[s]["heat"])}.</p>{_cards(on, off)}{caveat_html}'
                f'<h2>Energy analysis</h2>{_figure_html(F, energy)}{_energy_table(on, off)}'
                f'<h2>Economic and environmental breakdown</h2>{_figure_html(F, msp_fig)}{_figure_html(F, gwp_fig)}'
                f'{diagram}</section>')

    # Overall
    summary = ('<table><thead><tr><th>Case</th><th>REO</th><th>MSP<br>USD/kg H₂</th><th>Net GWP100<br>kg CO₂e/kg H₂'
               '</th><th>External-energy<br>EROI</th></tr></thead><tbody>')
    for s in SCENARIOS:
        for ree in REO:
            c = cases[s, ree]
            summary += (f'<tr><td><span class="dot" style="background:{SCENARIOS[s]["color"]}"></span>'
                        f'{SCENARIOS[s]["name"]}</td><td>{reo_label(ree)}</td><td>{_num(c["msp"], 4)}</td>'
                        f'<td>{_num(c["net_gwp"], 3)}</td><td>{_num(c["eroi"], 3)}</td></tr>')
    summary += '</tbody></table>'
    basis = (f'<div class="basis"><b>Common basis.</b> All six cases use the same dry Sargassum feed, '
             f'{_num(first["dry_kgph"], 2)} kg/h, and produce {_num(first["h2_kgph"], 2)} kg/h H₂ '
             f'({_num(first["operating_hours"], 0)} h/yr). The {name("S4")} case with REO On sets this feed: '
             f'it uses the whole cement-dust lime supply. {escape(_dry_basis(data))}<ul>'
             f'<li>{name("S1")}: no external waste heat.</li>'
             f'<li>{name("S3")}: the {name("S1")} process with carbide-plant waste heat replacing purchased LP '
             f'steam.</li>'
             f'<li>{name("S4")}: cement-plant flowsheet, cement-dust lime and clinker-cooler heat; CaCO₃ sold, '
             f'non-CaCO₃ solids disposed and GCC credited as in the other two cases, but the flowsheet differs, so it '
             f'differs from them in more than the heat source.</li></ul></div>')
    overall = (f'<section id="overall" role="tabpanel"><h2>Overall results</h2>{basis}{summary}'
               f'<div class="stack">{_figure_html(F, figs["msp"])}{_figure_html(F, figs["gwp"])}'
               f'{_figure_html(F, figs["eroi"])}</div><h2>Main conclusions</h2>{_conclusions(data)}'
               f'<p class="note">Model reconciliation: {len(checks)} checks passed '
               f'(<a href="validation.csv">validation.csv</a>).</p></section>')

    # CCS
    flags = [f"{sum(v['tier'] > 0 for v in ccs.values())} of {len(ccs)} cases qualify for a credit under "
             f"the model's 4.0 kg CO₂e/kg H₂ screening threshold."]
    for key, v in ccs.items():
        gap = abs(v['v_msp'] - v['q_msp'])
        if gap < 0.1:
            flags.append(f"{name(key[0])} {reo_label(key[1])}: {v['lower']} beats the other credit by only "
                         f"{_num(gap, 3)} USD/kg H₂.")
    near = [(key, v['q_t'] / method['q_threshold'] - 1) for key, v in ccs.items()
            if v['q_met'] and v['q_t'] / method['q_threshold'] - 1 < 0.25]
    if near:
        margins = [m for _, m in near]
        flags.append(f"45Q stored CO₂ is only {min(margins):.0%}–{max(margins):.0%} above the "
                     f"{method['q_threshold']:,.0f} t/yr minimum for " + ', '.join(f"{name(k[0])} {reo_label(k[1])}" for k, _ in near)
                     + f" ({min(ccs[k]['q_t'] for k, _ in near):,.0f}–{max(ccs[k]['q_t'] for k, _ in near):,.0f} t/yr).")
    negative = [f"{name(k[0])} {reo_label(k[1])} + {p}" for k, v in ccs.items() for p, x in (('45V', 'v_msp'), ('45Q', 'q_msp'))
                if v[x] < 0]
    if negative:
        flags.append('Negative MSP after a credit, shown as calculated: ' + ', '.join(negative) + '.')
    ccs_table = ('<table><thead><tr><th>Case</th><th>REO</th><th>Baseline MSP</th><th>+ CCS MSP</th><th>+ CCS GWP100</th>'
                 '<th>45V CI</th><th>45V tier</th><th>+ CCS + 45V MSP</th><th>45Q stored, t/yr</th>'
                 '<th>+ CCS + 45Q MSP</th><th>Lower</th></tr></thead><tbody>')
    for s in SCENARIOS:
        for ree in REO:
            v = ccs[s, ree]
            tier = f"{v['tier']:g}" if v['tier'] else 'none'
            ccs_table += (f'<tr><td>{SCENARIOS[s]["name"]}</td><td>{reo_label(ree)}</td><td>{_num(v["baseline_msp"], 4)}'
                          f'</td><td>{_num(v["ccs_msp"], 4)}</td><td>{_num(v["ccs_gwp"], 3)}</td><td>{_num(v["ci"], 3)}'
                          f'</td><td>{tier}</td><td{" class=flag" if v["v_msp"] < 0 else ""}>{_num(v["v_msp"], 4)}'
                          f'</td><td>{v["q_t"]:,.0f}{"" if v["q_met"] else " (below threshold)"}</td>'
                          f'<td{" class=flag" if v["q_msp"] < 0 else ""}>{_num(v["q_msp"], 4)}</td>'
                          f'<td><b>{v["lower"]}</b></td></tr>')
    ccs_table += '</tbody></table><p class="note">MSP in USD/kg H₂; GWP100 and CI in kg CO₂e/kg H₂.</p>'
    method_html = (
        '<div class="basis"><b>Method (s3_ccs.py, workbook basis)</b><ul>'
        f"<li>CCS captures {method['efficiency']:.0%} of the natural-gas combustion CO₂ only (direct-fired and boiler "
        f"fuel that remains after waste heat). Upstream gas, electricity and chemical emissions are not captured.</li>"
        f"<li>Cost {_num(method['capture_cost'] + method['transport_cost'] + method['storage_cost'], 1)} USD/t CO₂ "
        f"captured (capture + transport + storage); added emissions "
        f"{_num(method['capture_ef'] + method['transport_storage_ef'], 4)} kg CO₂e/kg CO₂ captured.</li>"
        f"<li>45V and 45Q are mutually exclusive; each is evaluated separately and the lower MSP is marked.</li>"
        f"<li>Credits are levelized at {method['discount_rate']:.0%} over the {method['lifetime']:g}-year plant life "
        f"(45V for {method['v_duration']:g} years, 45Q for {method['q_duration']:g} years). Prevailing wage and "
        f"apprenticeship requirements are assumed met (×{method['multiplier']:g}). 45Q: "
        f"{_num(method['q_base_rate'], 0)} USD/t base rate ({_num(method['q_base_rate'] * method['multiplier'], 0)} USD/t "
        f"with PWA), minimum {method['q_threshold']:,.0f} t/yr stored.</li>"
        '</ul></div>'
        '<div class="caveat"><b>The 45V CI is a preliminary screening value</b><ul>'
        '<li>The screen adds biogenic storage and GCC and REO displacement credits back to net GWP100 after CCS, '
        'then applies any workbook boundary adjustment. A formal 45VH2-GREET calculation is outside this report.</li>'
        + ''.join(f'<li>{escape(x)}</li>' for x in flags) + '</ul></div>')
    ccs_tab = (f'<section id="ccs" role="tabpanel" hidden><h2>CCS Analysis</h2>{method_html}{ccs_table}'
               + ''.join(_figure_html(F, f) for f in ccs_figs) + '</section>')

    tabs = [('overall', 'Overall', None)] + [(s, SCENARIOS[s]['name'], SCENARIOS[s]['color']) for s in SCENARIOS] \
        + [('ccs', 'CCS Analysis', None), ('sensitivity', 'Sensitivity analysis', None)]
    nav = ''.join(f'<button role="tab" data-tab="{i}" aria-selected="false">'
                  + (f'<span class="dot" style="background:{c}"></span>' if c else '') + f'{escape(n)}</button>'
                  for i, n, c in tabs)
    html = (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>ATT Sargassum hydrogen | Comprehensive report</title><style>{CSS}</style></head><body><div class="wrap">'
            f'<header><h1>Alkaline thermal treatment of Sargassum: hydrogen from land-based ATT and calcium carbide and cement '
            f'industry integration</h1>'
            f'<p>Techno-economic and life-cycle results, REO recovery On and Off, with CCS and 45V/45Q screening</p>'
            f'</header><nav role="tablist">{nav}</nav>{overall}'
            + ''.join(scenario_tab(s) for s in SCENARIOS) + ccs_tab
            + _sensitivity_section(F, data, sensitivity_figs)
            + f'</div><script>{JS}</script></body></html>')
    (out / REPORT_NAME).write_text(html, encoding='utf-8')
    return out / REPORT_NAME, F


def _jsonable(data, checks):
    def key(k):
        return f'{k[0]} {reo_label(k[1])}' if isinstance(k, tuple) else k
    return dict(cases={key(k): v for k, v in data['cases'].items()}, ccs={key(k): v for k, v in data['ccs'].items()},
                ccs_method=data['ccs_method'], ash_fraction=data['ash_fraction'],
                diagrams={key(k): str(v.name) for k, v in data['diagrams'].items()},
                sensitivity=data['sensitivity'], checks=checks)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--ccs-45v-workbook', type=Path, required=True, help='S3+CCS+45V calculation workbook')
    p.add_argument('--ccs-45q-workbook', type=Path, required=True, help='S3+CCS+45Q calculation workbook')
    p.add_argument('--out', type=Path, help='output folder (default: results/comprehensive_report)')
    args = p.parse_args()
    out = args.out or output_dir('comprehensive_report')
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    data = collect(args.ccs_45v_workbook, args.ccs_45q_workbook, diagram_dir=out / 'diagrams')
    checks = validate(data)
    with (out / 'validation.csv').open('w', newline='', encoding='utf-8') as file:
        writer = csv.DictWriter(file, fieldnames=list(checks[0]))
        writer.writeheader()
        writer.writerows(checks)
    path, F = write_report(out, data, checks)
    (out / 'report_values.json').write_text(json.dumps(_jsonable(data, checks), indent=1, default=float) + '\n',
                                            encoding='utf-8')
    print(path.resolve())


if __name__ == '__main__':
    main()
