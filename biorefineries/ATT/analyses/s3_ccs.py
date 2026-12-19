"""Workbook-backed S3 CCS supplement, with mutually exclusive 45V/45Q cases.

Current report data supply the baseline; CCS accounting lives in system.py.
Run with both source workbooks and --report to replace the supplement in place.
"""
import argparse
from base64 import b64encode
import csv
from datetime import datetime, timezone
import hashlib
from html import escape
import json
import math
import os
from pathlib import Path
import re
import shutil

from openpyxl import load_workbook


SECTION_ID = 's3-ccs'
TAB = ('<button id="tab-S3-ccs" role="tab" aria-controls="panel-S3-ccs" '
       'aria-selected="false" tabindex="-1" data-tab="S3-ccs">S3 + CCS + 45V/45Q</button>')
PAYLOAD = r'const ATT_DATA = (.*?);\s*const \$='
BEGIN, END = '<!-- ATT_CCS_BEGIN -->', '<!-- ATT_CCS_END -->'
COMMON_ROWS = dict(ng=5, efficiency=9, capture_cost=10, transport_cost=11,
                   storage_cost=12, capture_ef=14, transport_storage_ef=15,
                   lifetime=58, discount_rate=60)
BASE_ROWS = dict(msp=3, gwp=4, gcc=6, reo=7)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save_csv(path, rows):
    with Path(path).open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def calculate_case(baseline, common, policies, include_storage_credit_in_45v_ci=False):
    """Use the ATT model's shared supplemental calculation (see calculate_att_ccs_case for the 45V CI option)."""
    from biorefineries.ATT.system import calculate_att_ccs_case
    return calculate_att_ccs_case(baseline, common, policies,
                                  include_storage_credit_in_45v_ci=include_storage_credit_in_45v_ci)


def waterfall_rows(case, policy, metric):
    """Amounts, signed changes and running totals used by figures and CSVs."""
    r, p = case, case['policies'][policy]
    if metric == 'msp':
        stages = [('S3 baseline', r['baseline']['msp'], 'total'),
                  ('Capture', r['capture_increment'], 'increment'),
                  ('Pipeline transport', r['transport_increment'], 'increment'),
                  ('Geological storage', r['storage_increment'], 'increment'),
                  ('S4 (S3 + CCS)', r['msp'], 'total'),
                  ('Levelized '+policy+' credit', -p['levelized'], 'increment'),
                  ('Final S4 + '+policy, p['msp'], 'total')]
        unit = 'USD/kg H2'
    else:
        stages = [('S3 baseline', r['baseline']['gwp'], 'total'),
                  ('Gross CO2 capture', -r['captured'], 'increment'),
                  ('Capture emissions', r['capture_emissions'], 'increment'),
                  ('Transport and storage emissions', r['transport_storage_emissions'], 'increment'),
                  ('Final S3 + CCS GWP', r['gwp'], 'total')]
        unit = 'kg CO2e/kg H2'
    current, rows = 0., []
    for step, (label, value, kind) in enumerate(stages):
        start = 0. if kind=='total' else current
        end = value if kind=='total' else current+value
        if kind=='total' and step and not math.isclose(current, end, abs_tol=1e-11):
            raise ValueError(f'{r["case"]} {policy} {metric}: waterfall does not close')
        rows.append(dict(case=r['case'], policy=policy, metric=metric, step=step,
                         component=label, value=value, unit=unit, kind=kind, start=start, end=end))
        current = end
    return rows


