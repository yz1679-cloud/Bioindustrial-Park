"""Render the user's CCS/45V workbook as a supplement to saved ATT results.

Run with a workbook path and --report pointing to the saved comprehensive HTML.
The saved six-case payload is read without importing the ATT simulation modules.
"""
import argparse
from base64 import b64encode
import csv
from datetime import datetime, timezone
import hashlib
from html import escape
import json
import math
from pathlib import Path
import re
import shutil

from openpyxl import load_workbook


SECTION_ID = 's3-ccs-45v'
FIELDS = {
    3: 'S3_MSP_USD_per_kg_H2', 4: 'S3_net_GWP_kgCO2e_per_kg_H2',
    5: 'NG_combustion_CO2_kg_per_kg_H2', 6: 'avoided_GCC_kgCO2e_per_kg_H2',
    7: 'avoided_REO_kgCO2e_per_kg_H2', 9: 'capture_efficiency',
    10: 'capture_cost_USD_per_t_CO2', 11: 'transport_cost_USD_per_t_CO2',
    12: 'storage_cost_USD_per_t_CO2', 13: 'total_CCS_cost_USD_per_t_CO2',
    14: 'capture_EF_kgCO2_per_kg_captured', 15: 'transport_storage_EF_kgCO2e_per_kg_stored',
    16: 'combined_CCS_EF_kgCO2e_per_kg_captured', 18: 'captured_CO2_kg_per_kg_H2',
    19: 'residual_NG_CO2_kg_per_kg_H2', 20: 'transported_CO2_kg_per_kg_H2',
    21: 'stored_CO2_kg_per_kg_H2', 23: 'capture_increment_USD_per_kg_H2',
    24: 'transport_increment_USD_per_kg_H2', 25: 'storage_increment_USD_per_kg_H2',
    26: 'total_CCS_increment_USD_per_kg_H2', 27: 'S4_MSP_USD_per_kg_H2',
    28: 'MSP_increase_USD_per_kg_H2', 29: 'MSP_increase_fraction',
    31: 'gross_CO2_reduction_kg_per_kg_H2', 32: 'capture_emissions_kgCO2_per_kg_H2',
    33: 'transport_storage_emissions_kgCO2e_per_kg_H2',
    34: 'CCS_added_emissions_kgCO2e_per_kg_H2', 35: 'net_GHG_avoided_kgCO2e_per_kg_H2',
    36: 'S4_net_GWP_kgCO2e_per_kg_H2', 37: 'GWP_reduction_kgCO2e_per_kg_H2',
    38: 'GWP_reduction_fraction', 40: 'net_CO2_avoidance_efficiency',
    41: 'cost_USD_per_t_CO2e_avoided', 42: 'zero_GWP_combined_EF_threshold',
    49: 'other_CI_boundary_adjustment', 50: 'estimated_45V_CI_kgCO2e_per_kg_H2',
    52: 'workbook_PWA_status', 53: 'base_45V_rate_USD_per_kg_H2',
    54: 'PWA_multiplier', 55: 'credit_percentage', 56: 'annual_45V_rate_USD_per_kg_H2',
    58: 'plant_lifetime_years', 59: 'credit_period_years', 60: 'discount_rate',
    61: 'credit_period_PV_factor', 62: 'lifetime_PV_factor', 63: 'levelization_factor',
    64: 'levelized_45V_USD_per_kg_H2', 65: 'post_45V_MSP_USD_per_kg_H2',
    66: 'credit_MSP_reduction_USD_per_kg_H2', 67: 'credit_MSP_reduction_fraction',
    68: 'workbook_post_45V_change_fraction',
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save_csv(path, rows):
    with path.open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def collect(workbook, model):
    """Read cached spreadsheet values and verify their arithmetic independently."""
    formulas = load_workbook(workbook, read_only=True, data_only=False)
    values = load_workbook(workbook, read_only=True, data_only=True)
    cases, cells, checks, baselines = [], [], [], []

    def check(case, name, actual, expected, tolerance=1e-11):
        passed = math.isclose(actual, expected, rel_tol=tolerance, abs_tol=tolerance)
        checks.append(dict(case=case, check=name, actual=actual, expected=expected,
                           difference=actual-expected, status='PASS' if passed else 'FAIL'))
        if not passed:
            raise ValueError(f'{case}: {name}: {actual!r} != {expected!r}')

    for col, enabled in [('B', True), ('H', False)]:
        case = 'REO On' if enabled else 'REO Off'
        sheet = values['S3+CCS']
        v = {i: sheet[f'{col}{i}'].value for i in range(3, 69)}
        if any(v[i] is None for i in FIELDS):
            raise ValueError('Workbook formula caches are missing. Recalculate the source in Excel.')
        r = dict(case=case, **{name: v[i] for i, name in FIELDS.items()})
        expected = {
            13: v[10]+v[11]+v[12], 16: v[14]+v[15], 18: v[5]*v[9],
            19: v[5]-v[18], 20: v[18], 21: v[20], 23: v[18]*v[10]/1000,
            24: v[20]*v[11]/1000, 25: v[21]*v[12]/1000,
            26: v[23]+v[24]+v[25], 27: v[3]+v[26], 28: v[27]-v[3],
            29: v[27]/v[3]-1, 31: v[18], 32: v[18]*v[14], 33: v[21]*v[15],
            34: v[32]+v[33], 35: v[31]-v[34], 36: v[4]-v[35],
            37: v[4]-v[36], 38: v[37]/v[4], 40: v[35]/v[18],
            41: v[26]/v[35]*1000, 42: (v[18]-v[4])/v[18],
            45: v[27], 46: v[36], 47: v[6], 48: v[7],
            50: v[46]+v[47]+v[48]+v[49],
            53: .6 if v[50]<.45 else .2004 if v[50]<1.5 else .15 if v[50]<2.5 else .12 if v[50]<=4 else 0,
            54: 5 if v[52]=='Yes' else 1,
            55: 1 if v[50]<.45 else .334 if v[50]<1.5 else .25 if v[50]<2.5 else .2 if v[50]<=4 else 0,
            56: v[53]*v[54],
            61: (1-(1+v[60])**(-v[59]))/v[60] if v[60] else v[59],
            62: (1-(1+v[60])**(-v[58]))/v[60] if v[60] else v[58],
            63: v[61]/v[62], 64: v[56]*v[63], 65: v[45]-v[64],
            66: v[45]-v[65], 67: v[66]/v[45],
            # Preserve the actual H68 cross-reference to B3 and flag it below.
            68: v[65]/values['S3+CCS']['B3'].value-1,
        }
        for i, number in expected.items():
            check(case, f'S3+CCS!{col}{i}', v[i], number)
        summary_columns = ('B','C','D') if enabled else ('I','J','K')
        summary_rows = {3:(v[3],v[27],v[65]),4:(v[4],v[36],v[36]),
                        5:(None,v[50],v[50]),6:(None,None,v[56]),7:(None,None,v[64]),
                        8:(None,v[29],v[68]),9:(None,-v[38],-v[38])}
        for row, targets in summary_rows.items():
            for prefix, number in zip(summary_columns,targets):
                if number is not None:
                    check(case,f'summary!{prefix}{row}',values['summary'][f'{prefix}{row}'].value,number)
        annual = next(x for x in model['ree_tea']['cases'] if x['scenario']=='S3' and x['ree_enabled']==enabled)
        carbon = next(x for x in model['tables']['main_ci'] if x['scenario']=='S3' and x['ree_enabled']==enabled and x['basis']=='per_kg_h2')
        # Fuel LHV × combustion-only EF excludes the WHR upstream-supply credit.
        process = next(x for x in model['tables']['six_case_performance'] if x['scenario']=='S3' and x['ree_enabled']==str(enabled))
        ng = process['external_NG_LHV_kW']*3.6*.056/annual['h2_kg_per_hour']
        references = {3: annual['dcf_msp_usd_per_kg_H2'], 4: carbon['main_CI'], 5: ng,
                      6: carbon['avoided_gcc_production_emissions'], 7: carbon['avoided_reo_production_emissions']}
        for i, number in references.items():
            baselines.append(dict(case=case, workbook_cell=f'S3+CCS!{col}{i}', workbook_value=v[i],
                                  finalized_model_value=number, difference=v[i]-number,
                                  status='ROUNDING' if abs(v[i]-number)<=.00000051 else 'MISMATCH'))
            if i != 5:
                check(case, f'Rounded baseline row {i}', v[i], number, tolerance=.00000051)
        combustion = sum(x['kgCO2e_per_kg_H2'] for x in model['details'][str(enabled)]['base']['gwp']
                         if x['stage']=='Onsite fuel combustion')
        all_whr_avoided = model['details'][str(enabled)]['industrial']['avoided_emissions_kg_per_hour']/annual['h2_kg_per_hour']
        check(case, 'Workbook NG basis equals combustion minus full WHR credit',v[5],combustion-all_whr_avoided,tolerance=.00000051)
        r.update(H2_kg_per_year=annual['h2_kg_per_year'],
                 derived_annual_45V_total_USD=v[56]*annual['h2_kg_per_year'],
                 post_45V_MSP_change_USD_per_kg_H2=v[65]-v[3],
                 case_specific_post_45V_change_fraction=v[65]/v[3]-1,
                 tier_basis='1.5 to <2.5 kg CO2e/kg H2; workbook 25% base tier and assumed 5x PWA multiplier',
                 model_process_GWP100_kgCO2e_per_kg_H2=carbon['original_CI'],
                 model_net_GWP100_kgCO2e_per_kg_H2=carbon['main_CI'],
                 model_residual_NG_combustion_kgCO2_per_kg_H2=ng,
                 workbook_NG_basis_difference_kgCO2_per_kg_H2=v[5]-ng)
        cases.append(r)
        for i, field in FIELDS.items():
            cells.append(dict(case=case, parameter=field, label=sheet.cell(i,1 if enabled else 7).value,
                              cell=f'S3+CCS!{col}{i}',
                              formula_or_input=formulas['S3+CCS'][f'{col}{i}'].value,
                              cached_value=v[i], unit=sheet.cell(i,3 if enabled else 9).value or '',
                              basis=sheet.cell(i,4 if enabled else 10).value or ''))
    sources = [dict(parameter=row[0], value=row[1], literature_range=row[2], unit=row[3],
                    workbook_reference=row[4], url=row[5])
               for row in values['source'].iter_rows(min_row=2, max_row=9, values_only=True)]
    formulas.close()
    values.close()
    return cases, cells, sources, checks, baselines


def plot_figures(out, cases):
    import matplotlib
    matplotlib.use('Agg')
    from matplotlib import pyplot as plt
    import numpy as np

    plt.rcParams.update({'font.family':'DejaVu Sans', 'font.size':10, 'axes.spines.top':False,
                         'axes.spines.right':False, 'svg.fonttype':'none', 'pdf.fonttype':42})
    assets = []

    def save(fig, name, title, rows, caption):
        fig.savefig(out/(name+'.png'), dpi=300, bbox_inches='tight')
        fig.savefig(out/(name+'.svg'), bbox_inches='tight')
        fig.savefig(out/(name+'.pdf'), bbox_inches='tight')
        plt.close(fig)
        save_csv(out/(name+'.csv'), rows)
        assets.append((name,title,caption))

    fig, ax = plt.subplots(figsize=(8,4.8), layout='constrained')
    x=np.arange(2)
    for j,(field,label,color) in enumerate([
        ('S3_MSP_USD_per_kg_H2','S3 baseline','#526c86'),
        ('S4_MSP_USD_per_kg_H2','S3 + CCS','#bd753c'),
        ('post_45V_MSP_USD_per_kg_H2','S3 + CCS + 45V','#238779')]):
        bars=ax.bar(x+(j-1)*.24,[r[field] for r in cases],.23,label=label,color=color)
        ax.bar_label(bars,fmt='%.3f',padding=3)
    ax.set_xticks(x,[r['case'] for r in cases]);ax.set_ylim(0,2.7)
    ax.set_ylabel('MSP (USD/kg H₂)');ax.legend(frameon=False,loc='upper center',ncol=3,fontsize=8)
    save(fig,'figure_1_economics','Figure 1 — Economic comparison',
         [{k:r[k] for k in ('case','S3_MSP_USD_per_kg_H2','S4_MSP_USD_per_kg_H2','post_45V_MSP_USD_per_kg_H2')} for r in cases],
         'Workbook MSP values. The last bar subtracts the spreadsheet’s 20-year equivalent 45V credit.')
    fig, ax=plt.subplots(figsize=(8,4.8),layout='constrained')
    for j,(field,label,color) in enumerate([('S3_net_GWP_kgCO2e_per_kg_H2','S3 net GWP100','#526c86'),('S4_net_GWP_kgCO2e_per_kg_H2','S3 + CCS net GWP','#238779')]):
        bars=ax.bar(x+(j-.5)*.3,[r[field] for r in cases],.28,label=label,color=color);ax.bar_label(bars,fmt='%.3f',padding=3)
    ax.set_xticks(x,[r['case']+'\n'+f'{r["GWP_reduction_fraction"]:.1%} reduction' for r in cases])
    ax.set_ylabel('Net GWP (kg CO₂e/kg H₂)');ax.set_ylim(0,8);ax.legend(frameon=False)
    save(fig,'figure_2_climate','Figure 2 — Climate comparison',
         [{k:r[k] for k in ('case','S3_net_GWP_kgCO2e_per_kg_H2','S4_net_GWP_kgCO2e_per_kg_H2','GWP_reduction_fraction')} for r in cases],
         'Both net GWP values include the workbook’s product displacement credits and exclude beach decomposition.')

    def waterfall(name,title,r,stages,unit,caption):
        fig,ax=plt.subplots(figsize=(10.2,5),layout='constrained');rows=[];current=0.
        for i,(label,value,kind) in enumerate(stages):
            start=0. if kind=='total' else current
            end=value if kind=='total' else current+value
            color='#526c86' if kind=='total' else '#238779' if value<0 else '#bd753c'
            ax.bar(i,abs(end-start),bottom=min(start,end),width=.65,color=color)
            ax.text(i,max(start,end)+.035*(1+abs(end)),f'{value:.3f}',ha='center',fontsize=9)
            if i:ax.plot([i-1+.325,i-.325],[current,current],color='#adb6bb',lw=.8)
            rows.append(dict(case=r['case'],step=label,value=value,kind=kind,start=start,end=end))
            current=end
        ax.set_xticks(range(len(stages)),[s[0] for s in stages],fontsize=8)
        ax.set_ylabel(unit);ax.set_title(r['case'],loc='left');ax.axhline(0,color='#55616b',lw=.7);ax.margins(y=.18)
        save(fig,name,title,rows,caption)

    for r in cases:
        suffix='on' if r['case']=='REO On' else 'off'
        waterfall('figure_3_msp_'+suffix,'Figure 3 — MSP waterfall, '+r['case'],r,[
            ('S3',r['S3_MSP_USD_per_kg_H2'],'total'),
            ('Capture',r['capture_increment_USD_per_kg_H2'],'increment'),
            ('Transport',r['transport_increment_USD_per_kg_H2'],'increment'),
            ('Storage',r['storage_increment_USD_per_kg_H2'],'increment'),
            ('S3 + CCS\nsubtotal',r['S4_MSP_USD_per_kg_H2'],'total'),
            ('Levelized\n45V credit',-r['levelized_45V_USD_per_kg_H2'],'increment'),
            ('Final MSP',r['post_45V_MSP_USD_per_kg_H2'],'total')], 'MSP (USD/kg H₂)',
            f'Total CCS increment is {r["total_CCS_increment_USD_per_kg_H2"]:.6f} USD/kg H₂, equal to capture plus transport plus storage. The subtotal counts that increment once.')
        baseline=r['S3_net_GWP_kgCO2e_per_kg_H2']+r['avoided_GCC_kgCO2e_per_kg_H2']+r['avoided_REO_kgCO2e_per_kg_H2']
        waterfall('figure_4_ci_'+suffix,'Figure 4 — GWP and screening CI, '+r['case'],r,[
            ('S3 process\nGWP basis',baseline,'total'),
            ('Avoided GCC',-r['avoided_GCC_kgCO2e_per_kg_H2'],'increment'),
            ('Avoided REO',-r['avoided_REO_kgCO2e_per_kg_H2'],'increment'),
            ('S3 net\nGWP subtotal',r['S3_net_GWP_kgCO2e_per_kg_H2'],'total'),
            ('Captured CO₂',-r['captured_CO2_kg_per_kg_H2'],'increment'),
            ('CCS added\nemissions',r['CCS_added_emissions_kgCO2e_per_kg_H2'],'increment'),
            ('S4 net GWP',r['S4_net_GWP_kgCO2e_per_kg_H2'],'total'),
            ('Restore GCC\nand REO',r['avoided_GCC_kgCO2e_per_kg_H2']+r['avoided_REO_kgCO2e_per_kg_H2'],'increment'),
            ('Estimated\n45V CI',r['estimated_45V_CI_kgCO2e_per_kg_H2'],'total')], 'kg CO₂e/kg H₂',
            'The starting process GWP basis restores product displacement to the workbook’s rounded S3 net GWP. Credits enter once. Estimated 45V CI adds them back after CCS; the other CI boundary adjustment is zero.')
    summary_fields=[('S3 MSP','S3_MSP_USD_per_kg_H2','USD/kg H₂'),('S3 + CCS MSP','S4_MSP_USD_per_kg_H2','USD/kg H₂'),
                    ('Post-45V MSP','post_45V_MSP_USD_per_kg_H2','USD/kg H₂'),('S3 net GWP','S3_net_GWP_kgCO2e_per_kg_H2','kg CO₂e/kg H₂'),
                    ('S4 net GWP','S4_net_GWP_kgCO2e_per_kg_H2','kg CO₂e/kg H₂'),('Estimated 45V CI','estimated_45V_CI_kgCO2e_per_kg_H2','kg CO₂e/kg H₂'),
                    ('Gross CO₂ captured','captured_CO2_kg_per_kg_H2','kg CO₂/kg H₂'),('Levelized 45V','levelized_45V_USD_per_kg_H2','USD/kg H₂')]
    fig,ax=plt.subplots(figsize=(9,4.3),layout='constrained');ax.axis('off')
    rows=[dict(parameter=label,unit=unit,**{r['case']:r[field] for r in cases}) for label,field,unit in summary_fields]
    table=ax.table(cellText=[[r['parameter'],r['unit'],f'{r["REO On"]:.6f}',f'{r["REO Off"]:.6f}'] for r in rows],
                   colLabels=['Indicator','Unit','REO On','REO Off'],loc='center',cellLoc='left',colWidths=[.29,.27,.22,.22])
    table.auto_set_font_size(False);table.set_fontsize(10);table.scale(1,1.8)
    for (i,j),cell in table.get_celld().items():
        cell.set_edgecolor('white');cell.set_facecolor('#eaf0f3' if i%2 else '#f6f8f9')
        if i==0:cell.set_facecolor('#284b5d');cell.set_text_props(color='white',weight='bold')
    save(fig,'figure_5_summary','Figure 5 — Summary comparison',rows,'Spreadsheet-based supplement. CI and net GWP use distinct boundaries.')
    return assets


def render_section(cases,cells,sources,assets,out,provenance):
    def table(rows, columns):
        return '<div class="tablebox"><table><thead><tr>'+''.join('<th>'+escape(label)+'</th>' for _,label in columns)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+escape(f'{r[k]:.9g}' if isinstance(r[k],float) else str(r[k]))+'</td>' for k,_ in columns)+'</tr>' for r in rows)+'</tbody></table></div>'
    notes=[
        'These are spreadsheet-based post-processing calculations built on the corrected S3 results. CCS has no explicit simulated unit operation in the ATT model. S4 is the workbook label for this supplemental case.',
        'Process GWP100 includes the model’s biogenic storage convention before product displacement. Net GWP100 subtracts avoided conventional CaCO₃ and potential avoided conventional mixed REO production emissions. The workbook S3 baseline and S4 GWP use this net boundary without beach credit. Estimated 45V CI adds both product credits back and retains the spreadsheet’s zero other-boundary adjustment. Compatibility with the required 45VH2-GREET boundary remains unverified.',
        'The workbook uses 90% capture, equal captured/transported/stored CO₂, 80 USD/t capture including compression, 1.5 USD/t pipeline transport, and 15 USD/t geological storage. Capture and transport/storage emission factors are 0.35 and 0.0157 kg CO₂(e)/kg CO₂, respectively. Costs are added directly per kg H₂ without a new CCS capital, tax or energy integration simulation.',
        'The spreadsheet rate of 0.75 USD/kg H₂ is earned in each eligible production year for a 10-year period. The annual total below multiplies this rate by the finalized model’s annual H₂ production. The levelized rate uses 10- and 20-year annuity factors at 10%, with constant production and no startup, inflation or tax adjustment.',
        'The estimated CI values select the workbook’s 1.5 to <2.5 kg CO₂e/kg H₂ tier, with a 0.15 USD/kg base rate, 25% credit percentage and assumed 5× prevailing-wage/apprenticeship multiplier. Worksheet row 52 infers PWA status from CI alone. Actual PWA compliance requires separate evidence. These screening estimates establish neither tax eligibility nor an inflation-adjusted credit amount.',
        'Spreadsheet issue retained: S3+CCS!H68 divides the REO Off final MSP by B3, the REO On baseline. Its reported change is 18.989731%; the case-specific REO Off change is '+f'{cases[1]["case_specific_post_45V_change_fraction"]:.6%}'+'. Figure 1 and the waterfalls use the workbook’s unchanged dollar values. The summary CSV includes both percentages.',
        'Workbook S3 inputs are rounded to six decimal places. Baseline comparisons against the finalized full-precision model are exported separately. The workbook assumptions and formulas are preserved, including its nominal credit tiers. Literature references below are inherited from the source worksheet; no new ATT-specific capture design or property validation is implied.',
        'CCS basis inconsistency retained: workbook row 5 subtracts the full industrial WHR avoided-emissions credit, which includes both combustion and upstream supply, from baseline combustion alone. The workbook uses '+f'{cases[0]["NG_combustion_CO2_kg_per_kg_H2"]:.6f} / {cases[1]["NG_combustion_CO2_kg_per_kg_H2"]:.6f}'+ ' kg CO₂/kg H₂ (On / Off). The finalized residual-fuel combustion inventory is '+f'{cases[0]["model_residual_NG_combustion_kgCO2_per_kg_H2"]:.6f} / {cases[1]["model_residual_NG_combustion_kgCO2_per_kg_H2"]:.6f}'+'. This difference affects the capture basis, CCS cost and emissions. The displayed S4 outcomes preserve the workbook values and remain conditional on resolving this basis.',
    ]
    body=f'<section class="report-section" id="{SECTION_ID}"><h2>Supplemental analysis — S3 + CCS and S3 + CCS + 45V</h2>'
    body+=''.join('<p>'+escape(n)+'</p>' for n in notes)
    body+='<p>45V screening references and separate compliance requirements are described in the <a href="https://www.irs.gov/instructions/i7210">IRS Form 7210 instructions</a> and <a href="https://www.irs.gov/credits-deductions/prevailing-wage-and-apprenticeship-requirements">IRS PWA guidance</a>.</p>'
    body+='<h3>Spreadsheet outcomes and annual credit</h3>'+table(cases,[('case','Case'),('S3_MSP_USD_per_kg_H2','S3 MSP USD/kg H₂'),('S4_MSP_USD_per_kg_H2','S3 + CCS MSP USD/kg H₂'),('post_45V_MSP_USD_per_kg_H2','Post-45V MSP USD/kg H₂'),('S4_net_GWP_kgCO2e_per_kg_H2','S4 net GWP kg CO₂e/kg H₂'),('estimated_45V_CI_kgCO2e_per_kg_H2','Estimated 45V CI kg CO₂e/kg H₂'),('annual_45V_rate_USD_per_kg_H2','Annual-period rate USD/kg H₂'),('derived_annual_45V_total_USD','Derived annual total USD/year'),('levelized_45V_USD_per_kg_H2','Levelized 45V USD/kg H₂')])
    body+='<details><summary>All spreadsheet assumptions, calculations and source cells</summary>'+table(cells,[('case','Case'),('label','Parameter'),('cached_value','Workbook value'),('unit','Unit'),('cell','Source cell'),('formula_or_input','Formula or input'),('basis','Basis')])+'</details>'
    body+='<details><summary>Workbook literature register</summary>'+table(sources,[('parameter','Parameter'),('value','Baseline'),('literature_range','Range'),('unit','Unit'),('workbook_reference','Workbook citation'),('url','Reference URL')])+'</details>'
    body+='<p><a href="s3_ccs_45v/s3_ccs_45v_summary.csv">Consolidated CSV</a> · <a href="s3_ccs_45v/source_cells.csv">Source-cell ledger</a> · <a href="s3_ccs_45v/baseline_comparison.csv">Model baseline comparison</a> · <a href="s3_ccs_45v/validation.csv">Arithmetic verification</a> · <a href="s3_ccs_45v/source_workbook.xlsx">Source workbook</a> · <a href="s3_ccs_45v/provenance.json">Supplement provenance</a></p>'
    for name,title,caption in assets:
        encoded=b64encode((out/(name+'.png')).read_bytes()).decode('ascii')
        body+=f'<figure class="card"><figcaption><h3>{escape(title)}</h3><p>{escape(caption)}</p></figcaption><img src="data:image/png;base64,{encoded}" alt="{escape(title)}" style="width:100%;max-width:1100px"><p><a href="s3_ccs_45v/{name}.csv">Figure data CSV</a> · <a href="s3_ccs_45v/{name}.png">300 dpi PNG</a> · <a href="s3_ccs_45v/{name}.svg">SVG</a> · <a href="s3_ccs_45v/{name}.pdf">PDF</a></p></figure>'
    body+='<p>Model commit '+escape(provenance['model_commit'])+'. Source workbook SHA-256 '+escape(provenance['workbook_sha256'])+'.</p></section>'
    return body


