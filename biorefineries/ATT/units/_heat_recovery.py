"""ATT-local equilibrium heat recovery with BioSTEAM's network accounting.

The installed BioSTEAM single-condensable shortcut treats wet permanent gas
as a pure fluid and can force its entire outlet liquid. Bind its algorithms
to an equilibrium HXprocess locally; never patch the installed package or
global functions used by other flowsheets.
"""
from types import FunctionType, SimpleNamespace

import biosteam as bst
import numpy as np
from biosteam.units.design_tools import heat_transfer

_TARGET_TOLERANCE_K = 1e-6  # Numerical resolution used by the temperature-approach check.


def _bind(function, **replacements):
    """Inject local collaborators without editing/copying dependency source."""
    namespace = dict(function.__globals__, **replacements)
    bound = FunctionType(function.__code__, namespace, function.__name__,
                         function.__defaults__, function.__closure__)
    bound.__kwdefaults__ = function.__kwdefaults__
    return bound


def _equilibrium_condition(inlet, outlet, T=None, phase=None, H_lim=None,
                           f_equilibrium=None, heating=None):
    """Equilibrium T-P target, clipped to the specified enthalpy limit."""
    H = float(inlet.H)
    if H_lim is not None and ((heating and H >= H_lim) or
                              (not heating and H <= H_lim)):
        outlet.copy_like(inlet)
        return 0.
    # In particular, one VLE species does NOT imply a one-component fluid:
    # H2, CH4 and CO2 must stay in the equilibrium permanent-gas inventory.
    # At a pure-fluid saturation temperature T-P alone does not determine
    # vapor quality. Use the appropriate saturated endpoint, then clip H.
    # This exception requires ONE actual component, not one VLE component
    # mixed with permanent gases (the upstream bug).
    pure = sum(bool(n) for n in inlet.mol) == 1
    if pure and abs(T - outlet.bubble_point_at_P().T) < 1e-5:
        outlet.vle(V=1. if heating else 0., P=outlet.P)
    else:
        outlet.vle(T=T, P=outlet.P)
    if H_lim is not None:
        target = min(outlet.H, H_lim) if heating else max(outlet.H, H_lim)
        if target != outlet.H:
            outlet.vle(H=target, P=outlet.P)
    return float(outlet.H - H)


_countercurrent = _bind(heat_transfer.counter_current_heat_exchange,
                        heat_exchange_to_condition=_equilibrium_condition)


class _EquilibriumHXprocess(bst.HXprocess):
    def _run_counter_current_heat_exchange(self):
        if self.dP0:
            self.outs[0].P = self.ins[0].P - self.dP0
        if self.dP1:
            self.outs[1].P = self.ins[1].P - self.dP1
        self.total_heat_transfer = _countercurrent(
            *self.ins, *self.outs, self.dT, self.T_lim0, self.T_lim1,
            self.phase0, self.phase1, self.H_lim0, self.H_lim1)


