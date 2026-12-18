"""Excel audit ledgers built from the current comprehensive-report calculation.

Reporting only. No systems are created and no prices, factors or flows are set.
The caller supplies ``clean(collect())`` and its current ``tables``. Live helper
snapshots add detailed LCA activity/factors and equipment correlation outputs.
"""
import json
import math
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def _case(scenario, enabled):
    return f"{scenario} REO {'On' if enabled else 'Off'}"


def _ref(ws, row, col='C'):
    title = ws if isinstance(ws, str) else ws.title
    return f"'{title}'!{col}{row}"


def _text(value):
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _raw(book, name, records, note=''):
    headers = list(dict.fromkeys(k for r in records for k in r))
    ws = book.table(name, headers or ['No records'],
                    [[_text(r.get(k)) for k in headers] for r in records], note=note)
    # Source notes sometimes begin '= duty ...'. They describe a calculation;
    # they are not valid Excel expressions and must remain literal evidence.
    for row in ws.iter_rows(min_row=5):
        for cell in row:
            if cell.data_type == 'f':
                cell.data_type = 's'
    return ws


class _Audit:
    """Formula, model target and toleranced reconciliation, one quantity per row."""
    def __init__(self, book, name, note):
        self.book = book
        self.ws = book.table(name, ['Case', 'Quantity', 'Excel result', 'Current model result',
            'Excel minus model', 'Absolute tolerance', 'Check', 'Unit',
            'Reproduction level', 'Implemented method / source', 'Qualification'], note=note)
        self.refs = {}

    def add(self, case, name, formula, target, unit, source, tolerance=1e-7,
            level='Independent arithmetic on exposed model inputs', qualification=''):
        row = self.ws.max_row + 1
        # Some builders leave the sheet at the header; all data starts at 5.
        row = max(row, 5)
        values = [case, name, formula, target, f'=C{row}-D{row}', tolerance,
                  f'=IF(ABS(E{row})<=F{row},"PASS","FAIL")', unit,
                  level, source, qualification]
        for col, value in enumerate(values, 1):
            self.ws.cell(row, col, value)
        self.refs[case, name] = _ref(self.ws, row)
        return self.refs[case, name]

    def finish(self):
        self.book.count_checks(self.ws, 'G', first=5, last=self.ws.max_row)


def _inputs(book, data):
    rows, positions = [], {}
    for r in data['ree_tea']['cases']:
        case = _case(r['scenario'], r['ree_enabled'])
        for key, value in r.items():
            if key not in ('scenario', 'ree_enabled'):
                rows.append([case, key, _text(value), 'ree_tea_cases._snapshot; existing model output'])
                positions[case, key] = len(rows) + 4
        f = next(x for x in data['functional'] if x['scenario'] == r['scenario']
                 and x['ree_enabled'] == r['ree_enabled'] and x['basis'] == 'per_kg_h2')
        for key in ('wet_feed_kgph', 'dry_feed_kgph'):
            rows.append([case, key, f[key], 'comprehensive_report.collect / treatment_report'])
            positions[case, key] = len(rows) + 4
    fin = data['ree_tea']['financial_assumptions']
    for key, value in fin.items():
        rows.append(['All cases', key, _text(value), 'data/tea.yaml financial; ATTTEA configuration'])
        positions['All cases', key] = len(rows) + 4
    for key, value in [('start_year', fin['duration'][0]),
                       ('operating_years', fin['duration'][1]-fin['duration'][0])]:
        rows.append(['All cases', key, value, 'data/tea.yaml financial.duration'])
        positions['All cases', key] = len(rows) + 4
    ws = book.table('TEA Case Inputs', ['Case', 'Input / model output', 'Value', 'Source'], rows,
        note='Blue/source values are exported inputs or simulator outputs, not independent reproductions. Financial inputs are shared; six cases retain scenario-specific capital and OPEX.')
    return {(case, key): _ref(ws, row) for (case, key), row in positions.items()}


