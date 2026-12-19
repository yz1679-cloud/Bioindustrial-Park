"""
The S3 technical figure report (S3 with REO Recovery On), shared by the comprehensive HTML and optional PDF export.

Run:  python -m biorefineries.ATT.analyses.s3_figures
Outputs: results/avoided_emissions/ATT_S3_Figures.pdf and individual charts.

Every number comes from a run of the model in this checkout: the cases of the comprehensive report (comprehensive_report),
the industrial heat case (s3_industrial), and the four stages P0 (pessimistic disposal) to P3 (S3) of the waterfall.
The EROI and the hydrogen benchmarks are computed in headline_results. The checks inside raise if the groupings of the
figures do not add up to the totals they explain. The optional export also writes the figure values to JSON.
"""
import argparse
from base64 import b64encode
from html import escape
from io import BytesIO
import json
import math
import re
import textwrap
import yaml
from collections import defaultdict
from datetime import date
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import Rectangle, Patch

from biorefineries.ATT.analyses import headline_results as hr
from biorefineries.ATT.analyses import inventory, scenarios
from biorefineries.ATT.analyses.paths import output_dir
from biorefineries.ATT.analyses.paths import ATT_ROOT
from biorefineries.ATT.analyses import avoided_emissions as avoided
from biorefineries.ATT.utils import load_assumptions

COL = dict(ink='#233746',muted='#5E6C76',line='#D8E0E5',wash='#F2F5F7',
    materials='#4477AA',heat='#CC7744',electricity='#D3A638',waste='#88949A',
    fixed='#9B83B8',capital='#66558F',tax='#B09BC5',caco3='#228877',ree='#66AA99',
    whr='#66A8C7',storage='#337766',hxn='#A7C7A3',other='#AA6677',bad='#B5524D',gcc='#176B50',decomposition='#9467BD')
INK, MUTED, LINE, WASH = COL['ink'], COL['muted'], COL['line'], COL['wash']
plt.rcParams.update({'font.family':'DejaVu Sans','font.size':10,'axes.labelsize':10,
    'axes.titlesize':12,'axes.titleweight':'bold','axes.edgecolor':COL['line'],
    'text.color':COL['ink'],'axes.labelcolor':COL['ink'],'xtick.color':COL['muted'],
    'ytick.color':COL['muted'],'pdf.fonttype':42,'ps.fonttype':42,
    'axes.spines.top':False,'axes.spines.right':False,'axes.spines.left':False,
    'axes.grid':False,'savefig.facecolor':'white','figure.facecolor':'white',
    'text.parse_math':False})

# Assumptions of the figures, from the yaml files: hydrogen benchmarks (data/hydrogen_benchmarks.yaml), the DCF and the
# disposal price (data/tea.yaml).
# The report's source notes are UTF-8; the Windows locale otherwise corrupts
# section signs, en dashes and middle dots. Numerical benchmarks still use hr.
_HB = yaml.safe_load((ATT_ROOT/'data'/'hydrogen_benchmarks.yaml').read_text(encoding='utf-8'))
BENCHMARKS=[dict(name=name,technology=v['technology'],cost_source=v['cost_source'],ci_source=v['gwp_source'],
                 price=hr.BENCHMARKS[name][0],ci=hr.BENCHMARKS[name][1]) for name,v in _HB['benchmarks'].items()]
_TEA = load_assumptions('tea.yaml')
FRESH_MOISTURE = float(load_assumptions('feedstock.yaml')['feedstock_type']['nlr_fresh']['moisture_frac'])
DISPOSAL_USD_PER_KG = -float(_TEA['prices']['disposal_solid']['value'])      # the solid-waste disposal price, a positive cost
COST_YEAR = int(_TEA['cost_year']['basis_year'])

CHECKS = []
def check(name, actual, expected, atol=1e-7, rtol=1e-8):
    ok = math.isclose(float(actual),float(expected),abs_tol=atol,rel_tol=rtol)
    CHECKS.append(dict(check=name,actual=float(actual),expected=float(expected),status='PASS' if ok else 'FAIL'))
    if not ok: raise AssertionError(CHECKS[-1])


# ---------------------------------------------------------------------------
# Data: filled by _load()
# ---------------------------------------------------------------------------

C = B = S = ECON = DCF = LCA = U = None
DRY = H2 = HOURS = YIELD = ANNUAL_T = None


def _stages(data, *, include_disposal_case=True):
    """Reuse the shared report cases for P1–P3; only P0 changes disposal economics."""
    from biorefineries.ATT.analyses import lca, tea
    main = {(r['scenario'], r['ree_enabled']): r for r in avoided.reference_rows(data, 'main', 'per_kg_h2')}
    potential = {(r['scenario'], r['ree_enabled']): r for r in avoided.reference_rows(data, 'potential', 'per_kg_h2')}
    stages = {}
    for stage, scenario, ree in [('P1', 'S1', False), ('P2', 'S1', True), ('P3', 'S3', True)]:
        detail = data['details'][str(ree)]
        msp = (detail['industrial']['s3_MSP_usd_per_kg_H2'] if scenario == 'S3'
               else detail['base']['summary']['MSP_USD_per_kg_H2'])
        row, extra = main[scenario, ree], potential[scenario, ree]
        stages[stage] = dict(msp=msp, original_gwp=row['original_CI'], gwp=row['expanded_CI'],
                             potential_gwp=extra['expanded_CI'], gcc_credit=row['avoided_gcc_production_emissions'],
                             reo_credit=row['avoided_reo_production_emissions'])
    if not include_disposal_case:
        return stages, main['S3', True], potential['S3', True]
    system = scenarios.create(scenarios.ATT_S1, ree_recovery=False)
    streams = inventory._streams(system)
    baseline = tea.evaluate_att_tea(system, **scenarios.tea_config())
    cake_ids = tuple(baseline['caco3_sales'])
    try:
        result = tea.evaluate_att_tea(system, caco3_sales=None,
            price_overrides={**scenarios.tea_config()['price_overrides'], 'att_char': -DISPOSAL_USD_PER_KG})
        for ID in cake_ids:
            if not np.isclose(streams[ID].price, -DISPOSAL_USD_PER_KG):
                raise ValueError('Full cake disposal not enabled: '+ID)
        lca.apply_att_gwp(system, overrides=scenarios.lca_overrides())
        h2 = float(streams['h2_product'].imass['H2'])
        gwp = system.get_net_impact(lca.KEY)/system.operating_hours/h2
        cake = sum(float(streams[ID].F_mass) for ID in cake_ids)
        char = float(streams['att_char'].F_mass)
        stages['P0'] = dict(msp=result['msp'], gwp=gwp, original_gwp=gwp,
            potential_gwp=gwp-potential['S1', False]['avoided_sargassum_decomposition_emissions'],
            gcc_credit=0., reo_credit=0., cake_disposal_kgph=cake, char_disposal_kgph=char,
            cake_disposal_usd_per_year=cake*DISPOSAL_USD_PER_KG*system.operating_hours,
            char_disposal_usd_per_year=char*DISPOSAL_USD_PER_KG*system.operating_hours)
    finally:
        tea.evaluate_att_tea(system, **scenarios.tea_config())
    check('P0 and P1 original storage accounting unchanged',stages['P0']['original_gwp'],stages['P1']['original_gwp'])
    return stages, main['S3', True], potential['S3', True]


def _load(data=None, all_tables=None, *, include_disposal_case=True):
    """Run the model and set the data the pages read."""
    global C, B, S, ECON, DCF, LCA, U, DRY, H2, HOURS, YIELD, ANNUAL_T
    from biorefineries.ATT.analyses.comprehensive_report import clean, collect, tables
    data = collect(include_avoided_emissions=True) if data is None else clean(data)
    if all_tables is None:
        all_tables = tables(data)
    stages, main, potential = _stages(data, include_disposal_case=include_disposal_case)
    S = data['details']['True']['industrial']
    C = dict(stages=stages, main_ci=main, potential_ci=potential, avoided_emissions=data['avoided_emissions'],
             eroi=data['s3_report_energy'])
    C['presscake_moisture_fraction'] = next(r['moisture_fraction'] for r in data['functional']
                                          if r['scenario']=='S3' and r['ree_enabled'] and r['basis']=='per_kg_h2')
    B = data['details']['True']['base']
    DRY = next(r['dry_feed_kgph'] for r in data['functional'] if r['scenario']=='S3' and r['ree_enabled'])
    H2 = S['h2_kg_per_hour']
    HOURS = S['operating_hours_per_year']
    YIELD = H2/DRY*1000
    ANNUAL_T = DRY*HOURS/1000
    U = {r['item']:r['per_kg_dry'] for r in B['utilities']}
    ECON = next(r for r in data['ree_tea']['cases'] if r['scenario']=='S3' and r['ree_enabled'])
    DCF = [r for r in data['ree_tea']['dcf_components'] if r['scenario']=='S3' and r['ree_enabled']]
    LCA = [r for r in all_tables['lca_breakdown'] if r['scenario']=='S3' and str(r['ree_enabled'])=='True']
    check('P3 MSP equals the S3 DCF case with REO Recovery On', stages['P3']['msp'], ECON['dcf_msp_usd_per_kg_H2'], atol=1e-6)


# ---------------------------------------------------------------------------
# Drawing helpers
# ---------------------------------------------------------------------------

def fmt(v, digits=2):
    if v is None: return '—'
    if isinstance(v,str): return v
    return f'{v:,.{digits}f}'


def wrap(s, width):
    return '\n'.join('\n'.join(textwrap.wrap(p,width=width,break_long_words=True,break_on_hyphens=False) or ['']) for p in str(s).split('\n'))


def paragraph(fig,text,x=.05,y=.19,width=138,fs=9,color=None):
    fig.text(x,y,wrap(text,width),ha='left',va='top',fontsize=fs,linespacing=1.45,color=color or COL['muted'])


def note(fig, text, x, y, width, fs=9.5):
    fig.text(x, y, '\n'.join(textwrap.wrap(text, width, break_long_words=False)),
             fontsize=fs, va='top', color=MUTED, linespacing=1.35)