def collect(workbook_v, workbook_q, model, scenario='S3', include_storage_credit_in_45v_ci=False):
    """Audit source formulas/caches and reconcile against the saved model inventory.

    Reproduce workbook targets independently, then apply their assumptions to
    full-precision model baselines and combustion inventories for the report.
    ``scenario`` selects the model baseline (S3, or S1, S2 or S4 with the same method).
    The workbook reproduction always uses the workbooks' own 45V CI (storage credit kept);
    ``include_storage_credit_in_45v_ci`` sets the 45V CI of the model cases (default: storage
    credit added back, see system.calculate_att_ccs_case).
    """
    books, cells, sources = {}, [], []
    for policy, path in [('45V', workbook_v), ('45Q', workbook_q)]:
        formulas = load_workbook(path, read_only=True, data_only=False)
        values = load_workbook(path, read_only=True, data_only=True)
        books[policy] = {s.title: {c.coordinate: c.value for row in s for c in row if c.value is not None}
                         for s in values}
        for s in formulas:
            for row in s:
                for cell in row:
                    if cell.value is not None:
                        cached = values[s.title][cell.coordinate].value
                        if cell.data_type=='f' and cached is None:
                            raise ValueError(f'{path.name}: recalculate missing Excel cache at {s.title}!{cell.coordinate}')
                        cells.append(dict(policy=policy, workbook=path.name, sheet=s.title,
                                          cell=cell.coordinate, formula_or_input=cell.value, cached_value=cached))
        for source_row, row in enumerate(values['source'].iter_rows(min_row=2, max_col=6, values_only=True), 2):
            if row[0] is not None:
                calc_row = {2:9,3:10,4:11,5:12,6:13,7:14,8:15,9:16}.get(source_row)
                active = books[policy]['S3+CCS'][f'B{calc_row}'] if calc_row else row[1]
                sources.append(dict(policy=policy, parameter=row[0], value=row[1], active_value=active,
                                    status='OUTDATED SOURCE IGNORED' if active!=row[1] else 'CURRENT',
                                    literature_range=row[2] or '', unit=row[3] or '', reference=row[4] or '', url=row[5] or ''))
        formulas.close()
        values.close()

    checks, baselines, cases = [], [], []

    def check(case, name, actual, expected, tolerance=1e-11):
        numeric = isinstance(actual, (float, int)) and isinstance(expected, (float, int))
        passed = math.isclose(actual, expected, abs_tol=tolerance, rel_tol=1e-11) if numeric else actual==expected
        checks.append(dict(case=case, check=name, actual=actual, expected=expected,
                           difference=actual-expected if numeric else '', status='PASS' if passed else 'FAIL'))
        if not passed:
            raise ValueError(f'{case}: {name}: {actual!r} != {expected!r}')

    for col, enabled in [('B', True), ('H', False)]:
        name = 'REO ON' if enabled else 'REO OFF'
        v = {int(k[len(col):]): value for k, value in books['45V']['S3+CCS'].items() if re.fullmatch(col+r'\d+', k)}
        q = {int(k[len(col):]): value for k, value in books['45Q']['S3+CCS'].items() if re.fullmatch(col+r'\d+', k)}
        common = {k: v[row] for k, row in COMMON_ROWS.items()}
        common.update(h2_kgph=q[47], hours=q[48])
        for row in list(BASE_ROWS.values())+list(COMMON_ROWS.values()):
            check(name, f'Shared 45V/45Q input {col}{row}', v[row], q[row])
        b = dict(case=name, **{k:v[row] for k, row in BASE_ROWS.items()}, ci_adjustment=v[49])
        # PWA and other eligibility are independently assumed, as requested.
        policies = {'45V': dict(duration=v[59], pwa=True),
                    '45Q': dict(duration=q[59], pwa=q[52]=='Yes', base_rate=q[53], threshold=q[50], other_eligibility=q[69]=='Yes')}
        # The workbooks' own 45V CI keeps the biogenic storage credit.
        r = calculate_case(b, common, policies, include_storage_credit_in_45v_ci=True)
        expected = {13: common['capture_cost']+common['transport_cost']+common['storage_cost'],
                    16: common['capture_ef']+common['transport_storage_ef'], 18:r['captured'],
                    19:r['residual'], 20:r['transported'], 21:r['stored'],
                    23:r['capture_increment'], 24:r['transport_increment'], 25:r['storage_increment'],
                    26:r['added_cost'], 27:r['msp'], 28:r['msp']-b['msp'], 29:r['msp']/b['msp']-1,
                    31:r['captured'], 32:r['capture_emissions'], 33:r['transport_storage_emissions'],
                    34:r['added_emissions'], 35:r['avoided'], 36:r['gwp'], 37:b['gwp']-r['gwp'],
                    38:1-r['gwp']/b['gwp'], 40:r['avoided']/r['captured'],
                    41:r['added_cost']/r['avoided']*1000, 42:(r['captured']-b['gwp'])/r['captured'],
                    45:r['msp'], 46:r['gwp']}
        for policy, cached in [('45V', v), ('45Q', q)]:
            p = r['policies'][policy]
            targets = dict(expected)
            targets.update({52:'Yes', 53:p['base_rate'], 54:p['multiplier'],
                            56:p['annual_rate'], 61:p['credit_pvaf'], 62:p['lifetime_pvaf'],
                            63:p['factor'], 64:p['levelized'], 65:p['msp'],
                            66:r['msp']-p['msp'], 67:p['levelized']/r['msp'], 68:p['msp']/b['msp']-1})
            if policy=='45V':
                targets.update({47:b['gcc'], 48:b['reo'], 50:p['ci'], 55:p['tier']})
                # Audit the actual erroneous source percentage without propagating it.
                targets[68] = p['msp']/books['45V']['S3+CCS']['B3']-1
            else:
                targets.update({49:p['annual_stored_t'], 55:p['rate'], 69:'Yes',
                                70:'Yes' if p['threshold_met'] else 'No',
                                71:common['h2_kgph']*common['hours'], 72:p['annual_total'],
                                73:p['annual_total']*p['credit_pvaf'], 74:r['gwp']})
            for row, number in targets.items():
                check(name, f'{policy}:S3+CCS!{col}{row}', cached[row], number)
            columns = ('B','C','D') if enabled else ('I','J','K')
            summary = {3:(b['msp'],r['msp'],p['msp']), 4:(b['gwp'],r['gwp'],r['gwp']),
                       5:(None,p['ci'] if policy=='45V' else p['annual_stored_t'],
                          p['ci'] if policy=='45V' else p['annual_stored_t']),
                       6:(None,None,p['annual_rate']), 7:(None,None,p['levelized']),
                       8:(None,targets[29],targets[68]), 9:(None,-targets[38],-targets[38])}
            for row, numbers in summary.items():
                for prefix, number in zip(columns, numbers):
                    if number is not None:
                        check(name, f'{policy}:summary!{prefix}{row}', books[policy]['summary'][f'{prefix}{row}'], number)
        # Calculation sheets take precedence over outdated literature registers.
        for policy in books:
            for source_row, calc_row in {2:9,3:10,4:11,5:12,6:13,7:14,8:15,9:16}.items():
                source_value = books[policy]['source'][f'B{source_row}']
                if source_value == v[calc_row]:
                    check(name, f'{policy}:source!B{source_row}', source_value, v[calc_row])
                else:
                    checks.append(dict(case=name, check=f'{policy}:source!B{source_row}',
                                       actual=source_value, expected=v[calc_row],
                                       difference=source_value-v[calc_row], status='OUTDATED SOURCE IGNORED'))
        annual = next(x for x in model['ree_tea']['cases'] if x['scenario']==scenario and x['ree_enabled']==enabled)
        carbon = next(x for x in model['tables']['main_ci'] if x['scenario']==scenario and x['ree_enabled']==enabled and x['basis']=='per_kg_h2')
        process = next(x for x in model['tables']['six_case_performance'] if x['scenario']==scenario and str(x['ree_enabled'])==str(enabled))
        assumptions = {x['parameter']:x['value'] for x in model['assumptions']}
        ef = assumptions['lca.emission_factors.natural_gas_combustion.value']
        fired = process['fired_NG_LHV_kW']*3.6*ef/annual['h2_kg_per_hour']
        boiler = process['boiler_NG_LHV_kW']*3.6*ef/annual['h2_kg_per_hour']
        model_ng = fired+boiler
        check(name, 'Residual NG fuel ledger closure', process['external_NG_LHV_kW'],
              process['fired_NG_LHV_kW']+process['boiler_NG_LHV_kW'])
        references = dict(msp=annual['dcf_msp_usd_per_kg_H2'], gwp=carbon['main_CI'],
                          gcc=carbon['avoided_gcc_production_emissions'], reo=carbon['avoided_reo_production_emissions'],
                          ng=model_ng, h2_kgph=annual['h2_kg_per_hour'], hours=annual['operating_hours'])
        for key, number in references.items():
            source = b[key] if key in b else common[key]
            tolerance = .00000051 if key in BASE_ROWS else .000051 if key=='ng' else .0051 if key=='h2_kgph' else 1e-11
            status = 'ROUNDING' if abs(source-number)<=tolerance else 'WORKBOOK ASSUMPTION DIFFERS'
            baselines.append(dict(case=name, parameter=key, workbook_value=source, model_value=number,
                                  difference=source-number, status=status,
                                  fired_NG_LHV_kW=process['fired_NG_LHV_kW'] if key=='ng' else '',
                                  boiler_NG_LHV_kW=process['boiler_NG_LHV_kW'] if key=='ng' else '',
                                  fired_CO2_kg_per_kg_H2=fired if key=='ng' else '',
                                  boiler_CO2_kg_per_kg_H2=boiler if key=='ng' else ''))
            if status == 'ROUNDING':
                check(name, 'Model baseline '+key, source, number, tolerance=tolerance)
        financial = {x['parameter']:x['value'] for x in model['tables']['dcf_financial_assumptions']}
        check(name, 'ATT discount rate', common['discount_rate'], financial['IRR'])
        check(name, 'ATT lifetime', common['lifetime'], financial['duration'][1]-financial['duration'][0])
        workbook_result = r
        model_baseline = dict(b, **{k: references[k] for k in BASE_ROWS},
                              storage=-carbon['existing_storage_credit'])
        model_common = dict(common, **{k: references[k] for k in ('ng', 'h2_kgph', 'hours')})
        model_common.update(discount_rate=financial['IRR'],
                            lifetime=financial['duration'][1]-financial['duration'][0])
        r = calculate_case(model_baseline, model_common, policies,
                           include_storage_credit_in_45v_ci=include_storage_credit_in_45v_ci)
        r['inventory'] = dict(fired=fired, boiler=boiler, total=model_ng, combustion_ef=ef)
        r['workbook'] = workbook_result
        cases.append(r)
    # Technology assumptions are shared; residual fuel and production are case-specific.
    for key in COMMON_ROWS.keys() - {'ng'}:
        check('Both REO cases', 'Common CCS basis '+key,
              cases[0]['common'][key], cases[1]['common'][key])
    return cases, cells, sources, checks, baselines