def _tea(book, data, refs):
    ledger = data['ree_tea']['ledger']
    lr = [[_case(r['scenario'], r['ree_enabled']), r['item'], r['category'],
           r['cost_group'], r['USD_per_yr'], r['basis'],
           'analyses/tea.py _opex_table; ree_tea_cases._group'] for r in ledger]
    lws = book.table('TEA Annual Ledger', ['Case', 'Item', 'Category', 'Cost group',
        'USD/year signed', 'Price / calculation basis', 'Code source'], lr,
        note='Coproduct revenue is negative. Disposal is separated from gross cake revenue. Annual utilities already contain WHR savings. This is the annual screening ledger, not an MSP residual.')
    eq = _raw(book, 'TEA Installed Capital', data['ree_tea']['equipment'],
        'Installed unit costs include owned auxiliaries. Explicit S2/S3 increments are separate rows; their sum must equal FCI. No new scaling correlation is invented.')
    _raw(book, 'TEA Equipment Methods', [dict(ree_enabled=flag, **r)
        for flag, values in data.get('audit_equipment', {}).items() for r in values],
        'BioSTEAM purchase and installation costs are correlation outputs. Missing equipment is explicitly marked by the inventory helper. See unit design/cost methods and package versions in provenance.')
    _raw(book, 'TEA DCF Components', data['ree_tea']['dcf_components'],
        'Exported actual discounted capital, working capital, financing, taxes and startup-profile operating PVs. Excel independently reconstructs operating PV and all contributions below; no fitted capital remainder.')
    audit = _Audit(book, 'TEA Calculation Audit',
        'DCF MSP and annualized screening treatment cost use different methods. SUMIF(S) checks use the complete signed cost ledger. Tolerance 1e-5 USD on accounting sums and 1e-6 USD/kg on DCF roots reflects numerical solver precision, not a new model assumption.')
    last = lws.max_row
    for r in data['ree_tea']['cases']:
        case = _case(r['scenario'], r['ree_enabled'])
        ref = lambda key: refs[case, key]
        sum_group = lambda group: f'SUMIFS(\'TEA Annual Ledger\'!E5:E{last},\'TEA Annual Ledger\'!A5:A{last},"{case}",\'TEA Annual Ledger\'!D5:D{last},"{group}")'
        for group, key in [('materials','materials_usd_per_year'), ('utilities','utilities_usd_per_year'),
                           ('waste','waste_usd_per_year'), ('fixed','fixed_usd_per_year')]:
            audit.add(case, group+' annual cost', '='+sum_group(group), r[key], 'USD/year',
                      'ree_tea_cases._snapshot / tea._opex_table', 1e-5)
        gross = audit.add(case, 'Gross OPEX', '='+ '+'.join(sum_group(g) for g in ('materials','utilities','waste','fixed')),
            r['gross_opex_usd_per_year'], 'USD/year', 'ree_tea_cases._snapshot', 1e-5)
        revenue = audit.add(case, 'Coproduct revenue', '=-'+sum_group('coproduct_revenue'),
            r['coproduct_revenue_usd_per_year'], 'USD/year', 'ree_tea_cases._snapshot', 1e-5)
        audit.add(case, 'Annual contained H2 production', '='+ref('h2_kg_per_hour')+'*'+ref('operating_hours'),
            r['h2_kg_per_year'], 'kg H2/year', 'Actual H2 component; gas impurities earn no H2 revenue', 1e-5)
        crf = audit.add(case, 'Screening capital recovery factor',
            f'=IF({refs["All cases","IRR"]}=0,1/{refs["All cases","operating_years"]},{refs["All cases","IRR"]}/(1-(1+{refs["All cases","IRR"]})^(-{refs["All cases","operating_years"]})))',
            r['capital_recovery_factor'], '1/year', 'ree_tea_cases._snapshot; screening only')
        cap = audit.add(case, 'Annualized screening capital', '='+ref('FCI_usd')+'*'+crf,
            r['screening_capital_usd_per_year'], 'USD/year', 'FCI times CRF, not a DCF cost', 1e-5)
        net = audit.add(case, 'Annual net treatment cost', f'={gross}-{revenue}+{cap}',
            r['net_treatment_cost_usd_per_year'], 'USD/year', 'Gross OPEX - coproduct revenue + screening capital', 1e-5)
        audit.add(case, 'Net OPEX', f'={gross}-{revenue}', r['net_opex_usd_per_year'],
            'USD/year', 'Raw BioSTEAM AOC differs because negative-price wastes enter sales', 1e-5)
        for basis, flow in [('wet','wet_feed_kgph'), ('dry','dry_feed_kgph')]:
            audit.add(case, f'Net treatment cost per tonne {basis}',
                f'={net}/({ref(flow)}*{ref("operating_hours")}/1000)',
                r['net_treatment_cost_usd_per_year']/(float(next(x for x in data['functional']
                    if x['scenario']==r['scenario'] and x['ree_enabled']==r['ree_enabled']
                    and x['basis']=='per_kg_h2')[flow])*r['operating_hours']/1000),
                'USD/t '+basis, 'functional_unit.normalize_case', 1e-7)
        ei = [i+5 for i,v in enumerate(data['ree_tea']['equipment']) if v['scenario']==r['scenario'] and v['ree_enabled']==r['ree_enabled']]
        ecols = {eq.cell(4,c).value:c for c in range(1,eq.max_column+1)}
        from openpyxl.utils import get_column_letter
        ecol = get_column_letter(ecols['installed_cost_usd'])
        audit.add(case, 'Installed equipment and adjustments = FCI',
            '='+'+'.join(_ref(eq,i,ecol) for i in ei), r['FCI_usd'], 'USD', 'Unit installed costs + explicit scenario capital adjustments',1e-5)
        audit.add(case, 'Independent DCF root agrees with MSP', '='+ref('independent_msp_usd_per_kg_H2'),
            r['dcf_msp_usd_per_kg_H2'], 'USD/kg H2', 'ree_tea_cases._root: independent bracketed root of actual yearly NPV',1e-6,
            'Independent Python root; Excel traces the complete fixed-price DCF',
            'Excel Goal Seek may vary H2 selling price in a rebuilt DCF; price feedback into taxes requires recalculation, not a linear annuity shortcut.')
    audit.finish()
    _tea_consumption(book, data, refs)
    return _dcf(book, data, refs)