def table(fig,columns,rows,widths=None,top=.82,bottom=.15,fs=9,x=.047,total_width=.906,row_colors=None):
    """Draw a bounded, wrapped vector table; fail if it cannot fit on the page."""
    if widths is None: widths=[1/len(columns)]*len(columns)
    widths=np.array(widths)/sum(widths)*total_width
    # At 13 inches, 936 pt page width; ~0.53 em per text character.
    caps=[max(5,int(w*936/(fs*.55))-2) for w in widths]
    lines=[[wrap(v,cap) for v,cap in zip(row,caps)] for row in [columns]+list(rows)]
    heights=[max(v.count('\n')+1 for v in row)*fs*1.30/612+.015 for row in lines]
    if top-sum(heights)<bottom:
        raise ValueError(f'Table exceeds page: needs {sum(heights):.3f}, has {top-bottom:.3f}; rows={len(rows)}')
    y=top
    for i,(row,height) in enumerate(zip(lines,heights)):
        bg=COL['ink'] if i==0 else (COL['wash'] if i%2 else '#FFFFFF')
        fig.add_artist(Rectangle((x,y-height),total_width,height,transform=fig.transFigure,facecolor=bg,edgecolor='none',zorder=0))
        if row_colors and i>0 and i<=len(row_colors):
            fig.add_artist(Rectangle((x-.012,y-height+.006),.006,height-.012,
                transform=fig.transFigure,facecolor=row_colors[i-1],edgecolor='none',zorder=2))
        left=x
        for val,w in zip(row,widths):
            fig.text(left+.007,y-.008,val,fontsize=fs,va='top',color='white' if i==0 else COL['ink'],
                     weight='bold' if i==0 else 'normal',linespacing=1.3)
            left+=w
        y-=height
    return y


def style(ax,ylabel):
    ax.set_ylabel(ylabel,labelpad=10)
    ax.axhline(0,color=COL['muted'],lw=.8)
    ax.yaxis.grid(True,color=COL['line'],lw=.6,zorder=0)
    ax.set_axisbelow(True)
    ax.tick_params(axis='both',length=0)


def stack(ax,x,components,width=.58,label_threshold=0,number_fmt='.2f'):
    pos=neg=0.
    for label,value,color in components:
        base=pos if value>=0 else neg
        ax.bar(x,value,width,bottom=base,color=color,edgecolor='white',linewidth=.65,zorder=3,label=label)
        if abs(value)>label_threshold:
            ax.text(x,base+value/2,format(value,number_fmt),ha='center',va='center',fontsize=8.5,
                    color='white' if color in (COL['materials'],COL['capital'],COL['caco3'],COL['storage'],COL['ink'],COL['bad']) else COL['ink'])
        if value>=0: pos+=value
        else: neg+=value
    return pos,neg


def leg_entry(fig, x, y, label, color, fs=10.6):
    fig.add_artist(Rectangle((x, y-.006), .014, .016, transform=fig.transFigure, facecolor=color, edgecolor='none'))
    fig.text(x+.022, y+.001, label, fontsize=fs, va='center')


def stacked(ax, items, factor=1, negative_hatches=False):
    pos = neg = 0.0
    span = sum(abs(v * factor) for _, v, _ in items)
    for i, (name, value, color) in enumerate(items):
        v = value * factor
        bottom = pos if v >= 0 else neg
        hatch = ('///', '\\\\', 'xx')[i % 3] if v < 0 and negative_hatches else None
        ax.bar(0, v, .66, bottom=bottom, color=color, edgecolor='white', linewidth=.8, hatch=hatch, zorder=3)
        if abs(v) / span >= .065:                       # interior labels only where the segment has room
            rgb = matplotlib.colors.to_rgb(color)
            lum = .2126*rgb[0] + .7152*rgb[1] + .0722*rgb[2]
            ax.text(0, bottom+v/2, f'{v:.1f}' if factor != 1 else f'{v:.2f}', ha='center', va='center', fontsize=11.5,
                    color='white' if lum < .53 else INK, weight='bold')
        if v >= 0:
            pos += v
        else:
            neg += v
    return pos, neg


# ---------------------------------------------------------------------------
# Numbers behind the pages
# ---------------------------------------------------------------------------

def energy():
    groups=defaultdict(float)
    colors={}
    for r in B['unit_energy']:
        unit=r['unit']
        if unit=='HXN': continue
        if r['kind']=='heating':
            label,color=(('ATT reactor U2',COL['heat']) if unit=='U2' else
                ('Drying D0/D2',COL['materials']) if unit in ('D0','D2') else
                ('NaOH evaporation EC1',COL['capital']) if unit=='EC1' else
                ('Causticization C1',COL['fixed']) if unit=='C1' else
                ('REE processing',COL['ree']) if unit in ('LC1','RO1') else
                ('Gas processing heat',COL['other']))
            groups[label]+=r['process_duty_MJ_per_kg_dry']; colors[label]=color
        if r['kind']=='electricity':
            label,color=(('Gas processing power',COL['electricity']) if unit.startswith('U3') else
                ('REE processing',COL['ree']) if unit in ('LC1','RO1') else ('Other unit power',COL['waste']))
            groups[label]+=r['electricity_kWh_per_kg_dry']*3.6; colors[label]=color
    groups['Cooling-system power']=U['Electricity: cooling tower and CW pumps (estimate)']*3.6
    colors['Cooling-system power']=COL['tax']
    hxn= -sum(r['process_duty_MJ_per_kg_dry'] for r in B['unit_energy'] if r['unit']=='HXN' and r['agent']=='low_pressure_steam')
    whr={r['source']:r['steam_kW']*3.6/DRY for r in S['source_details']}
    eta=S['steam_agent']['utility_to_process_ratio']
    eroi=C['eroi']
    aux=eroi['whr_auxiliary_power_MJ_per_kg_dry']
    fuel,boiler,avoided,electric=(eroi['fuel_MJ_per_kg_dry'],eroi['boiler_fuel_S1_MJ_per_kg_dry'],
                                  eroi['avoided_boiler_fuel_MJ_per_kg_dry'],eroi['electricity_MJ_per_kg_dry'])
    process_total=sum(groups.values())
    supply=[('Fired heat to process',U['Direct-fired natural gas: process heat'],COL['heat']),
        ('Boiler steam to process',U['LP steam: process heat'],COL['other']),
        ('Internal HXN heat',hxn,COL['hxn']),
        ('Purchased electricity',U['Electricity: total']*3.6,COL['electricity'])]
    supply_s3=[(name,value-sum(whr.values())*eta if name=='Boiler steam to process' else value,color) for name,value,color in supply]
    supply_s3 += [('H1 recovered heat to process',whr['H1']*eta,COL['whr']),
                  ('H3 recovered heat to process',whr['H3']*eta,COL['ree']),
                  ('WHR auxiliary power',aux,COL['tax'])]
    requirements=[(k,v,colors[k]) for k,v in groups.items()]
    check('Process-plane balance before WHR',process_total,sum(v for _,v,_ in supply))
    check('Process-plane balance S3',process_total+aux,sum(v for _,v,_ in supply_s3))
    check('WHR heat source sum',sum(r['steam_kW'] for r in S['source_details']),S['used_average_kW'])
    return dict(requirements=requirements,supply=supply,supply_s3=supply_s3,aux=aux,hxn=hxn,
        fuel=fuel,boiler_before=boiler,boiler_after=boiler-avoided,electric=electric,
        ext0=eroi['external_S1_MJ_per_kg_dry'],ext3=eroi['external_S3_MJ_per_kg_dry'],
        eroi_before=eroi['EROI_S1'],eroi_s3=eroi['EROI_S3'],
        eroi_all_heat=eroi['EROI_S3_counting_recovered_heat'],output=eroi['h2_output_MJ_per_kg_dry'],whr=whr,
        steam_before=U['LP steam: utility heat incl. 5 % loss'],
        steam_after=U['LP steam: utility heat incl. 5 % loss']-sum(whr.values()))


def dcf_groups():
    groups=defaultdict(float)
    for r in DCF:
        n=r['component']
        label=('WHR heat savings' if n=='Industrial WHR: avoided heat' else
            'WHR auxiliary / heat purchase' if n.startswith('Industrial WHR:') else
            'Raw materials / chemicals' if r['group']=='materials' else
            'Heating / natural gas' if n in ('Utility: natural_gas','Utility: low_pressure_steam') or n.startswith('Natural gas:') else
            'Electricity / cooling' if n in ('Utility: cooling_water','Electricity: modeled units') else
            'Waste treatment / disposal' if r['group']=='waste' else
            'Fixed operating costs' if r['group']=='fixed' else
            'CaCO3 revenue' if n.startswith('CaCO3 sales:') else
            'REO revenue' if n=='REE product sales' else
            'Capital / net financing' if r['group'] in ('capital','financing') else
            'Taxes / working capital')
        groups[label]+=r['usd_per_kg_H2']
    order=[('Raw materials / chemicals','materials'),('Heating / natural gas','heat'),
        ('Electricity / cooling','electricity'),('Waste treatment / disposal','waste'),
        ('Fixed operating costs','fixed'),('Capital / net financing','capital'),
        ('Taxes / working capital','tax'),('WHR auxiliary / heat purchase','other'),
        ('CaCO3 revenue','caco3'),('REO revenue','ree'),('WHR heat savings','whr')]
    result=[(k,groups.pop(k),COL[c]) for k,c in order]
    assert not groups
    check('Discounted MSP component sum',sum(v for _,v,_ in result),C['stages']['P3']['msp'],atol=5e-7)
    return result