def supporting_tables(cases):
    comparison, common, credits, discounted, cashflows, waterfalls = [], [], [], [], [], []
    for r in cases:
        b, c = r['baseline'], r['common']
        scenarios = [('S3',b['msp'],b['gwp']), ('S4 (S3 + CCS)',r['msp'],r['gwp'])]
        scenarios += [('S4 + '+key,p['msp'],p['gwp']) for key,p in r['policies'].items()]
        for scenario, msp, gwp in scenarios:
            comparison.append(dict(case=r['case'], scenario=scenario, MSP_USD_per_kg_H2=msp,
                                   MSP_change_percent=100*(msp/b['msp']-1), GWP_kgCO2e_per_kg_H2=gwp,
                                   GWP_change_percent=100*(gwp/b['gwp']-1)))
        specs = [
            ('Direct NG combustion CO₂ intensity',c['ng'],'kg CO₂/kg H₂','Current S3 residual fired + boiler fuel; combustion-only model factor'),
            ('CO₂ capture efficiency',c['efficiency'],'fraction','Kazemifar (2022), p. 202'),
            ('Capture cost including compression',c['capture_cost'],'USD/t CO₂','Kazemifar (2022), Table 3; rounded from 79.6'),
            ('Pipeline transportation cost',c['transport_cost'],'USD/t CO₂','Kazemifar (2022), Table 12; representative value'),
            ('Geological storage cost',c['storage_cost'],'USD/t CO₂','Kazemifar (2022), Table 11; representative value'),
            ('Total CCS cost',c['capture_cost']+c['transport_cost']+c['storage_cost'],'USD/t CO₂','Calculated'),
            ('Capture emission factor',c['capture_ef'],'kg CO₂e/kg CO₂ captured','Updated workbook calculation sheet; supersedes outdated source-sheet factor'),
            ('Transportation and storage emission factor',c['transport_storage_ef'],'kg CO₂e/kg CO₂ stored','DOE NETL (2024), Appendix C.4'),
            ('Combined CCS emission factor',c['capture_ef']+c['transport_storage_ef'],'kg CO₂e/kg CO₂ captured','Calculated'),
            ('Annual operating hours',c['hours'],'h/year','ATT model assumption'),
            ('H₂ production rate',c['h2_kgph'],'kg/h','Current S3 model at full precision'),
            ('Plant lifetime',c['lifetime'],'years','ATT TEA'),
            ('Discount rate',c['discount_rate'],'fraction','ATT TEA'),
            ('Gross CO₂ captured',r['captured'],'kg CO₂/kg H₂','Calculated'),
            ('Residual combustion CO₂',r['residual'],'kg CO₂/kg H₂','Calculated'),
            ('Additional CCS cost',r['added_cost'],'USD/kg H₂','Calculated'),
            ('Additional CCS emissions',r['added_emissions'],'kg CO₂e/kg H₂','Calculated'),
            ('Net GHG avoided',r['avoided'],'kg CO₂e/kg H₂','Calculated')]
        common.extend(dict(case=r['case'], parameter=k, value=v, unit=u, source=s) for k,v,u,s in specs)
        for key, p in r['policies'].items():
            pspecs = [
                ('PWA compliance assumed','Yes' if p['pwa'] else 'No','assumption'),
                ('PWA multiplier',p['multiplier'],'multiplier'),
                ('Statutory base credit (workbook nominal basis)',p['base_rate'],'USD/kg H₂' if key=='45V' else 'USD/t CO₂'),
                ('Annual credit per kg H₂',p['annual_rate'],'USD/kg H₂'),
                ('Annual total tax credit',p['annual_total'],'USD/year'),
                ('Credit duration',p['duration'],'years'),
                ('Levelized credit adjustment factor',p['factor'],'ratio'),
                ('Levelized credit',p['levelized'],'USD/kg H₂')]
            if key=='45V':
                pspecs = [('Estimated CI (preliminary screening)',p['ci'],'kg CO₂e/kg H₂'),
                          ('Applicable statutory credit percentage',100*p['tier'],'%'),
                          ('Avoided CaCO₃ credit added back',b['gcc'],'kg CO₂e/kg H₂'),
                          ('Avoided REO credit added back',b['reo'],'kg CO₂e/kg H₂'),
                          ('Biogenic carbon storage credit added back',p['storage_added_back'],'kg CO₂e/kg H₂'),
                          ('Other CI boundary adjustment',b['ci_adjustment'],'kg CO₂e/kg H₂')]+pspecs
            else:
                pspecs = [('CO₂ capture source','Industrial natural gas combustion flue gas','pathway'),
                          ('CO₂ disposition','Secure geological storage','pathway'),
                          ('Gross CO₂ captured and stored',r['stored'],'kg CO₂/kg H₂'),
                          ('Annual CO₂ captured and stored',p['annual_stored_t'],'t/year'),
                          ('Minimum annual capture threshold',p['threshold'],'t/year'),
                          ('Annual quantity threshold satisfied','Yes' if p['threshold_met'] else 'No','quantity test only'),
                          ('Applicable 45Q credit',p['rate'],'USD/t CO₂')]+pspecs
            credits.extend(dict(case=r['case'], policy=key, parameter=k, value=v, unit=u) for k,v,u in pspecs)
            discounted.append(dict(case=r['case'], policy=key, discount_rate=c['discount_rate'],
                                   lifetime_years=c['lifetime'], credit_years=p['duration'],
                                   credit_PVAF=p['credit_pvaf'], lifetime_PVAF=p['lifetime_pvaf'],
                                   adjustment_factor=p['factor'], annual_USD_per_kg_H2=p['annual_rate'],
                                   levelized_USD_per_kg_H2=p['levelized'], before_credit_MSP=r['msp'], after_credit_MSP=p['msp']))
            for year in range(1, c['lifetime']+1):
                factor = (1+c['discount_rate'])**(-year)
                production = c['h2_kgph']*c['hours']
                credit = p['annual_total'] if year<=p['duration'] else 0.
                cashflows.append(dict(case=r['case'], policy=key, year=year, discount_factor=factor,
                                      H2_kg=production, credit_USD=credit,
                                      discounted_H2_kg=production*factor, discounted_credit_USD=credit*factor))
            for metric in ('msp','gwp'):
                waterfalls.extend(waterfall_rows(r, key, metric))
    reconciliation = []
    for r in cases:
        w = r['workbook']
        values = [('S4', 'msp', r['msp'], w['msp']), ('S4', 'gwp', r['gwp'], w['gwp'])]
        for policy in ('45V', '45Q'):
            for metric in ('msp', 'gwp', 'levelized'):
                values.append(('S4 + '+policy, metric, r['policies'][policy][metric], w['policies'][policy][metric]))
        values.append(('S4 + 45V', 'estimated_ci', r['policies']['45V']['ci'], w['policies']['45V']['ci']))
        for scenario, metric, actual, target in values:
            reconciliation.append(dict(case=r['case'], scenario=scenario, metric=metric,
                                       model_value=actual, workbook_value=target, difference=actual-target))
    return dict(overall_comparison=comparison, result_comparison=reconciliation, common_assumptions=common,
                assumptions_45v=[x for x in credits if x['policy']=='45V'],
                assumptions_45q=[x for x in credits if x['policy']=='45Q'],
                discounted_credits=discounted, credit_cashflows=cashflows, waterfall_components=waterfalls)