def _synthesize(utilities, approach, minimum_duty, *_options):
    """Match serial equilibrium streams with an explicit enthalpy budget.

    Native pinch matching can drop an isothermal load because its inlet and
    outlet temperatures are equal. Preserve the original enthalpy endpoints
    and test each pair at its current temperatures. Use lower-temperature
    sources first, leaving hotter sources for higher-temperature sinks.
    """
    cold = sorted((hu for hu in utilities if hu.duty > 0.),
                  key=lambda hu: hu.unit.outs[0].T, reverse=True)
    # Within the same target band, reserve high-grade heat for isothermal
    # loads such as D0. A sensible load such as C1 can also use heat below
    # that band's approach limit. Use IDs to resolve equal priorities.
    def tie_priority(hu):
        hx = hu.unit
        sensible = abs(hx.outs[0].T - hx.ins[0].T) > _TARGET_TOLERANCE_K
        return sensible, hx.owner.ID, hx.ID

    start = 0
    while start < len(cold):
        target_T = cold[start].unit.outs[0].T
        end = start + 1
        while end < len(cold) and target_T - cold[end].unit.outs[0].T <= _TARGET_TOLERANCE_K:
            end += 1
        cold[start:end] = sorted(cold[start:end], key=tie_priority)
        start = end
    hot = sorted((hu for hu in utilities if hu.duty < 0.),
                 key=lambda hu: hu.unit.ins[0].T)
    originals = cold + hot
    exchangers = [hu.unit for hu in originals]
    inlet = [hx.ins[0].copy() for hx in exchangers]
    outlet = [hx.outs[0] for hx in exchangers]
    target = [float(s.H) for s in outlet]
    cold_ids = list(range(len(cold)))
    hot_ids = list(range(len(cold), len(originals)))
    current = inlet.copy()
    matches = []
    by_stream = {i: [] for i in range(len(originals))}
    for h in hot_ids:
        for c in cold_ids:
            if (current[h].H - target[h] < minimum_duty
                    or target[c] - current[c].H < minimum_duty
                    or current[h].T - current[c].T < approach):
                continue
            name = f'HX_{h}_{c}_cs'
            source = current[h].copy(f's_{h}__{name}')
            sink = current[c].copy(f's_{c}__{name}')
            hx = _EquilibriumHXprocess(
                name, ins=(source, sink), dT=approach,
                H_lim0=target[h], H_lim1=target[c], thermo=source.thermo)
            hx._run()
            if hx.Q < minimum_duty:
                bst.main_flowsheet.unit.discard(hx)
                continue
            current[h], current[c] = hx.outs
            matches.append(hx)
            by_stream[h].append(hx)
            by_stream[c].append(hx)

    residual = []
    for i, hu in enumerate(originals):
        side = 'hs' if i in cold_ids else 'cs'
        name = f'Util_{i}_{side}'
        stream = current[i].copy(f's_{i}__{name}')
        hx = bst.HXutility(
            name, ins=stream, H=target[i], rigorous=True, thermo=stream.thermo,
            heat_transfer_efficiency=hu.heat_transfer_efficiency
            or hu.agent.heat_transfer_efficiency)
        hx._run()
        residual.append(hx)
        by_stream[i].append(hx)
    inlet_T = np.array([s.T for s in inlet])
    outlet_T = np.array([s.T for s in outlet])
    # Native HXN's bookkeeping accepts a serial network in its usual
    # synthesis format. There is no single estimated pinch for this search.
    return ([], matches, residual, exchangers, inlet_T, outlet_T, None, None,
            originals, inlet, by_stream, hot_ids, cold_ids)


class _EnthalpyConvergedSystem(bst.System):
    def converge(self, *args, **kwargs):
        self.thermal_converged = False
        super().converge(*args, **kwargs)
        # Native recycle convergence checks flow and temperature. Vapor
        # quality can still change at fixed saturation T and total flow.
        outlets = [stream for unit in self.units for stream in unit.outs]

        def state():
            return [(float(s.H), float(s.T), float(s.P), float(s.vapor_fraction),
                     np.asarray(s.mol).copy()) for s in outlets]

        previous = state()
        for _ in range(200):
            for unit in self.units:
                unit._run()
            current = state()
            if all(abs(a[0] - b[0]) <= 1e-4
                   and abs(a[1] - b[1]) <= 1e-7
                   and abs(a[2] - b[2]) <= 1e-5
                   and abs(a[3] - b[3]) <= 1e-9
                   and np.allclose(a[4], b[4], rtol=1e-10, atol=1e-9)
                   for a, b in zip(previous, current)):
                self.thermal_converged = True
                return
            previous = current
        raise RuntimeError('HXN phase-quality/enthalpy recycle did not converge')


_cost_bst = SimpleNamespace(**dict(vars(bst), System=_EnthalpyConvergedSystem))
_network_cost = _bind(bst.HeatExchangerNetwork._cost, bst=_cost_bst,
                      synthesize_network=_synthesize)