def lca_groups():
    g=defaultdict(float)
    for r in LCA:
        if r['stage'] in ('GCC avoided production', 'REO avoided production'):
            continue  # added below from the independent actual-component calculator
        n=r['contributor']
        label=('Direct natural gas combustion' if ': combustion' in n else
            'Upstream natural gas' if 'upstream supply' in n else
            'Purchased electricity' if n.startswith('Electricity:') else
            'NaOH input' if n=='NaOH makeup' else
            'HCl input (provisional)' if n.startswith('HCl') else
            'Oxalic acid (provisional)' if n=='Oxalic acid' else
            'Other chemicals / water' if n in ('Ca(OH)2','Process water (D1)','Purge neutralization (H2SO4)') else
            'Waste treatment' if n in ('Wastewater treatment', 'Landfill: solid residues',
                'Leachate neutralization (NaOH)', 'Fossil oxalate CO2 from wastewater treatment',
                'Fossil CO2 from roaster capture residue disposal') else
            'Oxalic acid (provisional)' if n == 'Fossil oxalate CO2 (RO1)' else
            'Biogenic carbon storage' if n.startswith('Biogenic carbon') else
            'Industrial WHR avoided emissions' if n=='avoided_emissions_kg_per_hour' else
            'WHR auxiliary electricity' if n=='auxiliary_emissions_kg_per_hour' else
            'WHR host heat burden')
        g[label]+=r['kgCO2e_per_kg_H2']
    order=[('Direct natural gas combustion','heat'),('Upstream natural gas','other'),
        ('Purchased electricity','electricity'),('NaOH input','materials'),
        ('HCl input (provisional)','fixed'),('Oxalic acid (provisional)','tax'),
        ('Other chemicals / water','capital'),('Waste treatment','waste'),
        ('WHR auxiliary electricity','ree'),('WHR host heat burden','hxn'),
        ('Biogenic carbon storage','storage'),('Industrial WHR avoided emissions','whr')]
    result=[(k,g.pop(k),COL[c]) for k,c in order]
    assert not g
    result.append(('Avoided conventional GCC production',-C['main_ci']['avoided_gcc_production_emissions'],COL['gcc']))
    result.append(('Avoided REO production emissions',-C['main_ci']['avoided_reo_production_emissions'],COL['ree']))
    check('GWP100 component sum including GCC and REO',sum(v for _,v,_ in result),C['stages']['P3']['gwp'])
    return result


def treatment_components(b, include_decomposition=False):
    eco=[('Gross operating costs',ECON['gross_opex_usd_per_year']/ANNUAL_T,COL['heat']),
        ('Annualized capital (FCI × CRF)',ECON['screening_capital_usd_per_year']/ANNUAL_T,COL['capital']),
        ('CaCO3 revenue',-ECON['caco3_revenue_usd_per_year']/ANNUAL_T,COL['caco3']),
        ('REO revenue',-ECON['reo_revenue_usd_per_year']/ANNUAL_T,COL['ree']),
        ('H2 revenue',-YIELD*b['price'],COL['materials'])]
    # Existing ATT LCA components are carried through exactly once.
    base=lca_groups()
    positive=sum(v for _,v,_ in base if v>0)*YIELD
    storage=sum(v for k,v,_ in base if k=='Biogenic carbon storage')*YIELD
    whr=sum(v for k,v,_ in base if k=='Industrial WHR avoided emissions')*YIELD
    env=[('ATT positive emissions',positive,COL['heat']),('Existing storage credit',storage,COL['storage']),
        ('Existing WHR utility credit',whr,COL['whr']),
        ('Avoided conventional GCC production',-YIELD*C['main_ci']['avoided_gcc_production_emissions'],COL['gcc']),
        ('Avoided REO production emissions',-YIELD*C['main_ci']['avoided_reo_production_emissions'],COL['ree']),
        ('Additional H2 displacement',-YIELD*b['ci'],COL['materials'])]
    decomposition = YIELD*C['potential_ci']['avoided_sargassum_decomposition_emissions'] if include_decomposition else 0.
    if include_decomposition:
        env.append(('Potential beach decomposition',-decomposition,COL['decomposition']))
    check(b['name']+' treatment cost',sum(v for _,v,_ in eco),
        ECON['net_treatment_cost_usd_per_year']/ANNUAL_T-YIELD*b['price'])
    check(b['name']+' treatment GWP100 '+str(include_decomposition),sum(v for _,v,_ in env),YIELD*(C['stages']['P3']['gwp']-b['ci'])-decomposition)
    return eco,env


def feedstock_headroom(net_cost_usd_per_t_dry, net_emissions_kgCO2e_per_t_dry):
    """Additional positive feedstock burdens permitted at the zero boundary.

    Inputs are the existing annualized screening comparison, after H2 sales
    or H2 displacement. A positive comparison is a deficit requiring savings
    or emission reductions; it cannot support additional feedstock burdens.
    """
    cost = float(net_cost_usd_per_t_dry)
    emissions = float(net_emissions_kgCO2e_per_t_dry)
    return dict(net_cost_usd_per_t_dry=cost, net_emissions_kgCO2e_per_t_dry=emissions,
                signed_cost_headroom_usd_per_t_dry=-cost,
                allowable_cost_usd_per_t_dry=max(-cost, 0.),
                cost_deficit_usd_per_t_dry=max(cost, 0.),
                signed_emissions_headroom_kgCO2e_per_t_dry=-emissions,
                allowable_emissions_kgCO2e_per_t_dry=max(-emissions, 0.),
                emissions_deficit_kgCO2e_per_t_dry=max(emissions, 0.))


def benchmark_headroom(b, include_decomposition=False):
    """Translate unchanged treatment ledgers to additional-feedstock headroom."""
    economic, environmental = treatment_components(b, include_decomposition)
    result = feedstock_headroom(math.fsum(v for _, v, _ in economic),
                               math.fsum(v for _, v, _ in environmental))
    check(b['name']+' feedstock cost zero-boundary accounting',
          result['net_cost_usd_per_t_dry']+result['allowable_cost_usd_per_t_dry']-result['cost_deficit_usd_per_t_dry'], 0.)
    check(b['name']+' feedstock emissions zero-boundary accounting '+str(include_decomposition),
          result['net_emissions_kgCO2e_per_t_dry']+result['allowable_emissions_kgCO2e_per_t_dry']-result['emissions_deficit_kgCO2e_per_t_dry'], 0.)
    return result


def energy_basis_values(E):
    """Convert the same unrounded dry-basis energy ledger to reporting bases."""
    demand, supply, hydrogen = energy_page_values(E)
    moisture = C['presscake_moisture_fraction']
    bases = {}
    for key, factor, unit, label in (
        ('hydrogen', hydrogen, 'MJ/kg H₂ produced', 'A  Hydrogen basis'),
        ('dry', 1., 'MJ/kg dry Sargassum\n0 wt% moisture', 'B  Dry Sargassum basis'),
        ('fresh_reference', .125, 'MJ/kg legacy wet-mass equivalent\n87.5 wt% reference moisture', 'C  Legacy fresh-mass basis\n87.5 wt% moisture'),
        ('presscake', 1.-moisture, f'MJ/kg modeled wet presscake\n{100*moisture:.1f} wt% moisture', f'D  Actual modeled presscake\n{100*moisture:.1f} wt% moisture'),
    ):
        converted_demand = {k: v*factor for k, v, _ in demand}
        converted_supply = {k: v*factor for k, v, _ in supply}
        bases[key] = dict(factor=factor, unit=unit, label=label,
                          demand=converted_demand, supply=converted_supply,
                          total_demand=math.fsum(converted_demand.values()),
                          total_supply=math.fsum(converted_supply.values()))
        check('Reporting energy conservation '+key, bases[key]['total_demand'], bases[key]['total_supply'])
    return bases


def energy_page_values(E):
    """Demand and supply of S3 grouped for the energy figure (H1 + H3 summed; minor demands together)."""
    req = {k: v for k, v, _ in E['requirements']}
    supply = {k: v for k, v, _ in E['supply_s3']}
    major = ['Drying D0/D2', 'ATT reactor U2', 'NaOH evaporation EC1', 'Causticization C1']
    demand = [(k, req[k], c) for k, c in zip(major, ['#0072B2', '#D55E00', '#7B3294', '#E6AB02'])]
    minor = {k: v for k, v in req.items() if k not in major}
    minor['WHR auxiliary power'] = E['aux']
    demand.append(('Other demand (heat + electricity)', math.fsum(minor.values()), '#717B83'))
    whr = supply['H1 recovered heat to process'] + supply['H3 recovered heat to process']
    delivered = [
        ('Fired heat to process', supply['Fired heat to process'], '#D55E00'),
        ('Boiler steam to process', supply['Boiler steam to process'], '#CC79A7'),
        ('Internal HXN heat', supply['Internal HXN heat'], '#0072B2'),
        ('Waste Heat Recovery', whr, '#009E73'),
        ('Purchased electricity (incl. WHR auxiliary)', supply['Purchased electricity'] + supply['WHR auxiliary power'], '#E6AB02'),
    ]
    check('Demand grouping preserves S3', math.fsum(v for _, v, _ in demand), math.fsum(req.values()) + E['aux'])
    check('Supply grouping preserves S3', math.fsum(v for _, v, _ in delivered), math.fsum(supply.values()))
    check('Demand and supply of S3 are equal', math.fsum(v for _, v, _ in demand), math.fsum(v for _, v, _ in delivered), atol=1e-6)
    return demand, delivered, DRY/H2


def contribution_values():
    d = {k: v for k, v, _ in dcf_groups()}
    l = {k: v for k, v, _ in lca_groups()}
    dcf_names = ['Raw materials / chemicals', 'Heating / natural gas', 'Electricity / cooling',
                 'Waste treatment / disposal', 'Fixed operating costs', 'Capital / net financing']
    dcf_colors = ['#0072B2', '#D55E00', '#E6AB02', '#8C564B', '#CC79A7', '#5E3C99']
    dcf = [('Heating / natural gas (net WHR)' if k=='Heating / natural gas' else k,
            d[k]+d['WHR heat savings'] if k=='Heating / natural gas' else d[k], c)
           for k, c in zip(dcf_names, dcf_colors)]
    other_cost = d['Taxes / working capital'] + d['WHR auxiliary / heat purchase']
    dcf += [('Other costs', other_cost, '#717B83'), ('CaCO3 revenue', d['CaCO3 revenue'], '#00875A'),
            ('REO revenue', d['REO revenue'], '#A4AD39')]
    other_names = ['HCl input (provisional)', 'Oxalic acid (provisional)', 'Other chemicals / water',
                   'Waste treatment', 'WHR auxiliary electricity']
    other_emissions = math.fsum(l[k] for k in other_names)
    net_ng = l['Direct natural gas combustion'] + l['Industrial WHR avoided emissions']
    lca = [('Natural gas combustion\n(net WHR adjustment)', net_ng, '#D55E00'),
           ('Upstream natural gas', l['Upstream natural gas'], '#7B3294'),
           ('Purchased electricity', l['Purchased electricity'], '#E6AB02'),
           ('NaOH input', l['NaOH input'], '#0072B2'),
           ('Other emissions', other_emissions, '#717B83'),
           ('Biogenic carbon storage', l['Biogenic carbon storage'], '#00875A'),
           ('Avoided conventional GCC production',l['Avoided conventional GCC production'],COL['gcc']),
           ('Avoided REO production emissions',l['Avoided REO production emissions'],COL['ree'])]
    check('MSP grouping preserves the sum', math.fsum(v for _, v, _ in dcf), math.fsum(d.values()))
    check('GWP100 grouping preserves the sum', math.fsum(v for _, v, _ in lca), math.fsum(l.values()))
    check('Host heat contributes no burden', l['WHR host heat burden'], 0)
    return dcf, lca, l


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