def plot_figures(out, cases, tables):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import numpy as np
    import textwrap

    plt.rcParams.update({'font.family':'DejaVu Sans', 'font.size':10, 'axes.spines.top':False,
                         'axes.spines.right':False, 'svg.fonttype':'none', 'pdf.fonttype':42,
                         'text.parse_math':False})
    assets = []

    def save(fig, name, title, rows, policy='', metric=''):
        for ext in ('png','svg','pdf'):
            fig.savefig(out/(name+'.'+ext), dpi=300, bbox_inches='tight')
        plt.close(fig)
        save_csv(out/(name+'.csv'), rows)
        assets.append(dict(name=name,title=title,rows=rows,policy=policy,metric=metric))

    comparison = tables['overall_comparison']
    labels = list(dict.fromkeys(x['scenario'] for x in comparison))
    colors = ['#526c86','#bd753c','#238779','#9467bd']
    for metric, field, unit in [('msp','MSP_USD_per_kg_H2','MSP (USD/kg H₂)'),
                                ('gwp','GWP_kgCO2e_per_kg_H2','Net GWP100 (kg CO₂e/kg H₂)')]:
        fig, ax = plt.subplots(figsize=(9,4.8), layout='constrained')
        for j, (label, color) in enumerate(zip(labels, colors)):
            values = [x[field] for x in comparison if x['scenario']==label]
            bars = ax.bar(np.arange(2)+(j-1.5)*.2,values,.19,label=label,color=color)
            ax.bar_label(bars,fmt='%.3f',padding=3,fontsize=8)
        ax.set_xticks(range(2),[r['case'] for r in cases])
        ax.set_ylabel(unit)
        ax.set_ylim(min(0,min(x[field] for x in comparison)*1.25),max(x[field] for x in comparison)*1.25)
        ax.legend(frameon=False,loc='upper center',ncol=2,fontsize=9)
        save(fig,'comparison_'+metric,'Hydrogen MSP comparison' if metric=='msp' else
             'Net GWP100 comparison · without beach-decomposition credit', comparison, metric=metric)
    for policy in ('45V','45Q'):
        for r in cases:
            for metric, unit in [('msp','MSP (USD/kg H₂)'),('gwp','Net GWP100 (kg CO₂e/kg H₂)')]:
                rows = waterfall_rows(r, policy, metric)
                fig, ax = plt.subplots(figsize=(10.2,5),layout='constrained')
                for i, row in enumerate(rows):
                    lo, hi = sorted((row['start'],row['end']))
                    color = '#526c86' if row['kind']=='total' else '#238779' if row['value']<0 else '#bd753c'
                    ax.bar(i,hi-lo,bottom=lo,width=.65,color=color)
                    ax.annotate(f'{row["value"]:.3f}',(i,hi),xytext=(0,5),textcoords='offset points',ha='center',fontsize=9)
                    if i:
                        ax.plot([i-1+.325,i-.325],[rows[i-1]['end']]*2,color='#adb6bb',lw=.8)
                ax.set_xticks(range(len(rows)),[textwrap.fill(x['component'],16) for x in rows],fontsize=8)
                ax.set_ylabel(unit)
                ax.set_title(r['case']+' · '+policy,loc='left')
                ax.axhline(0,color='#55616b',lw=.7)
                ax.margins(y=.22)
                name = f'{policy.lower()}_{metric}_{"on" if r["case"]=="REO ON" else "off"}'
                save(fig,name,metric.upper()+' waterfall · '+r['case']+' · '+policy,rows,policy,metric)
    return assets