class HeatExchangerNetwork(bst.HeatExchangerNetwork):
    """Serial equilibrium matches and residual utilities with original losses."""
    def _cost(self):
        _network_cost(self)
        # BioSTEAM catches convergence errors and tries a single pass.
        # Never use this fallback for utility or cost accounting.
        if not self.HXN_sys.thermal_converged:
            raise RuntimeError('HXN phase-quality/enthalpy recycle did not converge')
        # The upstream diagnostic multiplies every HU by the agent default,
        # even when the original unit specifies a different efficiency. Use
        # actual process duties for the energy-conservation diagnostic.
        original = sum(abs(hu.unit_duty) for hu in self.original_heat_utils)
        residual = sum(abs(hu.unit_duty) for hx in self.new_HX_utils
                       for hu in hx.heat_utilities)
        recovered = sum(abs(hx.outs[0].H - hx.ins[0].H) for hx in self.new_HXs)
        self.energy_balance_percent_error = (
            100. * ((2. * recovered + residual) / original - 1.)
            if original else 0.)
        self.physics_audit = self.validate_physics()

    def validate_physics(self, profile_points=33):
        """Fail closed on inconsistent equilibrium states or temperature crossing.

        Enthalpy closure alone cannot detect a fictitious phase state. Check
        H-P flash temperatures, both sides of every process exchanger, and
        complete source/sink lifecycles as well as countercurrent profiles.
        """
        minimum = float('inf')
        state_error = exchanger_error = lifecycle_error = 0.
        for hx in (*self.new_HXs, *self.new_HX_utils):
            for stream in (*hx.ins, *hx.outs):
                flashed = stream.copy()
                flashed.vle(H=stream.H, P=stream.P)
                error = abs(float(flashed.T - stream.T))
                state_error = max(state_error, error)
                if error > 1e-5 or abs(flashed.vapor_fraction - stream.vapor_fraction) > 1e-7:
                    raise RuntimeError(f'{hx.ID}: inconsistent equilibrium state ({error:g} K)')
        for hx in self.new_HXs:
            hot = 0 if hx.outs[0].H < hx.ins[0].H else 1
            cold = 1 - hot
            qh = float(hx.ins[hot].H - hx.outs[hot].H)
            qc = float(hx.outs[cold].H - hx.ins[cold].H)
            exchanger_error = max(exchanger_error, abs(qh - qc) / 3600.)
            hs, cs = hx.ins[hot].copy(), hx.ins[cold].copy()
            for step in range(profile_points):
                fraction = step / (profile_points - 1)
                hs.vle(H=hx.ins[hot].H - fraction * qh, P=hs.P)
                cs.vle(H=hx.outs[cold].H - fraction * qc, P=cs.P)
                gap = float(hs.T - cs.T)
                minimum = min(minimum, gap)
                if gap < self.T_min_app - _TARGET_TOLERANCE_K:
                    raise RuntimeError(f'{hx.ID}: approach {gap:g} K < {self.T_min_app:g} K')
        for life in self.stream_life_cycles:
            original = self.original_heat_exchangers[life.index]
            target = float(original.outs[0].H - original.ins[0].H)
            actual = sum(float(stage.unit.outs[stage.index].H -
                               stage.unit.ins[stage.index].H)
                         for stage in life.life_cycle)
            lifecycle_error = max(lifecycle_error, abs(actual - target) / 3600.)
        if max(exchanger_error, lifecycle_error) > 1e-5:
            raise RuntimeError(f'HXN enthalpy balance failed: exchanger {exchanger_error:g} kW; '
                               f'lifecycle {lifecycle_error:g} kW')
        return dict(minimum_approach_K=minimum, max_state_temperature_error_K=state_error,
                    max_exchanger_error_kW=exchanger_error,
                    max_lifecycle_error_kW=lifecycle_error)