def cover_kpis(f, cards):
    for i,(name,value,txt) in enumerate(cards):
        x=.047+i*.308
        f.add_artist(Rectangle((x,.656),.29,.155,transform=f.transFigure,facecolor=COL['wash'],edgecolor='none'))
        f.text(x+.015,.775,name,fontsize=11,color=COL['muted'])
        f.text(x+.015,.716,value,fontsize=25,weight='bold')
        f.text(x+.015,.678,txt,fontsize=8.2,color=COL['muted'])


def energy_legend(fig, demand, supply):
    fig.add_artist(Rectangle((.047,.183),.906,.171,transform=fig.transFigure,facecolor=WASH,edgecolor='none',zorder=0))
    for x,heading,items in [(.062,'DEMAND',demand),(.51,'SUPPLY',supply)]:
        fig.text(x,.331,heading,fontsize=10,weight='bold',color=MUTED)
        for j,(label,_,color) in enumerate(items):
            leg_entry(fig,x,.306-j*.024,label,color)


def cover(book,E):
    f=book.new('ATT S3: Industrial Waste Heat Integration',kicker='ATT · S3 LAND-BASED INDUSTRIAL WASTE HEAT',
        subtitle='Techno-Economic Analysis, Life Cycle Assessment, Material and Energy Balances')
    cards=[('Hydrogen MSP',f"${C['stages']['P3']['msp']:.6f}",'per kg H2 · discounted cash flow'),
        ('Net GWP100',f"{C['stages']['P3']['gwp']:.6f}",'kg CO₂e/kg H₂ · excluding beach decomposition'),
        ('External-energy EROI',f"{E['eroi_s3']:.3f}",'H2 LHV / burdened external energy')]
    book.kpis(f,cards)
    rows=[['Dry Sargassum presscake',f'{DRY:,.2f} kg/h','Total dry mass, including ash; not DAF'],
        ['H2 component / H2-rich gas',f'{H2:,.5f} / {B["products"]["h2_product_gas_kgph"]:,.5f} kg/h','No PSA; only the H2 component earns H2 credits'],
        ['H2 yield / annual dry throughput',f'{YIELD:,.5f} kg/t / {ANNUAL_T:,.2f} t/y',f'{HOURS:,.0f} operating h/y'],
        ['Industrial WHR delivered',f'{S["used_average_kW"]:,.2f} kW','Useful LP steam from H1 and H3; upstream heat burden = 0'],
        ['Treatment cost before H2 revenue',f'${ECON["net_treatment_cost_usd_per_year"]/ANNUAL_T:,.2f}/t dry','Existing screening capital convention; not the DCF MSP'],
        ['Net GWP100 including potential beach avoidance',f"{C['stages']['P3']['potential_gwp']:.6f} kg CO₂e/kg H₂",'Additional scenario; storage, GCC and REO counted once']]
    book.table(f,['Quantity','Value','Interpretation'],rows,[.29,.29,.42],top=.606,bottom=.25,fs=9)
    book.paragraph(f,'GCC = Ground Calcium Carbonate. Recovered CaCO₃ is assumed to displace conventional GCC production; its own production pathway does not classify it as GCC. Net GWP100 includes assumed long-term storage of eligible Sargassum-derived carbonate/char carbon (permanence is not experimentally confirmed), GCC displacement and potential contained-REO displacement. Low-grade REO commercial substitution is unverified; upgrading burdens are excluded. Beach-decomposition avoidance is a separate additional scenario.',y=.235,width=157,fs=8.5)
    book.paragraph(f,'Figures 1–2: energy. Figures 3–5: MSP and GWP100. Figure 6: unchanged H₂ benchmark assumptions. Figures 7–9: detailed Gray, Blue and Green H₂ balances. Figure 10: benchmark summary. Figures 11–13: waterfalls and six-configuration/decomposition comparisons.',y=.118,width=157,fs=8.3)
    book.save(f)


def energy_figure(book,E):
    demand,supply,factor=energy_page_values(E)
    fig=book.new('Figure 1 · Heat duty and energy supply',
        subtitle='Process-heat accounting plane: useful heat transferred to the process + delivered electrical energy')
    total=math.fsum(v for _,v,_ in demand)
    basis_values=energy_basis_values(E)
    bases=[(b['factor'], b['unit'], b['label']) for b in basis_values.values()]
    for i,(fac,unit,title) in enumerate(bases):
        ax=fig.add_axes([.065+i*.235,.425,.18,.355])
        for x,items in enumerate([demand,supply]):
            pos=0
            for name,v,color in items:
                value=v*fac
                ax.bar(x,value,.56,bottom=pos,color=color,edgecolor='white',linewidth=.8,zorder=3)
                if v/total>=.075:
                    rgb=matplotlib.colors.to_rgb(color)
                    lum=.2126*rgb[0]+.7152*rgb[1]+.0722*rgb[2]
                    ax.text(x,pos+value/2,f'{value:.1f}' if i==0 else f'{value:.2f}',fontsize=9.5,ha='center',va='center',
                            weight='bold',color='white' if lum<.53 else INK)
                pos+=value
            ax.text(x,pos+total*fac*.025,f'{pos:.2f}',fontsize=10,ha='center',weight='bold')
        check('Figure 1 demand/supply closure: '+title,sum(v*fac for _,v,_ in demand),sum(v*fac for _,v,_ in supply))
        style(ax,unit)
        ax.set_ylabel(unit,fontsize=9)
        ax.set_xticks([0,1],['Demand S3','Supply S3'],fontsize=9)
        ax.set_xlim(-.6,1.6)
        ax.set_ylim(0,total*fac*1.13)
        ax.tick_params(axis='y',labelsize=9)
        ax.set_title(title,loc='left',fontsize=10.5,pad=16)
    book.energy_legend(fig, demand, supply)
    moisture=C['presscake_moisture_fraction']
    book.note(fig,f'The same unrounded dry energy ledger supplies all four reporting bases; no additional simulation is run. The 87.5 wt% panel is a retained legacy equivalent-mass reference (factor 0.125), not the fresh-feed dataset: feedstock.yaml nlr_fresh specifies {100*FRESH_MOISTURE:.1f} wt% moisture (factor {1.-FRESH_MOISTURE:g}). The actual ATT inlet remains {moisture*100:.1f} wt% presscake; MJ/kg wet presscake = MJ/kg dry × {1.-moisture:g}. Neither fresh reference models an upstream pressing balance. HXN and WHR auxiliary power are counted once.',
         .05,.157,157,8.5)
    book.save(fig)


def energy_accounting(book,E):
    f=book.new('Figure 2 · Calculation and EROI assumptions',subtitle='Useful process heat and primary fuel are separate accounting planes; the steam boiler is counted once')
    burner=float(inventory._NG['burner_efficiency']); boiler=float(inventory._LCA['steam_boiler_efficiency'])
    vals=[('Direct-fired NG (U2 + roaster), fuel LHV',E['fuel'],E['fuel'],f'Delivered utility heat / {burner:.2f} burner efficiency'),
        ('Boiler NG, fuel LHV',E['boiler_before'],E['boiler_after'],f'Steam utility heat / {boiler:.2f} boiler efficiency'),
        ('Purchased electricity, delivered',E['electric'],E['electric']+E['aux'],'Unit power + cooling auxiliaries + S3 WHR power'),
        ('EROI denominator: burdened external inputs',E['ext0'],E['ext3'],'Fuel LHV + delivered electricity; zero-burden recovered heat'),
        ('H2 energy output, LHV',E['output'],E['output'],f'{hr.H2_LHV_MJ_PER_KG:.0f} MJ/kg H₂; only modeled H2 component'),
        ('Recovered industrial heat, steam utility plane',0,sum(E['whr'].values()),'H1/H3 heat delivered at LP steam boundary'),
        ('Steam utility duty purchased',E['steam_before'],E['steam_after'],'Physical steam; its fuel equivalent is already above'),
        ('Internal HXN, useful process heat',E['hxn'],E['hxn'],'Recovered internally; excluded from external-input denominator')]
    rows=[[n,fmt(v0,4),fmt(v1,4),fmt(v1*DRY/H2,3),txt] for n,v0,v1,txt in vals]
    y=book.table(f,['Energy item','WHR off\nMJ/kg dry','S3\nMJ/kg dry','S3\nMJ/kg H₂','Calculation / boundary'],rows,[.29,.12,.12,.12,.35],top=.818,bottom=.32,fs=8.8)
    steam={r['source']:r['steam_kW'] for r in S['source_details']}
    configuration = S['configuration']
    book.table(f,['Ratio / source detail','WHR off','S3','Interpretation'],[
        ['External-energy EROI',fmt(E['eroi_before'],4),fmt(E['eroi_s3'],4),'H2 LHV / external fuel LHV + delivered electricity'],
        ['Ratio including physical industrial heat','—',fmt(E['eroi_all_heat'],4),'Denominator additionally counts recovered LP-steam heat; no host fuel allocated'],
        ['H1 / H3 useful steam (kW)','0 / 0',f"{steam['H1']:,.2f} / {steam['H3']:,.2f}",
         f"{configuration['effectiveness']:.0%} transfer effectiveness; {configuration['approach_C']:g} °C approach; D0/EC1 sinks"],
        ['S3 electricity / external heat (kW)','—',f"{(E['electric']+E['aux'])*DRY/3.6:,.2f} / {S['heating_after_average_kW']:,.2f}",
         f"WHR auxiliary power = {S['auxiliary_average_kW']:,.2f} kW ({configuration['auxiliary_kW_per_kW']:.0%} of useful steam)"]
    ],[.29,.12,.22,.37],top=y-.032,bottom=.14,fs=8.7)
    book.paragraph(f,'Electricity is delivered energy (3.6 MJ/kWh), with no primary-energy multiplier. Waste heat has zero energy burden under the current host cut-off. EROI excludes upstream chemical embodied energy, construction energy and feedstock chemical energy; therefore it is an operational external-energy ratio, not a full life-cycle EROI. No defensible feedstock LHV is available in the validated ledger, so no feedstock-inclusive EROI is calculated.',y=.145,width=165,fs=8.1)
    book.save(f)