def _tea_consumption(book, data, refs):
    """Annual quantities times the exact implemented price basis, not cost/flow."""
    cfg=yaml.safe_load((ROOT/'data'/'tea.yaml').read_text(encoding='utf-8'))
    prices={key:float(value['value']) for key,value in cfg['prices'].items() if isinstance(value,dict)}
    from biorefineries.ATT.analyses.scenarios import tea_config
    prices.update(tea_config().get('price_overrides') or {})
    records=[]
    for case in data['ree_tea']['cases']:
        name=_case(case['scenario'],case['ree_enabled'])
        base=data['details'][str(case['ree_enabled'])]['base']
        external=base['external']
        quantity=lambda ids,component='TOTAL': sum(float(x['kg_per_h']) for x in external if x['stream'] in ids and x['component']==component)
        ledger=[r for r in data['ree_tea']['ledger'] if _case(r['scenario'],r['ree_enabled'])==name]
        items=[('NaOH makeup',quantity(['fresh_naoh_solid'],'NaOH'),prices['NaOH'],'kg effective NaOH'),
            ('Ca(OH)2',quantity(['lime','scrubber_lime'],'CaOH2'),prices['CaOH2'],'kg contained Ca(OH)2; waste-lime baseline price override'),
            ('Process water',quantity(['dissolution_water']),prices['process_water'],'kg water'),
            ('Process water (F1 washing)',quantity(['f1_wash_water']),prices['process_water'],'kg water'),
            ('Process water (F2 washing)',quantity(['f2_wash_water']),prices['process_water'],'kg water'),
            ('Sargassum feedstock',quantity(['att_sargassum_feed']),prices['sargassum'],'kg actual wet presscake')]
        if case['ree_enabled']:
            items.extend([('HCl (31 %)',quantity(['fresh_hcl']),prices['HCl_31'],'kg purchased HCl solution; tea._apply_prices uses total stream'),
                ('Oxalic acid',quantity(['fresh_oxalic_acid']),prices['oxalic_acid'],'kg purchased acid stream'),
                ('Process water (REE leach)',quantity(['leach_water']),prices['process_water'],'kg water'),
                ('NaOH (REE leach)',quantity(['leachate_naoh'],'NaOH'),prices['NaOH'],'kg effective NaOH'),
                ('REE product sales',base['products']['reo_component_kgph'],-prices['REO'],'kg contained REO, never total product')])
        for cake in base['caco3_cakes']:
            items.extend([('CaCO3 sales: '+cake['stream'],cake['sold_caco3_kgph'],-float(cfg['caco3_sales']['price_usd_per_metric_ton'])/1000,'kg saleable contained CaCO3'),
                ('CaCO3 cake disposal (non-sold mass): '+cake['stream'],cake['disposed_kgph'],-prices['disposal_solid'],'kg disposed non-sold wet remainder')])
        for row in ledger:
            if row['item'].startswith('Disposal: '):
                stream=row['item'].partition(': ')[2]
                rate=(prices['att_char'] if stream=='att_char' else prices['disposal_wastewater'] if stream in cfg['prices']['wastewater_streams'] else prices['disposal_solid'])
                items.append((row['item'],quantity([stream]),-rate,'kg wet waste stream; negative stream price becomes positive cost'))
        for item,amount,price,basis in items:
            matched=[r for r in ledger if r['item']==item]
            if not matched: continue
            row=len(records)+5
            records.append([name,item,amount,price,'='+refs[name,'operating_hours'],
                f'=C{row}*E{row}',f'=F{row}*D{row}',sum(r['USD_per_yr'] for r in matched),f'=G{row}-H{row}',
                f'=IF(ABS(I{row})<=0.00001,"PASS","FAIL")',basis,
                'Actual boundary inventory / caco3_sales_accounting; data/tea.yaml prices; scenarios.tea_config overrides; tea._apply_prices and _opex_table'])
    ws=book.table('TEA Consumption Audit',['Case','Annual ledger item','Quantity per hour','Signed USD/unit','Hours/year','Excel annual quantity','Excel annual USD','Model annual USD','Difference USD','Check','Quantity / price basis','Sources'],records,
        note='Annual consumption/revenue is independently rebuilt from actual boundary quantities and implemented configured prices. Revenue prices are negative here. Free wet waste lime uses its contained Ca(OH)2 and baseline price override. HCl pricing intentionally follows total purchased stream, as implemented; LCA uses its separate 31%-solution factor basis. Utility-agent cost correlations remain library-derived and are supplied in the annual ledger, not reverse-engineered as cost/quantity.')
    book.count_checks(ws,'J',first=5,last=ws.max_row)