def html_table(rows, columns):
    def cell(value):
        return escape(f'{value:.9f}' if isinstance(value,float) else str(value))
    return ('<div class="tablebox"><table><thead><tr>'+''.join('<th scope="col">'+escape(label)+'</th>' for _,label in columns)+
            '</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+cell(r[key])+'</td>' for key,_ in columns)+'</tr>' for r in rows)+
            '</tbody></table></div>')


def render_section(cases, tables, assets, out, relative, sources, baselines, provenance):
    def link(name, label):
        return '<a href="'+escape(relative+'/'+name,quote=True)+'">'+escape(label)+'</a>'

    def figure(asset):
        name, title = asset['name'], asset['title']
        encoded = b64encode((out/(name+'.png')).read_bytes()).decode('ascii')
        detail = ''
        if asset['policy']:
            detail = '<details><summary>Numerical figure data</summary>'+html_table(asset['rows'],[
                ('component','Component'),('value','Amount / signed increment'),('unit','Unit'),
                ('kind','Accounting'),('start','Bar start'),('end','Running total')])+'</details>'
        return ('<figure class="card"><figcaption><h3>'+escape(title)+'</h3></figcaption>'+
                f'<img src="data:image/png;base64,{encoded}" alt="{escape(title)}" style="width:100%;height:auto">'+
                '<p class="note">'+ ' · '.join(link(name+'.'+ext,label) for ext,label in
                    [('csv','Figure data CSV'),('png','300 dpi PNG'),('svg','SVG'),('pdf','PDF')])+'</p>'+detail+'</figure>')

    columns = [('case','REO recovery'),('scenario','Configuration'),('MSP_USD_per_kg_H2','MSP (USD/kg H₂)'),
               ('MSP_change_percent','MSP change vs S3 (%)'),('GWP_kgCO2e_per_kg_H2','Net GWP100 (kg CO₂e/kg H₂)'),
               ('GWP_change_percent','GWP change vs S3 (%)')]
    body = ('<section id="s3-ccs" class="report-intro"><h2>S3 + CCS + 45V/45Q</h2>'
            '<p>Supplemental model calculation of S3 with industrial flue-gas capture and secure geological storage. '
            'The BioSTEAM process, configuration, baseline TEA and baseline LCA are unchanged. Both REO configurations use the '
            'same workbook CCS technology assumptions with case-specific, full-precision model baselines and residual fuel. S4 means S3 + CCS.</p></section>'
            '<nav class="jump-links" aria-label="S3 + CCS contents">'
            '<a href="#ccs-overall">Overall results</a><a href="#ccs-method">Assumptions and methodology</a>'
            '<a href="#ccs-45v">45V analysis</a><a href="#ccs-45q">45Q analysis</a></nav>'
            '<section class="report-section" id="ccs-overall"><h2>1 · Overall results comparison</h2>'
            '<p>Adding CCS substantially reduces net GWP100 while increasing MSP. Both incentives partially offset the additional '
            'CCS cost. The policy with the larger discounted credit gives the lower MSP under the supplied assumptions. Neither incentive changes physical '
            'emissions or GWP. 45V and 45Q are mutually exclusive scenarios.</p><div class="grid2">')
    body += ''.join(figure(a) for a in assets if not a['policy'])+'</div>'
    body += html_table(tables['overall_comparison'],columns)
    body += '<p>'+ '; '.join(
        f'{r["case"]}: '+min(r['policies'],key=lambda p:r['policies'][p]['msp'])+
        ' gives the lower MSP after the levelized credit' for r in cases)+'.</p>'
    body += ('<p class="note">All GWP values exclude beach-decomposition credit and retain the S3 avoided conventional CaCO₃ '
             'and REO production credits. Percentage changes are calculated from each configuration’s own S3 baseline. '
             'The 45V workbook H68 / summary K8 cross-reference uses the REO ON denominator for REO OFF; that source '
             'percentage is audited but corrected in these tables and CSVs.</p></section>'
             '<section class="report-section" id="ccs-method"><h2>2 · Assumptions and calculation methodology</h2>'
             '<h3>A · Common CCS assumptions</h3>')
    common_rows = tables['common_assumptions']
    body += html_table([dict(parameter=a['parameter'], unit=a['unit'], source=a['source'],
                             on=a['value'], off=b['value'])
                           for a,b in zip([x for x in common_rows if x['case']=='REO ON'],
                                          [x for x in common_rows if x['case']=='REO OFF'])],
        [('parameter','Parameter'),('on','REO ON'),('off','REO OFF'),('unit','Unit'),('source','Source / basis')])
    body += ('<div class="callout"><b>Model-derived capture basis:</b> '+
             '; '.join(f'{r["case"]}: {r["inventory"]["fired"]:.9f} fired + {r["inventory"]["boiler"]:.9f} boiler = '
                       f'{r["inventory"]["total"]:.9f} kg CO₂/kg H₂' for r in cases)+
             '. These current model values replace the workbook input of '+
             '; '.join(f'{r["case"]}: {r["workbook"]["common"]["ng"]:.9f}' for r in cases)+
             ' kg CO₂/kg H₂. S3 MSP, GWP, coproduct credits and H₂ production also use current model values. '
             'Workbook reproduction and model differences are recorded separately below.</div>'
             '<p>Direct combustion uses residual fired and boiler natural gas LHV × 3.6 MJ/kWh × the current '
             'combustion-only factor ('+
             '; '.join(f'{r["case"]}: {r["inventory"]["combustion_ef"]:.12f} kg CO₂/MJ' for r in cases)+
             '), divided by H₂ throughput. Upstream natural gas supply emissions remain in the LCA inventory '
             'and are excluded from capture.</p>'
             '<p>All captured CO₂ is transported and securely geologically stored with no transport or storage mass losses. '
             'Only natural gas combustion flue-gas CO₂ enters the supplemental capture quantity and 45Q credit. Existing ATT '
             'carbonate mineralization is excluded from both. EOR, ENGR and DAC pathways are excluded.</p>'
             '<div class="code">Gross CO₂ captured = direct NG combustion CO₂ × capture efficiency<br>'
             'Incremental CCS cost = captured CO₂ × total CCS cost / 1,000<br>'
             'Incremental CCS emissions = captured CO₂ × combined CCS emission factor<br>'
             'Net GHG avoided = gross CO₂ captured − incremental CCS emissions<br>'
             'S3 + CCS MSP = S3 MSP + incremental CCS cost<br>'
             'S3 + CCS GWP = S3 GWP − net GHG avoided</div>'
             '<p class="note">The capture factor is the updated workbook calculation-sheet value, not a '
             'site-specific ATT capture simulation. The capture and T&amp;S factors retain the boundaries documented in the '
             'calculation worksheets. Outdated 0.35 capture and 0.3657 combined factors in the source sheets are ignored. No additional factor or simulated CCS capital, tax or energy integration is introduced.</p>'
             '<h3>B · 45V assumptions</h3>')
    def policy_table(key):
        rows = tables['assumptions_'+key.lower()]
        return html_table([dict(parameter=a['parameter'],unit=a['unit'],on=a['value'],off=b['value'])
                           for a,b in zip([x for x in rows if x['case']=='REO ON'],[x for x in rows if x['case']=='REO OFF'])],
                          [('parameter','Parameter'),('on','REO ON'),('off','REO OFF'),('unit','Unit')])
    body += policy_table('45V')
    body += ('<p>Estimated CI = post-CCS net GWP + avoided conventional CaCO₃ production credit + avoided conventional REO '
             'production credit + biogenic carbon storage credit + the workbook’s zero other-boundary adjustment; the CI '
             'holds no avoided-production or storage credit (the source workbooks keep the storage credit). This is a <b>preliminary CI screening estimate</b>, '
             'not a formally verified 45VH2-GREET carbon intensity. '+
             '; '.join(f'{r["case"]}: CI {r["policies"]["45V"]["ci"]:.9f} kg CO₂e/kg H₂, '
                       f'{100*r["policies"]["45V"]["tier"]:g}% of the nominal $0.60 base' for r in cases)+'.</p>'
             '<p>PWA compliance is an independent assumed eligibility condition. The spreadsheet row 52 formula infers PWA '
             'from CI; this report does not adopt that inference. The 45V scenario assumes all relevant statutory eligibility '
             'requirements, including the applicable construction-start deadline, ownership, qualifying production and unrelated-party '
             'verification, are satisfied. See <a href="https://uscode.house.gov/us/usc/119-124/t26/s45V/">26 U.S.C. §45V</a>; '
             'the construction-start deadline is before January 1, 2028.</p>'
             '<p class="note">The workbook nominal credit convention is retained: '+
             '; '.join(f'{r["case"]}: ${r["policies"]["45V"]["base_rate"]:g} × '
                       f'{r["policies"]["45V"]["multiplier"]} = ${r["policies"]["45V"]["annual_rate"]:g}/kg H₂'
                       for r in cases)+'. '
             'Statutory rounding, inflation adjustments and future credit-rate changes are not applied in this screening calculation; '
             'the workbook rate is not a verified payable tax amount.</p><h3>C · 45Q assumptions</h3>')
    body += policy_table('45Q')
    body += ('<p>Under <a href="https://uscode.house.gov/us/usc/119-124/t26/s45Q/">26 U.S.C. §45Q</a>, '
             'the workbook’s industrial non-power annual capture threshold is 12,500 t/year. Exceeding this quantity threshold '
             'does not demonstrate full legal eligibility. Secure geological storage, reporting, credit ownership, independent '
             'PWA compliance, applicable construction requirements and full credit realization are assumed. No 45V credit is '
             'claimed in the 45Q scenario. The $17/t base and 5× multiplier give $85/t on the workbook’s constant nominal '
             '2025–2026 basis; no future inflation escalation is modeled.</p>'
             '<h3>D · Discounted levelized-credit methodology</h3>'
             '<p>The time value of money is included. Both policy scenarios use a 10% discount rate and 20-year operating '
             'lifetime, with respective credit durations of 10 years (45V) and 12 years (45Q).</p>'
             '<div class="code">PVAF(r,n) = [1 − (1+r)<sup>−n</sup>] / r<br>'
             'Levelized credit = Annual credit × PVAF(r, credit duration) / PVAF(r, plant lifetime)<br>'
             'MSP after credit = MSP before credit − Levelized credit</div>')
    body += html_table(tables['discounted_credits'],[('case','REO'),('policy','Policy'),('credit_years','Credit years'),
        ('credit_PVAF','Credit PVAF'),('lifetime_PVAF','20-year PVAF'),('adjustment_factor','Adjustment factor'),
        ('annual_USD_per_kg_H2','Annual USD/kg H₂'),('levelized_USD_per_kg_H2','Levelized USD/kg H₂')])
    body += ('<p>This simplified discounted levelized-credit calculation assumes constant annual production, constant credit '
             'rates, year-end cash flows and full credit realization. It is not a full re-solution of BioSTEAM’s after-tax DCF '
             'model. Startup, inflation, monetization costs, tax-capacity constraints and CCS energy/capital integration require '
             'separate assessment.</p><details><summary>Workbook literature register and source boundaries</summary>')
    body += html_table(sources,[('policy','Workbook'),('parameter','Parameter'),('value','Source sheet value'),('active_value','Active calculation value'),('status','Status'),('literature_range','Source sheet range'),
        ('unit','Unit'),('reference','Reference / boundary'),('url','Reference URL')])+'</details>'
    body += '<details><summary>Full model inventory reconciliation</summary>'+html_table(baselines,[('case','REO'),
        ('parameter','Parameter'),('workbook_value','Workbook'),('model_value','Model'),('difference','Difference'),('status','Status')])+'</details></section>'
    body += '<details><summary>Updated model results versus workbook verification targets</summary>'+html_table(
        tables['result_comparison'], [('case','REO'),('scenario','Scenario'),('metric','Metric'),
        ('model_value','Updated model'),('workbook_value','Workbook target'),('difference','Model minus workbook')])+'</details>'
    for i, policy in enumerate(('45V','45Q'),3):
        body += f'<section class="report-section" id="ccs-{policy.lower()}"><h2>{i} · Detailed S3 + CCS + {policy} analysis</h2>'
        if policy=='45V':
            body += '<p>'+ '; '.join(f'{r["case"]}: estimated CI {r["policies"][policy]["ci"]:.9f} kg CO₂e/kg H₂' for r in cases)+\
                '. These preliminary screening estimates do not establish formal CI or PWA compliance.</p>'
            body += '<p>'+ '; '.join(
                f'{r["case"]}: {100*r["policies"][policy]["tier"]:.1f}% tier, '
                f'${r["policies"][policy]["annual_rate"]:.3f}/kg H₂ annual credit for '
                f'{r["policies"][policy]["duration"]} years, and '
                f'${r["policies"][policy]["levelized"]:.9f}/kg H₂ after discounting over '
                f'{r["common"]["lifetime"]} years' for r in cases)+'. PWA compliance is independently assumed.</p>'
        else:
            body += '<p>'+ '; '.join(
                f'{r["case"]}: {r["policies"][policy]["annual_stored_t"]:,.6f} t CO₂/year stored versus '
                f'{r["policies"][policy]["threshold"]:,.0f} t/year threshold; '
                f'${r["policies"][policy]["rate"]:g}/t gives '
                f'${r["policies"][policy]["annual_rate"]:.9f}/kg H₂ annually '
                f'(${r["policies"][policy]["annual_total"]:,.2f}/year), and '
                f'${r["policies"][policy]["levelized"]:.9f}/kg H₂ levelized over '
                f'{r["common"]["lifetime"]} years for a {r["policies"][policy]["duration"]}-year credit'
                for r in cases)+'. Full eligibility is independently assumed.</p>'
        body += ('<p class="note">The MSP waterfall includes CCS costs once and subtracts only this scenario’s levelized '
                 'credit. The GWP waterfall uses the same physical emissions ledger in both policy scenarios; the tax credit '
                 'adds no GWP reduction. Blue bars are totals, orange bars are added burdens, and green bars are reductions. '
                 'Signed GWP increments can cross zero.</p>')
        for metric in ('msp','gwp'):
            body += '<div class="grid2">'+''.join(figure(a) for a in assets if a['policy']==policy and a['metric']==metric)+'</div>'
        body += '</section>'
    body += '<details class="technical-card" id="ccs-support"><summary>Supporting CSVs, source workbooks and provenance</summary><div class="technical-body"><p>'
    body += ' · '.join(link(name+'.csv',name.replace('_',' ').capitalize()) for name in tables)
    body += ' · '+link('source_cells.csv','Source formulas and cached values')+' · '+link('validation.csv','Calculation checks')
    body += ' · '+link('baseline_comparison.csv','Model reconciliation')+' · '+link('provenance.json','Supplement provenance')+'</p>'
    for source in provenance['workbooks']:
        body += '<p>'+link(source['name'],source['name'])+' · SHA-256 '+escape(source['sha256'])+'</p>'
    body += '<p class="note">Source paths and hashes identify the actual supplied files (without numbered filename suffixes). '
    body += 'Original model payload SHA-256: '+escape(provenance['model_payload_sha256'])+'.</p></div></details>'
    return body