def contribution_table(fig, items, row_height, unit):
    x, top, width = .475, .805, .478
    fig.add_artist(Rectangle((x, top-.035), width, .035, transform=fig.transFigure, facecolor=INK))
    fig.text(x+.012, top-.0175, 'Contribution', color='white', fontsize=11, weight='bold', va='center')
    fig.text(x+width-.012, top-.0175, f'Value ({unit})', color='white', fontsize=10, weight='bold', ha='right', va='center')
    y = top-.035
    for i, (label, value, color) in enumerate(items):
        fig.add_artist(Rectangle((x, y-row_height), width, row_height, transform=fig.transFigure,
                                 facecolor=WASH if i%2 == 0 else 'white', edgecolor='none'))
        fig.add_artist(Rectangle((x+.003, y-row_height+.007), .008, row_height-.014, transform=fig.transFigure, facecolor=color))
        fig.text(x+.018, y-row_height/2, label, fontsize=10.8, va='center', linespacing=1.15)
        fig.text(x+width-.012, y-row_height/2, f'{value:+.6f}', fontsize=11, va='center', ha='right')
        y -= row_height
    fig.add_artist(Rectangle((x, y-.039), width, .039, transform=fig.transFigure, facecolor=INK))
    fig.text(x+.012, y-.0195, 'NET (sum of components)', fontsize=11, weight='bold', color='white', va='center')
    fig.text(x+width-.012, y-.0195, f'{math.fsum(v for _, v, _ in items):.6f}', fontsize=11.5,
             weight='bold', color='white', va='center', ha='right')
    return y-.039


def contribution_page(book, items, kind, original_lca=None):
    dcf = kind == 'dcf'
    title = 'Figure 3 · Discounted cash-flow MSP breakdown' if dcf else 'Figure 4 · GWP100 breakdown'
    unit = 'USD/kg H₂' if dcf else 'kg CO₂e/kg H₂'
    net = C['stages']['P3']['msp' if dcf else 'gwp']
    fig = book.new(title, subtitle='Positive costs and negative economic credits' if dcf
                   else 'Net GWP100: GCC and potential mixed REO displacement included; beach decomposition excluded')
    ax = fig.add_axes([.09, .295, .325, .49])
    pos, neg = stacked(ax, items, negative_hatches=True)
    span = pos-neg
    style(ax, unit)
    ax.set_ylabel(unit, fontsize=12)
    ax.tick_params(axis='both', labelsize=11)
    ax.set_xticks([0], ['S3 REO On'], fontsize=12)
    ax.set_xlim(-.85, .85)
    ax.set_ylim(neg-span*.10, pos+span*.12)
    ax.text(0, pos+span*.035, f'Positive {pos:.3f}', fontsize=11, ha='center')
    ax.text(0, neg-span*.06, f'Credits {neg:.3f}', fontsize=11, ha='center')
    ax.plot([.34, .60], [net, net], color=INK, linewidth=1.1, zorder=5)
    ax.plot(.60, net, 'D', color=INK, markersize=7, zorder=5)
    # Include the below-axis label in the crop for the standalone HTML SVG.
    ax.text(.09, .247, f'◆ Net {net:.6f} {unit}', transform=fig.transFigure,
            fontsize=13, weight='bold', clip_on=False)
    bottom = book.contribution_table(fig, items, .035 if dcf else .041, unit)
    if dcf:
        f_ = _TEA['financial']
        book.note(fig, f"DCF: {f_['IRR']:.0%} IRR; {f_['duration'][1]-f_['duration'][0]} operating years; {f_['income_tax']:.0%} income tax; "
                  f"{f_['depreciation']}; {f_['finance_fraction']:.0%} debt at {f_['finance_interest']:.0%} for {f_['finance_years']} years; "
                  f"working capital = {f_['WC_over_FCI']:.0%} FCI.", .475, bottom-.024, 79, 9.2)
        book.note(fig, f"WHR additions included above: installed capital ${S['incremental_capex_usd']:,.0f}; fixed OPEX ${S['incremental_foc_usd_per_year']:,.0f}/y; auxiliary power ${S['auxiliary_electricity_cost_usd_per_year']:,.0f}/y.",
             .475, bottom-.077, 79, 9.2)
        residual = abs(math.fsum(v for _, v, _ in items)-net)
        raw = {k:v for k,v,_ in dcf_groups()}
        net_heat = raw['Heating / natural gas']+raw['WHR heat savings']
        book.note(fig, f"Heating / natural gas is net of WHR heat savings: {raw['Heating / natural gas']:.6f} − {-raw['WHR heat savings']:.6f} = {net_heat:.6f} USD/kg H₂. "
             'The saving is included once, with no separate negative credit. Other costs retain WHR auxiliary electricity / heat purchase and taxes / working capital. WHR installed capital, financing and fixed costs remain in their existing categories. Operating contributions use actual startup and discount factors; no screening capital charge enters this DCF breakdown. Component sum minus solver MSP: '+f'{residual:.1e} USD/kg H₂.',
             .05, .195, 158, 9)
    else:
        l = original_lca
        gcc = C['avoided_emissions']['assumptions']['avoided_gcc_production_emissions']
        book.note(fig, f"GCC displacement: pure CaCO3 only, {gcc['emission_factor']:g} kg CO₂e/kg (Lafarge Granulats 2026 EPD, A1-A3), separate from storage. "
             f'Potential REO: {C["main_ci"]["reo_emission_factor"]:g} kg CO₂e/kg contained REO, substitution {C["main_ci"]["reo_substitution_fraction"]:g} (Wan et al. 2022). '
             'Low-grade product; upgrading burdens and commercial equivalence unresolved. Other emissions combines reagents, water, waste treatment and WHR power.',
             .475, bottom-.026, 79, 8.7)
        net_ng = l['Direct natural gas combustion'] + l['Industrial WHR avoided emissions']
        book.note(fig, 'The existing WHR-related natural-gas emissions savings are incorporated once into the displayed natural-gas contribution: '
             f"{l['Direct natural gas combustion']:.6f} − {-l['Industrial WHR avoided emissions']:.6f} = {net_ng:.6f} kg CO₂e/kg H₂. "
             'This is presentation-only netting of the inherited modeled fuel-related emissions credit, not a recalculated direct-combustion emission factor. Upstream natural gas is unchanged. Storage credits assume permanence for eligible feed-derived cake/char carbon. HCl and oxalic-acid factors are provisional. Landfill emissions, untracked-residue treatment and beach-decomposition benefits remain excluded. Host waste heat has zero assigned burden.',
             .05, .203, 156, 9.2)
    book.save(fig)


def benchmark_assumptions(book):
    f=book.new('Figure 6 · Hydrogen benchmark assumptions',subtitle='Illustrative selling-price and avoided-production benchmarks; no ATT MSP is used as a market price')
    rows=[]
    for b in BENCHMARKS:
        rows.append([b['name']+' H₂\n'+b['technology'],f"{b['price']:.2f}",f"{b['ci']:.2f}",b['cost_source'],b['ci_source']])
    book.table(f,['Reference case','Selling price\nUSD/kg H₂','Benchmark\nGWP100\nkg CO₂e/kg H₂','Economic basis','LCA basis'],rows,[.21,.11,.13,.27,.28],top=.813,bottom=.52,fs=9)
    book.paragraph(f,'Price year and geography: all three prices are analyst-selected 2024-USD screening assumptions for a U.S. plant gate. They are informed by production-cost studies, not quoted sales contracts. No price inflation or deflation is applied; the ATT model retains its existing ' + str(COST_YEAR) + ' equipment cost basis and mixed-year operating prices. This is not a harmonized price-year comparison.',y=.50,width=147,fs=9)
    book.paragraph(f,'Environmental boundary: U.S. well-to-production-gate H2. Gray uses the published ' + f"{BENCHMARKS[0]['ci']:g}" + ' value excluding plant capital emissions; Blue and Green are rounded values from Figure 5 of the Argonne source [3], including embodied capital. This boundary mismatch is retained explicitly. Delivery, dispensing and further purification are excluded. ATT gas is H2-rich at 2 MPa, with no PSA; full selling-price realization and 1:1 H2 substitution are provisional.',y=.375,width=147,fs=9)
    refs=[(r['title'],r['url'],r['note']) for r in _HB['references']]
    y=.255
    for title,url,txt in refs:
        book.text(f,.05,y,title,fontsize=9,color=COL['materials'],url=url,weight='bold')
        book.text(f,.05,y-.023,txt,fontsize=8.1,color=COL['muted']); y-=.056
    book.text(f,.05,.086,_HB['references_note'],fontsize=7.5,color=COL['muted'])
    book.save(f)


def treatment_page(book,b,index):
    """Detailed annualized economic and environmental balances, Figures 7–9."""
    eco, env = treatment_components(b)
    _, env_beach = treatment_components(b, True)
    f=book.new(f"Figure {index} · {b['name']} H₂ detailed comparison",
        subtitle=f"S3 REO On | H₂ selling price ${b['price']:.2f}/kg | Benchmark GWP100 {b['ci']:.2f} kg CO₂e/kg H₂")
    all_eco=[treatment_components(ref)[0] for ref in BENCHMARKS]
    all_env=[treatment_components(ref,dec)[1] for ref in BENCHMARKS for dec in (False,True)]
    for i,(items,variants,common,title,unit) in enumerate([
        (eco,[(0.,eco)],all_eco,'Treatment economics','USD/t dry Sargassum'),
        (env_beach,[(0.,env),(1.3,env_beach)],all_env,'Environmental balance','kg CO₂e/t dry Sargassum'),
    ]):
        ax=f.add_axes([.09+i*.48,.405,.38,.365])
        low=min(sum(min(v,0.) for _,v,_ in values) for values in common)
        high=max(sum(max(v,0.) for _,v,_ in values) for values in common)
        span=max(high-low,1.)
        for x,components in variants:
            stack(ax,x,components,label_threshold=25 if i==0 else 150,number_fmt='.1f')
            net=math.fsum(value for _,value,_ in components)
            ax.plot(x,net,'D',color=INK,markersize=6,zorder=5)
            ax.annotate(f'Net {net:+,.2f}',(x,net),xytext=(7,7),textcoords='offset points',
                        fontsize=9,weight='bold',bbox=dict(facecolor='white',edgecolor='none',alpha=.85,pad=1))
        ax.set_ylim(low-.08*span,high+.10*span)
        ax.set_xlim(-.8,1.1 if i==0 else 2.2)
        ax.set_xticks([0.] if i==0 else [0.,1.3],['Including H₂ revenue'] if i==0 else
            ['Excluding beach-\ndecomposition avoidance','Including potential beach-\ndecomposition avoidance'],fontsize=8.2)
        style(ax,unit)
        ax.set_title(title,loc='left',pad=15)
        labels=[]
        for name,value,_ in items:
            display={'Additional H2 displacement':'Avoided benchmark H₂ production',
                     'Existing storage credit':'Biogenic carbon storage',
                     'Existing WHR utility credit':'WHR emissions adjustment',
                     'Potential beach decomposition':'Potential avoided beach decomposition'}.get(name,name)
            labels.append(f'{display}: {value:+,.2f}')
        ax.legend([Patch(facecolor=color) for _,_,color in items],labels,
                  loc='upper left',bbox_to_anchor=(-.07,-.15),fontsize=7.8,frameon=False)
    book.paragraph(f,'Economic balance = gross OPEX + annualized capital recovery − CaCO₃ revenue − REO revenue − H₂ revenue '
        '(existing screening basis, not DCF MSP). Environmental balance = ATT burdens + storage and WHR adjustments − GCC and '
        'potential contained-REO benefits − benchmark H₂ displacement. Only the second bar adds potential beach-decomposition avoidance. '
        'Net emissions are relative to displaced H₂; Figure 10 summarizes the balances. Credits enter once; benchmark plots share scales.',
        y=.145,width=161,fs=8)
    book.save(f)


