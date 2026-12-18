"""Frozen before/after comparison for the UCLA high-temperature capture change.

Run ``--stage original`` before changing the model, then ``--stage updated``.
Run ``--stage adiabatic`` to compare with the saved isothermal model and
retain the original wet-capture results for the key metrics.
Existing scenario, DCF, heat integration, LCA and CCS methods are reused.
"""
import argparse
import csv
import hashlib
import importlib.metadata
import json
from pathlib import Path
import subprocess
import warnings
from html import escape

from .paths import ATT_ROOT, output_dir


def _json_default(value):
    if hasattr(value, 'item'):
        return value.item()
    raise TypeError(f'Cannot serialize {type(value).__name__}')


def provenance():
    versions = {}
    for name in ('biosteam', 'thermosteam', 'hensmith', 'numpy', 'scipy'):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = 'not installed as a distribution'
    paths = [ATT_ROOT / 'system.py', *sorted((ATT_ROOT / 'units').glob('*.py')),
             *sorted((ATT_ROOT / 'data').glob('*.yaml')),
             *sorted((ATT_ROOT / 'analyses').glob('*.py')), ATT_ROOT / '_chemicals.py']
    return dict(commit=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
                sha256={str(p.relative_to(ATT_ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in paths},
                versions=versions)


def collect(ccs_inputs):
    from . import scenarios, inventory as inv, tea, lca, marine_tea, avoided_emissions
    from .breakdown import build_att_breakdown
    from .s3_industrial import run as industrial_run
    from .release_tables import thermal_snapshot
    from ..system import calculate_att_ccs_case

    result = dict(provenance=provenance(), cases=[], process={}, supplemental=[])
    for enabled in (False, True):
        print(f'Simulating REO {"On" if enabled else "Off"}', flush=True)
        sys = scenarios.create(scenarios.ATT_S1, ree_recovery=enabled)
        units, streams = inv._units(sys), inv._streams(sys)
        base = build_att_breakdown('att_s1', sys=sys)['summary']
        utility = {r['item']: r['per_kg_dry'] for r in inv.get_att_purchased_utilities(sys)}
        dry, h2 = inv._dry_feed_kgph(sys), float(streams['h2_product'].imass['H2'])
        thermal = thermal_snapshot(sys)
        process = dict(summary=base, utilities=utility, thermal=thermal,
                       mass_elements=inv.check_att_inventory(sys),
                       water=inv.get_att_water_balance(sys),
                       unit_energy=inv.get_att_unit_energy_balance(sys),
                       units={u.ID: dict(type=type(u).__name__,
                            ins=[s.ID for s in u.ins], outs=[s.ID for s in u.outs],
                            process_duty_kW=sum(hu.unit_duty for hu in u.heat_utilities)/3600,
                            utility_duty_kW=sum(hu.duty for hu in u.heat_utilities)/3600,
                            installed_cost_USD=float(u.installed_cost), design=dict(u.design_results))
                              for u in sys.units},
                       streams={ID: dict(T_K=float(s.T), P_Pa=float(s.P), phase=s.phase,
                            mass_kgph=float(s.F_mass), Hnet_kJph=float(s.Hnet),
                            components_kgph={c.ID: float(s.imass[c.ID]) for c in s.chemicals
                                             if s.imass[c.ID]}) for ID, s in streams.items()},
                       invariants=dict(gas_yields=units['U2']._model_gas_yield_mmol_per_g_daf,
                            naoh_conversion=units['U2'].naoh_to_na2co3_conversion,
                            co2_capture=units['SCRUB'].co2_capture,
                            lime_excess=units['SCRUB'].lime_excess,
                            h2_recovery=h2/float(streams['att_gas'].imass['H2']),
                            c1_conversion=inv._ATT['downstream']['causticization_conversion']))
        result['process'][str(enabled)] = process
        _, hours, load = marine_tea.operating_mode()
        marine, mw = marine_tea.evaluate_case(sys, marine_tea.s1_reference(sys), 'S2',
                            sources=('jacket', 'scavenge', 'exhaust'), hours=hours, load=load)
        industrial = industrial_run(system=sys, enable_ree_recovery=enabled)
        process['marine_whr'], process['industrial_whr'] = mw, industrial
        burner = float(inv._NG['burner_efficiency'])
        boiler = float(inv._LCA['steam_boiler_efficiency'])
        gross_fired = utility['Direct-fired natural gas: fuel input (LHV)']*dry/3.6
        gross_boiler = utility['LP steam: boiler natural gas (LHV)']*dry/3.6
        offset = inv.get_att_tail_gas_offset(sys)['offset_MJph']/3.6
        for scenario, summary, steam_whr, fired_whr, auxiliary in (
            ('S1', base, 0., 0., 0.),
            ('S2', dict(MSP_USD_per_kg_H2=marine['MSP_USD_per_kg_H2'],
                       GWP_kgCO2e_per_kg_H2=marine['GWP_kgCO2e_per_kg_H2'],
                       FCI_MUSD=marine['FCI_USD']/1e6, AOC_MUSD_per_yr=marine['AOC_net_USD_per_yr']/1e6),
                   sum(a['assigned_kW'] for a in mw['assignments'] if 'steam' in a['sink_utility']),
                   sum(a['assigned_kW'] for a in mw['assignments'] if 'natural_gas' in a['sink_utility']),
                   mw['pump_kW']),
            ('S3', dict(MSP_USD_per_kg_H2=industrial['s3_MSP_usd_per_kg_H2'],
                       GWP_kgCO2e_per_kg_H2=industrial['s3_GWP_kg_per_kg_H2'],
                       FCI_MUSD=industrial['s3_FCI_usd']/1e6,
                       AOC_MUSD_per_yr=industrial['s3_net_AOC_usd_per_year']/1e6),
                   industrial['used_average_kW'], 0., industrial['auxiliary_average_kW'])):
            fired, boiler_fuel = gross_fired-fired_whr/burner-offset, gross_boiler-steam_whr/boiler
            ci = avoided_emissions.calculate_avoided_emissions(sys,
                        original_ci=summary['GWP_kgCO2e_per_kg_H2'], include_decomposition=False)['per_kg_h2']
            row = dict(summary, scenario=scenario, ree_enabled=enabled,
                       main_CI_kgCO2e_per_kg_H2=ci['main_CI'],
                       H2_kgph=h2, operating_hours=float(sys.operating_hours),
                       internal_heat_recovery_kW=thermal['hxn_validation']['recovered_kW'],
                       external_waste_heat_kW=steam_whr+fired_whr,
                       purchased_LP_steam_kW=boiler_fuel*boiler,
                       LP_steam_kgph=utility['LP steam: mass']*dry * (1-steam_whr/(gross_boiler*boiler)),
                       fired_NG_LHV_kW=fired, boiler_NG_LHV_kW=boiler_fuel,
                       total_NG_LHV_kW=fired+boiler_fuel,
                       electricity_kW=utility['Electricity: total']*dry+auxiliary,
                       cooling_kW=utility['Cooling water: heat removed']*dry/3.6,
                       cooling_water_kgph=utility['Cooling water: circulation']*dry,
                       fresh_process_water_kgph=sum(float(s.imass['Water']) for s in sys.feeds
                           if s.ID in ('dissolution_water','f2_wash_water','f1_wash_water')),
                       recovered_gas_water_kgph=sum(float(streams[ID].imass['Water']) for ID in
                                                   ('u3_condensate', 'u3_dryer_removed_water')),
                       capture_net_process_kW=process['units']['SCRUB']['process_duty_kW'],
                       gas_cooling_process_kW=process['units']['U3HX']['process_duty_kW'],
                       flash_process_kW=process['units']['U3C']['process_duty_kW'],
                       capture_solids_conditioning_kW=process['units']['SC3']['process_duty_kW'])
            result['cases'].append(row)
            print(f'{scenario} REO={enabled}: MSP={row["MSP_USD_per_kg_H2"]:.8f}, GWP={row["GWP_kgCO2e_per_kg_H2"]:.8f}', flush=True)
            if scenario == 'S3':
                source = next(x for x in ccs_inputs if x['case'] == ('REO ON' if enabled else 'REO OFF'))
                common = dict(source['common'], ng=(fired+boiler_fuel)*3.6*lca._factors(None)['natural_gas_combustion']/h2,
                              h2_kgph=h2, hours=float(sys.operating_hours))
                baseline = dict(case=source['case'], msp=row['MSP_USD_per_kg_H2'], gwp=ci['main_CI'],
                                gcc=ci['avoided_gcc_production_emissions'], reo=ci['avoided_reo_production_emissions'],
                                ci_adjustment=source['baseline']['ci_adjustment'])
                # Source JSON preserves the workbook's existing policy assumptions.
                policies = {k: {key: v[key] for key in (('duration','pwa') if k=='45V' else
                           ('duration','pwa','base_rate','threshold','other_eligibility'))}
                            for k,v in source['policies'].items()}
                result['supplemental'].append(calculate_att_ccs_case(baseline, common, policies))
    return result


HEAT_METRICS = {
    'capture_net_process_kW': ('Capture net process duty', 'kW, signed'),
    'gas_cooling_process_kW': ('Gas heat exchange and condensation', 'kW, signed'),
    'flash_process_kW': ('U3C flash duty', 'kW, signed'),
    'capture_solids_conditioning_kW': ('Capture solids drying/cooling', 'kW, signed'),
    'internal_heat_recovery_kW': ('Internal HXN recovery', 'kW'),
    'external_waste_heat_kW': ('External waste heat delivered', 'kW'),
    'purchased_LP_steam_kW': ('Purchased LP steam heat', 'kW utility'),
    'LP_steam_kgph': ('Purchased LP steam', 'kg/h'),
    'fired_NG_LHV_kW': ('Fired natural gas', 'kW LHV'),
    'boiler_NG_LHV_kW': ('Boiler natural gas', 'kW LHV'),
    'total_NG_LHV_kW': ('Total natural gas', 'kW LHV'),
    'electricity_kW': ('Electricity including WHR auxiliaries and CW pumps', 'kW'),
    'cooling_kW': ('Cooling water heat rejection', 'kW removed'),
    'cooling_water_kgph': ('Cooling water circulation', 'kg/h'),
    'fresh_process_water_kgph': ('Fresh dissolution, wash and capture water', 'kg/h'),
    'recovered_gas_water_kgph': ('Gas water recovered in U3C and U3D', 'kg/h'),
}
TEA_METRICS = {
    'MSP_USD_per_kg_H2': ('H2 MSP', 'USD/kg H2'),
    'GWP_kgCO2e_per_kg_H2': ('Process GWP100, existing storage credit', 'kg CO2e/kg H2'),
    'main_CI_kgCO2e_per_kg_H2': ('Main CI, existing GCC/REO displacement', 'kg CO2e/kg H2'),
    'FCI_MUSD': ('Fixed capital investment', 'million USD'),
    'AOC_MUSD_per_yr': ('Net annual operating cost, after coproduct revenue', 'million USD/year'),
}

ADIABATIC_HEAT_METRICS = {
    'capture_outlet_C': ('SCRUB outlet temperature (gas and solids)', '°C'),
    'capture_external_heat_kW': ('SCRUB external heating', 'kW utility'),
    'capture_external_cooling_kW': ('SCRUB external cooling', 'kW removed'),
    'net_external_heating_kW': ('Net external heating after HXN and WHR', 'kW utility'),
    **HEAT_METRICS,
}
ADIABATIC_TEA_METRICS = {
    **TEA_METRICS,
    'main_CI_kgCO2e_per_kg_H2': ('Net GWP100 with GCC/REO displacement, before beach avoidance', 'kg CO2e/kg H2'),
    'GWP_with_beach_kgCO2e_per_kg_H2': ('GWP100 with potential beach decomposition avoidance', 'kg CO2e/kg H2'),
    'gross_OPEX_MUSD_per_yr': ('Gross operating cost before coproduct revenue', 'million USD/year'),
    'carbonate_production_t_per_yr': ('CaCO3 coproduct production', 't/year'),
    'carbonate_revenue_USD_per_yr': ('CaCO3 coproduct revenue', 'USD/year'),
    'solid_disposal_USD_per_yr': ('Solid waste disposal, including carbonate cake impurities', 'USD/year'),
    'H2_kgph': ('H2 component production', 'kg/h'),
}


def add_refinement_metrics(snapshot):
    """Extend saved case ledgers from their own flows, without re-simulation."""
    import biosteam as bst
    from .._chemicals import create_chemicals
    from . import avoided_emissions, inventory, tea

    create_chemicals(include_att=True)
    prices = tea._T['prices']
    for flag, process in snapshot['process'].items():
        streams = process['streams']
        feed = bst.Stream(None, units='kg/hr', **streams['att_sargassum_feed']['components_kgph'])
        beach = avoided_emissions.decomposition_emissions(feed)['avoided_co2e_kg']
        roasting = streams.get('ree_product', {}).get('components_kgph', {})
        reo_revenue_per_hour = roasting.get('REO', 0.) * prices['REO']['value']
        base = process['summary']
        capture = process['units']['SCRUB']['utility_duty_kW']
        for case in snapshot['cases']:
            if str(case['ree_enabled']) != flag:
                continue
            hours = case['operating_hours']
            carbonate_revenue = base['CaCO3_sales_revenue_USD_per_yr']
            solid_disposal = (base['CaCO3_cake_disposal_USD_per_yr']
                              - streams['salt_cake']['mass_kgph'] * hours * prices['disposal_solid']['value']
                              - streams['att_char']['mass_kgph'] * hours * min(0., prices['att_char']['value']))
            case.update(capture_outlet_C=streams['u3_scrubbed_gas']['T_K'] - 273.15,
                        capture_external_heat_kW=max(0., capture), capture_external_cooling_kW=max(0., -capture),
                        net_external_heating_kW=case['fired_NG_LHV_kW'] * inventory._NG['burner_efficiency']
                        + case['purchased_LP_steam_kW'],
                        GWP_with_beach_kgCO2e_per_kg_H2=case['main_CI_kgCO2e_per_kg_H2'] - beach / case['H2_kgph'],
                        carbonate_production_t_per_yr=base['CaCO3_recovered_t_per_yr'],
                        carbonate_revenue_USD_per_yr=carbonate_revenue,
                        solid_disposal_USD_per_yr=solid_disposal,
                        gross_OPEX_MUSD_per_yr=case['AOC_MUSD_per_yr']
                        + (carbonate_revenue + reo_revenue_per_hour * hours) / 1e6)


def comparison_rows(original, updated, metrics):
    old = {(r['scenario'], r['ree_enabled']): r for r in original['cases']}
    rows = []
    for r in updated['cases']:
        before = old[r['scenario'], r['ree_enabled']]
        for key, (label, unit) in metrics.items():
            a, b = before[key], r[key]
            rows.append(dict(scenario=r['scenario'], REO='On' if r['ree_enabled'] else 'Off',
                metric=label, unit=unit, original=a, updated=b, change=b-a,
                percent_change=100*(b-a)/abs(a) if abs(a)>1e-9 and unit!='°C' else None))
    return rows


def write_comparison(out, original, updated, wet_reference=None):
    adiabatic = wet_reference is not None
    heat = comparison_rows(original, updated, ADIABATIC_HEAT_METRICS if adiabatic else HEAT_METRICS)
    economics = comparison_rows(original, updated, ADIABATIC_TEA_METRICS if adiabatic else TEA_METRICS)
    mass = []
    for enabled in ('False', 'True'):
        for ID in ('att_gas', 'scrubber_lime', 'u3_scrubbed_gas', 'scrubber_cake',
                   'u3_condensate', 'u3_dryer_removed_water'):
            a, b = (data['process'][enabled]['streams'][ID] for data in (original, updated))
            quantities = {'Total mass (kg/h)': (a['mass_kgph'], b['mass_kgph']),
                          'Temperature (K)': (a['T_K'], b['T_K']),
                          'Moisture mass fraction': tuple(x['components_kgph'].get('Water',0.)/x['mass_kgph']
                                                        if x['mass_kgph'] else 0. for x in (a,b))}
            for component in sorted(a['components_kgph'].keys() | b['components_kgph'].keys()):
                quantities[component+' (kg/h)'] = (a['components_kgph'].get(component,0.),
                                                  b['components_kgph'].get(component,0.))
            for quantity, (old_value, new_value) in quantities.items():
                mass.append(dict(REO='On' if enabled=='True' else 'Off', stream=ID, quantity=quantity,
                                 original=old_value, updated=new_value, change=new_value-old_value))
    supplemental = []
    old = {r['case']: r for r in original['supplemental']}
    for r in updated['supplemental']:
        before = old[r['case']]
        for policy in (None, '45V', '45Q'):
            a, b = (before['policies'][policy], r['policies'][policy]) if policy else (before, r)
            p = r['policies'].get(policy, {})
            supplemental.append(dict(case=r['case']+' S3 + CCS'+(' + '+policy if policy else ''),
                original_MSP=a['msp'], updated_MSP=b['msp'], change_MSP=b['msp']-a['msp'],
                original_GWP=a['gwp'], updated_GWP=b['gwp'], change_GWP=b['gwp']-a['gwp'],
                updated_CI=r['policies']['45V']['ci'],
                combustion_CO2_kg_per_kg_H2=r['common']['ng'],
                captured_CO2_kg_per_kg_H2=r['captured'],
                stored_CO2_t_per_year=r['policies']['45Q']['annual_stored_t'],
                annual_credit_USD_per_kg_H2=p.get('annual_rate', 0.),
                annual_credit_USD=p.get('annual_total', 0.),
                levelized_credit_USD_per_kg_H2=p.get('levelized', 0.),
                credit_45V_tier=r['policies']['45V']['tier'] if policy=='45V' else None,
                credit_45Q_USD_per_t=r['policies']['45Q']['rate'] if policy=='45Q' else None))
    history = []
    if adiabatic:
        key_metrics = {'internal_heat_recovery_kW': HEAT_METRICS['internal_heat_recovery_kW'],
                       'external_waste_heat_kW': HEAT_METRICS['external_waste_heat_kW'], **{
                           key: ADIABATIC_TEA_METRICS[key] for key in (
                               'MSP_USD_per_kg_H2', 'GWP_kgCO2e_per_kg_H2', 'main_CI_kgCO2e_per_kg_H2',
                               'GWP_with_beach_kgCO2e_per_kg_H2')}}
        wet = comparison_rows(wet_reference, updated, key_metrics)
        isothermal = comparison_rows(original, updated, key_metrics)
        history = [dict(scenario=a['scenario'], REO=a['REO'], metric=a['metric'], unit=a['unit'],
                        wet_capture=a['original'], isothermal_capture=b['original'], adiabatic_capture=a['updated'],
                        change_vs_wet=a['change']) for a,b in zip(wet,isothermal)]
    checks = []
    for enabled in ('False','True'):
        a, b = original['process'][enabled], updated['process'][enabled]
        checks.extend(dict(REO=enabled, check=key, original=value, updated=b['invariants'][key],
                           passed=value==b['invariants'][key]) for key,value in a['invariants'].items())
        checks.append(dict(REO=enabled, check='Whole-system mass relative residual',
                      value=b['mass_elements']['mass_relative_error'],
                      passed=abs(b['mass_elements']['mass_relative_error'])<1e-8))
        for element, value in b['mass_elements']['element_relative_error'].items():
            checks.append(dict(REO=enabled, check=element+' relative residual', value=value, passed=abs(value)<1e-8))
        for ID in ('SCRUB','F3','SC3','U3HX','U3C'):
            row = next(x for x in b['unit_energy'] if x['unit']==ID)
            checks.append(dict(REO=enabled, check=ID+' energy residual MJ/kg dry',
                              value=row['unexplained_MJ_per_kg_dry'],
                              passed=abs(row['unexplained_MJ_per_kg_dry'])<1e-7))
        water = next(x['kg_per_kg_dry'] for x in b['water'] if x['group']=='check')
        checks.append(dict(REO=enabled, check='Water residual kg/kg dry', value=water, passed=abs(water)<1e-8))
        if adiabatic:
            snapshots = b['streams']
            gas, solids = (snapshots[k] for k in ('u3_scrubbed_gas','capture_hot_solids'))
            inlet, lime = (snapshots[k] for k in ('att_gas','scrubber_lime'))
            capture = b['units']['SCRUB']
            checks.extend([
                dict(REO=enabled, check='Zero bed utility and common gas and dry solids outlet temperature',
                     passed=(capture['utility_duty_kW']==0. and gas['phase']=='g' and solids['phase']=='s'
                             and solids['components_kgph'].get('Water',0.)==0. and gas['T_K']==solids['T_K'])),
                dict(REO=enabled, check='U2 gas outlet remains at 500 °C', passed=abs(inlet['T_K']-773.15)<1e-8),
                dict(REO=enabled, check='Stream balance confirms capture of 99% of inlet CO2',
                     passed=abs(gas['components_kgph']['CarbonDioxide']/inlet['components_kgph']['CarbonDioxide']-.01)<1e-10),
                dict(REO=enabled, check='Ca(OH)2 conversion equals 1/1.1',
                     passed=abs(1.-solids['components_kgph']['CaOH2']/lime['components_kgph']['CaOH2']-1./1.1)<1e-10),
            ])
    for path, old_hash in original['provenance']['sha256'].items():
        if path.startswith('data') and Path(path).name != 'att.yaml':
            checks.append(dict(check='Unchanged '+path,
                               passed=updated['provenance']['sha256'][path]==old_hash))
    for row in checks:
        row['passed'] = bool(row['passed'])
    (out/'checks.json').write_text(json.dumps(checks, indent=2), encoding='utf-8')
    if any(not r['passed'] for r in checks):
        raise RuntimeError('Comparison checks failed; see checks.json')
    from openpyxl import Workbook
    book = Workbook()
    book.remove(book.active)
    tables = [('Table 1 Heat utilities', heat), ('Table 2 TEA LCA', economics),
              ('Table 3 Supplemental', supplemental), ('Table 4 Mass inventory', mass)]
    if history:
        tables.append(('Table 5 Historical context', history))
    for name, rows in tables:
        columns = list(rows[0])
        with (out/(name.split()[1]+'_comparison.csv')).open('w', newline='', encoding='utf-8-sig') as file:
            writer = csv.DictWriter(file, columns)
            writer.writeheader()
            writer.writerows(rows)
        sheet = book.create_sheet(name)
        sheet.append(columns)
        for row in rows:
            sheet.append([row.get(col) for col in columns])
        sheet.freeze_panes='A2'
        sheet.auto_filter.ref=sheet.dimensions
        for col in sheet.columns:
            sheet.column_dimensions[col[0].column_letter].width=min(60,max(14,max(len(str(c.value or '')) for c in col)+2))
    book.save(out/'capture_comparison.xlsx')
    def table(rows):
        columns = list(rows[0])
        fmt = lambda v: '' if v is None else f'{v:,.6g}' if isinstance(v, float) else escape(str(v))
        return '<table><thead><tr>'+''.join('<th>'+escape(c)+'</th>' for c in columns)+'</tr></thead><tbody>'+''.join(
            '<tr>'+''.join('<td>'+fmt(row.get(c))+'</td>' for c in columns)+'</tr>' for row in rows)+'</tbody></table>'
    note = (ATT_ROOT/'scenario_docs'/'HIGH_TEMPERATURE_CO2_CAPTURE.md').read_text(encoding='utf-8')
    html = '<!doctype html><html><head><meta charset="utf-8"><title>ATT high-temperature capture comparison</title><style>'
    html += 'body{font:15px system-ui;margin:2rem;color:#162832}table{border-collapse:collapse;margin:1rem 0;font-size:13px}td,th{border:1px solid #ccd5db;padding:.45rem;text-align:right}th{background:#e6f0ed}pre{white-space:pre-wrap;font:inherit;max-width:95ch}h2{margin-top:2rem}</style></head><body>'
    html += '<h1>ATT high-temperature CO2 capture</h1><p>Immediate baseline commit: '+original['provenance']['commit']+'</p>'
    if adiabatic:
        html += '<p>The comparison columns original and updated mean isothermal and adiabatic SCRUB. The historical table also shows the wet-capture model at commit '+wet_reference['provenance']['commit']+'.</p>'
    html += '<p>Matched environment; original model simulated before changes. Positive process duty adds heat; negative removes heat. Recovery and fuel consumption are positive magnitudes. HXN recovery is process-side; purchased steam is utility-side; gas is LHV fuel. Changes = updated minus original. Percent = change / absolute original; omitted for zero baselines.</p>'
    html += '<p>Process GWP retains the existing storage credit. Main CI adds existing GCC/REO displacement. The potential beach avoidance column applies the existing beach model to main CI. Supplemental CCS uses main CI before beach avoidance.</p>'
    html += '<h2>Engineering basis and limitations</h2><pre>'+escape(note)+'</pre>'
    if adiabatic:
        html += '<p>Heat from the U2 gas and carbonation supplies the wet-lime duty. The lower F3 inlet temperature changes the sensible heat available at U3HX and SC3. With REO on, network rematching also shifts compressor heat away from D0 and reduces the U3HX duty recovered at D0. The lower network recovery raises purchased steam and GWP in that case. Restored lime carbonate increases saleable CaCO3 and reduces impurity disposal.</p>'
    html += '<h2>Table 1. Heat balance and utilities</h2>'+table(heat)
    html += '<h2>Table 2. TEA and LCA</h2>'+table(economics)
    html += '<h2>Table 3. Supplemental CCS and incentives</h2><p>MSP: USD/kg H2; GWP and CI: kg CO2e/kg H2. Incentives are mutually exclusive. Existing policy eligibility assumptions retained; tier and eligible storage recalculated.</p>'+table(supplemental)
    html += '<h2>Affected stream inventory</h2><p>The physical process is shared by S1, S2 and S3 for each REO configuration.</p>'+table(mass)
    if history:
        html += '<h2>Historical wet, isothermal and adiabatic results</h2>'+table(history)
    html += '<h2>Verification</h2><p>All comparison checks passed; see checks.json and the two snapshots for mass, element, water, energy and HXN audits, stream compositions, equipment design and utility ledgers.</p></body></html>'
    (out/'capture_comparison.html').write_text(html, encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage', choices=('original','updated','adiabatic'), required=True)
    parser.add_argument('--ccs-inputs', type=Path)
    args = parser.parse_args()
    out = output_dir('capture_comparison')
    out.mkdir(parents=True, exist_ok=True)
    if args.stage == 'adiabatic':
        isothermal = json.loads((out/'updated.json').read_text(encoding='utf-8'))
        wet = json.loads((out/'original.json').read_text(encoding='utf-8'))
        source = json.loads((out/'ccs_inputs.json').read_text(encoding='utf-8'))
        warnings.filterwarnings('ignore')
        data = collect(source)
        for snapshot in (wet, isothermal, data):
            add_refinement_metrics(snapshot)
        out = output_dir('adiabatic_capture')
        out.mkdir(parents=True, exist_ok=True)
        (out/'updated.json').write_text(json.dumps(data, indent=2, default=_json_default), encoding='utf-8')
        write_comparison(out, isothermal, data, wet_reference=wet)
        return
    if args.stage == 'original':
        if args.ccs_inputs is None:
            parser.error('--ccs-inputs is required for the original run')
        source = json.loads(args.ccs_inputs.read_text(encoding='utf-8'))
        (out/'ccs_inputs.json').write_text(json.dumps(source, indent=2), encoding='utf-8')
    else:
        source = json.loads((out/'ccs_inputs.json').read_text(encoding='utf-8'))
    warnings.filterwarnings('ignore')
    data = collect(source)
    (out/f'{args.stage}.json').write_text(json.dumps(data, indent=2, default=_json_default), encoding='utf-8')
    if args.stage == 'updated':
        write_comparison(out, json.loads((out/'original.json').read_text(encoding='utf-8')), data)


if __name__ == '__main__':
    main()
