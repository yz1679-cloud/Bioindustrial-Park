"""ATT release ledgers derived from the live process and scenario results."""
def thermal_snapshot(system):
    from . import inventory
    from .process_diagram import equipment_connections

    hxn = system.facilities[0]
    owners = {
        (id(stage.unit), stage.index): hxn.original_heat_exchangers[life.index].owner.ID
        for life in hxn.stream_life_cycles for stage in life.life_cycle
    }
    matches = []
    for hx in hxn.new_HXs:
        hot = 0 if hx.ins[0].H > hx.outs[0].H else 1
        cold = 1 - hot
        hi, ho, ci, co = hx.ins[hot], hx.outs[hot], hx.ins[cold], hx.outs[cold]
        matches.append(dict(exchanger=hx.ID, source=owners[id(hx), hot], sink=owners[id(hx), cold],
                            recovered_kW=(hi.H-ho.H)/3600, hot_in_C=hi.T-273.15,
                            hot_out_C=ho.T-273.15, cold_in_C=ci.T-273.15, cold_out_C=co.T-273.15,
                            terminal_approach_K=min(hi.T-co.T, ho.T-ci.T)))
    units = inventory._units(system)
    physical = dict(hxn.validate_physics(profile_points=301), C1_C=units['C1'].outs[0].T-273.15,
                    thermal_converged=hxn.HXN_sys.thermal_converged,
                    recovered_kW=sum(m['recovered_kW'] for m in matches))
    blocks, edges = equipment_connections(system)
    return dict(hxn_matches=matches, hxn_validation=physical, equipment_blocks=blocks,
                equipment_connections=edges, unit_energy_balance=inventory.get_att_unit_energy_balance(system),
                temperatures=[dict(unit=u.ID, port=port, stream=s.ID, temperature_C=s.T-273.15,
                                   pressure_Pa=s.P, mass_kgph=s.F_mass)
                              for u in system.units for port, group in [('inlet',u.ins), ('outlet',u.outs)]
                              for s in group if s.F_mass])


def tables(data):
    from . import inventory
    from .headline_results import H2_LHV_MJ_PER_KG, MJ_PER_KWH

    performance, matches, temperature, validation, energy_balance = [], [], [], [], []
    eta = float(inventory._LCA['steam_boiler_efficiency'])
    burner = float(inventory._NG['burner_efficiency'])
    costs = {(r['scenario'], str(r['ree_enabled'])): r for r in data['ree_tea']['cases']}
    for ree, detail in data['details'].items():
        base, marine, industrial = (detail[k] for k in ('base','marine_whr','industrial'))
        for key, rows in [('hxn_matches', matches), ('temperatures', temperature),
                          ('unit_energy_balance', energy_balance)]:
            rows.extend(dict(ree_enabled=ree, **r) for r in base[key])
        validation.append(dict(ree_enabled=ree, **base['hxn_validation']))
        utilities = {r['item']: r['per_kg_dry'] for r in base['utilities']}
        for case in data['functional']:
            if case['basis'] != 'per_kg_h2' or str(case['ree_enabled']) != ree:
                continue
            scenario, dry = case['scenario'], case['dry_feed_kgph']
            steam = gas = auxiliary = 0.
            if scenario == 'S2':
                steam = sum(r['assigned_kW'] for r in marine['assignments'] if 'steam' in r['sink_utility'])
                gas = sum(r['assigned_kW'] for r in marine['assignments'] if 'natural_gas' in r['sink_utility'])
                auxiliary = marine['pump_kW']
            elif scenario == 'S3':
                steam = industrial['used_average_kW']
                auxiliary = industrial['auxiliary_average_kW']
            fired_fuel = utilities['Direct-fired natural gas: fuel input (LHV)']*dry/MJ_PER_KWH - gas/burner
            boiler_fuel = utilities['LP steam: boiler natural gas (LHV)']*dry/MJ_PER_KWH - steam/eta
            power = utilities['Electricity: total']*dry + auxiliary
            h2 = base['products']['h2_component_kgph']
            annual = costs[scenario, ree]
            performance.append(dict(scenario=scenario, ree_enabled=ree, dry_feed_kgph=dry,
                H2_kgph=h2, H2_kg_per_year=annual['h2_kg_per_year'], operating_hours=case['operating_hours'],
                C1_C=base['hxn_validation']['C1_C'], internal_recovery_kW=base['hxn_validation']['recovered_kW'],
                WHR_delivered_kW=steam+gas, WHR_auxiliary_kW=auxiliary,
                purchased_LP_steam_kW=boiler_fuel*eta, fired_NG_LHV_kW=fired_fuel, boiler_NG_LHV_kW=boiler_fuel,
                external_NG_LHV_kW=fired_fuel+boiler_fuel, electricity_kW=power,
                cooling_kW=utilities['Cooling water: heat removed']*dry/MJ_PER_KWH,
                external_energy_kW=fired_fuel+boiler_fuel+power,
                EROI=(h2*H2_LHV_MJ_PER_KG/MJ_PER_KWH)/(fired_fuel+boiler_fuel+power),
                FCI_usd=annual['FCI_usd'], gross_OPEX_usd_per_year=annual['gross_opex_usd_per_year'],
                net_OPEX_usd_per_year=annual['net_opex_usd_per_year'],
                coproduct_revenue_usd_per_year=annual['coproduct_revenue_usd_per_year'],
                MSP_usd_per_kg_H2=annual['dcf_msp_usd_per_kg_H2'],
                process_GWP100_kgCO2e_per_kg_H2=case['net_gwp_kg_co2e']))
    by_case = {(r['scenario'], r['ree_enabled']): r for r in performance}
    comparisons = []
    for r in performance:
        reference = by_case['S1', r['ree_enabled']] if r['scenario'] != 'S1' else None
        pairs = [('Waste heat case vs land', reference)] if reference else []
        if r['ree_enabled'] == 'True':
            pairs.append(('REE on vs off', by_case[r['scenario'], 'False']))
        for comparison, baseline in pairs:
            comparisons.append(dict(scenario=r['scenario'], ree_enabled=r['ree_enabled'],
                comparison=comparison, **{
                    'delta_' + key: r[key] - baseline[key] for key in (
                        'FCI_usd', 'net_OPEX_usd_per_year', 'coproduct_revenue_usd_per_year',
                        'MSP_usd_per_kg_H2', 'process_GWP100_kgCO2e_per_kg_H2',
                        'external_energy_kW', 'EROI')}))
    return dict(six_case_performance=performance, scenario_increments=comparisons, heat_recovery_matches=matches,
                process_temperatures=temperature, heat_recovery_validation=validation,
                unit_energy_closure=energy_balance)