def _dcf(book, data, refs):
    records = data['ree_tea']['cashflows']
    keys = [k for k in records[0] if k not in ('scenario','ree_enabled','year')]
    headers = ['Case','Year'] + keys + ['Excel discount factor', 'Excel taxable cashflow MM$',
        'Excel taxable incl loss carry MM$', 'Excel tax MM$', 'Excel net earnings MM$',
        'Excel nontaxable cashflow MM$', 'Excel cashflow MM$', 'Excel NPV USD',
        'Cashflow difference MM$', 'Cashflow check', 'Tax check', 'Discount check',
        'VOC startup profile', 'FOC startup profile', 'Sales startup profile']
    ws = book.table('DCF Yearly Audit', headers, note=
        'Model columns are actual TEA.get_cashflow_table values, MM$ except discount factor. Formula columns implement installed BioSTEAM _tea.py get_cashflow_table, including its full loan-payment deduction before taxes. Taxable losses carry forward. Depreciation and replacement schedules remain exported library outputs. Excel reconstructs cashflows and NPV at the solved model price; it does not replace the nonlinear MSP solver.')
    from openpyxl.utils import get_column_letter as letter
    col = {name:letter(i+1) for i,name in enumerate(headers)}
    by_case = {}
    for record in records:
        case = _case(record['scenario'], record['ree_enabled'])
        row = max(ws.max_row+1,5)
        for i,value in enumerate([case,record['year']]+[record[k] for k in keys],1): ws.cell(row,i,_text(value))
        c = lambda name: f'{col[name]}{row}'
        setf = lambda name, formula: setattr(ws[c(name)], 'value', formula)
        start = refs['All cases','start_year']; irr = refs['All cases','IRR']
        tax = refs['All cases','income_tax']; sm = refs['All cases','startup_months']
        financed = bool(data['ree_tea']['financial_assumptions']['finance_interest'])
        accumulated = next(r['finance_accumulate_interest_during_construction'] for r in data['ree_tea']['cases']
                           if _case(r['scenario'],r['ree_enabled'])==case)
        setf('Excel discount factor', f'=(1+{irr})^(-({c("Year")}-{start}+1))')
        taxable = f'{c("Sales [MM$]")}-{c("Annual operating cost (excluding depreciation) [MM$]")}-{c("Depreciation [MM$]")}'
        if financed: taxable += '-'+c('Loan payment [MM$]')
        setf('Excel taxable cashflow MM$', '='+taxable)
        previous = by_case.get(case, [])
        carry = f'+MIN(0,{col["Excel taxable incl loss carry MM$"]}{previous[-1]})' if previous else ''
        # Preserve negative carry in a separate recurrence: Excel taxed-earnings
        # column stores pre-clamp running taxable amount, tax uses MAX(.,0).
        setf('Excel taxable incl loss carry MM$', '='+c('Excel taxable cashflow MM$')+carry)
        setf('Excel tax MM$', f'=MAX(0,{c("Excel taxable incl loss carry MM$")})*{tax}')
        setf('Excel net earnings MM$', f'={c("Excel taxable cashflow MM$")}+{c("Incentives [MM$]")}-{c("Excel tax MM$")}')
        nontax = f'{c("Depreciation [MM$]")}-{c("Fixed capital investment [MM$]")}-{c("Working capital [MM$]")}'
        if financed: nontax += '+'+c('Loan [MM$]')
        if financed and not accumulated:
            nontax += f'-IF({c("Year")}<{start},{c("Loan interest payment [MM$]")},0)'
        setf('Excel nontaxable cashflow MM$', '='+nontax)
        setf('Excel cashflow MM$', f'={c("Excel net earnings MM$")}+{c("Excel nontaxable cashflow MM$")}')
        setf('Excel NPV USD', f'={c("Excel cashflow MM$")}*{c("Excel discount factor")}*1000000')
        setf('Cashflow difference MM$', f'={c("Excel cashflow MM$")}-{c("Cash flow [MM$]")}')
        setf('Cashflow check', f'=IF(ABS({c("Cashflow difference MM$")})<=0.000000001,"PASS","FAIL")')
        setf('Tax check', f'=IF(ABS({c("Excel tax MM$")}-{c("Tax [MM$]")})<=0.000000001,"PASS","FAIL")')
        setf('Discount check', f'=IF(ABS({c("Excel discount factor")}-{c("Discount factor")})<=0.0000000001,"PASS","FAIL")')
        for profile,key in [('VOC','startup_VOCfrac'),('FOC','startup_FOCfrac'),('Sales','startup_salesfrac')]:
            # Same finite startup duration as _dcf_components, generalized to >12 months.
            elapsed=f'({c("Year")}-{start})'; years=f'({sm}/12)'
            setf(profile+' startup profile', f'=IF({elapsed}<0,0,IF({elapsed}<INT({years}),{refs["All cases",key]},IF({elapsed}=INT({years}),MOD({years},1)*{refs["All cases",key]}+1-MOD({years},1),1)))')
        by_case.setdefault(case,[]).append(row)
    for key in ('Cashflow check','Tax check','Discount check'): book.count_checks(ws,col[key],first=5,last=ws.max_row)
    dcf = _Audit(book,'DCF MSP Audit',
        'Operating PV is independently annual ledger amount times an Excel-rebuilt startup/discount factor. Non-operating PV comes from actual cashflow columns. Their sum divided by discounted contained H2 reproduces solved MSP to 1e-6 USD/kg. Full NPV at that price must be within USD 1.')
    component_rows=[]
    for r in data['ree_tea']['cases']:
        case=_case(r['scenario'],r['ree_enabled']); rr=by_case[case]
        prod=lambda a,b: f'SUMPRODUCT(\'{ws.title}\'!{col[a]}{rr[0]}:{col[a]}{rr[-1]},\'{ws.title}\'!{col[b]}{rr[0]}:{col[b]}{rr[-1]})'
        factors={p:dcf.add(case,p+' discounted startup factor','='+prod(p+' startup profile','Excel discount factor'),
                    r[p.lower()+'_discount_factor'] if p=='Sales' else r[p+'_discount_factor'],
                    'discounted years','ree_tea_cases._dcf_components',1e-10) for p in ('VOC','FOC','Sales')}
        discounted_h2=dcf.add(case,'Discounted H2',f'={refs[case,"h2_kg_per_year"]}*{factors["Sales"]}',r['discounted_h2_kg'],
                             'kg H2 discounted','Annual contained H2 times sales startup profile',1e-5)
        pv=lambda key:'='+prod(key,'Excel discount factor')+'*1000000'
        comps=[x for x in data['ree_tea']['dcf_components'] if _case(x['scenario'],x['ree_enabled'])==case]
        for v in comps:
            profile=next((p for p in ('VOC','FOC','sales') if v['basis'].startswith(p+' startup')),None)
            if profile:
                matched=[i+5 for i,x in enumerate(data['ree_tea']['ledger']) if _case(x['scenario'],x['ree_enabled'])==case and x['item']==v['component']]
                # Duplicate labels (e.g. water) each have distinct underlying DCF
                # rows; use one-to-one occurrence, not a label-wide SUMIF.
                occurrence=sum(1 for x in component_rows if x[0]==case and x[1]==v['component'])
                chosen=matched[min(occurrence,len(matched)-1)]
                formula=f'={_ref("TEA Annual Ledger",chosen,"E")}*{factors[profile.upper() if profile!="sales" else "Sales"]}'
            else:
                key={'Fixed capital including modeled replacements':'Fixed capital investment [MM$]',
                     'Working capital, net of terminal recovery':'Working capital [MM$]',
                     'Loan proceeds':'Loan [MM$]','Debt service and construction interest':'Loan payment [MM$]',
                     'Income taxes':'Tax [MM$]','Incentives':'Incentives [MM$]'}[v['component']]
                formula=pv(key)
                if v['component'] in ('Loan proceeds','Incentives'): formula='=-('+formula[1:]+')'
                if v['component']=='Debt service and construction interest' and not r['finance_accumulate_interest_during_construction']:
                    construction=[i for i in rr if ws.cell(i,2).value<data['ree_tea']['financial_assumptions']['duration'][0]]
                    formula=pv(key)+'+'+'+'.join(f'{_ref(ws,i,col["Loan interest payment [MM$]"])}*{_ref(ws,i,col["Excel discount factor"])}*1000000' for i in construction)
            row=len(component_rows)+5
            component_rows.append([case,v['component'],v['group'],formula,v['present_value_usd'],
                f'=D{row}-E{row}',f'=D{row}/{discounted_h2}',v['usd_per_kg_H2'],
                f'=IF(AND(ABS(F{row})<=0.00001,ABS(G{row}-H{row})<=0.000001),"PASS","FAIL")',v['basis']])
        dcf.add(case,'Full yearly NPV residual',f'=SUM(\'{ws.title}\'!{col["Excel NPV USD"]}{rr[0]}:{col["Excel NPV USD"]}{rr[-1]})',0.,'USD',
                'Full taxes/financing cashflow, not annualized treatment cost',1.)
        dcf.add(case,'Excel reconstructed MSP',f'=SUMIF(\'DCF Component Audit\'!A5:A{len(data["ree_tea"]["dcf_components"])+4},"{case}",\'DCF Component Audit\'!G5:G{len(data["ree_tea"]["dcf_components"])+4})',
                r['dcf_msp_usd_per_kg_H2'],'USD/kg H2','Actual discounted cost, financing and tax components / discounted H2',1e-6)
    cws=book.table('DCF Component Audit',['Case','Component','Group','Excel PV USD','Model PV USD','Difference USD','Excel USD/kg H2','Model USD/kg H2','Check','Method'],component_rows)
    book.count_checks(cws,'I',first=5,last=cws.max_row)
    dcf.finish()