def benchmark_comparison_page(book):
    """Retained net comparisons; the underlying benchmark results are unchanged."""
    f=book.new('Figure 10 · Hydrogen benchmark comparison',
        subtitle='S3 REO On | Treatment balances per tonne dry Sargassum; benchmark inputs per kg H₂')
    without=[benchmark_headroom(b) for b in BENCHMARKS]
    with_beach=[benchmark_headroom(b,True) for b in BENCHMARKS]
    book.table(f,['H₂ reference','Selling price\nUSD/kg H₂','Benchmark GWP100\nkg CO₂e/kg H₂',
             'Net treatment balance\nincluding H₂ revenue\nUSD/t dry Sargassum',
             'Net emissions relative to displaced H₂\nexcluding beach avoidance\nkg CO₂e/t dry Sargassum',
             'Net emissions relative to displaced H₂\nincluding potential beach avoidance\nkg CO₂e/t dry Sargassum'],[
        [b['name'],fmt(b['price']),fmt(b['ci']),fmt(r['net_cost_usd_per_t_dry']),
         fmt(r['net_emissions_kgCO2e_per_t_dry']),fmt(p['net_emissions_kgCO2e_per_t_dry'])]
        for b,r,p in zip(BENCHMARKS,without,with_beach)],
        [.10,.12,.15,.23,.20,.20],top=.78,bottom=.40,fs=9.6)
    book.paragraph(f,'Economic boundary: gross operating costs + annualized capital recovery − CaCO₃ revenue − REO revenue − H₂ revenue, '
        'per tonne dry Sargassum. This is the existing annualized screening balance including H₂ sales; it is not the discounted-cash-flow MSP. '
        'A negative balance is a net economic surplus; a positive balance is a net cost.',y=.46,width=151,fs=9.5)
    book.paragraph(f,'Environmental boundary: ATT Net GWP100 (including existing storage, GCC displacement and potential contained-REO displacement) '
        'minus avoided production of the benchmark H₂, per tonne dry Sargassum. The last column also subtracts the separate potential beach-decomposition credit. '
        'Negative net emissions mean a benefit relative to the displaced H₂-production benchmark; they are not ATT process emissions alone.',y=.32,width=151,fs=9.5)
    book.paragraph(f,'Figures 7–9 show the component balances. The REO credit is a potential substitution benefit on contained REO only; '
        'commercial equivalence and upgrading requirements and burdens remain unverified. H₂ benchmarks, TEA and all credit calculations are unchanged.',
        y=.17,width=151,fs=8.6)
    book.save(f)


def waterfall(ax,values,ylabel):
    x=[0,1.2,2.4,3.6,4.8]
    increments=[values[0],values[1]-values[0],values[2]-values[1],values[3]-values[2],values[3]]
    for i,(xx,v) in enumerate(zip(x,increments)):
        start=0 if i in (0,4) else values[i-1]
        color=COL['ink'] if i in (0,4) else COL['caco3'] if v<0 else COL['bad']
        ax.bar(xx,v,bottom=start,width=.74,color=color,edgecolor='white',zorder=3)
        end=start+v
        if i<4:
            ax.plot([xx+.37,x[i+1]-.37],[end,end],color=COL['muted'],lw=.8,ls='--',zorder=2)
        label=f'{v:.6f}' if i in (0,4) else f'{v:+.6f}'
        ax.annotate(label,(xx,max(start,end)),xytext=(0,8),textcoords='offset points',ha='center',fontsize=9,weight='bold')
        if i in (1,2):
            ax.annotate(f'P{i}: {end:.6f}',(xx,min(start,end)),xytext=(0,-16),textcoords='offset points',ha='center',fontsize=8,color=COL['muted'])
    ax.set_xticks(x,['P0\nPessimistic','P1 change\nCaCO3 + char','P2 change\nREE recovery','P3 change\nIndustrial WHR','P3\nFinal S3'])
    lower=min(0.,min(values)); upper=max(0.,max(values)); span=max(1.,upper-lower)
    ax.set_ylim(lower-.18*span,upper+.25*span)
    style(ax,ylabel)


def waterfall_page(book):
    f=book.new('Figure 11 · Sequential MSP and GWP100',kicker='LAND-BASED · P0 → P1 → P2 → P3',subtitle='True waterfalls: increments float from the preceding stage; worsening changes are shown in red')
    for i,(key,ylabel) in enumerate([('msp','USD/kg H₂'),('gwp','kg CO₂e/kg H₂')]):
        ax=f.add_axes([.08+i*.47,.42,.40,.36])
        values=[C['stages'][stage][key] for stage in ['P0','P1','P2','P3']]
        waterfall(ax,values,ylabel)
        ax.set_title('11A  Hydrogen MSP' if i==0 else '11B  GWP100',loc='left',pad=16)
        check('Waterfall telescopes '+key,values[0]+sum(values[j]-values[j-1] for j in range(1,4)),values[-1])
    P=C['stages']
    rows=[['P0','REO Off','Off',f'No sale; full cakes + char at ${DISPOSAL_USD_PER_KG:g}/kg',fmt(P['P0']['msp'],6),fmt(P['P0']['gwp'],6)],
        ['P1 = S1','REO Off','Off','CaCO3 component sold; char $0/kg',fmt(P['P1']['msp'],6),fmt(P['P1']['gwp'],6)],
        ['P2 = S1','REO On','Off','Retain P1 commercialization',fmt(P['P2']['msp'],6),fmt(P['P2']['gwp'],6)],
        ['P3 = S3','REO On','On','Retain P2; add existing S3 WHR',fmt(P['P3']['msp'],6),fmt(P['P3']['gwp'],6)]]
    book.table(f,['Stage','REO recovery','WHR','Cake / char economics','MSP\nUSD/kg H₂','Net GWP100\nkg CO₂e/kg H₂'],rows,[.15,.07,.07,.43,.14,.14],top=.35,bottom=.13,fs=8.3)
    p0=P['P0']
    book.paragraph(f,f"Only P0 adds disposal assumptions: full CaCO3 cakes ({p0['cake_disposal_kgph']:,.2f} kg/h) and ATT char ({p0['char_disposal_kgph']:,.2f} kg/h) incur ${DISPOSAL_USD_PER_KG:g}/kg. P0 cake disposal is ${p0['cake_disposal_usd_per_year']:,.2f}/y and char disposal ${p0['char_disposal_usd_per_year']:,.2f}/y. Untracked residue is disposed of as solid waste, with no storage credit. Storage is unchanged by sale/disposal. P0 has no GCC substitution; P1 starts commercialization and its GCC credit. Decomposition is excluded.",y=.126,width=166,fs=8)
    book.save(f)


# ---------------------------------------------------------------------------

def decomposition_caption():
    d=C['avoided_emissions']['assumptions']['avoided_sargassum_decomposition_emissions']
    return (f"Hypothetical ATT presscake decomposition; actual moisture {C['presscake_moisture_fraction']*100:.1f} wt%. "
        f"Original organics: {d['anaerobic_fraction']*100:g}% anaerobic, {(1-d['anaerobic_fraction'])*100:g}% aerobic. "
        f"Boyle CH4 and CO2 use BI = {d['anaerobic_biodegradability']:.4f} once (Milledge et al., Table 11). "
        f"Aerobic mineralization = {d['aerobic_mineralization']:.10f}: an anaerobic-derived BI transfer assumption, not independently validated aerobic biodegradability. "
        f"Atmospheric methane realization = {d['methane_realization']:g}; GWP100 = {d['ch4_gwp100']:g}. "
        "Screening inputs, not measured beach fluxes. Biogenic CO2 formation is not necessarily atmospheric release and has no credit. "
        "Storage remains counted once; historical decomposition indicators are excluded.")