def integrate_report(report, workbook):
    """Append or replace only the supplemental HTML and its own result assets."""
    report,workbook=Path(report).resolve(),Path(workbook).resolve()
    before=report.read_text(encoding='utf-8')
    payload=re.search(r'const ATT_DATA = (.*?);\s*const \$=',before,re.S)
    if payload is None:
        raise ValueError('Select the comprehensive report containing saved model data.')
    model=json.loads(payload[1])
    cases,cells,sources,checks,baselines=collect(workbook,model)
    out=report.parent/'s3_ccs_45v'
    out.mkdir(exist_ok=True)
    save_csv(out/'s3_ccs_45v_summary.csv',cases)
    save_csv(out/'source_cells.csv',cells)
    save_csv(out/'sources.csv',sources)
    save_csv(out/'validation.csv',checks)
    save_csv(out/'baseline_comparison.csv',baselines)
    if workbook!=out/'source_workbook.xlsx':
        shutil.copyfile(workbook,out/'source_workbook.xlsx')
    assets=plot_figures(out,cases)
    provenance=dict(source_workbook=str(workbook),workbook_sha256=digest(workbook),
                    model_commit=model['provenance']['commit'],model_payload_sha256=hashlib.sha256(payload[1].encode()).hexdigest(),
                    rendering_script_sha256=digest(Path(__file__)),
                    generated_utc=datetime.now(timezone.utc).isoformat(),calculation_scope='Spreadsheet post-processing; no process simulation',
                    validation_passes=len(checks),source_precision='Workbook cached values; source formulas preserved',
                    known_issues=['Workbook NG capture basis subtracts upstream WHR credit from combustion','H68 uses REO On baseline in REO Off percentage','PWA status inferred from CI; independent compliance unverified','Annual credit row is USD/kg H2; dollar total is separately derived'])
    section=render_section(cases,cells,sources,assets,out,provenance)
    block='<!-- ATT_CCS_45V_BEGIN -->'+section+'<!-- ATT_CCS_45V_END -->'
    html=re.sub(r'<!-- ATT_CCS_45V_BEGIN -->.*?<!-- ATT_CCS_45V_END -->','',before,flags=re.S)
    html=html.replace('</main>',block+'</main>',1)
    nav=f'<a href="#{SECTION_ID}">Supplemental S3 + CCS + 45V</a>'
    if nav not in html:
        html=html.replace('<a href="#supporting">Technical information</a>','<a href="#supporting">Technical information</a>'+nav,1)
    assert re.search(r'const ATT_DATA = (.*?);\s*const \$=',html,re.S)[1]==payload[1]
    report.write_text(html,encoding='utf-8')
    provenance['updated_report_sha256']=digest(report)
    (out/'provenance.json').write_text(json.dumps(provenance,indent=2)+'\n',encoding='utf-8')
    return provenance


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workbook',type=Path)
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args()
    print(json.dumps(integrate_report(args.report,args.workbook),indent=2))


if __name__=='__main__':
    main()