def integrate_report(report, workbook_v, workbook_q):
    """Replace the supplemental panel/assets while preserving baseline JSON bytes."""
    report, workbook_v, workbook_q = map(lambda p:Path(p).resolve(), (report,workbook_v,workbook_q))
    root = Path(__file__).resolve().parents[1]/'results'
    if not report.is_relative_to(root):
        raise ValueError('Generated reports must be under ATT/results/.')
    before = report.read_text(encoding='utf-8')
    payload = re.search(PAYLOAD,before,re.S)
    if payload is None:
        raise ValueError('Select the comprehensive report containing saved model data.')
    model = json.loads(payload[1])
    cases,cells,sources,checks,baselines = collect(workbook_v,workbook_q,model)
    tables = supporting_tables(cases)
    out = report.parent/'s3_ccs'
    out.mkdir(exist_ok=True)
    # Track generated files so reruns replace this generator's assets in place.
    for name, rows in tables.items():
        save_csv(out/(name+'.csv'),rows)
    for name, rows in [('source_cells',cells),('sources',sources),('validation',checks),('baseline_comparison',baselines)]:
        save_csv(out/(name+'.csv'),rows)
    for workbook in (workbook_v,workbook_q):
        if workbook != out/workbook.name:
            shutil.copyfile(workbook,out/workbook.name)
    (out/'calculation_results.json').write_text(json.dumps(cases,indent=2)+'\n',encoding='utf-8')
    assets = plot_figures(out,cases,tables)
    provenance = dict(workbooks=[dict(name=p.name,path=str(p),sha256=digest(p)) for p in (workbook_v,workbook_q)],
                      model_commit=model['provenance']['commit'], model_generated_utc=model['provenance']['generated_utc'],
                      model_payload_sha256=hashlib.sha256(payload[1].encode()).hexdigest(),
                      rendering_script_sha256=digest(__file__), generated_utc=datetime.now(timezone.utc).isoformat(),
                      calculation_scope='Current S3 model baselines and combustion-only residual fuel; workbook technology and policy assumptions',
                      validation_passes=sum(x['status']=='PASS' for x in checks),
                      ignored_outdated_sources=[x for x in checks if x['status']=='OUTDATED SOURCE IGNORED'],
                      workbook_targets_reproduced=True, model_precision_preserved=True,
                      qualifications=['Both REO configurations have model combustion different from the shared workbook capture input',
                                      'Model S3 MSP, GWP, coproduct credits, production and combustion replace workbook baseline inputs',
                                      '45V H68 percentage denominator corrected for report',
                                      'PWA independently assumed; source CI-derived status is not evidence',
                                      'Nominal workbook policy rates retained; statutory rounding/inflation not applied'])
    relative = Path(os.path.relpath(out,report.parent)).as_posix()
    section = render_section(cases,tables,assets,out,relative,sources,baselines,provenance)
    # Migrate legacy supplements and replace this panel idempotently.
    html = re.sub(r'<!-- ATT_CCS_45V_BEGIN -->.*?<!-- ATT_CCS_45V_END -->','',before,flags=re.S)
    html = re.sub(re.escape(BEGIN)+r'.*?'+re.escape(END),'',html,flags=re.S)
    html = re.sub(r'<a href="#s3-ccs-45v">.*?</a>','',html)
    html = re.sub(r'<button id="tab-S3-ccs"[^>]*>.*?</button>','',html)
    html = html.replace('<!--__ATT_CCS_TAB__-->','')
    html = html.replace('<!--__ATT_CCS_PANEL__-->','')
    html = html.replace('</nav>','\n'+TAB+'\n</nav>',1)
    panel = ('<section id="panel-S3-ccs" class="scenario-panel s3" role="tabpanel" '
             'aria-labelledby="tab-S3-ccs" tabindex="0" hidden>'+section+'</section>')
    html = html.replace('</main>',BEGIN+panel+END+'</main>',1)
    # Use the same generic navigation logic in saved and newly rendered reports.
    template = Path(__file__).with_name('comprehensive_report_template.html').read_text(encoding='utf-8')
    navigation = re.search(r'// ATT_TAB_NAV_BEGIN.*?// ATT_TAB_NAV_END',template,re.S)[0]
    html = re.sub(r'(?:// ATT_TAB_NAV_BEGIN\s*)?const tabs = \[.*?let activeUnits = null;',
                  navigation+'\nlet activeUnits = null;',html,count=1,flags=re.S)
    if re.search(PAYLOAD,html,re.S)[1] != payload[1]:
        raise ValueError('Baseline model payload changed unexpectedly.')
    report.write_text(html,encoding='utf-8')
    provenance.update(updated_report_sha256=digest(report), baseline_payload_unchanged=True)
    (out/'provenance.json').write_text(json.dumps(provenance,indent=2)+'\n',encoding='utf-8')
    # Superseded ad hoc audits contained results from earlier factor/workbook sets.
    # Current validation.csv, baseline_comparison.csv and result_comparison.csv
    # replace those ledgers on every run.
    for name in ('greet_calculation_checks.json', 'model_reconciliation.json'):
        (out/name).unlink(missing_ok=True)
    # Remove obsolete, exclusively generated assets only after successful migration.
    legacy = report.parent/'s3_ccs_45v'
    if legacy.is_dir():
        if legacy.resolve().parent != report.parent or not legacy.resolve().is_relative_to(root):
            raise ValueError('Legacy generated folder resolves outside the report directory.')
        shutil.rmtree(legacy)
    return provenance