def decomposition_comparison_page(book):
    """Figure 5: compare the same S3 case as Figure 4; change CH4 avoidance only."""
    main, potential = C['main_ci'], C['potential_ci']
    main_ci, potential_ci = main['expanded_CI'], potential['expanded_CI']
    reduction = potential['avoided_sargassum_decomposition_emissions']
    check('Figure 5 main matches Figure 4',main_ci,C['stages']['P3']['gwp'])
    check('Figure 5 GCC included equally in both cases',main['avoided_gcc_production_emissions'],potential['avoided_gcc_production_emissions'])
    check('Figure 5 REO included equally in both cases',main['avoided_reo_production_emissions'],potential['avoided_reo_production_emissions'])
    check('Figure 5 main excludes decomposition',main['avoided_sargassum_decomposition_emissions'],0.)
    check('Figure 5 decomposition is the only additional term',main_ci-potential_ci,reduction)
    f=book.new('Figure 5 · GWP100 with and without decomposition',
        subtitle='Potential additional avoided emissions from Sargassum beach decomposition · S3 REO On')
    ax=f.add_axes([.10,.405,.54,.375])
    ax.bar([0.,1.15],[main_ci,potential_ci],.54,color=[COL['gcc'],COL['decomposition']],zorder=3)
    style(ax,'kg CO₂e/kg H₂')
    span=max(1.,abs(main_ci),abs(potential_ci),abs(reduction))
    ax.set_ylim(min(0.,main_ci,potential_ci)-.15*span,max(0.,main_ci,potential_ci)+.17*span)
    ax.set_xlim(-.6,2.)
    ax.set_xticks([0.,1.15],['Net GWP100 excluding avoided\nbeach-decomposition emissions',
                             'Net GWP100 including potential avoided\nbeach-decomposition emissions'],fontsize=9)
    for x,value in [(0.,main_ci),(1.15,potential_ci)]:
        ax.annotate(f'{value:.6f}',(x,value),xytext=(0,9 if value>=0 else -16),
                    textcoords='offset points',ha='center',fontsize=11,weight='bold')
    ax.annotate('',xy=(1.73,potential_ci),xytext=(1.73,main_ci),
                arrowprops=dict(arrowstyle='->',color=COL['decomposition'],lw=1.5))
    ax.text(1.82,(main_ci+potential_ci)/2.,f'{reduction:.3f} additional reduction',
            rotation=90,ha='center',va='center',fontsize=9,color=COL['decomposition'])
    book.table(f,['GWP100 term','kg CO₂e/kg H₂'],[
        ['Net GWP100 excluding beach avoidance',fmt(main_ci,6)],
        ['GCC reduction in BOTH cases',fmt(main['avoided_gcc_production_emissions'],6)],
        ['Avoided REO production emissions in both cases',fmt(main['avoided_reo_production_emissions'],6)],
        ['Additional decomposition reduction',fmt(reduction,6)],
        ['Net GWP100 including potential beach avoidance',fmt(potential_ci,6)]],
        [.64,.36],x=.69,total_width=.263,top=.79,bottom=.42,fs=9)
    book.paragraph(f,'Avoided GCC production emissions and potential avoided conventional mixed REO production emissions enter once in both cases. Sargassum beach-decomposition avoidance is '
        'the only additional term. Figure 4 reports Net GWP100 excluding avoided beach-decomposition emissions. '
        'The additional scenario includes the separate potential avoided emissions from beach decomposition.',y=.315,width=151,fs=9.3)
    book.paragraph(f,decomposition_caption(),y=.225,width=156,fs=8.8)
    book.text(f,.05,.105,'BI: Milledge et al. 2020; aerobic factor: assumed transfer of anaerobic BI, not independent aerobic validation; GWP100: IPCC 2025 errata.',
        fontsize=8,color=COL['materials'],url='https://doi.org/10.3390/en13061523')
    book.save(f)


def decomposition_page(book):
    f=book.new('Figure 12 · Six-configuration GWP100 comparison',subtitle='Net GWP100 excludes beach avoidance; the additional GWP100 scenario subtracts potential methane avoidance.')
    rows=[r for r in C['avoided_emissions']['rows'] if r['basis']=='per_kg_h2' and r['reference_case']]
    main=[r for r in rows if r['credit_case']=='main']; potential=[r for r in rows if r['credit_case']=='potential']
    ax=f.add_axes([.09,.40,.84,.36]); x=np.arange(len(main))
    ax.bar(x-.19,[r['expanded_CI'] for r in main],.38,color=COL['gcc'],label='Net GWP100 excluding beach-decomposition avoidance')
    ax.bar(x+.19,[r['expanded_CI'] for r in potential],.38,color=COL['decomposition'],label='Net GWP100 including potential beach-decomposition avoidance')
    ax.set_xticks(x,[f"{r['scenario']} / {'REO On' if r['ree_enabled'] else 'REO Off'}" for r in main],fontsize=9)
    style(ax,'kg CO₂e/kg H₂')
    ax.legend(frameon=False,loc='upper center',bbox_to_anchor=(.5,1.17),fontsize=8.7)
    ax.set_ylim(min(0.,min(r['expanded_CI'] for r in potential))-2.5,
                max(r['expanded_CI'] for r in main)+2.)
    for i,(m,p) in enumerate(zip(main,potential)):
        check('Potential decomposition credited once '+m['scenario']+str(m['ree_enabled']),m['expanded_CI']-p['expanded_CI'],p['avoided_sargassum_decomposition_emissions'])
        ax.text(i-.19,m['expanded_CI']+.3,f"{m['expanded_CI']:.2f}",ha='center',fontsize=9)
        ax.text(i+.19,p['expanded_CI']-.7,f"{p['expanded_CI']:.2f}",ha='center',va='top',fontsize=9)
    book.paragraph(f,decomposition_caption(),y=.30,width=156,fs=9)
    gcc = C['avoided_emissions']['assumptions']['avoided_gcc_production_emissions']
    book.paragraph(f,f"GCC: {gcc['emission_factor']:g} kg CO₂e/kg pure CaCO3; Lafarge Granulats (2026), EPD-IES-0031144:001, A1-A3. "
        'GCC quality equivalence and permanent storage remain assumptions. Neither legacy optional IPCC beach-rot credit nor biogenic CO2 is added.',y=.17,width=156,fs=8.5)
    book.text(f,.05,.095,'Anaerobic BI: Milledge et al. (2020), Table 11; aerobic factor: assumed BI transfer, not independently validated.',
        fontsize=8,color=COL['materials'],url='https://doi.org/10.3390/en13061523')
    book.save(f)


def potential_waterfall_page(book):
    f=book.new('Figure 13 · Potential decomposition comparison',subtitle='Net GWP100 and potential additional decomposition; storage counted once')
    for i,(key,title) in enumerate([('gwp','Net GWP100 excluding beach avoidance'),('potential_gwp','Net GWP100 including potential beach avoidance')]):
        ax=f.add_axes([.08+i*.47,.43,.40,.35]); values=[C['stages'][p][key] for p in ('P0','P1','P2','P3')]
        waterfall(ax,values,'kg CO₂e/kg H₂'); ax.set_title(title,loc='left',fontsize=11)
        check('Potential waterfall telescopes '+key,values[0]+sum(values[j]-values[j-1] for j in range(1,4)),values[-1])
    rows=[[p,fmt(s['original_gwp'],6),fmt(s['gcc_credit'],6),fmt(s['reo_credit'],6),fmt(s['gwp'],6),fmt(s['potential_gwp'],6)] for p,s in C['stages'].items()]
    rows.sort(key=lambda r:r[0])
    book.table(f,['Stage','Process LCA\nbefore GCC/REO\nkg CO₂e/kg H₂','GCC reduction\nkg CO₂e/kg H₂','Potential REO\nreduction\nkg CO₂e/kg H₂','Net GWP100\nexcluding beach avoidance\nkg CO₂e/kg H₂','GWP100 including potential\nbeach avoidance\nkg CO₂e/kg H₂'],rows,[.07,.16,.15,.18,.22,.22],top=.33,bottom=.12,fs=8.1)
    book.paragraph(f,'P0 disposes the cakes and receives no GCC substitution; P1 starts commercialization and its GCC credit. Storage is unchanged by sale/disposal. '
        'Both scenarios use the same unchanged dry-solids flows. The potential CH4 factor is normalized to dry solids; moisture only converts reporting units. Detailed assumptions are on the preceding pages.',y=.112,width=165,fs=7.4)
    book.save(f)


class Book:
    """The independent PDF and individual figure exports."""

    kpis = staticmethod(cover_kpis)
    energy_legend = staticmethod(energy_legend)
    table = staticmethod(table)
    contribution_table = staticmethod(contribution_table)
    paragraph = staticmethod(paragraph)
    note = staticmethod(note)

    def __init__(self, pdf, out):
        self.pdf = pdf
        self.out = out
        self.pages = []

    def new(self, title, kicker='S3 · LAND-BASED INDUSTRIAL WHR · REO ON', subtitle=None):
        self.pages.append(title)
        f = plt.figure(figsize=(13, 8.5))
        f.text(.047,.954,kicker.upper(),fontsize=8.8,color=COL['caco3'],weight='bold')
        f.text(.047,.910,title,fontsize=20,weight='bold')
        if subtitle: f.text(.047,.872,subtitle,fontsize=10,color=COL['muted'])
        f.add_artist(plt.Line2D([.047,.953],[.071,.071],transform=f.transFigure,color=COL['line'],lw=.8))
        f.text(.047,.041,f'ATT  |  S3 figures  |  computed from the model on {date.today():%B %d, %Y}  |  Dry-feed units: 0 wt% moisture',fontsize=7.5,color=COL['muted'])
        f.text(.953,.041,f'{len(self.pages):02d}',fontsize=8,ha='right',color=COL['muted'])
        return f

    @staticmethod
    def text(fig, *args, **kwargs):
        fig.text(*args, **kwargs)

    def save(self, f):
        self.pdf.savefig(f)
        title = self.pages[-1].replace('H₂', 'H2')
        name = re.sub(r'[^a-z0-9]+', '_', title.lower()).strip('_')
        f.savefig(self.out/(name+'.png'), dpi=150)
        f.savefig(self.out/(name+'.pdf'))
        plt.close(f)