def _energy(book, data, refs):
    cfg=yaml.safe_load((ROOT/'data'/'att.yaml').read_text(encoding='utf-8'))['att']
    burner=float(cfg['energy_sources']['natural_gas']['burner_efficiency'])
    boiler=float(cfg['inventory']['lca']['steam_boiler_efficiency'])
    from biorefineries.ATT.analyses.headline_results import H2_LHV_MJ_PER_KG
    source=[]
    def source_ref(case,name,value,unit,method):
        source.append([case,name,value,unit,method])
        return f"'Energy Inputs'!C{len(source)+4}"
    common={k:source_ref('All cases',k,v,u,s) for k,v,u,s in (
        ('Boiler efficiency',boiler,'useful utility heat/fuel LHV','data/att.yaml inventory.lca.steam_boiler_efficiency'),
        ('Burner efficiency',burner,'delivered utility heat/fuel LHV','data/att.yaml energy_sources.natural_gas.burner_efficiency'),
        ('H2 LHV',H2_LHV_MJ_PER_KG,'MJ/kg H2','headline_results.H2_LHV_MJ_PER_KG; operational EROI convention'),
        ('Electric conversion',3.6,'MJ/kWh','Exact unit conversion'))}
    audits=_Audit(book,'Energy Calculation Audit',
        'Utilities originate from the simulated post-HXN inventory. Rebuilding heat exchange from stream enthalpies is simulator-dependent; those unit duty traces are separately supplied. External energy counts fuel LHV and delivered electricity once, with recovered WHR heat burden-free and auxiliary power included. S1/S3 REO On EROI is the published convention; other cases use the same explicit derived convention and are not independently published model outputs.')
    unit_rows=[]
    energy_refs={}
    for r in data['ree_tea']['cases']:
        scenario=r['scenario']; enabled=r['ree_enabled']; case=_case(scenario,enabled)
        det=data['details'][str(enabled)]; base=det['base']; utilities={x['item']:x['per_kg_dry'] for x in base['utilities']}
        urefs={key:source_ref(case,key,v,next(x['unit'] for x in base['utilities'] if x['item']==key),
                'inventory.get_att_purchased_utilities; post-HXN simulated utility') for key,v in utilities.items()}
        dry=refs[case,'dry_feed_kgph']; wet=refs[case,'wet_feed_kgph']; h2=refs[case,'h2_kg_per_hour']; hours=refs[case,'operating_hours']
        for u in base['unit_energy']:
            unit_rows.append(dict(case=case,**u,method='inventory.get_att_unit_energy; simulator enthalpy/heat-utility trace',
                qualification='Unit rows include gross duties and HXN transfers; do not sum with purchased utilities as separate demand.'))
        if scenario=='S1': steam_kW=gas_kW=aux_kW=0.
        elif scenario=='S2':
            w=det['marine_whr']; steam_kW=sum(a['assigned_kW'] for a in w['assignments'] if 'steam' in a['sink_utility'])
            gas_kW=sum(a['assigned_kW'] for a in w['assignments'] if 'natural_gas' in a['sink_utility']); aux_kW=w['pump_kW']
        else:
            w=det['industrial']; steam_kW=w['used_average_kW']; gas_kW=0.; aux_kW=w['auxiliary_average_kW']
        st=source_ref(case,'WHR steam delivered',steam_kW,'kW utility heat','Marine assigned steam / industrial used_average_kW; no separate primary-energy burden')
        ga=source_ref(case,'WHR fired utility displaced',gas_kW,'kW utility heat','Marine assignment to natural-gas sink')
        au=source_ref(case,'WHR auxiliary electricity',aux_kW,'kW','Marine pump / industrial auxiliary_average_kW')
        avoided=audits.add(case,'Avoided boiler fuel',f'={st}*{common["Electric conversion"]}/{dry}/{common["Boiler efficiency"]}',
            steam_kW*3.6/float(next(x['dry_feed_kgph'] for x in data['functional'] if x['scenario']==scenario and x['ree_enabled']==enabled))/boiler,
            'MJ/kg dry','marine_lca.whr_gwp_change / headline_results.s3_energy_and_eroi',1e-8)
        fuel=audits.add(case,'Remaining burner fuel',f'={urefs["Direct-fired natural gas: fuel input (LHV)"]}-{ga}*3.6/{dry}/{common["Burner efficiency"]}',
            utilities['Direct-fired natural gas: fuel input (LHV)']-gas_kW*3.6/float(next(x['dry_feed_kgph'] for x in data['functional'] if x['scenario']==scenario and x['ree_enabled']==enabled))/burner,
            'MJ/kg dry','Delivered fired duty / burner efficiency, minus corresponding WHR-displaced fuel',1e-8)
        electric=audits.add(case,'Delivered electricity incl WHR auxiliaries',f'={urefs["Electricity: total"]}*3.6+{au}*3.6/{dry}',
            utilities['Electricity: total']*3.6+aux_kW*3.6/float(next(x['dry_feed_kgph'] for x in data['functional'] if x['scenario']==scenario and x['ree_enabled']==enabled)),
            'MJ/kg dry','Purchased process/cooling electricity plus scenario auxiliary electricity',1e-8)
        val=utilities['Direct-fired natural gas: fuel input (LHV)']+utilities['LP steam: boiler natural gas (LHV)']+utilities['Electricity: total']*3.6-(steam_kW/boiler+gas_kW/burner-aux_kW)*3.6/float(next(x['dry_feed_kgph'] for x in data['functional'] if x['scenario']==scenario and x['ree_enabled']==enabled))
        model_energy=data.get('s3_report_energy',{})
        target=model_energy.get('external_'+scenario+'_MJ_per_kg_dry',val) if enabled and scenario in ('S1','S3') else val
        total=audits.add(case,'External fuel plus delivered electricity',f'={fuel}+{urefs["LP steam: boiler natural gas (LHV)"]}-{avoided}+{electric}',target,
            'MJ/kg dry','headline_results.s3_energy_and_eroi; S2 same operational external-energy accounting',1e-8,
            qualification='Published S1/S3 REO On energy targets where available; other case target independently sums supplied utility inputs.')
        energy_refs[case]=total
        audits.add(case,'External energy per kg H2',f'={total}*{dry}/{h2}',target*float(next(x['dry_feed_kgph'] for x in data['functional'] if x['scenario']==scenario and x['ree_enabled']==enabled))/r['h2_kg_per_hour'],
            'MJ/kg contained H2','Exact denominator conversion',1e-7)
        audits.add(case,'External energy per kg wet presscake',f'={total}*{dry}/{wet}',target*float(next(x['dry_feed_kgph']/x['wet_feed_kgph'] for x in data['functional'] if x['scenario']==scenario and x['ree_enabled']==enabled)),
            'MJ/kg actual wet presscake','Exact dry/wet mass ratio; actual moisture, not fresh-mass reference',1e-8)
        eroi_target=model_energy.get('EROI_'+scenario,H2_LHV_MJ_PER_KG*r['h2_kg_per_hour']/float(next(x['dry_feed_kgph'] for x in data['functional'] if x['scenario']==scenario and x['ree_enabled']==enabled))/target) if enabled and scenario in ('S1','S3') else H2_LHV_MJ_PER_KG*r['h2_kg_per_hour']/float(next(x['dry_feed_kgph'] for x in data['functional'] if x['scenario']==scenario and x['ree_enabled']==enabled))/target
        audits.add(case,'Operational external-energy EROI',f'={common["H2 LHV"]}*{h2}/{dry}/{total}',eroi_target,
            'MJ H2 LHV/MJ external','headline_results.s3_energy_and_eroi',1e-9,
            qualification='Excludes embodied chemical, capital and feedstock energy. S2 and REO Off values are derived extensions, not previously reported EROI pins.')
        audits.add(case,'Annual external energy',f'={total}*{dry}*{hours}',target*float(next(x['dry_feed_kgph'] for x in data['functional'] if x['scenario']==scenario and x['ree_enabled']==enabled))*r['operating_hours'],
            'MJ/year','Specific external energy times actual dry processing rate and operating hours',1e-3)
        audits.add(case,'Burner delivered heat/fuel efficiency',f'={urefs["Direct-fired natural gas: delivered utility heat"]}/{common["Burner efficiency"]}',
            utilities['Direct-fired natural gas: fuel input (LHV)'],'MJ/kg dry','Fuel basis; use utility duty, not another addition of reactor heat loss',1e-9)
        audits.add(case,'Boiler delivered heat/fuel efficiency',f'={urefs["LP steam: utility heat incl. 5 % loss"]}/{common["Boiler efficiency"]}',
            utilities['LP steam: boiler natural gas (LHV)'],'MJ/kg dry','Fuel basis; steam purchase costs already include generation',1e-9)
    book.table('Energy Inputs',['Case','Quantity','Value','Unit','Source / method'],source)
    _raw(book,'Energy Unit Traces',unit_rows,'Unit heat and power ledger at common physical flows. S2/S3 WHR does not re-simulate physical units; only the allocation/purchased-utility ledger changes.')
    _raw(book,'WHR Source Allocations',data['tables']['energy_balance'],'Source/sink/assignment records retain temperatures, approach feasibility and actual allocations. Mixed row types are identified explicitly.')
    audits.finish()
    return energy_refs