def current_model():
    """Rebuild the comprehensive-report model payload in memory, without writing files."""
    from biorefineries.ATT.analyses import comprehensive_report
    from biorefineries.ATT.analyses.avoided_emissions import reference_rows
    data = comprehensive_report.collect()
    tables = comprehensive_report.tables(data)
    tables['main_ci'] = reference_rows(data, 'main')
    return comprehensive_report.clean(dict(data, tables=tables))


def s4_model():
    """Build the collect() inputs for S4 from the S4 cement model, in memory.

    Residual fuel is the S4 direct-fired heat and the LP steam left after cement
    heat recovery, as fuel LHV. The S4 cakes follow the idealized S1/S3 CaCO3 sales
    accounting, and the main CI includes the same GCC displacement credit, as in analyses/s4_cement.py.
    """
    from biorefineries.ATT.analyses import avoided_emissions, inventory, lca
    from biorefineries.ATT.analyses.s4_cement import evaluate_cement
    from biorefineries.ATT.system import create_att_cement_system
    gas = lca._LCA['natural_gas']
    cases, main_ci, performance, financial = [], [], [], {}
    for enabled in (True, False):
        system = create_att_cement_system(ree_recovery=enabled)
        result, _, heat = evaluate_cement(system)
        h2 = float(inventory._streams(system)['h2_product'].imass['H2'])
        process_gwp = system.get_net_impact(lca.KEY) / (h2 * system.operating_hours)
        credits = avoided_emissions.calculate_avoided_emissions(
            system, original_ci=process_gwp, include_gcc=True, include_decomposition=False)['per_kg_h2']
        fired = heat['fired_kW'] / float(gas['burner_efficiency'])
        boiler = heat['remaining_steam_kW'] / float(gas['boiler_efficiency'])
        cases.append(dict(scenario='S4', ree_enabled=enabled, dcf_msp_usd_per_kg_H2=result['msp'],
                          h2_kg_per_hour=h2, operating_hours=system.operating_hours))
        main_ci.append(dict(scenario='S4', ree_enabled=enabled, basis='per_kg_h2', main_CI=credits['main_CI'],
                            existing_storage_credit=credits['existing_storage_credit'],
                            avoided_gcc_production_emissions=credits['avoided_gcc_production_emissions'],
                            avoided_reo_production_emissions=credits['avoided_reo_production_emissions']))
        performance.append(dict(scenario='S4', ree_enabled=str(enabled), fired_NG_LHV_kW=fired,
                                boiler_NG_LHV_kW=boiler, external_NG_LHV_kW=fired + boiler))
        financial = dict(IRR=result['tea'].IRR, duration=list(result['tea'].duration))
    ef = lca._LCA['emission_factors']['natural_gas_combustion']['value']
    return dict(ree_tea=dict(cases=cases),
                assumptions=[dict(parameter='lca.emission_factors.natural_gas_combustion.value', value=ef)],
                tables=dict(main_ci=main_ci, six_case_performance=performance,
                            dcf_financial_assumptions=[dict(parameter=k, value=v) for k, v in financial.items()]))


def current_cases(workbook_v, workbook_q, scenarios=('S1', 'S2', 'S3', 'S4'), include_storage_credit_in_45v_ci=False):
    """Apply the workbook CCS and 45V/45Q basis to each scenario of the current model."""
    model = current_model() if set(scenarios) - {'S4'} else None
    s4 = s4_model() if 'S4' in scenarios else None
    return {scenario: collect(Path(workbook_v), Path(workbook_q), s4 if scenario == 'S4' else model, scenario,
                              include_storage_credit_in_45v_ci=include_storage_credit_in_45v_ci)[0]
            for scenario in scenarios}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workbook_v',type=Path)
    parser.add_argument('workbook_q',type=Path)
    parser.add_argument('--report',type=Path,
                        help='Replace the supplement in this report; without it, print the current S1-S4 cases')
    args = parser.parse_args()
    if args.report is None:
        print(json.dumps(current_cases(args.workbook_v,args.workbook_q),indent=2,default=float))
        return
    print(json.dumps(integrate_report(args.report,args.workbook_v,args.workbook_q),indent=2))


if __name__=='__main__':
    main()