class HTMLBook:
    """Render the shared S3 pages as HTML with vector graphics for the axes."""

    def __init__(self, first_figure=0):
        self.first_figure = first_figure
        self.pages = []

    def new(self, title, kicker=None, subtitle=None):
        self.title = title
        self.subtitle = subtitle
        self.content = []
        return plt.figure(figsize=(13, 8.5))

    def kpis(self, fig, cards):
        self.content.append('<div class="kpis">'+''.join(
            f'<div class="kpi"><label>{escape(name)}</label><b>{escape(value)}</b><span>{escape(note)}</span></div>'
            for name, value, note in cards)+'</div>')

    def energy_legend(self, fig, demand, supply):
        legend = []
        for heading, entries in [('Demand', demand), ('Supply', supply)]:
            legend.append(f'<div><h4>{heading}</h4><ul class="s3-legend">'+''.join(
                f'<li><span class="cost-key" style="background:{color}"></span>{escape(label)}</li>'
                for label, _, color in entries)+'</ul></div>')
        self.content.append('<div class="grid2">'+''.join(legend)+'</div>')

    def table(self, fig, columns, rows, *args, row_colors=None, **kwargs):
        labels = ''.join(f'<th scope="col">{escape(col)}</th>' for col in columns)
        body = []
        for i, (heading, *cells) in enumerate(rows):
            key = (f'<span class="cost-key" style="background:{row_colors[i]}"></span>'
                   if row_colors and i < len(row_colors) else '')
            values = ''.join(f'<td>{escape(str(cell))}</td>' for cell in cells)
            body.append(f'<tr><th scope="row">{key}{escape(heading)}</th>{values}</tr>')
        self.content.append('<div class="result-table"><div class="tablebox"><table><thead><tr>'
                            +labels+'</tr></thead><tbody>'+''.join(body)+'</tbody></table></div></div>')
        return 0.  # The following note's PDF position is ignored in HTML.

    def contribution_table(self, fig, items, row_height, unit):
        rows = [(name, f'{value:+.6f}') for name, value, _ in items]
        rows.append(('NET (sum of components)', f'{math.fsum(v for _, v, _ in items):.6f}'))
        return self.table(fig, ['Contribution', f'Value ({unit})'], rows,
                          row_colors=[color for _, _, color in items])

    def paragraph(self, fig, text, *args, **kwargs):
        self.content.append(f'<p>{escape(text)}</p>')

    note = paragraph

    def text(self, fig, x, y, text, url=None, weight=None, **kwargs):
        label = escape(text)
        if url:
            label = f'<a href="{escape(url, quote=True)}">{label}</a>'
        if weight == 'bold':
            label = f'<strong>{label}</strong>'
        self.content.append(f'<p>{label}</p>')

    def chart(self, fig, ax):
        title = ax.get_title(loc='left') or ax.get_title() or self.title
        renderer = fig.canvas.get_renderer()
        bounds = ax.get_tightbbox(renderer).transformed(fig.dpi_scale_trans.inverted()).padded(.12)
        # Draw only the selected chart; adjacent PDF panels have independent labels.
        other_axes = [other for other in fig.axes if other is not ax]
        for other in other_axes:
            other.set_visible(False)
        try:
            svg = BytesIO()
            fig.savefig(svg, format='svg', bbox_inches=bounds)
        finally:
            for other in other_axes:
                other.set_visible(True)
        encoded = b64encode(svg.getvalue()).decode('ascii')
        return (f'<div class="s3-chart"><img alt="{escape(title, quote=True)}" '
                f'style="width:{bounds.width*96:.0f}px" src="data:image/svg+xml;base64,{encoded}"></div>')

    def save(self, fig):
        try:
            fig.canvas.draw()
            charts = ''.join(self.chart(fig, ax) for ax in fig.axes)
        finally:
            plt.close(fig)
        number = self.first_figure + len(self.pages)
        subtitle = f'<p class="chart-subtitle">{escape(self.subtitle)}</p>' if self.subtitle else ''
        chart_grid = f'<div class="s3-chart-grid">{charts}</div>' if charts else ''
        body = ''.join(self.content)
        if number in (3, 4, 5):
            body = f'<div class="grid2 s3-chart-with-table">{chart_grid}<div>{body}</div></div>'
        else:
            body = chart_grid + body
        anchor = f's3-figure-{number}' if number else 's3-summary'
        self.pages.append(f'<figure class="card" id="{anchor}" aria-labelledby="{anchor}-title">'
                          f'<figcaption><h3 id="{anchor}-title">{escape(self.title)}</h3>{subtitle}</figcaption>'
                          f'{body}</figure>')

    def render(self):
        groups = (
            ('s3-overview', 'A. S3 Overview', 0, 1),
            ('s3-energy', 'B. Energy Analysis', 1, 3),
            ('s3-breakdown', 'C. Economic and Environmental Breakdown', 3, 6),
            ('s3-benchmarks', 'D. Hydrogen Benchmark Comparisons', 6, 11),
            ('s3-comparisons', 'E. Scenario and Sensitivity-Related Comparisons', 11, 14),
        )
        links = ''.join(f'<a href="#{anchor}">{title}</a>' for anchor, title, _, _ in groups)
        sections = ''.join(
            f'<section class="report-section" id="{anchor}"><h2>{title}</h2>'
            +''.join(self.pages[begin:end])+'</section>'
            for anchor, title, begin, end in groups)
        return ('<div class="scenario-intro"><h2>S3 Detailed Analysis</h2>'
                '<p>Land-based industrial waste heat recovery with REO Recovery On. Comparative charts identify REO Off cases. '
                'Dry-feed units refer to Sargassum at 0 wt% moisture.</p></div>'
                f'<nav class="jump-links" aria-label="S3 Detailed Analysis contents">{links}</nav>{sections}')


def _draw_report(book, data=None, all_tables=None):
    CHECKS.clear()
    _load(data, all_tables)
    E = energy()
    dcf, lca, lca_all = contribution_values()
    cover(book,E); energy_figure(book,E); energy_accounting(book,E)
    contribution_page(book,dcf,'dcf'); contribution_page(book,lca,'lca',original_lca=lca_all)
    decomposition_comparison_page(book)
    benchmark_assumptions(book)
    for b,index in zip(BENCHMARKS,(7,8,9)): treatment_page(book,b,index)
    benchmark_comparison_page(book)
    waterfall_page(book); decomposition_page(book); potential_waterfall_page(book)
    return E, dcf


def render_html(data, all_tables=None):
    """Draw the S3 details from the comprehensive report's live case data."""
    book = HTMLBook()
    with matplotlib.rc_context({'svg.fonttype': 'none', 'font.family': 'sans-serif',
                                'font.sans-serif': ['Arial', 'DejaVu Sans']}):
        _draw_report(book, data, all_tables)
    return book.render()


def refresh_contribution_html(s3_detail, data, all_tables):
    """Regenerate Figures 3 and 4 from saved case ledgers in an existing S3 section."""
    CHECKS.clear()
    _load(data, all_tables, include_disposal_case=False)
    book = HTMLBook(first_figure=3)
    with matplotlib.rc_context({'svg.fonttype': 'none', 'font.family': 'sans-serif',
                                'font.sans-serif': ['Arial', 'DejaVu Sans']}):
        dcf, lca, lca_all = contribution_values()
        contribution_page(book, dcf, 'dcf')
        contribution_page(book, lca, 'lca', original_lca=lca_all)
    for number, page in enumerate(book.pages, start=3):
        s3_detail, matches = re.subn(fr'<figure class="card" id="s3-figure-{number}".*?</figure>',
                                     lambda _: page, s3_detail, flags=re.S)
        if matches != 1:
            raise ValueError(f'Expected one saved S3 Figure {number}, found {matches}')
    return s3_detail


def generate(out=None, data=None):
    from matplotlib.backends.backend_pdf import PdfPages

    dedicated=output_dir('avoided_emissions',root=ATT_ROOT/'results').resolve()
    out=dedicated if out is None else Path(out).resolve()
    audit=(ATT_ROOT/'results'/'result_final check').resolve()
    if not any(out.is_relative_to(p) for p in (dedicated, audit)):
        raise ValueError('Updated S3 outputs must stay in ATT/results/avoided_emissions/ or results/result_final check/')
    out.mkdir(parents=True,exist_ok=True)
    # Remove superseded S3-only artifact names after renumbering. Shared HTML
    # sensitivity graphics are retained, together with their numerical data.
    obsolete = (
        'figure_1_calculation_and_eroi_assumptions',
        'figure_2a_discounted_cash_flow_msp_breakdown',
        'figure_2b_carbon_intensity_breakdown',
        'figure_2c_carbon_intensity_with_and_without_decomposition',
        'figure_3_hydrogen_benchmark_assumptions',
        'figure_3a_gray_h2_reference_case', 'figure_3b_blue_h2_reference_case',
        'figure_3c_green_h2_reference_case',
        'figure_3d_gray_h2_allowable_feedstock_burdens',
        'figure_3e_blue_h2_allowable_feedstock_burdens',
        'figure_3f_green_h2_allowable_feedstock_burdens',
        'figure_3g_hydrogen_benchmark_comparison',
        'figure_4_sequential_msp_and_carbon_intensity',
        'potential_additional_analysis_beach_decomposition',
        'figure_4_potential_decomposition_comparison',
    )
    for stem in obsolete:
        for suffix in ('.pdf','.png'):
            (out/(stem+suffix)).unlink(missing_ok=True)
    pdf_path=out/'ATT_S3_Figures.pdf'
    with PdfPages(pdf_path,metadata={'Title':'ATT S3: Industrial Waste Heat Integration','Author':'ATT research model',
            'Subject':'Net GWP100 and separate potential beach decomposition'}) as pdf:
        book=Book(pdf,out)
        E, dcf = _draw_report(book, data)
    results=dict(pdf=str(pdf_path),pages=book.pages,checks=CHECKS,stages=C['stages'],energy=E,
        dcf_display_components=dcf,
        dcf_display_positive_total=math.fsum(max(v,0.) for _,v,_ in dcf),
        dcf_display_negative_total=math.fsum(min(v,0.) for _,v,_ in dcf),
        reporting_basis_factors=dict(hydrogen=DRY/H2,dry_zero_moisture=1.,fresh_wet_87_5_moisture=.125,
                                     modeled_presscake=1.-C['presscake_moisture_fraction']),
        reporting_energy_bases=energy_basis_values(E),
        modeled_presscake_moisture_fraction=C['presscake_moisture_fraction'],
        main_ci=C['main_ci'],potential_ci=C['potential_ci'],credit_assumptions=avoided.assumptions(),
        benchmark_results=[dict(b,cost=sum(v for _,v,_ in treatment_components(b)[0]),
            gwp_without_decomposition=sum(v for _,v,_ in treatment_components(b)[1]),
            gwp_with_decomposition=sum(v for _,v,_ in treatment_components(b,True)[1]),
            feedstock_headroom_without_decomposition=benchmark_headroom(b),
            feedstock_headroom_with_decomposition=benchmark_headroom(b,True),
            environmental_components_without_decomposition=treatment_components(b)[1],
            environmental_components_with_decomposition=treatment_components(b,True)[1]) for b in BENCHMARKS])
    (out/'ATT_S3_Figures_data.json').write_text(json.dumps(results,indent=2,default=float),encoding='utf-8')
    print(f'Saved {pdf_path} ({len(book.pages)} pages, {len(CHECKS)} accounting checks)',flush=True)
    return pdf_path


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--out', type=Path, help='output directory within results/avoided_emissions')
    args = p.parse_args(argv)
    print('Running the model ...', flush=True)
    return generate(out=args.out)


if __name__ == '__main__':
    main()