def _lca(book,data,refs):
    cfg=yaml.safe_load((ROOT/'data'/'lca.yaml').read_text(encoding='utf-8'))['lca']
    factors=cfg['emission_factors']
    _raw(book,'LCA Factor Sources',[dict(parameter=k,**v) for k,v in factors.items()],
        'Configured factors and documented sources, boundaries, geography/year where available. Sources named in YAML are not independent validation. Actual baseline overrides (e.g. waste lime cut-off) appear in LCA Activity Audit. Collection and transport are outside the current model boundary, not assigned a new factor.')
    inputs=[]
    def inp(case,name,value,unit,source):
        inputs.append([case,name,value,unit,source]); return f"'LCA Credit Inputs'!C{len(inputs)+4}"
    common={key:inp('All cases',key,v['value'],v.get('unit',''),v.get('source','')) for key,v in factors.items()}
    invrows=[]; inventory_refs={}
    if not data.get('audit_lca_inventory'):
        raise ValueError('Workbook needs audit_lca_inventory from get_att_gwp_contributions on baseline-configured frozen systems.')
    for flag,values in data['audit_lca_inventory'].items():
        enabled=str(flag).lower()=='true'
        case=_case('S1',enabled); dry=refs[case,'dry_feed_kgph']; h2=refs[case,'h2_kg_per_hour']
        inventory_refs[enabled]=[]
        for v in values:
            if v['item'].startswith('TOTAL'): continue
            row=len(invrows)+5
            invrows.append([enabled,v['item'],v['stage'],v['activity_per_kg_dry'],v['activity_unit']+'/kg dry',v['EF'],v['EF_unit'],
                f'=D{row}*F{row}',v['GWP_kgCO2e_per_kg_dry'],f'=H{row}*{dry}/{h2}',v['GWP_kgCO2e_per_kg_H2'],
                f'=IF(AND(ABS(H{row}-I{row})<=0.00000001,ABS(J{row}-K{row})<=0.0000001),"PASS","FAIL")',
                v.get('source') or 'lca.get_att_gwp_contributions; System process-impact item',
                'A8 activity / A5 or A6 factor; see Master register for source authority',
                'Stored carbon has signed activity/factor; no storage is added again in final reporting credits.'])
            inventory_refs[enabled].append(row)
    ws=book.table('LCA Activity Audit',['REO recovery enabled','Inventory item','Stage','Activity/kg dry','Activity unit','Actual applied factor','Factor unit',
        'Excel kg CO2e/kg dry','Model kg CO2e/kg dry','Excel kg CO2e/kg H2','Model kg CO2e/kg H2','Check','Source','Evidence status','Boundary'],invrows,
        note='Recomputed activity times actual applied factor. This is the underlying process LCA, including storage and baseline chemical/waste burdens, before reporting-only GCC/REO and beach credits. The inventory snapshot is taken with the same scenario overrides as the report.')
    book.count_checks(ws,'L',first=5,last=ws.max_row)
    audit=_Audit(book,'LCA Calculation Audit',
        'All credits are positive reductions except the existing signed storage component. Original process LCA = gross + signed storage + WHR adjustment. Net = process - GCC - potential REO. The additional hypothetical beach scenario subtracts atmospheric methane impact once. No biogenic CO2 formation credit is assigned.')
    for r in data['ree_tea']['cases']:
        scenario=r['scenario']; enabled=r['ree_enabled']; case=_case(scenario,enabled)
        basecase=_case('S1',enabled); det=data['details'][str(enabled)]; base=det['base']
        h2=refs[case,'h2_kg_per_hour']; dry=refs[case,'dry_feed_kgph']; wet=refs[case,'wet_feed_kgph']
        rr=inventory_refs[enabled]
        process_s1='+' .join(_ref(ws,i,'J') for i in rr)
        process_target=base['summary']['GWP_kgCO2e_per_kg_H2']
        baseline=audit.add(case,'Underlying S1 process LCA', '='+process_s1,process_target,
            'kg CO2e/kg H2','Sum independently recalculated actual inventory activity times applied factors',1e-7)
        storage=inp(case,'Signed existing storage',sum(base['storage_credits'].values()),'kg CO2e/kg H2','lca.get_att_stored_carbon_credit; eligible carbonate/char feed carbon only')
        # Preserve distinct fossil-combustion and upstream natural-gas effects.
        if scenario=='S1': steam_kW=gas_kW=aux=heat_burden=0.; delta=0.
        elif scenario=='S2':
            w=det['marine_whr']; steam_kW=sum(a['assigned_kW'] for a in w['assignments'] if 'steam' in a['sink_utility'])
            gas_kW=sum(a['assigned_kW'] for a in w['assignments'] if 'natural_gas' in a['sink_utility']); aux=w['pump_kW'];heat_burden=0.
            delta=det['marine_lca']['delta_kgCO2e_per_kg_H2']
        else:
            w=det['industrial'];steam_kW=w['used_average_kW'];gas_kW=0.;aux=w['auxiliary_average_kW'];heat_burden=w['heat_burden_kg_per_hour']
            delta=(-w['avoided_emissions_kg_per_hour']+w['auxiliary_emissions_kg_per_hour']+heat_burden)/r['h2_kg_per_hour']
        lcacfg=cfg['natural_gas']; actual_dry=float(next(x['dry_feed_kgph'] for x in data['functional'] if x['scenario']==scenario and x['ree_enabled']==enabled))
        fuel=(steam_kW/lcacfg['boiler_efficiency']+gas_kW/lcacfg['burner_efficiency'])*3.6
        fuelref=inp(case,'WHR avoided fuel',fuel,'MJ fuel LHV/h','Assigned steam*3.6/boiler efficiency + fired heat*3.6/burner efficiency; WHR allocations separately supplied')
        auxref=inp(case,'WHR auxiliary power',aux,'kW','Marine pumps / industrial auxiliary power')
        burdenref=inp(case,'WHR host heat burden',heat_burden,'kg CO2e/h','Existing configured host heat burden; baseline cut-off is zero')
        direct=audit.add(case,'WHR combustion adjustment',f'=-{fuelref}*{common["natural_gas_combustion"]}/{h2}',
            -fuel*factors['natural_gas_combustion']['value']/r['h2_kg_per_hour'],'kg CO2e/kg H2','marine_lca and s3_industrial apply combustion and upstream factors to displaced fuel',1e-9)
        upstream=audit.add(case,'WHR upstream natural-gas adjustment',f'=-{fuelref}*{common["natural_gas_upstream"]}/{h2}',
            -fuel*factors['natural_gas_upstream']['value']/r['h2_kg_per_hour'],'kg CO2e/kg H2','Upstream fuel savings are included once; not a change of the gas factor',1e-9)
        whr=audit.add(case,'WHR net adjustment',f'={direct}+{upstream}+{auxref}*{common["electricity"]}/{h2}+{burdenref}/{h2}',delta,
            'kg CO2e/kg H2','Existing fossil fuel displacement + auxiliary electricity + configured host burden',1e-7)
        potential=next(x for x in data['avoided_emissions']['rows'] if x['scenario']==scenario and x['ree_enabled']==enabled
                       and x['basis']=='per_kg_h2' and x['credit_case']=='potential' and x['reference_case'])
        original=audit.add(case,'Underlying scenario process LCA',f'={baseline}+{whr}',potential['original_CI'],
            'kg CO2e/kg H2','Original system LCA with applicable scenario WHR; storage is already inside',1e-7)
        gross=audit.add(case,'Gross process emissions after WHR',f'={original}-{storage}',potential['original_CI']-sum(base['storage_credits'].values()),
            'kg CO2e/kg H2','Remove signed existing storage from process net to expose gross emissions',1e-7)
        products=base['products']; gcccfg=cfg['avoided_emissions']['avoided_gcc_production_emissions']
        gccmass=inp(case,'Pure CaCO3 in boundary sale products',products['caco3_component_kgph'],'kg CaCO3/h','Actual component mass in caco3_cake plus scrubber_cake; existing credit basis')
        gccfactor=inp(case,'GCC avoided-production factor',gcccfg['emission_factor'],'kg CO2e/kg CaCO3',gcccfg['source'])
        gcc=audit.add(case,'Avoided conventional GCC production',f'={gccmass}*{gccfactor}/{h2}' if potential['include_gcc'] else '=0',potential['avoided_gcc_production_emissions'],
            'kg CO2e/kg H2','avoided_emissions.gcc_production_emissions; pure CaCO3 only, separate from storage',1e-9)
        reomass=inp(case,'Contained REO in boundary product',products['reo_component_kgph'],'kg REO/h','Actual REO component; never total mineral/salt product')
        reofactor=inp(case,'Potential REO production emission factor',potential['reo_emission_factor'],'kg CO₂e/kg contained REO','Wan et al 2022 regional mixed-REO proxy; not commercial equivalence')
        substitution=inp(case,'REO substitution fraction',potential['reo_substitution_fraction'],'fraction','Configured hypothetical substitution; upgrading burdens excluded')
        reo=audit.add(case,'Potential avoided conventional mixed REO production emissions',f'={reomass}*{reofactor}*{substitution}/{h2}' if potential['include_reo'] else '=0',potential['avoided_reo_production_emissions'],
            'kg CO2e/kg H2','avoided_emissions.calculate_avoided_emissions',1e-9,
            qualification='The credit is zero with REO Recovery Off; contained oxide proxy only; no upgrading, element-specific product specification or demonstrated substitution.')
        from chemicals.elements import molecular_weight
        mw=molecular_weight({'C':1,'H':4})
        params={key:inp(case,key,potential[key],'See parameter name','Actual organic component CHONS; avoided_emissions.decomposition_emissions') for key in
            ('formula_unit_kmol','formula_H_per_C','formula_O_per_C','formula_N_per_C','formula_S_per_C',
             'anaerobic_fraction','anaerobic_biodegradability','methane_realization','ch4_gwp100')}
        mwref=inp(case,'CH4 molecular weight',mw,'kg/kmol','chemicals.elements molecular_weight; same chemical basis as CH4')
        ch4=audit.add(case,'Atmospheric methane from hypothetical beach fate',
            f'={params["formula_unit_kmol"]}*{params["anaerobic_fraction"]}*{params["anaerobic_biodegradability"]}*(0.5+{params["formula_H_per_C"]}/8-{params["formula_O_per_C"]}/4-3*{params["formula_N_per_C"]}/8-{params["formula_S_per_C"]}/4)*{mwref}*{params["methane_realization"]}',
            potential['atmospheric_ch4_kg'],'kg CH4/kg H2','Boyle stoichiometry on carbon-normalized organics; anaerobic share, BI and realization each applied once',1e-9)
        beach=audit.add(case,'Potential avoided beach decomposition',f'={ch4}*{params["ch4_gwp100"]}',potential['avoided_sargassum_decomposition_emissions'],
            'kg CO2e/kg H2','Atmospheric CH4 times GWP100; no credit for biogenic CO2',1e-8,
            qualification='Hypothetical counterfactual, not measured process reduction. Aerobic mineralization affects physical CO2 formation, not methane climate credit.')
        net=audit.add(case,'Net GWP100 excluding beach avoidance',f'={original}-{gcc}-{reo}',potential['main_CI'],'kg CO2e/kg H2','Each separate reporting credit subtracted once',1e-7)
        expanded=audit.add(case,'Net GWP100 including potential beach avoidance',f'={net}-{beach}',potential['expanded_CI'],'kg CO2e/kg H2','Additional beach scenario only',1e-7)
        for name,formula,target in [('Net excluding beach',net,potential['main_CI']),('Net including beach',expanded,potential['expanded_CI'])]:
            for basis,den in [('wet',wet),('dry',dry)]:
                flow=float(next(x['wet_feed_kgph' if basis=='wet' else 'dry_feed_kgph'] for x in data['functional'] if x['scenario']==scenario and x['ree_enabled']==enabled))
                audit.add(case,name+' per tonne '+basis,f'={formula}*{h2}/{den}*1000',target*r['h2_kg_per_hour']/flow*1000,
                    'kg CO2e/t '+basis+' presscake','Exact functional-unit conversion from actual wet/dry feed mass and contained H2',1e-6)
    book.table('LCA Credit Inputs',['Case','Quantity','Value','Unit','Source / evidence / boundary'],inputs)
    audit.finish()


def write_ledgers(book, data):
    """Write six-case TEA, DCF, energy and LCA sheets into an audit workbook."""
    refs=_inputs(book,data)
    _tea(book,data,refs)
    _energy(book,data,refs)
    _lca(book,data,refs)
