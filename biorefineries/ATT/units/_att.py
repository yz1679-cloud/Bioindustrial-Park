# Bioindustrial-Park: BioSTEAM's Premier Biorefinery Models and Results
# Copyright (C) 2026-, Yu Zhou,
#                      Yalin Li <mailto.yalin.li@gmail.com>
#
# This module is under the UIUC open-source license. See
# github.com/BioSTEAMDevelopmentGroup/biosteam/blob/master/LICENSE.txt
# for license details.

from math import ceil, exp, log, log10, pi

import biosteam as bst
import thermosteam as tmo
from scipy.optimize import brentq
from biosteam.units.design_tools import PressureVessel
from biosteam.units.design_tools.specification_factors import pressure_vessel_material_factors
from biosteam.units.design_tools.vacuum import compute_vacuum_system_power_and_cost
from biosteam.units._batch_crystallizer import crystallizer_material_factors
from biosteam.units.heat_exchange import compute_furnace_purchase_cost

from biorefineries.ATT.utils import load_assumptions

__all__ = (
    "ATTReactor",
    "close_att_u2_balance",
    "CausticizationReactor",
    "NaOHEvaporator",
    "aqueous_naoh_enthalpy_correction_kJph",
    "ATTDrumDryer",
    "ATTCompressor",
    "ATTMolecularSieve",
    "ATTPSA",
    "ATTScrubber",
    "ATTGasSolidSeparator",
    "ATTCaptureSolidsCooler",
)

_ATT_DATA = load_assumptions("att.yaml")["att"]

_ATT = _ATT_DATA["reactor"]
_ATT_DOWNSTREAM = _ATT_DATA["downstream"]
_EQUIPMENT = _ATT_DATA["inventory"]["equipment_sizing"]   # sizing of equipment BioSTEAM has no unit model for
_NAOH_HEAT_OF_SOLUTION_kJ_per_kg = float(_ATT_DOWNSTREAM["naoh_heat_of_solution_kJ_per_kg"])
_FRESH_NAOH_MASS_FRACTION = float(_ATT_DATA["feed_preparation"]["fresh_naoh_wt_frac"])
_HCL_AQUEOUS_HF = -167160.0  # J/mol, dilute aqueous 25 C reference
_CACL2_AQUEOUS_HF = -877100.0
_CACL2_SOLID_HF = -795800.0

_SARGASSUM_ASH_IDS = (
    "Ash",
    "NaCl",       # soluble ash salts (att.yaml feed_preparation.ash_split); with Ash they are the inorganic part of the dry feed
    "KCl",
    "REO",        # rare earth oxides of the seaweed (att.yaml downstream.ree_recovery)
)
_SARGASSUM_DRY_IDS = _SARGASSUM_ASH_IDS + (
    "Protein",
    "Lignin",
    "Glucan",
    "Xylan",
    "Mannan",
    "Galactan",
    "Arabinan",
    "Alginate",
    "Fucoidan",
    "Mannitol",
    "OtherSolids",
)


def _set_lime_stream(stream, ca_oh2_kmolph, prepare=None):
    """
    Fill ``stream`` with the lime that carries ``ca_oh2_kmolph`` of Ca(OH)2: the waste carbide lime paste of
    att.yaml downstream.waste_lime (Ca(OH)2 with CaCO3 and inert mineral impurities and water) or, if that is
    disabled, pure Ca(OH)2.
    """
    if prepare is not None:
        prepare(ca_oh2_kmolph)
        return
    stream.empty()
    cfg = _ATT_DOWNSTREAM.get("waste_lime", {})
    if not cfg.get("enabled", False):
        stream.phase = "s"
        stream.imol["CaOH2"] = ca_oh2_kmolph
        return
    frac = cfg["dry_basis_wt_frac"]
    dry_kgph = ca_oh2_kmolph * 74.09268 / float(frac["CaOH2"])
    stream.phase = "l"
    stream.imass["CaOH2"] = dry_kgph * float(frac["CaOH2"])
    stream.imass["CaCO3"] = dry_kgph * float(frac["CaCO3"])
    stream.imass["LimeInerts"] = dry_kgph * float(frac["LimeInerts"])
    moisture = float(cfg["moisture_wt_frac"])
    stream.imass["Water"] = dry_kgph * moisture / (1.0 - moisture)
    stream.T = 298.15


def _att_add_proxy_exchanger(unit, name, efficiency=None):
    """Create the auxiliary HXutility used by ``_att_proxy_exchanger`` (call in the unit's init)."""
    aux = unit.auxiliary(f"hxn_{name}", bst.HXutility, ins=bst.Stream(None),
                         heat_transfer_efficiency=efficiency)
    unit.register_auxiliary(aux, f"hxn_{name}")   # costs and utilities roll up into the parent unit
    return aux


def _att_proxy_exchanger(unit, name, duty_kJph, T_in, T_out=None, *, latent=False, hxn_ok=True,
                         costed=True, proxy_pressure_Pa=None, carrier_ID="Water"):
    """
    Carry a heating or cooling duty of ``unit`` in an auxiliary BioSTEAM
    ``HXutility`` whose process side is a water stream, so that the duty has
    an exchanger (capital, utility) and, when ``hxn_ok``, process streams that
    BioSTEAM's HeatExchangerNetwork can match.

    The water stream is a PROXY for a process stream that BioSTEAM's unit
    models do not carry or that cannot be flashed (solids, NaOH/Na2CO3
    liquor): sensible duty between ``T_in`` and ``T_out`` (water of equal
    heat capacity) or latent duty at ``T_in`` (evaporating, duty > 0, or
    condensing, duty < 0, water). ``costed=False`` zeroes the exchanger cost
    where the heating or cooling surface is already inside the unit's own
    cost correlation or estimate.
    """
    if abs(duty_kJph) <= 1e-9:
        return None
    hx = getattr(unit, f"hxn_{name}")   # created in the unit's _init by _att_add_proxy_exchanger
    Water = bst.settings.chemicals["Water"]
    if latent:
        P = float(Water.Psat(T_in))
        heating = duty_kJph > 0.0
        s_in = bst.Stream(None, Water=1.0, T=T_in, P=P, phase="l" if heating else "g")
        s_out = bst.Stream(None, Water=1.0, T=T_in, P=P, phase="g" if heating else "l")
        # Scale by the SAME caloric enthalpies carried by these streams.
        # The separate Hvap correlation is not identical to H(g)-H(l);
        # using it here turns an intended isothermal carrier into sensible heat.
        per_kmol = abs(s_out.H - s_in.H)
    elif carrier_ID != "Water":
        # A noncondensing caloric carrier is needed above water's critical
        # temperature. This is an auxiliary HXN representation, not a feed.
        # ThermoSTEAM's equilibrium network needs a condensable species.
        # 1e-6 mol/mol virtual water stays vapor across this temperature
        # range. It is a numerical carrier component, never process water.
        composition = {carrier_ID: 1.0, "Water": 1e-6}
        s_in = bst.Stream(None, **composition, T=T_in, P=101325., phase="g")
        s_out = bst.Stream(None, **composition, T=T_out, P=101325., phase="g")
        per_kmol = s_out.H - s_in.H
    else:
        # A sensible-only water carrier must remain liquid throughout its
        # temperature range. Atmospheric liquid water above 100 C silently
        # changes enthalpy/temperature when the HXN flashes it (notably U3K).
        # This is virtual carrier pressure, not a process-pressure change.
        pressure = max(101325.0 if proxy_pressure_Pa is None else float(proxy_pressure_Pa),
                       1.05 * float(Water.Psat(max(T_in, T_out))))
        s_in = bst.Stream(None, Water=1.0, T=T_in, P=pressure, phase="l")
        s_out = bst.Stream(None, Water=1.0, T=T_out, P=pressure, phase="l")
        per_kmol = s_out.H - s_in.H
    scale = abs(duty_kJph) / abs(per_kmol)
    s_in.scale(scale)
    s_out.scale(scale)
    hx.simulate_as_auxiliary_exchanger(ins=[s_in], outs=[s_out], duty=duty_kJph, vle=latent or False,
                                       hxn_ok=hxn_ok)
    if not costed:
        for d in (hx.baseline_purchase_costs, hx.purchase_costs, hx.installed_costs):
            for k in list(d):
                d[k] = 0.0
    return hx


class ATTDrumDryer(bst.DrumDryer):
    """
    BioSTEAM DrumDryer whose steam duty is carried by an auxiliary exchanger
    (water evaporating at the drum temperature) that BioSTEAM's
    HeatExchangerNetwork can match. The exchanger cost is zero: the heated
    drum is already inside the DrumDryer cost correlation.

    BioSTEAM sizes a single drum from the evaporation rate. Here the load is
    split over identical parallel drums no larger than ``max_drum_diameter_m``
    (cost and power per drum from the BioSTEAM correlation, times the number
    of drums).
    """

    def _init(self, *args, max_drum_diameter_m=None, **kwargs):
        super()._init(*args, **kwargs)
        self.max_drum_diameter_m = None if max_drum_diameter_m is None else float(max_drum_diameter_m)
        self._N_drums = 1
        _att_add_proxy_exchanger(self, "steam")

    def _design(self):
        n = len(self.heat_utilities)
        super()._design()
        self._N_drums = 1
        D_max = self.max_drum_diameter_m
        if D_max is not None:
            from math import ceil, pi
            from biosteam.units.design_tools import cylinder_diameter_from_volume, cylinder_area
            results = self.design_results
            V_max = pi / 4.0 * D_max ** 2 * (D_max * self.length_to_diameter)
            N = max(1, int(ceil(results["Volume"] / V_max - 1e-9)))
            if N > 1:
                results["Volume"] = V = results["Volume"] / N
                results["Diameter"] = D = cylinder_diameter_from_volume(V, self.length_to_diameter)
                results["Length"] = L = D * self.length_to_diameter
                results["Peripheral drum area"] = cylinder_area(D, L)
            self._N_drums = N
        self.design_results["Number of drums"] = self._N_drums
        for hu in self.heat_utilities[n:]:
            self.heat_utilities.remove(hu)
            _att_proxy_exchanger(self, "steam", hu.unit_duty, self.T, latent=True, costed=False)

    def _cost(self):
        super()._cost()   # one drum
        N = self._N_drums
        if N > 1:
            for k in self.baseline_purchase_costs:
                self.baseline_purchase_costs[k] *= N
            self.power_utility.scale(N)


class ATTCompressor(bst.IsothermalCompressor):
    """
    IsothermalCompressor whose intercooling duty is carried by a costed
    auxiliary cooler (water proxy, sensible from ``intercooler_T_K`` to the
    outlet temperature). Its duty is matched in the heat exchanger network at the assumed interstage
    temperature (att.yaml heat_recovery.u3k_interstage_temperature_K).
    """

    def _init(self, *args, intercooler_T_K=400.0, **kwargs):
        super()._init(*args, **kwargs)
        self.intercooler_T_K = float(intercooler_T_K)
        _att_add_proxy_exchanger(self, "intercooler")

    def _design(self):
        n = len(self.heat_utilities)
        super()._design()
        for hu in self.heat_utilities[n:]:
            self.heat_utilities.remove(hu)
            _att_proxy_exchanger(self, "intercooler", hu.unit_duty, self.intercooler_T_K, self.outs[0].T,
                                 hxn_ok=True)


class ATTMolecularSieve(bst.MolecularSieve):
    """
    MolecularSieve whose regeneration heating and cooling duties are carried
    by costed auxiliary exchangers (water proxy at ``regeneration_T_K``).
    Both duties are matched in the heat exchanger network (BioSTEAM's duties, at the assumed regeneration
    temperature of att.yaml heat_recovery.u3d_regeneration_temperature_K).
    """

    def _init(self, *args, regeneration_T_K=450.0, **kwargs):
        super()._init(*args, **kwargs)
        self.regeneration_T_K = float(regeneration_T_K)
        _att_add_proxy_exchanger(self, "regeneration_heater")
        _att_add_proxy_exchanger(self, "regeneration_cooler")

    def _design(self):
        n = len(self.heat_utilities)
        super()._design()
        new = list(self.heat_utilities[n:])
        for hu in new:
            self.heat_utilities.remove(hu)
        T_in = float(self.ins[0].T)
        # The proxy represents sensible heat only. Keep it liquid when HXN
        # flashes the stream above water's atmospheric boiling temperature.
        proxy_P = max(101325.0, 1.05 * float(bst.settings.chemicals["Water"].Psat(max(T_in, self.regeneration_T_K))))
        for hu in new:
            if hu.unit_duty > 0.0:
                _att_proxy_exchanger(self, "regeneration_heater", hu.unit_duty, T_in, self.regeneration_T_K,
                                     hxn_ok=True, proxy_pressure_Pa=proxy_P)
            else:
                _att_proxy_exchanger(self, "regeneration_cooler", hu.unit_duty, self.regeneration_T_K, T_in,
                                     hxn_ok=True, proxy_pressure_Pa=proxy_P)



class ATTPSA(bst.Splitter):
    """
    Idealized PSA (component splitter) with a capital cost: BioSTEAM has no PSA
    model, so one installed-cost item, anchor x (H2 product / anchor capacity)
    ** exponent x cost_factor, is carried by the unit (bare-module factor 1,
    the anchor being an installed cost). PRELIMINARY: see att.yaml gas_treatment.psa_cost.
    """
    _F_BM_default = {"PSA unit": 1.0}

    def _init(self, *args, anchor_installed_cost_usd, anchor_capacity_t_H2_per_day, exponent=0.6, cost_factor=1.0,
              **kwargs):
        super()._init(*args, **kwargs)
        self.anchor_installed_cost_usd = float(anchor_installed_cost_usd)
        self.anchor_capacity_t_H2_per_day = float(anchor_capacity_t_H2_per_day)
        self.exponent = float(exponent)
        self.cost_factor = float(cost_factor)

    def _design(self):
        self.design_results["H2 product (t/d)"] = float(self.outs[0].imass["H2"]) * 24.0 / 1e3
        self._units["H2 product (t/d)"] = "t/d"

    def _cost(self):
        tpd = self.design_results["H2 product (t/d)"]
        self.baseline_purchase_costs["PSA unit"] = (
            self.anchor_installed_cost_usd * (tpd / self.anchor_capacity_t_H2_per_day) ** self.exponent
            * self.cost_factor
        )


class ATTScrubber(bst.Unit, PressureVessel):
    """
    Adiabatic hot gas-solid carbonation bed, retaining the SCRUB ID.

    The existing net reaction Ca(OH)2 + CO2 -> CaCO3 + H2O and fixed
    conversion at the calculated temperature are engineering assumptions
    pending experimental validation. As-received lime water and reaction water leave as vapor with
    the incoming hot-gas moisture. F3 subsequently separates the dry solids.
    The common gas and solids temperature follows the full enthalpy balance,
    including formation, sensible and phase-change enthalpy once.

    Costing is a vertical hot-alloy vessel.
    The former 0.5 h contact time is transferred to solids holdup; density,
    fill and aspect ratio use the existing U2 vessel engineering basis.
    Bed internals, elevated-temperature stress and pressure drop are unknown.
    """
    _N_ins = 2
    _N_outs = 1
    _F_BM_default = PressureVessel._F_BM_default
    _units = dict(PressureVessel._units, **{"Net heat duty": "kJ/hr", "Enthalpy residual": "kJ/hr",
                                          "Outlet temperature": "K", "Bed volume": "m3"})

    def _init(self, co2_capture=0.99, lime_excess=1.1, tau_h=0.5, prepare_lime=None,
              extra_lime_solids=()):
        self.co2_capture = float(co2_capture)
        self.lime_excess = float(lime_excess)
        self.tau_h = float(tau_h)
        self.prepare_lime = prepare_lime
        self.extra_lime_solids = extra_lime_solids
        self.vessel_type, self.vessel_material = "Vertical", "Stainless steel 316"
        self.F_M["Vertical pressure vessel"] = pressure_vessel_material_factors[_EQUIPMENT["U2_vessel"]["material"]]

    def _run(self):
        gas, lime = self.ins
        mixture = self.outs[0]
        n_co2 = float(gas.imol["CO2"])
        captured = self.co2_capture * n_co2
        _set_lime_stream(lime, self.lime_excess * captured, self.prepare_lime)
        mixture.copy_like(gas)
        mixture.phases = ("g", "s")
        mixture.imol["g", "CO2"] = n_co2-captured
        mixture.imol["g", "Water"] = float(gas.imol["Water"]+lime.imol["Water"])+captured
        mixture.imol["s", "CaCO3"] = float(lime.imol["CaCO3"])+captured
        mixture.imol["s", "CaOH2"] = float(lime.imol["CaOH2"])-captured
        mixture.imol["s", "LimeInerts"] = float(lime.imol["LimeInerts"])
        for ID in self.extra_lime_solids:
            mixture.imol["s", ID] = lime.imol[ID]
        mixture.T, mixture.P = gas.T, gas.P
        # ThermoSTEAM solves temperature at fixed phase flows and pressure.
        # Check the assumed vapor phase before passing it to the dry separator.
        mixture.Hnet = gas.Hnet + lime.Hnet
        vapor_water = mixture.imol['g', 'Water']
        if vapor_water:
            water = mixture.chemicals.Water
            partial_pressure = mixture.P * vapor_water / mixture['g'].F_mol
            if mixture.T < water.Tc and partial_pressure > water.Psat(mixture.T):
                raise ValueError('Adiabatic SCRUB outlet would condense water. F3 requires dry solids.')

    def _design(self):
        mixture = self.outs[0]
        self.design_results["Net heat duty"] = 0.
        self.design_results["Enthalpy residual"] = float(mixture.Hnet-sum(s.Hnet for s in self.ins))
        T = self.design_results["Outlet temperature"] = mixture.T
        # Diagnostic decomposition of the adiabatic balance.
        gas, lime = self.ins
        hot_gas = gas.copy()
        hot_gas.T = T
        hot_lime = bst.MultiStream(None, phases=('g', 's'), T=T, P=gas.P)
        for ID in ('CaOH2', 'CaCO3', 'LimeInerts', *self.extra_lime_solids):
            hot_lime.imol['s', ID] = lime.imol[ID]
        hot_lime.imol['g', 'Water'] = lime.imol['Water']
        liquid = bst.Stream(None, Water=float(lime.imol['Water']), T=lime.T, phase='l')
        boiling_liquid = liquid.copy()
        boiling_liquid.T = 373.15
        saturated_vapor = boiling_liquid.copy()
        saturated_vapor.phase = 'g'
        hot_vapor = saturated_vapor.copy()
        hot_vapor.T = T
        parts = {
            'Lime liquid water sensible heat': boiling_liquid.H-liquid.H,
            'Lime water vaporization heat': saturated_vapor.H-boiling_liquid.H,
            'Lime vapor sensible heat': hot_vapor.H-saturated_vapor.H,
            'Lime dry solids sensible heat': hot_lime.H-lime.H-(hot_vapor.H-liquid.H),
            'Incoming gas conditioning heat': hot_gas.Hnet-gas.Hnet,
            'Carbonation heat at bed temperature': mixture.Hnet-hot_lime.Hnet-hot_gas.Hnet,
        }
        for name, value in parts.items():
            self.design_results[name] = float(value)
            self._units[name] = 'kJ/hr'
        cfg = _EQUIPMENT["U2_vessel"]
        solids_mass = float(mixture['s'].F_mass)
        volume = solids_mass/cfg["density_kg_per_m3"]*self.tau_h/cfg["fill_fraction"]
        self.design_results["Bed volume"] = volume
        if volume > 0.:
            diameter = (4.*volume/(pi*cfg["length_to_diameter"]))**(1./3.)
            self._design_and_cost_pressure_vessel(mixture.P, diameter,
                diameter*cfg["length_to_diameter"], pressure_units="Pa", length_units="m")


class ATTGasSolidSeparator(bst.Flash):
    """Ideal hot solids collection with native vertical separator-shell costing.

    Native Flash gas-throughput/disengagement sizing is only a shell proxy;
    it does not predict particle collection. Complete collection preserves
    existing solids recovery. No liquid holdup, dewatering or thermal duty.
    Filter elements, fouling, pressure drop and hot discharge hardware are
    not designed or costed in this screening estimate.
    """
    def _run(self):
        feed = self.ins[0]
        gas, solids = self.outs
        gas.copy_like(feed['g'])
        solids.copy_like(feed['s'])


class ATTCaptureSolidsCooler(bst.Unit):
    """Dry captured solids cooling, with a gas caloric proxy for the HXN.

    Total sensible enthalpy is exact in the existing property model; H2
    supplies an approximate temperature/enthalpy profile to avoid an invalid
    solids VLE flash. U and material use the existing RC1 solids-cooler basis.
    Solids conveying, abrasion and cooler geometry remain unvalidated.
    """
    _N_ins = _N_outs = 1

    def _init(self, T=343.15):
        self.T = float(T)
        hx = _att_add_proxy_exchanger(self, "cooler")
        cfg = _ATT_DATA['heat_recovery']
        hx.U = float(cfg['RC1_heat_transfer_coefficient_kW_per_m2_per_K'])
        hx.material = cfg['cooler_material']

    def _run(self):
        self.outs[0].copy_like(self.ins[0])
        self.outs[0].T = self.T

    def _design(self):
        feed, product = self.ins[0], self.outs[0]
        _att_proxy_exchanger(self, "cooler", product.Hnet-feed.Hnet,
                             feed.T, product.T, carrier_ID="H2")


class ATTResidueSplit(bst.Unit):
    """
    RS1: partition of the cooled ATT residue into the insoluble CHAR that goes to the dissolver and the part of the lumped residual
    carbon that is not tracked (att.yaml downstream.char, user decision 2026-11-03).

    The insoluble solids leaving the water dissolution are ``char_yield`` g per g of dry feed (the collaborator's ATT mass balance,
    10-20 wt %): the insoluble seaweed minerals (Ash), the N and S char and an organic char (``char_species``, CH0.5O0.1) that
    takes the rest of that mass. The remaining lumped residue (U2's elemental-closure surrogate, same H/C) leaves as
    ``att_residue_untracked``: its carbon has no measured sink, is neither credited nor treated, and no element is created
    (the split conserves C, H and O exactly). U2 itself, and so its heat duty, is not changed.
    ins: [0] cooled residue. outs: [0] char residue (to D1), [1] untracked organics.
    """
    _N_ins = 1
    _N_outs = 2

    def _init(self, char_yield, dry_feed_kgph, char_species="Char", lumped_species=("ResidueCH", "ResidueCHO")):
        self.char_yield = float(char_yield)
        self.dry_feed_kgph = dry_feed_kgph                       # callable: dry feed [kg/h]
        self.char_species = char_species
        self.lumped_species = tuple(lumped_species)

    def _run(self):
        res = self.ins[0]
        char, lost = self.outs
        char.copy_like(res)
        lost.empty()
        lost.phase = "s"
        lost.T, lost.P = res.T, res.P
        ch, cho = self.lumped_species
        c_res = float(res.imol[ch] + res.imol[cho])
        o_res = 2.0 * float(res.imol[cho])
        char.imol[ch] = 0.0
        char.imol[cho] = 0.0
        mineral_kgph = float(res.imass["Ash"] + res.imass["REO"] + res.imass["CharN"] + res.imass["CharS"])
        organic_kgph = self.char_yield * float(self.dry_feed_kgph()) - mineral_kgph
        if organic_kgph < 0.0:
            raise ValueError(f"RS1: the char yield {self.char_yield} g/g is below the mineral and N, S char of the residue "
                             f"({mineral_kgph:.1f} kg/h of {self.char_yield * float(self.dry_feed_kgph()):.1f} kg/h)")
        spec = res.chemicals[self.char_species]
        n_char = organic_kgph / spec.MW                          # kmol/h of CH_aO_b = kmol C/h
        o_char = n_char * spec.atoms.get("O", 0.0) / spec.atoms["C"]
        if n_char > c_res * (1.0 + 1e-9) or o_char > o_res * (1.0 + 1e-9):
            raise ValueError("RS1: the organic char would hold more C or O than the lumped residue of U2")
        char.imol[self.char_species] = n_char
        c_left, o_left = c_res - n_char, o_res - o_char
        lost.imol[cho] = o_left / 2.0
        lost.imol[ch] = c_left - o_left / 2.0


class ATTSaltCrystallizer(bst.Unit):
    """
    XL1: removes the soluble ash salts (NaCl, KCl) from the NaOH recycle liquor (the EC1 concentrate, 50 wt % NaOH, in which they
    are nearly insoluble): a crystallizer vessel and a solids centrifuge. ``removal`` of each salt leaves in the salt cake, which
    holds ``cake_liquor_wt_frac`` of entrained liquor (its NaOH is lost). Costing: BioSTEAM MixTank (``tau_h``) and SolidsCentrifuge
    sized on the EC1 concentrate with the crystals as the solids; PRELIMINARY (carbon-steel/stainless defaults, no nickel
    alloy, no cooling or evaporation duty, no solubility data: the removal fraction is an input).
    ins: [0] EC1 concentrate. outs: [0] clarified liquor (the NaOH recycle), [1] salt cake.
    """
    _N_ins = 1
    _N_outs = 2

    def _init(self, salts=("NaCl", "KCl"), removal=0.99, cake_liquor_wt_frac=0.10, tau_h=2.0):
        self.salts = tuple(salts)
        self.removal = float(removal)
        self.cake_liquor_wt_frac = float(cake_liquor_wt_frac)
        vessel = self.auxiliary("vessel", bst.MixTank, ins=bst.Stream(None), tau=float(tau_h))
        self.register_auxiliary(vessel, "vessel")
        separator = self.auxiliary("separator", bst.SolidsCentrifuge, ins=bst.Stream(None),
                                   outs=(bst.Stream(None), bst.Stream(None)), split={"Ash": 0.99}, moisture_content=self.cake_liquor_wt_frac)
        self.register_auxiliary(separator, "separator")

    def _run(self):
        feed = self.ins[0]
        liquor, cake = self.outs
        liquor.copy_like(feed)
        cake.empty()
        cake.phases = liquor.phases                     # the cake keeps the phase of every species (energy is conserved)
        cake.T, cake.P = feed.T, feed.P
        for ID in self.salts:
            n = self.removal * float(feed.imol[ID])
            liquor.imol["l", ID] -= n
            cake.imol["l", ID] += n
        salt_kgph = float(cake.F_mass)
        entrained = salt_kgph * self.cake_liquor_wt_frac / (1.0 - self.cake_liquor_wt_frac)      # kg/h of liquor in the cake
        share = min(entrained / float(liquor.F_mass), 1.0) if float(liquor.F_mass) > 0.0 else 0.0
        for phase in liquor.phases:
            for chemical in liquor.chemicals:
                ID = chemical.ID
                moved = share * float(liquor.imass[phase, ID])
                liquor.imass[phase, ID] -= moved
                cake.imass[phase, ID] += moved

    def _design(self):
        feed = self.ins[0]
        self.vessel.ins[0].copy_like(feed)
        self.vessel.simulate()
        sep_in = self.separator.ins[0]
        sep_in.empty()
        sep_in.phase = "l"
        sep_in.T, sep_in.P = feed.T, feed.P
        for chemical in feed.chemicals:
            if chemical.ID not in self.salts:
                sep_in.imass[chemical.ID] = float(feed.imass[chemical.ID])
        sep_in.imass["Ash"] = self.removal * sum(float(feed.imass[ID]) for ID in self.salts)     # the crystals as the solids of the separator
        self.separator.simulate()


def ree_thermo(thermo):
    """Add downstream REE chemicals while keeping the existing ATT species."""
    water, reo, co2 = (thermo.chemicals[i] for i in ("Water", "REO", "CO2"))
    cao = bst.Chemical("CaO", phase="s")
    cao.copy_models_from(water, ["mu"])
    # Use the aqueous standard enthalpy of the dissociated CaCl2 pair.
    cacl2 = bst.Chemical("CaCl2", search_ID="CalciumChloride", Hf=_CACL2_AQUEOUS_HF)
    cacl2.V.l.add_model(tmo.functional.rho_to_V(1e5, cacl2.MW), top_priority=True)
    # OECD/NEA Chemical Thermodynamics, Vol. 9, Table VI-16.
    calcium_oxalate = bst.Chemical("CalciumOxalateMonohydrate", search_db=False,
                                  phase="s", formula="CaC2O5H2", Hf=-1681000.0, default=True)
    calcium_oxalate.Cn.add_model(153.0, top_priority=True)
    calcium_oxalate.V.add_model(tmo.functional.rho_to_V(2200.0, calcium_oxalate.MW), top_priority=True)
    # Anhydrous Nd salt proxy. Table 7, air, 5 K/min (arXiv:1402.3046)
    # gives -155.7 kJ/mol after dehydration. Use the existing REO reference.
    ree_oxalate = bst.Chemical("REEOxalate", search_db=False, phase="s", formula="Nd2C6O12",
                              MW=reo.MW + 3.0 * (thermo.chemicals.OxalicAcid.MW - water.MW),
                              Hf=reo.Hf + 6.0 * co2.Hf + 155700.0, default=True)
    ree_oxalate.copy_models_from(reo, ["Cn", "V"])
    # Aqueous Nd3+ and Cl- reference, offset by the Nd2O3 formation
    # enthalpy so it is consistent with the existing zero-Hf REO proxy.
    hcl = thermo.chemicals.HCl
    ree_chloride = bst.Chemical("REEChloride", search_db=False, phase="l", formula="Nd2Cl6",
                               MW=reo.MW + 6.0 * hcl.MW - 3.0 * water.MW,
                               Hf=2.0 * -695000.0 + 6.0 * _HCL_AQUEOUS_HF + 1801212.0,
                               default=True)
    ree_chloride.copy_models_from(cacl2, ["Cn", "V"])
    return thermo.extended((cao, cacl2, calcium_oxalate, ree_oxalate, ree_chloride))


class _ATTReeTank(bst.MixTank, isabstract=True):
    """Common stirred-tank design for the isothermal REE slurry stages."""

    _ins_size_is_fixed = True
    _DISSOLVED = ("Water", "Na2CO3", "NaOH", "NaCl", "KCl", "CaCl2", "HCl", "OxalicAcid", "REEChloride", "K2SO4")

    @property
    def dissolved_IDs(self):
        return tuple(ID for ID in self._DISSOLVED if ID in self.chemicals)
    _water_bypass = None

    @bst.MixTank.vessel_material.setter
    def vessel_material(self, material):
        if material == "Rubber lined carbon steel":
            # Screening proxy: use BioSTEAM's atmospheric crystallizer lining
            # factor on the native conventional mixing-tank correlation.
            self._vessel_material = material
            self.F_M["Tank"] = crystallizer_material_factors[material]
        else:
            bst.MixTank.vessel_material.fset(self, material)

    def _init(self, tau, filter_name, cake_moisture_wt_frac):
        super()._init(tau=tau, vessel_material="Rubber lined carbon steel")
        self.cake_moisture_wt_frac = float(cake_moisture_wt_frac)
        _att_add_proxy_exchanger(self, "cooler")
        _att_add_proxy_exchanger(self, "heater")
        # Retain the original pressure-filter cost and power proxies.
        aux = self.auxiliary(filter_name, bst.PressureFilter, ins=bst.Stream(None),
                             outs=(bst.Stream(None), bst.Stream(None)),
                             split={"Ash": 1.0}, moisture_content=self.cake_moisture_wt_frac)
        self.register_auxiliary(aux, filter_name)

    @classmethod
    def _solids(cls, stream):
        return {c.ID: float(stream.imass[c.ID]) for c in stream.chemicals
                if c.ID not in cls._DISSOLVED and stream.imass[c.ID] > 0.0}

    def _size_filter(self, aux, solids_kgph, liquor_feeds):
        feed = aux.ins[0]
        feed.empty()
        feed.phase = "l"
        feed.T, feed.P = self.ins[0].T, self.ins[0].P
        for ID in self.dissolved_IDs:
            feed.imass[ID] = sum(float(s.imass[ID]) for s in liquor_feeds)
        feed.imass["Ash"] = solids_kgph
        aux.simulate()

    def _design(self):
        # Use the full slurry volume before cake allocation and exclude vented CO2.
        slurry_flow = sum(s.F_vol for i, s in enumerate(self.outs) if s.phase == "l" and i != self._water_bypass)
        self.design_results["Residence time"] = self.tau
        self.design_results["Total volume"] = self.tau * slurry_flow / self.V_wf
        # Auxiliaries handle the combined flow of all parallel tanks.
        for name in self.auxiliary_unit_names:
            self.parallel[name] = 1
        duty = float(sum(s.Hnet for s in self.outs) - sum(s.Hnet for s in self.ins))
        # Use the aqueous reference for HCl at both stages. Treat the
        # dissolved fraction of the lumped Ash with the CaO reference.
        net_hcl = sum(s.imol["HCl"] for s in self.outs) - sum(s.imol["HCl"] for s in self.ins)
        correction = net_hcl * (_HCL_AQUEOUS_HF - self.chemicals.HCl.Hf)
        correction -= getattr(self, "calcium_dissolved_kmolph", 0.0) * self.chemicals.CaO.Hf
        self.enthalpy_reference_correction_kJph = correction
        duty += correction
        T = self.ins[0].T
        if duty < 0.0:
            _att_proxy_exchanger(self, "cooler", duty, T + 10.0, T, hxn_ok=True)
        elif duty > 0.0:
            _att_proxy_exchanger(self, "heater", duty, T, T + 10.0, hxn_ok=True)


class ATTReeLeach(_ATTReeTank):
    """Leach ATT insoluble ash and filter the solids before LC2."""

    line = "HCl leaching and filtration"
    _N_ins = 4
    _N_outs = 4
    _water_bypass = 2
    hcl_mass_fraction = 0.31

    def _init(self, sargassum_feed, calcium_wt_frac, overall_recovery, oxalate_water_demand,
              hcl_mol_per_kg_char, leach_liquor_kg_per_kg_char, cake_moisture_wt_frac,
              leach_tau_h, REO_per_TREE, REE_molar_mass, scale_reagents_with_REE,
              hcl_mol_per_mol_REE, reagent_excess):
        super()._init(leach_tau_h, "leach_filter", cake_moisture_wt_frac)
        self.sargassum_feed = sargassum_feed
        self.calcium_wt_frac = calcium_wt_frac
        self.overall_recovery = overall_recovery
        self._oxalate_water_demand = oxalate_water_demand
        self.hcl_mol_per_kg_char = hcl_mol_per_kg_char
        self.leach_liquor_kg_per_kg_char = leach_liquor_kg_per_kg_char
        self.REO_per_TREE = REO_per_TREE
        self.REE_molar_mass = REE_molar_mass
        self.scale_reagents_with_REE = scale_reagents_with_REE
        self.hcl_mol_per_mol_REE = hcl_mol_per_mol_REE
        self.reagent_excess = reagent_excess

    def _hcl_dose(self, cake, solids_kgph):
        dose = self.hcl_mol_per_kg_char * solids_kgph / 1e3
        if self.scale_reagents_with_REE:
            ree = float(cake.imass["REO"]) / self.REO_per_TREE / self.REE_molar_mass
            dose = max(dose, self.hcl_mol_per_mol_REE * ree * self.reagent_excess)
        return dose

    def water_demand_kgph(self):
        """Dilution of the commercial acid and preparation of oxalate solution."""
        cake = self.ins[0]
        solids_kgph = sum(self._solids(cake).values())
        solution = self._hcl_dose(cake, solids_kgph) * cake.chemicals.HCl.MW / self.hcl_mass_fraction
        return (max(self.leach_liquor_kg_per_kg_char * solids_kgph - solution, 0.0)
                + self._oxalate_water_demand(cake, solids_kgph))

    def _run(self):
        cake, hcl, makeup, condensate = self.ins
        filtrate, co2, oxalate_water, residue = self.outs
        solids_kgph = sum(self._solids(cake).values())
        dose = self._hcl_dose(cake, solids_kgph)
        hcl.empty()
        hcl.imol["HCl"] = dose
        hcl.imass["Water"] = hcl.imass["HCl"] * (1.0 / self.hcl_mass_fraction - 1.0)
        makeup.imass["Water"] = max(self.water_demand_kgph() - condensate.imass["Water"], 0.0)
        oxalate_water.mix_from((makeup, condensate))
        oxalate_water.imass["Water"] = self._oxalate_water_demand(cake, solids_kgph)

        filtrate.copy_like(cake)
        filtrate.imass["Water"] += sum(s.imass["Water"] for s in (hcl, makeup, condensate)) - oxalate_water.F_mass
        # Na2CO3 + 2 HCl -> 2 NaCl + H2O + CO2; NaOH + HCl -> NaCl + H2O.
        carbonate = min(float(cake.imol["Na2CO3"]), dose / 2.0)
        hydroxide = min(float(cake.imol["NaOH"]), dose - 2.0 * carbonate)
        acid = dose - 2.0 * carbonate - hydroxide
        filtrate.imol["Na2CO3"] -= carbonate
        filtrate.imol["NaOH"] -= hydroxide
        filtrate.imol["NaCl"] += 2.0 * carbonate + hydroxide
        filtrate.imol["Water"] += carbonate + hydroxide

        # Reserve the acid for the specified recovered share of REO before
        # allocating the balance to gangue. RE2O3 + 6 HCl -> 2 RECl3 + 3 H2O.
        ree = self.overall_recovery * float(self.sargassum_feed.imol["REO"])
        if ree > cake.imol["REO"] + 1e-12 or 6.0 * ree > acid + 1e-12:
            raise ValueError(f"{self.ID}: insufficient REO or HCl for the specified TREE recovery")
        filtrate.imol["REO"] -= ree
        filtrate.imol["REEChloride"] = ree
        filtrate.imol["Water"] += 3.0 * ree
        acid = max(0.0, acid - 6.0 * ree)

        # Bound the CaO-equivalent withdrawn from the lumped Ash by the
        # raw-feed Ca assay, the actual ash mass, and the remaining acid.
        # CaO + 2 HCl -> CaCl2 + H2O. Actual reactive Ca in the cake is unmeasured.
        feed = self.sargassum_feed
        dry_feed = feed.F_mass - feed.imass["Water"]
        cao_mw = cake.chemicals.CaO.MW
        calcium_capacity = min(self.calcium_wt_frac * dry_feed / 40.078,
                               float(cake.imass["Ash"]) / cao_mw)
        calcium = min(calcium_capacity, acid / 2.0)
        self.calcium_capacity_kmolph = calcium_capacity
        self.calcium_dissolved_kmolph = calcium
        self.hcl_for_alkalinity_kmolph = 2.0 * carbonate + hydroxide
        filtrate.imass["Ash"] -= calcium * cao_mw
        filtrate.imol["CaCl2"] += calcium
        filtrate.imol["HCl"] += acid - 2.0 * calcium
        filtrate.imol["Water"] += calcium

        residue.empty()
        residue.phase = "l"
        residue.T, residue.P = filtrate.T, filtrate.P
        for ID, kgph in self._solids(filtrate).items():
            residue.imass[ID] = kgph
            filtrate.imass[ID] = 0.0

        # TREE recovery specifies net transfer to the filtrate. Account for
        # unrecovered REE as REO in the residue and entrain the bulk liquor.
        bulk_liquor = tuple(ID for ID in self.dissolved_IDs if ID != "REEChloride")
        x = self.cake_moisture_wt_frac
        water = float(filtrate.imass["Water"])
        liquor = sum(float(filtrate.imass[ID]) for ID in bulk_liquor)
        water_capacity = water - x * liquor
        share = min(x * residue.F_mass / water_capacity, 1.0) if water_capacity > 0.0 else 1.0
        for ID in bulk_liquor:
            residue.imass[ID] = share * filtrate.imass[ID]
            filtrate.imass[ID] -= residue.imass[ID]
        co2.empty()
        co2.phase = "g"
        co2.imol["CO2"] = carbonate
        co2.T, co2.P = cake.T, cake.P

    def _design(self):
        super()._design()
        filtrate, _, _, residue = self.outs
        self._size_filter(self.leach_filter, sum(self._solids(residue).values()), (filtrate, residue))


class ATTReePrecipitation(_ATTReeTank):
    """Precipitate dissolved REE and calcium from the LC1 filtrate."""

    line = "Oxalic acid precipitation tank"
    _N_ins = 3
    _N_outs = 2
    _units = {**_ATTReeTank._units, "Spent liquor TDS": "g/L",
              "Spent liquor non-HCl solutes": "g/L", "Spent liquor free HCl": "mol/L"}

    def _init(self, leach, oxalic_mol_per_kg_char,
              oxalate_solution_kg_per_kg_char, cake_moisture_wt_frac, oxalate_tau_h,
              REO_per_TREE, REE_molar_mass, oxalate_per_REE,
              scale_reagents_with_REE, reagent_excess, precipitate_wash_efficiency,
              requested_grade=None):
        super()._init(oxalate_tau_h, "oxalate_filter", cake_moisture_wt_frac)
        self.leach = leach
        self.oxalic_mol_per_kg_char = oxalic_mol_per_kg_char
        self.oxalate_solution_kg_per_kg_char = oxalate_solution_kg_per_kg_char
        self.REO_per_TREE = REO_per_TREE
        self.REE_molar_mass = REE_molar_mass
        self.oxalate_per_REE = oxalate_per_REE
        self.scale_reagents_with_REE = scale_reagents_with_REE
        self.reagent_excess = reagent_excess
        self.precipitate_wash_efficiency = precipitate_wash_efficiency
        self.requested_grade = requested_grade

    def _oxalic_kmolph(self, cake, solids_kgph):
        dose = self.oxalic_mol_per_kg_char * solids_kgph / 1e3
        if self.scale_reagents_with_REE:
            ree = float(cake.imass["REO"]) / self.REO_per_TREE / self.REE_molar_mass
            dose = max(dose, self.oxalate_per_REE * ree * self.reagent_excess)
        return dose

    def oxalate_water_demand_kgph(self, cake, solids_kgph):
        oxalic_mass = self._oxalic_kmolph(cake, solids_kgph) * cake.chemicals.OxalicAcid.MW
        return max(self.oxalate_solution_kg_per_kg_char * solids_kgph - oxalic_mass, 0.0)

    def _run(self):
        filtrate, ox, oxalate_water = self.ins
        roast, leachate = self.outs
        chems = filtrate.chemicals
        pool = {ID: float(filtrate.imol[ID]) for ID in self.dissolved_IDs}
        pool["Water"] += oxalate_water.imol["Water"]
        char_feed = self.leach.ins[0]
        dose = self._oxalic_kmolph(char_feed, sum(self._solids(char_feed).values()))
        ox.empty()
        ox.phase = "s"
        ox.imol["OxalicAcid"] = dose

        # 2 RECl3 + 3 H2C2O4 -> RE2(C2O4)3 + 6 HCl.
        ree_oxalate = pool["REEChloride"]
        ree_dose = 3.0 * ree_oxalate
        feed_ree_dose = 3.0 * float(char_feed.imol["REO"])
        self._stoich_ceiling = min(1.0, dose / feed_ree_dose) if feed_ree_dose else 1.0
        if ree_dose > dose + 1e-12:
            raise ValueError(f"{self.ID}: insufficient oxalic acid for the specified TREE recovery")
        pool["REEChloride"] = 0.0
        hcl_from_ree = 6.0 * ree_oxalate
        pool["HCl"] += hcl_from_ree

        # CaCl2 + H2C2O4 + H2O -> CaC2O4.H2O + 2 HCl.
        available_oxalate = max(dose - ree_dose, 0.0)
        calcium_limit = available_oxalate
        if self.requested_grade is not None:
            max_cao = ree_oxalate * chems.REO.MW * (1.0 / self.requested_grade - 1.0)
            calcium_limit = min(calcium_limit, max_cao / chems.CaO.MW)
        calcium = min(pool["CaCl2"], calcium_limit)
        self.calcium_precipitated_kmolph = calcium
        self.hcl_liberated_kmolph = hcl_from_ree + 2.0 * calcium
        pool["CaCl2"] -= calcium
        pool["HCl"] += 2.0 * calcium
        pool["Water"] -= calcium
        pool["OxalicAcid"] += max(available_oxalate - calcium, 0.0)

        for s in (roast, leachate):
            s.empty()
            s.phase = "l"
            s.T, s.P = filtrate.T, filtrate.P
        roast.imol["REEOxalate"] = ree_oxalate
        roast.imol["CalciumOxalateMonohydrate"] = calcium

        water_mass = pool["Water"] * chems.Water.MW
        water_per_dry = self.cake_moisture_wt_frac / (1.0 - self.cake_moisture_wt_frac)
        share_roast = min(roast.F_mass * water_per_dry / water_mass, 1.0) if water_mass else 0.0
        for ID, mol in pool.items():
            wash_retention = 1.0 if ID == "Water" else 1.0 - self.precipitate_wash_efficiency
            roast.imol[ID] = mol * share_roast * wash_retention
            leachate.imol[ID] = mol - roast.imol[ID]

    def _design(self):
        super()._design()
        roast, leachate = self.outs
        precipitate = float(roast.imass["CalciumOxalateMonohydrate"] + roast.imass["REEOxalate"])
        self._size_filter(self.oxalate_filter, precipitate, (roast, leachate))
        if leachate.F_vol:
            dissolved = sum(leachate.imass[ID] for ID in self.dissolved_IDs if ID != "Water")
            acid = float(leachate.imol["HCl"] / leachate.F_vol)
            self.design_results["Spent liquor TDS"] = dissolved / leachate.F_vol
            self.design_results["Spent liquor non-HCl solutes"] = (dissolved - leachate.imass["HCl"]) / leachate.F_vol
            self.design_results["Spent liquor free HCl"] = acid
            oxalate = float(leachate.imol["OxalicAcid"] / leachate.F_vol)
            # Ideal charge balance with complete HCl dissociation and
            # dilute-solution oxalic acid pKa values. No brine activities.
            if acid or oxalate:
                ka1, ka2 = 10.0**-1.25, 10.0**-4.27

                def charge(h):
                    oxalate_charge = oxalate * ka1 * (h + 2.0 * ka2) / (h*h + ka1 * (h + ka2))
                    return h - acid - oxalate_charge - 1e-14 / h

                proton = brentq(charge, 1e-7, acid + 2.0 * oxalate + 1e-7)
                self.design_results["Spent liquor ideal pH"] = -log10(proton)


class ATTReeRoaster(bst.Unit):
    """Oxidatively calcine the two oxalates and evaporate entrained cake water."""
    _N_ins = 2
    _N_outs = 2
    auxiliary_unit_names = ("heat_exchanger",)
    _F_BM_default = {"Rotary kiln": 2.06}
    _units = {"Feed solids": "t/d", "Kiln shell area": "m2"}

    def _init(self, temperature_K=1173.15, excess_air=0.2, heat_loss_fraction=0.45, area_m2_per_t_per_day=3.14,
              refractory_factor=2.0, solids_outlet_K=363.15, exhaust_K=473.15):
        self.excess_air = float(excess_air)
        self.heat_loss_fraction = float(heat_loss_fraction)
        self.area_m2_per_t_per_day = float(area_m2_per_t_per_day)
        self.refractory_factor = float(refractory_factor)
        self.solids_outlet_K = float(solids_outlet_K)
        self.exhaust_K = float(exhaust_K)
        _att_add_proxy_exchanger(self, "cooler")
        self.auxiliary("heat_exchanger", bst.HXutility, ins=bst.Stream(None), T=float(temperature_K), rigorous=False, heat_only=True,
                       heat_transfer_efficiency=1.0 / (1.0 + self.heat_loss_fraction))

    def _run(self):
        feed, air = self.ins
        prod, exhaust = self.outs
        prod.copy_like(feed)
        exhaust.empty()
        exhaust.phase = "g"
        calcium = float(feed.imol["CalciumOxalateMonohydrate"])
        ree = float(feed.imol["REEOxalate"])
        free_acid = float(feed.imol["OxalicAcid"])
        # CaC2O4.H2O + 0.5 O2 -> CaO + 2 CO2 + H2O.
        # RE2(C2O4)3 + 1.5 O2 -> RE2O3 + 6 CO2.
        oxalate = calcium + 3.0 * ree + free_acid
        n_o2 = 0.5 * oxalate
        prod.imol["CaO"] += calcium
        prod.imol["REO"] += ree
        for ID in ("CalciumOxalateMonohydrate", "REEOxalate", "OxalicAcid", "Water", "HCl"):
            prod.imol[ID] = 0.0
        o2_air = n_o2 * (1.0 + self.excess_air)
        air.empty()
        air.phase = "g"
        air.imol["Oxygen"] = o2_air
        air.imol["Nitrogen"] = o2_air * 79.0 / 21.0
        air.T, air.P = 298.15, 101325.0
        exhaust.imol["CO2"] = 2.0 * oxalate
        self.reaction_water_kgph = (calcium + free_acid) * feed.chemicals.Water.MW
        exhaust.imass["Water"] = float(feed.imass["Water"]) + self.reaction_water_kgph
        exhaust.imol["HCl"] = feed.imol["HCl"]
        exhaust.imol["Nitrogen"] = air.imol["Nitrogen"]
        exhaust.imol["Oxygen"] = o2_air - n_o2
        prod.phase = "s"
        prod.T, exhaust.T = self.solids_outlet_K, self.exhaust_K
        prod.P = exhaust.P = feed.P

    def _design(self):
        feed, air = self.ins
        prod, exhaust = self.outs
        duty = float(prod.Hnet + exhaust.Hnet - feed.Hnet - air.Hnet)
        self.enthalpy_reference_correction_kJph = (
            -feed.imol["HCl"] * (_HCL_AQUEOUS_HF - feed.chemicals.HCl.Hf)
            + prod.imol["CaCl2"] * (_CACL2_SOLID_HF - _CACL2_AQUEOUS_HF)
        )
        duty += self.enthalpy_reference_correction_kJph
        hx = self.heat_exchanger
        if duty > 0.0:
            hx.ins[0].copy_like(feed)
            hx.outs[0].copy_like(feed)
            hx.outs[0].T = hx.T
            hx.simulate(run=False, design_kwargs={"duty": duty})
        else:
            hx.baseline_purchase_costs.clear()
            if duty < 0.0:
                _att_proxy_exchanger(self, "cooler", duty, self.exhaust_K + 20.0, self.exhaust_K, hxn_ok=False)
        solids_tpd = float(feed.F_mass - feed.imass["Water"]) * 24.0 / 1e3
        self.design_results["Feed solids"] = solids_tpd
        self.design_results["Kiln shell area"] = self.area_m2_per_t_per_day * solids_tpd
        self.design_results["Net heat duty"] = duty
        self._units["Net heat duty"] = "kJ/hr"

    def _cost(self):
        area = self.design_results["Kiln shell area"]
        if area > 0.0:
            ratio = area / 1235.35
            self.baseline_purchase_costs["Rotary kiln"] = 0.52 * 2268000.0 * bst.CE / 525.4 * ratio ** 0.6 * self.refractory_factor
            self.add_power_utility(938.866 * ratio ** 0.6)


class ATTRoasterCarbonation(bst.MixTank):
    """Cooled, lime-slurry contactor for RO1 gas, with a separate vent."""

    line = "Roaster exhaust carbonation"
    _N_ins = 2
    _ins_size_is_fixed = True
    _N_outs = 2
    _units = {**bst.MixTank._units, "Net heat duty": "kJ/hr"}

    def _init(self, temperature_K, pressure_drop_Pa, blower_efficiency,
              co2_capture, lime_excess, tau_h, prepare_lime=None):
        super()._init(tau=tau_h)
        self.temperature_K = temperature_K
        self.pressure_drop_Pa = pressure_drop_Pa
        self.blower_efficiency = blower_efficiency
        self.co2_capture = co2_capture
        self.lime_excess = lime_excess
        self.prepare_lime = prepare_lime
        _att_add_proxy_exchanger(self, "cooler")
        _att_add_proxy_exchanger(self, "heater")

    def _run(self):
        gas, lime = self.ins
        vent, solids = self.outs
        captured = self.co2_capture * float(gas.imol["CO2"])
        _set_lime_stream(lime, self.lime_excess * captured, self.prepare_lime)
        vent.copy_like(gas)
        solids.copy_like(lime)
        vent.T = solids.T = self.temperature_K
        solids.P = gas.P
        vent.imol["CO2"] -= captured
        solids.imol["CaOH2"] -= captured
        solids.imol["CaCO3"] += captured
        # Any trace HCl from the cake uses the residual lime capacity.
        hcl = min(float(gas.imol["HCl"]), 2.0 * float(solids.imol["CaOH2"]))
        vent.imol["HCl"] -= hcl
        solids.imol["CaOH2"] -= hcl / 2.0
        solids.imol["CaCl2"] += hcl / 2.0
        # The cooled vent is at most saturated. Condensate stays in the cake.
        total_water = gas.imol["Water"] + lime.imol["Water"] + captured + hcl
        dry_gas = vent.F_mol - vent.imol["Water"]
        y_water = gas.chemicals.Water.Psat(vent.T) / vent.P
        vent.imol["Water"] = min(total_water, dry_gas * y_water / (1.0 - y_water))
        solids.imol["Water"] = total_water - vent.imol["Water"]

    def _design(self):
        vent, solids = self.outs
        self.design_results["Residence time"] = self.tau
        # Screen the vessel on combined gas/slurry throughput. No rate-based
        # interfacial area or internals correlations are available here.
        self.design_results["Total volume"] = self.tau * (vent.F_vol + solids.F_vol) / self.V_wf
        # Size the auxiliary on the total flow once, independent of the
        # number of parallel vessels selected for the contactor.
        for name in self.auxiliary_unit_names:
            self.parallel[name] = 1
        duty = sum(s.Hnet for s in self.outs) - sum(s.Hnet for s in self.ins)
        self.design_results["Net heat duty"] = duty
        T = self.temperature_K
        if duty < 0.0:
            _att_proxy_exchanger(self, "cooler", duty, T + 10.0, T, hxn_ok=False)
        elif duty > 0.0:
            _att_proxy_exchanger(self, "heater", duty, T, T + 10.0, hxn_ok=False)

    def _cost(self):
        super()._cost()
        blower_kW = self.pressure_drop_Pa * self.ins[0].F_vol / (3.6e6 * self.blower_efficiency)
        # BioSTEAM multiplies the main unit power by its vessel count.
        self.power_utility.consumption += blower_kW / self.parallel.get("self", 1)


def close_att_u2_balance(feed_atoms, fixed_atoms, specified_gas_kmolph, species_atoms, lumped_atoms):
    """
    Specified-yield U2 closure: the gas yields are inputs and are never
    changed. Carbon that is not in the specified gases or the carbonate (the
    residual carbon) leaves as the lumped residual product CH_aO_b, a
    stoichiometric surrogate (not measured char). a is the H/C of the two
    basis species in ``lumped_atoms`` ({ID: atoms}, end members b = 0 and
    b = 2); the product water closes H and b closes O, so C, H and O (and with
    them mass and electrons) all balance. Requires water >= 0 and 0 <= b <= 2,
    otherwise it raises (nothing is forced). A carbon deficit (the specified
    gases and carbonate hold more C than the feed) leaves no residue and the
    water closes O.

    Returns (gas kmol/h by species, residual product kmol/h by species, product
    water kmol/h, scale factor 1.0).
    """
    gas = dict(specified_gas_kmolph)
    fixed = dict(fixed_atoms)
    for ID, kmolph in gas.items():
        for element, n in species_atoms[ID].items():
            fixed[element] = fixed.get(element, 0.0) + n * kmolph
    remaining_C = feed_atoms.get("C", 0.0) - fixed.get("C", 0.0)
    if remaining_C > 0.0:
        (ID0, atoms0), (ID2, atoms2) = sorted(lumped_atoms.items(), key=lambda kv: kv[1].get("O", 0.0))
        a = atoms0.get("H", 0.0) / atoms0["C"]
        if abs(atoms2.get("H", 0.0) / atoms2["C"] - a) > 1e-12 or atoms0.get("O", 0.0) != 0.0:
            raise ValueError("lumped_atoms must be two CH_a end members with b = 0 and b > 0 at the same H/C.")
        b_max = atoms2["O"] / atoms2["C"]
        water_kmolph = (feed_atoms.get("H", 0.0) - fixed.get("H", 0.0) - a * remaining_C) / 2.0
        b = (feed_atoms.get("O", 0.0) - fixed.get("O", 0.0) - water_kmolph) / remaining_C
        if water_kmolph < 0.0 or not 0.0 <= b <= b_max:
            raise RuntimeError(
                f"Lumped residual closure infeasible: product water {water_kmolph:.6g} kmol/h, "
                f"O/C of the residue {b:.6g} (allowed 0-{b_max:g}); nothing is forced."
            )
        x2 = b / b_max * remaining_C / atoms2["C"]
        x0 = (remaining_C - x2 * atoms2["C"]) / atoms0["C"]
        return gas, {ID0: x0, ID2: x2}, water_kmolph, 1.0
    water_kmolph = feed_atoms.get("O", 0.0) - fixed.get("O", 0.0)
    if water_kmolph < 0.0:
        raise RuntimeError(
            f"The specified gas slate cannot be produced from this feed: the oxygen balance "
            f"gives product water {water_kmolph:.6g} kmol/h."
        )
    return gas, {}, water_kmolph, 1.0


class ATTReactor(bst.Unit, PressureVessel):
    """
    Alkaline thermal treatment (ATT) reactor for Sargassum.

    The baseline case is Ni-CatATT_1to1 (ATT Scenario 1). The NaOH loading
    is set by the flowsheet (kg NaOH per kg DRY Sargassum, M1); the gas
    yields are per g DAF of this reactor's own feed. NaOH-to-Na2CO3
    conversion follows att.yaml (workbook: complete).

    The gas yields are specified (att.yaml: measured Ni-CatATT 1:1 slate) and
    never changed. C, O and Na are closed: carbon beyond the specified gases
    and the carbonate leaves as the lumped residual product CH_aO_b (an
    assumed surrogate), and the product water closes hydrogen. Hydrogen is
    a check, not an unknown; an excess of H in the identified products
    (unresolved balance) is warned about and reported as FAIL. N and S are
    not followed (they stay in an inert N/S residue). ``balance_checks`` reports (i) whether the
    NaOH can absorb the CO2 generated and (ii) whether the products respect
    the electron, mass and energy balances of the feed.

    The process heat duty is Hnet(outlets) - Hnet(inlet) and therefore
    includes the reaction enthalpy. The organic feed's formation enthalpy is
    re-referenced to the HHV in att.yaml, and the dissolved NaOH in the
    feed is corrected to the NaOH(aq) electrolyte enthalpy
    (``aqueous_feed_enthalpy_correction_kJph``, set by the flowsheet).

    Notes
    -----
    The heat supplied to the reactor is a natural-gas furnace (a heat utility of this unit, costed in ``_cost`` with
    the Seider et al. fired-heater correlation that ``bst.HXutility`` uses) and the hold-up vessel is a vertical
    pressure vessel (``_design``). Material: Inconel-600 (cost factor), assumed for the hot, high-salt caustic feed
    (user decision 2026-11-04); stainless steel may not be sufficient. BioSTEAM has no density for Inconel, so the
    wall weight is computed with stainless steel 316. The vertical vessel is a placeholder reactor type.
    This is a reduced-order, data-reconciled yield model, not a kinetic or
    mechanistic reaction model.
    """

    gas_closure_method = "specified_yields"     # the gas yields are inputs and are never changed
    residual_carbon_fate = "lumped"             # residual carbon leaves as the lumped residual product CH_aO_b

    _N_ins = 2          # [0] feed, [1] PSA tail gas: fuel gas burned in the U2 furnace (empty without a PSA)
    _N_outs = 2

    _F_BM_default = {"Furnace": 2.19, "Vertical pressure vessel": 4.16, "Platform and ladders": 1.0}
    _units = {"Pressure": "psi", "Diameter": "ft", "Length": "ft", "Wall thickness": "in", "Weight": "lb"}

    def _init(
        self,
        target_temperature_K=_ATT["target_temperature_K"],
        heat_loss_fraction=_ATT["heat_loss_fraction"],
        sargassum_feed=None,
        extra_inorganic_solutes=(),
    ):
        self.sargassum_feed = sargassum_feed
        self._inert_feed_IDs = ("Ash", "NaCl", "KCl", "REO", *extra_inorganic_solutes)
        self.target_temperature_K = float(
            target_temperature_K
        )
        self.heat_loss_fraction = float(
            heat_loss_fraction
        )

        if self.heat_loss_fraction < 0.0:
            raise ValueError(
                "heat_loss_fraction must be non-negative."
            )

        # A 5% heat-loss assumption is defined here as:
        #
        #     Q_utility = Q_process * (1 + heat_loss_fraction)
        #
        # HXutility uses heat-transfer efficiency, therefore:
        #
        #     efficiency = Q_process / Q_utility
        #                = 1 / (1 + heat_loss_fraction)
        self.heat_transfer_efficiency = (
            1.0 / (1.0 + self.heat_loss_fraction)
        )

        self.case_name = _ATT["baseline_case"]
        self.case_data = _ATT["cases"][self.case_name]

        # Dose of the case [kg NaOH/kg dry Sargassum]; applied by the
        # flowsheet (M1), kept here for reporting.
        self.naoh_kg_per_kg_dry = float(
            self.case_data["naoh_kg_per_kg_dry"]
        )

        self.reported_gas_yield_mmol_per_g_daf = dict(
            self.case_data[
                "gas_yield_mmol_per_g_daf"
            ]
        )

        self.ignored_reported_gas_yields = dict(
            self.case_data.get(
                "ignored_reported_gas_yields_mmol_per_g_daf",
                {},
            )
        )

        balance = _ATT["material_balance"]

        self.naoh_to_na2co3_conversion = float(
            balance["naoh_to_na2co3_conversion"]
        )

        # Basis species of the lumped residual product.
        self.lumped_residue_IDs = tuple(balance["lumped_residue"]["species"])
        self.lumped_residue_H_per_C = float(balance["lumped_residue"]["H_per_C"])
        self.heteroatom_IDs = dict(balance["heteroatom_species"])

        self.enforce_full_elemental_balance = bool(
            balance["enforce_full_elemental_balance"]
        )

        self.feed_HHV_MJ_per_kg_daf = float(
            _ATT["energy_basis"]["feed_HHV_MJ_per_kg_daf"]
        )

        # Electrolyte enthalpy correction of the aqueous NaOH in the feed
        # [kJ/h]; set by the flowsheet (see aqueous_naoh_enthalpy_correction_kJph).
        self.aqueous_feed_enthalpy_correction_kJph = 0.0

        if not (
            0.0 <= self.naoh_to_na2co3_conversion <= 1.0
        ):
            raise ValueError(
                "naoh_to_na2co3_conversion must be between 0 and 1."
            )

        # Reactor vessel (hold-up volume): costed with the pressure-vessel correlation in _design(); its volume
        # follows the feed. BioSTEAM has no density for most alloys: the wall is sized with SS316 and the material
        # factor of the specified alloy is applied.
        cfg = _EQUIPMENT["U2_vessel"]
        self.vessel_length_to_diameter = float(cfg["length_to_diameter"])
        self.vessel_type = "Vertical"
        self.vessel_material = "Stainless steel 316"
        self.F_M["Vertical pressure vessel"] = pressure_vessel_material_factors[cfg["material"]]

    def _run(self):
        feed = self.ins[0]
        gas, residue = self.outs

        # ----------------------------------------------------------
        # Feed basis
        # ----------------------------------------------------------
        # Use the conditioned presscake before M1 adds recycled salts.
        sargassum = feed if self.sargassum_feed is None else self.sargassum_feed
        dry_sargassum_kgph = sum(
            float(sargassum.imass[ID])
            for ID in _SARGASSUM_DRY_IDS
        )

        ash_kgph = sum(float(sargassum.imass[ID]) for ID in _SARGASSUM_ASH_IDS)

        daf_sargassum_kgph = max(
            dry_sargassum_kgph - ash_kgph,
            0.0,
        )

        self._dry_sargassum_kgph = (
            dry_sargassum_kgph
        )
        self._daf_sargassum_kgph = (
            daf_sargassum_kgph
        )
        self._feed_water_kgph = float(
            feed.imass["Water"]
        )
        self._feed_naoh_kgph = float(
            feed.imass["NaOH"]
        )

        gas.empty()
        residue.empty()

        gas.phase = "g"
        residue.phase = "s"

        gas.T = self.target_temperature_K
        residue.T = self.target_temperature_K
        gas.P = feed.P
        residue.P = feed.P

        # ----------------------------------------------------------
        # 1. Fixed (non-gas) outlets: inert ash, Na2CO3/NaOH from the
        #    specified conversion, and feed N/S retained in the char.
        # ----------------------------------------------------------
        for ID in self._inert_feed_IDs:
            residue.imass[ID] = float(feed.imass[ID])

        sodium_kmolph = float(feed.imol["NaOH"] + 2.0 * feed.imol["Na2CO3"])    # NaCl is not a NaOH source
        na2co3_kmolph = (
            0.5 * sodium_kmolph * self.naoh_to_na2co3_conversion
        )
        residue.imol["Na2CO3"] = na2co3_kmolph
        residue.imol["NaOH"] = sodium_kmolph - 2.0 * na2co3_kmolph

        chemicals = feed.chemicals
        inorganic_IDs = ("Water", "NaOH", "Na2CO3", *self._inert_feed_IDs)
        organic_IDs = tuple(
            chemical.ID for chemical in chemicals
            if chemical.ID not in inorganic_IDs
            and float(feed.imol[chemical.ID]) > 0.0
        )
        for ID in organic_IDs:
            if "C" not in chemicals[ID].atoms:
                raise RuntimeError(
                    f"U2 feed species {ID!r} is not an organic feed "
                    "component; extend the U2 balance before using it."
                )

        def atoms_of(flows):
            totals = {}
            for ID, kmolph in flows.items():
                for element, n in chemicals[ID].atoms.items():
                    totals[element] = totals.get(element, 0.0) + n * kmolph
            return totals

        def flows_of(*streams):
            flows = {}
            for stream in streams:
                for chemical in chemicals:
                    kmolph = float(stream.imol[chemical.ID])
                    if kmolph != 0.0:
                        flows[chemical.ID] = flows.get(chemical.ID, 0.0) + kmolph
            return flows

        feed_atoms = atoms_of(flows_of(feed))
        inert_atoms = atoms_of({ID: float(feed.imol[ID]) for ID in self._inert_feed_IDs})
        for element, ID in self.heteroatom_IDs.items():
            residue.imol[ID] = feed_atoms.get(element, 0.0) - inert_atoms.get(element, 0.0)

        # ----------------------------------------------------------
        # 2. Measured gas yields (mmol/g daf = mol/kg daf -> kmol/h).
        #    Gas 4 is ignored.
        # ----------------------------------------------------------
        measured_gas_kmolph = {
            ID: float(y) * daf_sargassum_kgph / 1000.0
            for ID, y in self.reported_gas_yield_mmol_per_g_daf.items()
        }

        # ----------------------------------------------------------
        # 3. Close C with the specified gases, the carbonate and the
        #    lumped residual product CH_aO_b: b closes O while water
        #    closes H. The specified gases are never changed.
        # ----------------------------------------------------------
        fixed_atoms = atoms_of(flows_of(residue))
        species_atoms = {ID: chemicals[ID].atoms for ID in measured_gas_kmolph}
        lumped_atoms = {ID: chemicals[ID].atoms for ID in self.lumped_residue_IDs}
        for ID, a in lumped_atoms.items():
            if abs(a.get("H", 0.0) / a["C"] - self.lumped_residue_H_per_C) > 1e-12:
                raise ValueError(f"{ID} has H/C {a.get('H', 0.0) / a['C']}, not lumped_residue.H_per_C "
                                 f"{self.lumped_residue_H_per_C} (att.yaml).")
        model_gas_kmolph, residue_kmolph, water_kmolph, scale = close_att_u2_balance(
            feed_atoms, fixed_atoms, measured_gas_kmolph, species_atoms, lumped_atoms,
        )
        gas_atoms = atoms_of(model_gas_kmolph)

        for ID, kmolph in model_gas_kmolph.items():
            gas.imol[ID] = kmolph
        gas.imol["Water"] = water_kmolph
        for ID, kmolph in residue_kmolph.items():
            residue.imol[ID] = kmolph
        self._residual_product_IDs = tuple(residue_kmolph)
        residual_C = sum(kmolph * chemicals[ID].atoms["C"] for ID, kmolph in residue_kmolph.items())
        residual_O = sum(kmolph * chemicals[ID].atoms.get("O", 0.0) for ID, kmolph in residue_kmolph.items())
        residual_H = sum(kmolph * chemicals[ID].atoms.get("H", 0.0) for ID, kmolph in residue_kmolph.items())
        self._residual_carbon_kmolph = residual_C
        # Lumped formula CH_aO_b of the residual product (per C), as solved.
        self._residual_product_formula = ({"C": 1.0, "H": residual_H / residual_C, "O": residual_O / residual_C}
                                          if residual_C > 0.0 else {})

        # ----------------------------------------------------------
        # 4. Verification and reporting.
        # ----------------------------------------------------------
        out_atoms = atoms_of(flows_of(gas, residue))
        atomic_balance_errors = {
            element: out_atoms.get(element, 0.0) - feed_atoms.get(element, 0.0)
            for element in set(feed_atoms) | set(out_atoms)
        }
        tolerance = 1e-9 * max(1.0, max(map(abs, feed_atoms.values())))
        # Unresolved elemental residuals (outlet - inlet, kmol/h): only oxygen
        # may remain, and only within 2 % of the organic oxygen of the feed
        # (otherwise the specified slate violates the electron/mass balance).
        self._unresolved_element_kmolph = {
            element: error for element, error in atomic_balance_errors.items()
            if abs(error) > tolerance
        }
        organic_atoms_feed = {
            e: sum(float(feed.imol[ID]) * chemicals[ID].atoms.get(e, 0.0) for ID in organic_IDs)
            for e in ("C", "O")
        }
        organic_atoms_feed["H"] = sum(
            float(feed.imol[ID]) * chemicals[ID].atoms.get("H", 0.0) for ID in organic_IDs
        )
        # The identified products may hold LESS hydrogen/reducing power than the
        # feed (the rest is in unidentified products), never more. An excess
        # is kept as an explicit, unresolved residual (warning + FAIL in
        # balance_checks); no product is added or removed to hide it.
        bad = {}
        self._hydrogen_excess_kmolph = 0.0
        for e, v in self._unresolved_element_kmolph.items():
            if e == "H":
                if v > 0.005 * organic_atoms_feed["H"]:
                    self._hydrogen_excess_kmolph = v
            elif e == "C":
                if abs(v) > 0.02 * organic_atoms_feed["C"]:
                    bad[e] = v
            else:
                bad[e] = v
        if self._hydrogen_excess_kmolph:
            from warnings import warn
            warn(f"U2: UNRESOLVED balance: the identified products (measured gases, residual product, water) hold "
                 f"{self._hydrogen_excess_kmolph * 1e3 / daf_sargassum_kgph:.2f} mmol H/g daf more hydrogen "
                 f"than the feed; reported in balance_checks(), not corrected.", RuntimeWarning, stacklevel=2)
        if bad:
            raise RuntimeError(
                "The specified gas slate violates the elemental/electron balance of the feed "
                "(identified products hold more hydrogen than the feed, a carbon mismatch beyond 2 %, "
                f"or another element): {bad}; all residuals {self._unresolved_element_kmolph}."
            )

        def available_electrons(atoms):
            # Reference states CO2, H2O and NH3; Na+ and Ca2+ are redox-inert.
            return (4.0 * atoms.get("C", 0.0) + atoms.get("H", 0.0)
                    - 2.0 * atoms.get("O", 0.0) - 3.0 * atoms.get("N", 0.0))

        organic_atoms = atoms_of(
            {ID: float(feed.imol[ID]) for ID in organic_IDs}
        )
        measured_gas_electrons = available_electrons(atoms_of(measured_gas_kmolph))
        char_solid_atoms = atoms_of(
            {ID: float(residue.imol[ID])
             for ID in (*self._residual_product_IDs, *self.heteroatom_IDs.values())}
        )

        self._organic_atoms_kmolph = organic_atoms
        self._measured_gas_kmolph = measured_gas_kmolph
        self._gas_scale_factor = scale
        # Gas yields as specified (scale factor 1.0 kept for the reports).
        self._model_gas_kmolph = model_gas_kmolph
        self._model_gas_yield_mmol_per_g_daf = {
            ID: kmolph * 1000.0 / daf_sargassum_kgph
            for ID, kmolph in model_gas_kmolph.items()
        }
        self._redox_balance_kmol_e_per_h = {
            "feed_organics": available_electrons(organic_atoms),
            "measured_gases": measured_gas_electrons,
            "model_gases": available_electrons(gas_atoms),
            "char": available_electrons(char_solid_atoms),
        }
        # Residual product (lumped residue or char) plus the N/S residue.
        self._char_kgph = sum(
            float(residue.imass[ID])
            for ID in (*self._residual_product_IDs, *self.heteroatom_IDs.values())
        )
        self._char_carbon_fraction_of_feed_organic_C = (
            residual_C / organic_atoms["C"]
        )
        self._product_water_kgph = float(gas.imass["Water"])
        self._net_water_formation_kmolph = (
            water_kmolph - float(feed.imol["Water"])
        )

        self._mass_in_kgph = float(feed.F_mass)
        self._mass_out_kgph = float(gas.F_mass + residue.F_mass)
        self._mass_balance_error_kgph = self._mass_out_kgph - self._mass_in_kgph
        self._mass_balance_error_fraction = (
            self._mass_balance_error_kgph / self._mass_in_kgph
            if self._mass_in_kgph > 0.0 else 0.0
        )
        self._atomic_balance_errors_kmolph = atomic_balance_errors
        self._max_atomic_balance_error_kmolph = max(map(abs, atomic_balance_errors.values()), default=0.0)
        self._elemental_balance_enforced = not self._unresolved_element_kmolph
        c_residual = self._unresolved_element_kmolph.get("C", 0.0)
        h_residual = self._unresolved_element_kmolph.get("H", 0.0)
        status = (f"C/O/Na closed with the specified gas slate (extra closure CO2 "
                  f"{(model_gas_kmolph['CO2'] - measured_gas_kmolph['CO2']) * 1000.0 / daf_sargassum_kgph:.2f} mmol/g daf); "
                  f"residuals (outlet - inlet): C {c_residual * 1000.0 / daf_sargassum_kgph:+.3f}, "
                  f"H {h_residual * 1000.0 / daf_sargassum_kgph:+.3f} mmol/g daf (unidentified H products).")
        self._elemental_balance_status = status

        if dry_sargassum_kgph > 0.0:
            self._reported_product_mol_per_kg_dry = {
                ID: kmolph * 1000.0 / dry_sargassum_kgph
                for ID, kmolph in measured_gas_kmolph.items()
            }
            self._balanced_product_mol_per_kg_dry = {
                ID: float(gas.imol[ID]) * 1000.0 / dry_sargassum_kgph
                for ID in (*measured_gas_kmolph, "Water")
            }
            self._balanced_product_mol_per_kg_dry["Na2CO3"] = (
                na2co3_kmolph * 1000.0 / dry_sargassum_kgph
            )
        else:
            self._reported_product_mol_per_kg_dry = {}
            self._balanced_product_mol_per_kg_dry = {}

    def _make_thermal_state(
        self,
        feed,
        IDs,
        phase,
        T,
    ):
        """
        Build an unregistered ThermoSteam stream for enthalpy accounting.
        """
        stream = tmo.Stream(
            None,
            T=T,
            P=feed.P,
            phase=phase,
            thermo=feed.thermo,
        )

        for ID in IDs:
            amount = float(feed.imol[ID])
            if amount:
                stream.imol[ID] = amount

        return stream

    def _calculate_thermodynamic_heat_duty(
        self,
    ):
        """
        Calculate ATT feed-heating duty from ThermoSteam enthalpies.

        Feed water is heated from the actual mixer temperature, vaporized,
        and superheated to the ATT temperature. Dry Sargassum remains in
        the solid phase. NaOH is represented as a liquid sensible-heat
        load after evaporation of its associated solution water.
        """
        feed = self.ins[0]
        T_in = float(feed.T)
        T_out = self.target_temperature_K

        # ----------------------------------------------------------
        # Water: liquid feed -> superheated vapor at ATT temperature
        # ----------------------------------------------------------
        water_in = self._make_thermal_state(
            feed,
            ("Water",),
            "l",
            T_in,
        )
        water_out = self._make_thermal_state(
            feed,
            ("Water",),
            "g",
            T_out,
        )
        water_duty_kJph = float(
            water_out.H - water_in.H
        )

        # ----------------------------------------------------------
        # Dry Sargassum: sensible heating as solids
        # ----------------------------------------------------------
        dry_in = self._make_thermal_state(
            feed,
            _SARGASSUM_DRY_IDS,
            "s",
            T_in,
        )
        dry_out = self._make_thermal_state(
            feed,
            _SARGASSUM_DRY_IDS,
            "s",
            T_out,
        )
        dry_duty_kJph = float(
            dry_out.H - dry_in.H
        )

        # ----------------------------------------------------------
        # NaOH: sensible heating of the nonvolatile alkali.
        #
        # The NaOH enters as an aqueous solution; solution water is
        # already included in the water evaporation duty above.
        # ----------------------------------------------------------
        naoh_in = self._make_thermal_state(
            feed,
            ("NaOH",),
            "l",
            T_in,
        )
        naoh_out = self._make_thermal_state(
            feed,
            ("NaOH",),
            "l",
            T_out,
        )
        naoh_duty_kJph = float(
            naoh_out.H - naoh_in.H
        )

        # ----------------------------------------------------------
        # Any additional feed components not covered above.
        # These are not expected in the present M1 definition, but this
        # keeps the energy accounting robust to later model extensions.
        # ----------------------------------------------------------
        covered_IDs = set(
            _SARGASSUM_DRY_IDS
        )
        covered_IDs.update(
            ("Water", "NaOH")
        )

        other_IDs = tuple(
            chemical.ID
            for chemical in feed.chemicals
            if (
                chemical.ID not in covered_IDs
                and abs(float(feed.imol[chemical.ID]))
                > 1e-16
            )
        )

        other_duty_kJph = 0.0

        if other_IDs:
            feed_phase = feed.phase
            if len(feed_phase) != 1:
                feed_phase = "l"

            other_in = self._make_thermal_state(
                feed,
                other_IDs,
                feed_phase,
                T_in,
            )
            other_out = self._make_thermal_state(
                feed,
                other_IDs,
                feed_phase,
                T_out,
            )
            other_duty_kJph = float(
                other_out.H - other_in.H
            )

        total_duty_kJph = (
            water_duty_kJph
            + dry_duty_kJph
            + naoh_duty_kJph
            + other_duty_kJph
        )

        return {
            "water": water_duty_kJph,
            "dry_sargassum": dry_duty_kJph,
            "naoh": naoh_duty_kJph,
            "other": other_duty_kJph,
            "total": total_duty_kJph,
        }

    def _feed_organic_Hf_correction_kJph(self):
        """
        Re-reference the formation enthalpy of the organic feed to the HHV
        in att.yaml (Hess's law: Hf = sum Hf[CO2, H2O(l), SO2] + HHV*mass;
        N leaves as N2). Returns Hf(HHV basis) - sum of pseudo-component Hf.
        """
        feed = self.ins[0]
        chemicals = feed.chemicals
        Hf_products = {"C": -393474.0, "H": -285825.0 / 2.0, "S": -296810.0}
        organic_IDs = [
            chemical.ID for chemical in chemicals
            if chemical.ID not in ("Water", "NaOH", "Na2CO3", *self._inert_feed_IDs)
            and float(feed.imol[chemical.ID]) > 0.0
        ]
        native_Hf_kJph = 0.0
        products_Hf_kJph = 0.0
        organic_kgph = 0.0
        for ID in organic_IDs:
            kmolph = float(feed.imol[ID])
            native_Hf_kJph += kmolph * chemicals[ID].Hf
            organic_kgph += float(feed.imass[ID])
            for element, n in chemicals[ID].atoms.items():
                products_Hf_kJph += kmolph * n * Hf_products.get(element, 0.0)
        HHV_Hf_kJph = (
            products_Hf_kJph + self.feed_HHV_MJ_per_kg_daf * 1e3 * organic_kgph
        )
        return HHV_Hf_kJph - native_Hf_kJph

    def _design(self):
        feed = self.ins[0]
        gas, residue = self.outs

        # Feed sensible/latent heating to the reactor temperature (kept as a
        # breakdown term; the process duty below is the full Hnet balance).
        duties = (
            self._calculate_thermodynamic_heat_duty()
        )

        hf_correction_kJph = self._feed_organic_Hf_correction_kJph()
        aqueous_correction_kJph = float(self.aqueous_feed_enthalpy_correction_kJph)
        inlet_Hnet_kJph = (
            float(feed.Hnet) + hf_correction_kJph + aqueous_correction_kJph
        )
        outlet_Hnet_kJph = float(gas.Hnet + residue.Hnet)
        heat_duty_kJph = outlet_Hnet_kJph - inlet_Hnet_kJph
        reaction_and_product_state_kJph = heat_duty_kJph - duties["total"]

        self._inlet_Hnet_kJph = inlet_Hnet_kJph
        self._outlet_Hnet_kJph = outlet_Hnet_kJph
        self._feed_Hf_HHV_correction_kJph = hf_correction_kJph
        self._aqueous_feed_correction_kJph = aqueous_correction_kJph
        self._feed_heating_duty_kJph = float(duties["total"])
        self._reaction_and_product_state_kJph = reaction_and_product_state_kJph

        if heat_duty_kJph < 0:
            raise RuntimeError(
                "U2 Hnet balance gives a net exothermic reactor "
                f"({heat_duty_kJph:.6g} kJ/h); the heating-utility "
                "representation would be invalid."
            )

        # Heat supply: the natural-gas furnace of this unit. The detailed phase-change duty is the full Hnet
        # balance above; the heat-loss allowance enters through the heat-transfer efficiency.
        T_in = float(feed.T)
        self.add_heat_utility(heat_duty_kJph, T_in, max(self.target_temperature_K, T_in),
                              heat_transfer_efficiency=self.heat_transfer_efficiency, hxn_ok=True)

        cfg = _EQUIPMENT["U2_vessel"]
        volume_m3 = float(feed.F_mass) / cfg["density_kg_per_m3"] * cfg["tau_h"] / cfg["fill_fraction"]
        D_m = (4.0 * volume_m3 / (pi * self.vessel_length_to_diameter)) ** (1.0 / 3.0)
        self._design_and_cost_pressure_vessel(
            101325.0, D_m, self.vessel_length_to_diameter * D_m, pressure_units="Pa", length_units="m")

        utility_heat_duty_kJph = sum(
            max(float(hu.duty), 0.0)
            for hu in self.heat_utilities
        )

        # PSA tail gas (ins[1]) is fuel for the furnace: its LHV x the burner efficiency replaces natural gas heat,
        # up to the furnace duty. The natural gas utility above stays the gross furnace duty (heat demand); the
        # purchased natural gas is that duty minus the tail gas heat (``natural_gas_purchased_duty_kJph``).
        tail = self.ins[1]
        eta_burner = float(_ATT_DATA["energy_sources"]["natural_gas"]["burner_efficiency"])
        burn = _ATT_DATA["gas_treatment"]["tail_gas_combustion"] == "offset_u2_natural_gas"
        tail_LHV_kJph = float(tail.LHV) if tail.F_mol else 0.0
        gross_ng_kJph = sum(max(float(hu.duty), 0.0) for hu in self.heat_utilities
                            if hu.agent is not None and hu.agent.ID == "natural_gas")
        self.tail_gas_LHV_kJph = tail_LHV_kJph
        self.tail_gas_heat_kJph = min(tail_LHV_kJph * eta_burner, gross_ng_kJph) if burn else 0.0
        self.natural_gas_gross_duty_kJph = gross_ng_kJph
        self.natural_gas_purchased_duty_kJph = gross_ng_kJph - self.tail_gas_heat_kJph

        heat_loss_kJph = max(
            utility_heat_duty_kJph - heat_duty_kJph,
            0.0,
        )

        self._water_heating_duty_kJph = (
            duties["water"]
        )
        self._dry_sargassum_heating_duty_kJph = (
            duties["dry_sargassum"]
        )
        self._naoh_heating_duty_kJph = (
            duties["naoh"]
        )
        self._other_heating_duty_kJph = (
            duties["other"]
        )

        # Keep this attribute name for compatibility with the existing
        # ATT energy-summary helper, but it is now thermodynamically
        # calculated rather than read from a fixed MJ/kg input.
        self._heat_duty_kJph = heat_duty_kJph
        self._thermal_power_kW = (
            heat_duty_kJph / 3600.0
        )

        self._heat_loss_kJph = (
            heat_loss_kJph
        )
        self._utility_heat_duty_kJph = (
            utility_heat_duty_kJph
        )
        self._utility_thermal_power_kW = (
            utility_heat_duty_kJph / 3600.0
        )

        self.design_results[
            "ATT water heating and evaporation duty"
        ] = duties["water"]

        self.design_results[
            "ATT dry Sargassum heating duty"
        ] = duties["dry_sargassum"]

        self.design_results[
            "ATT NaOH heating duty"
        ] = duties["naoh"]

        self.design_results[
            "ATT other-feed heating duty"
        ] = duties["other"]

        self.design_results[
            "ATT reaction and product-state enthalpy"
        ] = reaction_and_product_state_kJph

        self.design_results[
            "ATT feed Hf re-referenced to HHV"
        ] = hf_correction_kJph

        self.design_results[
            "ATT aqueous NaOH enthalpy correction"
        ] = aqueous_correction_kJph

        # Gas basis: specified yields and the oxygen check.
        self.design_results[
            "Hydrogen balance residual (unidentified products), outlet - inlet [mmol/g daf]"
        ] = self._unresolved_element_kmolph.get("H", 0.0) * 1000.0 / self._daf_sargassum_kgph
        self.design_results[
            "H2 yield, measured [mmol/g daf]"
        ] = float(self.reported_gas_yield_mmol_per_g_daf["H2"])
        self.design_results[
            "H2 yield, model [mmol/g daf]"
        ] = self._model_gas_yield_mmol_per_g_daf["H2"]

        self.design_results[
            "ATT thermodynamic process heat duty"
        ] = heat_duty_kJph

        self.design_results[
            "ATT thermodynamic thermal power"
        ] = self._thermal_power_kW

        self.design_results[
            "ATT heat loss"
        ] = heat_loss_kJph

        self.design_results[
            "ATT auxiliary utility heat duty"
        ] = utility_heat_duty_kJph

        self.design_results[
            "ATT auxiliary utility thermal power"
        ] = self._utility_thermal_power_kW


    def _cost(self):
        # Natural-gas furnace, as bst.HXutility costs a fuel-heated exchanger: Seider et al. fired-heater purchase
        # cost on the heat absorbed (Btu/h), bare-module factor 2.19 (_F_BM_default).
        duty = abs(self.net_duty)
        if duty <= 1e-12:
            return
        if not self.heat_utilities[0].agent.isfuel:
            raise RuntimeError("U2 heat must be supplied by a fuel-fired furnace.")
        self.baseline_purchase_costs["Furnace"] = compute_furnace_purchase_cost(duty * 0.947817, bst.CE)



def _att_u2_balance_checks(self):
    """
    Checks of the specified slate (call after the system is simulated):

    (i) NaOH capacity for CO2: CO2 generated = gas CO2 + CO2 captured as
        Na2CO3; capturing it all needs 2 NaOH per CO2.
    (ii) electrons: available electrons of the feed organics against the
        gases and residue; overall mass; and energy: the chemical energy of
        the product gases (HHV) must not exceed the feed HHV plus the
        process heat.
    (iii) diagnostics: C/H/O residuals, the electrons per residual-carbon
        atom that would close the balance, and the U2 duty, labeled
        PROVISIONAL while the elemental balance is unresolved.
    """
    daf = self._daf_sargassum_kgph
    gas, residue = self.outs
    feed = self.ins[0]
    chemicals = feed.chemicals
    co2_gas = float(gas.imol["CO2"])
    carbonate = float(residue.imol["Na2CO3"]) - float(feed.imol["Na2CO3"])   # formed in U2 (recycled carbonate excluded)
    co2_generated = co2_gas + carbonate
    naoh_available = float(feed.imol["NaOH"])
    naoh_required = 2.0 * co2_generated
    atoms = self._organic_atoms_kmolph
    e_feed = 4.0 * atoms.get("C", 0.0) + atoms.get("H", 0.0) - 2.0 * atoms.get("O", 0.0)   # C/H/O only
    e_out = sum(float(gas.imol[ID]) * v for ID, v in (("H2", 2.0), ("CH4", 8.0), ("CO", 2.0)))
    # Residual product: the lumped CH_aO_b surrogate (its basis species) or the char.
    res_IDs = getattr(self, "_residual_product_IDs", ())

    def e_of(a):
        return 4.0 * a.get("C", 0.0) + a.get("H", 0.0) - 2.0 * a.get("O", 0.0)

    e_char = sum(float(residue.imol[ID]) * e_of(chemicals[ID].atoms) for ID in res_IDs)
    res_kg = sum(float(residue.imass[ID]) for ID in res_IDs)
    formula = getattr(self, "_residual_product_formula", {})
    formula_txt = (f"CH{formula['H']:.4g}O{formula['O']:.4g}" if formula else "none")
    h_residual = self._unresolved_element_kmolph.get("H", 0.0)   # outlet - inlet [kmol H/h]
    h2 = chemicals["H2"]
    gas_HHV_kJph = sum(float(gas.imol[ID]) * chemicals[ID].HHV for ID in ("H2", "CH4", "CO"))
    feed_HHV_kJph = self.feed_HHV_MJ_per_kg_daf * 1e3 * daf
    heat_kJph = getattr(self, "_heat_duty_kJph", float("nan"))
    ratio = gas_HHV_kJph / (feed_HHV_kJph + max(heat_kJph, 0.0)) if feed_HHV_kJph > 0 else float("nan")
    # Diagnostics (ATT Scenario 1): elemental residuals with the standards _run applies (C within 2 % of the
    # organic C; O closed by the product water to round-off; H: no excess beyond 0.5 % of the organic H), the
    # available electrons per residual-carbon atom that would close the balance against those the residual
    # product carries, and the chemical energy of all fuel-like products (gases + residual product).
    errors = self._atomic_balance_errors_kmolph
    tolerance = 1e-9 * max(1.0, max(map(abs, self._organic_atoms_kmolph.values())))
    c_res, o_res = errors.get("C", 0.0), errors.get("O", 0.0)
    n_char_C = sum(float(residue.imol[ID]) * chemicals[ID].atoms["C"] for ID in res_IDs)
    e_per_C_needed = (e_feed - e_out) / n_char_C if n_char_C > 0.0 else float("nan")
    e_per_C_char = e_char / n_char_C if n_char_C > 0.0 else float("nan")
    char_HHV_kJph = sum(float(residue.imol[ID]) * chemicals[ID].HHV for ID in res_IDs)
    surrogate = True
    ratio_all = ((gas_HHV_kJph + char_HHV_kJph) / (feed_HHV_kJph + max(heat_kJph, 0.0))
                 if feed_HHV_kJph > 0 else float("nan"))
    unresolved = bool(getattr(self, "_hydrogen_excess_kmolph", 0.0))
    rows = [
        dict(check="NaOH available for CO2 capture [mmol/g daf]", value=naoh_available * 1e3 / daf, unit="mmol/g daf"),
        dict(check="NaOH needed to capture all CO2 generated [mmol/g daf]", value=naoh_required * 1e3 / daf, unit="mmol/g daf"),
        dict(check="CO2 captured as Na2CO3 / CO2 generated", value=carbonate / co2_generated if co2_generated else float("nan"),
             unit="-", status="SUFFICIENT" if naoh_available >= naoh_required - 1e-12 else "INSUFFICIENT (CO2 remains in the gas)"),
        dict(check="Electrons: feed organics, C/H/O [mmol/g daf]", value=e_feed * 1e3 / daf, unit="mmol e-/g daf"),
        dict(check="Electrons: identified gases [mmol/g daf]", value=e_out * 1e3 / daf, unit="mmol e-/g daf",
             status="PASS" if e_out <= 1.01 * e_feed else "FAIL"),
        dict(check="Reducing power left to unidentified products / feed", value=(e_feed - e_out) / e_feed, unit="-"),
        dict(check="Residual carbon fate (closure)", value=float("nan"), unit=self.residual_carbon_fate,
             status="PROVISIONAL" if surrogate else None),
        dict(check="Residual product formula per C (assumed surrogate, not measured)", value=formula.get("O", float("nan")),
             unit=formula_txt, status="ASSUMED" if surrogate else None),
        dict(check="Residual product [g/g daf]", value=res_kg / daf, unit="g/g daf"),
        dict(check="Residual product carbon / feed organic carbon", value=n_char_C / atoms["C"] if atoms.get("C") else float("nan"),
             unit="-"),
        dict(check="Electrons: identified gases + residual product [mmol/g daf]", value=(e_out + e_char) * 1e3 / daf,
             unit="mmol e-/g daf", status="PASS" if e_out + e_char <= 1.01 * e_feed else "FAIL"),
        dict(check="H residual, identified products - feed (+ = excess, unresolved) [mmol H/g daf]",
             value=h_residual * 1e3 / daf, unit="mmol H/g daf",
             status="FAIL (unresolved H excess)" if getattr(self, "_hydrogen_excess_kmolph", 0.0) else "PASS"),
        dict(check="H residual as H2 HHV (energy not backed by the feed) [kJ/g daf]",
             value=0.5 * h_residual * h2.HHV / daf / 1e3, unit="kJ/g daf"),
        dict(check="H residual as H2 LHV (energy not backed by the feed) [kJ/g daf]",
             value=0.5 * h_residual * h2.LHV / daf / 1e3, unit="kJ/g daf"),
        dict(check="Elemental residual C, products - feed [mmol C/g daf]", value=c_res * 1e3 / daf, unit="mmol C/g daf",
             status="PASS" if abs(c_res) <= 0.02 * atoms.get("C", 0.0) else "FAIL"),
        dict(check="Elemental residual O, products - feed [mmol O/g daf]", value=o_res * 1e3 / daf, unit="mmol O/g daf",
             status="PASS" if abs(o_res) <= tolerance else "FAIL"),
        dict(check="Electron residual, gases + residual product - feed organics [mmol e-/g daf]",
             value=(e_out + e_char - e_feed) * 1e3 / daf, unit="mmol e-/g daf",
             status="PASS" if e_out + e_char <= 1.01 * e_feed else "FAIL"),
        dict(check="Available electrons per residual-C atom needed for closure (residual product value in unit)",
             value=e_per_C_needed, unit=f"e-/C (residual product {e_per_C_char:.4g})",
             status="PASS" if n_char_C == 0.0 or e_per_C_needed >= e_per_C_char - 1e-9 else "FAIL (residual C must be more oxidized than the residual product)"),
        dict(check="Mass balance error / inlet", value=self._mass_balance_error_fraction, unit="-",
             status="PASS" if abs(self._mass_balance_error_fraction) <= 5e-3 else "FAIL"),
        dict(check="Product gas HHV / (feed HHV + process heat)", value=ratio, unit="-",
             status="PASS" if ratio == ratio and ratio <= 1.0 else "FAIL"),
        dict(check="Product gas + residual product HHV / (feed HHV + process heat)", value=ratio_all, unit="-",
             status="PASS" if ratio_all == ratio_all and ratio_all <= 1.0 else "FAIL"),
        dict(check="U2 process heat duty [MJ/kg dry]", value=heat_kJph / 1e3 / self._dry_sargassum_kgph, unit="MJ/kg dry",
             status=("PROVISIONAL (elemental balance unresolved)" if unresolved else
                     "PROVISIONAL (assumed residual-product composition and thermo)" if surrogate else "PASS")),
    ]
    return rows


ATTReactor.balance_checks = _att_u2_balance_checks


class CausticizationReactor(bst.Unit):
    """
    Causticization reactor for regenerating NaOH from sodium carbonate.

    Reaction
    --------
    Na2CO3 + Ca(OH)2 -> 2 NaOH + CaCO3

    Parameters
    ----------
    ins : tuple[stream, stream]
        Sodium-carbonate solution and Ca(OH)2 reagent.
    outs : stream
        Causticization slurry containing regenerated NaOH and CaCO3.
    conversion : float
        Fraction of Na2CO3 converted.
    lime_equiv : float
        Molar Ca(OH)2 supplied per stoichiometric requirement.
        1.0 corresponds to the stoichiometric amount.
    """

    _N_ins = 2
    _N_outs = 1

    def __init__(
        self,
        ID="",
        ins=None,
        outs=(),
        conversion=_ATT_DOWNSTREAM["causticization_conversion"],
        lime_equiv=_ATT_DOWNSTREAM["lime_equiv"],
        target_temperature_K=_ATT_DOWNSTREAM["causticization_temperature_K"],
        heat_loss_fraction=_ATT_DOWNSTREAM["heat_loss_fraction"],
        prepare_lime=None,
        slurry_transfer_pressure_rise_Pa=0.0,
        **kwargs,
    ):
        super().__init__(ID, ins, outs, **kwargs)

        self.conversion = float(conversion)
        self.lime_equiv = float(lime_equiv)
        if not 0.0 <= self.conversion <= self.lime_equiv:
            # The conversion applies to the Na2CO3 regardless of the lime, so a
            # lime dose below it would consume more Ca(OH)2 than is fed.
            raise ValueError(f"C1 conversion ({self.conversion}) must be within [0, lime_equiv={self.lime_equiv}].")
        self.target_temperature_K = float(target_temperature_K)
        self.heat_loss_fraction = float(heat_loss_fraction)
        self.prepare_lime = prepare_lime
        _att_add_proxy_exchanger(self, "heater", 1.0 / (1.0 + self.heat_loss_fraction))
        # Agitated reaction tank (holding time tau): BioSTEAM MixTank with its agitator power.
        tank = self.auxiliary("tank", bst.MixTank, ins=bst.Stream(None), tau=_EQUIPMENT["C1"]["tau_h"])
        self.register_auxiliary(tank, "tank")
        if slurry_transfer_pressure_rise_Pa:
            pump = self.auxiliary("slurry_pump", bst.Pump, ins=bst.Stream(None),
                                  P=101325.0 + slurry_transfer_pressure_rise_Pa)
            self.register_auxiliary(pump, "slurry_pump")

        self.reaction = tmo.Reaction(
            "Na2CO3 + CaOH2 -> 2 NaOH + CaCO3",
            reactant="Na2CO3",
            X=self.conversion,
        )

    def _run(self):
        carbonate_solution, lime = self.ins
        slurry = self.outs[0]

        # Determine the stoichiometric Ca(OH)2 requirement from Na2CO3 feed.
        na2co3_kmolph = float(carbonate_solution.imol["Na2CO3"])
        required_lime_kmolph = na2co3_kmolph * self.lime_equiv

        # Automatically dose Ca(OH)2.
        _set_lime_stream(lime, required_lime_kmolph, self.prepare_lime)
        slurry.T = self.target_temperature_K
        slurry.P = carbonate_solution.P

        # Combine carbonate solution and lime.
        slurry.mix_from((carbonate_solution, lime))

        # Apply causticization reaction.
        self.reaction.X = self.conversion
        self.reaction(slurry)

        slurry.T = self.target_temperature_K
        slurry.P = carbonate_solution.P

        self._required_lime_kmolph = required_lime_kmolph

    def _design(self):
        carbonate_solution, lime = self.ins
        slurry = self.outs[0]

        # C1_FORMATION_ENTHALPY_PATCH_20261009
        # ThermoSTEAM .H is sensible/phase enthalpy; .Hnet = H + Hf.
        # Reactants -> products changes chemical composition, so ignoring
        # formation enthalpy silently omits the reaction heat.
        # This assumes the chemical Hf reference and phase identities
        # in create_chemicals() are thermodynamically compatible.
        inlet_sensible_kJph = float(carbonate_solution.H + lime.H)
        outlet_sensible_kJph = float(slurry.H)
        inlet_formation_kJph = float(carbonate_solution.Hf + lime.Hf)
        outlet_formation_kJph = float(slurry.Hf)

        inlet_enthalpy_kJph = float(carbonate_solution.Hnet + lime.Hnet)
        outlet_enthalpy_kJph = float(slurry.Hnet)
        formation_term_kJph = outlet_formation_kJph - inlet_formation_kJph
        sensible_term_kJph = outlet_sensible_kJph - inlet_sensible_kJph

        # A missing Hf must NOT be interpreted as a zero reaction heat.
        # Check the four reaction species before using corrected duties.
        reaction_ids = ('Na2CO3', 'CaOH2', 'NaOH', 'CaCO3')
        import math
        missing_hf = tuple(
            ID for ID in reaction_ids
            if (slurry.chemicals[ID].Hf is None
                or not math.isfinite(float(slurry.chemicals[ID].Hf))
                or abs(float(slurry.chemicals[ID].Hf)) < 1.0)
        )
        if missing_hf:
            raise ValueError(
                f'C1 chemical Hf missing/zero/nonfinite: {missing_hf}. '
                'Supply consistent standard heats of formation first.'
            )
        if abs(formation_term_kJph) < 1e-9:
            raise ValueError(
                'C1 formation enthalpy change is zero; chemical Hf may be '
                'missing or inconsistent. Check create_chemicals() rather '
                'than returning a misleading sensible-only duty.'
            )

        # C1_AQUEOUS_REFERENCE_PATCH_20261009
        # True C1 inlet/outlet salts are dissolved in aqueous mother liquor.
        # Native Hf is keyed to isolated species, often pure solid phase.
        # Replace only the salt formation references by the CRC 298.15 K
        # infinite-dilution aqueous-ion standards, NOT by molten NaOH Hf.
        # Concentrated-solution enthalpy is NOT included. The historical
        # 90 C uncertainty screening is not a validated bound at 70 C
        # (att.yaml c1_energy_basis_status); the reference method is unchanged.
        from biorefineries.ATT.analyses.thermodynamics import from_reactor_streams
        aqueous_reference = from_reactor_streams(carbonate_solution, lime, slurry)
        heat_duty_kJph = aqueous_reference.phase_reference_corrected_delta_kJph
        # The recorded in/out enthalpies and formation term must use the
        # *same* new reference basis as the duty (no mixed-basis metadata).
        inlet_enthalpy_kJph += aqueous_reference.inlet_correction_kJph
        outlet_enthalpy_kJph += aqueous_reference.outlet_correction_kJph
        formation_term_kJph += aqueous_reference.delta_correction_kJph
        self.design_results['C1 reaction formation enthalpy contribution'] = formation_term_kJph
        self._native_Hnet_heat_kJph = aqueous_reference.uncorrected_Hnet_delta_kJph
        self._aqueous_reference_correction_kJph = aqueous_reference.delta_correction_kJph
        self._aqueous_reference_scope = aqueous_reference.provenance
        self._energy_basis = 'Hnet_with_298K_aqueous_ion_standard_reference__concentrated_solution_enthalpy_not_modelled'
        self.design_results['C1 aqueous phase-reference correction'] = aqueous_reference.delta_correction_kJph
        self.design_results['C1 native Hnet heat before aqueous correction'] = aqueous_reference.uncorrected_Hnet_delta_kJph
        self._formation_reaction_heat_kJph = formation_term_kJph
        self._sensible_phase_heat_kJph = sensible_term_kJph
        # Superseded by the aqueous reference scope above
        self.design_results['C1 reaction formation enthalpy contribution'] = formation_term_kJph
        self.design_results['C1 sensible and phase enthalpy contribution'] = sensible_term_kJph

        # Additional utility demand caused by heat loss.
        if heat_duty_kJph > 0:
            heat_loss_kJph = (
                heat_duty_kJph
                * self.heat_loss_fraction
            )
        else:
            heat_loss_kJph = 0.0

        utility_heat_duty_kJph = (
            heat_duty_kJph
            + heat_loss_kJph
        )

        # Register C1's calculated duty with BioSTEAM through an auxiliary
        # heater (water-equivalent proxy for the liquor, T_in -> T_out) that
        # is costed and can be matched by BioSTEAM's HeatExchangerNetwork.
        # The duty passed is the PROCESS duty (hu.unit_duty); the heat-loss
        # allowance enters through the heat-transfer efficiency, so it is not
        # counted twice. The duty lumps sensible heating and the (small)
        # reaction enthalpy.
        self.tank.ins[0].copy_like(self.outs[0])
        self.tank.simulate()
        pump = getattr(self, "slurry_pump", None)
        if pump is not None:
            # Use water properties at the actual slurry volume for pump cost and power.
            inlet = pump.ins[0]
            inlet.T, inlet.P = slurry.T, slurry.P
            inlet.imass["Water"] = slurry.F_vol * self.chemicals.Water.rho("l", inlet.T, inlet.P)
            pump.simulate()
        if abs(heat_duty_kJph) > 1e-12:
            mixed = bst.Stream(None)
            mixed.mix_from(self.ins)
            T_out = float(self.target_temperature_K)
            T_in = float(mixed.T)
            if abs(T_out - T_in) < 1.0:
                T_in = T_out - 1.0
            hx = _att_proxy_exchanger(self, "heater", heat_duty_kJph, T_in, T_out, hxn_ok=True)
            utility_heat_duty_kJph = sum(float(hu.duty) for hu in hx.heat_utilities)
            heat_loss_kJph = (
                utility_heat_duty_kJph - heat_duty_kJph
                if heat_duty_kJph > 0.0 else 0.0
            )
        else:
            utility_heat_duty_kJph = 0.0
            heat_loss_kJph = 0.0

        self._inlet_enthalpy_kJph = (
            inlet_enthalpy_kJph
        )
        self._outlet_enthalpy_kJph = (
            outlet_enthalpy_kJph
        )

        self._heat_duty_kJph = (
            heat_duty_kJph
        )
        self._thermal_power_kW = (
            heat_duty_kJph / 3600.0
        )

        self._heat_loss_kJph = (
            heat_loss_kJph
        )
        self._utility_heat_duty_kJph = (
            utility_heat_duty_kJph
        )
        self._utility_thermal_power_kW = (
            utility_heat_duty_kJph / 3600.0
        )

        self.design_results[
            "C1 inlet enthalpy"
        ] = inlet_enthalpy_kJph

        self.design_results[
            "C1 outlet enthalpy"
        ] = outlet_enthalpy_kJph

        self.design_results[
            "C1 net process heat duty"
        ] = heat_duty_kJph

        self.design_results[
            "C1 thermal power"
        ] = self._thermal_power_kW

        self.design_results[
            "C1 heat loss"
        ] = heat_loss_kJph

        self.design_results[
            "C1 utility heat duty"
        ] = utility_heat_duty_kJph

        self.design_results[
            "C1 utility thermal power"
        ] = self._utility_thermal_power_kW

# ======================================================================
# NaOH-Na2CO3-H2O recycle liquor: EC1 evaporator
# ======================================================================
_MW_NAOH = 39.997      # g/mol
_MW_NA2CO3 = 105.988   # g/mol
_LIQUOR_IDS = ("Water", "NaOH", "Na2CO3")
_PASSIVE_SALTS = ("NaCl", "KCl")      # soluble ash salts: carried through EC1 unchanged, removed in the crystallizer XL1


def _liquor_masses(stream, unit_ID, passive_salts=_PASSIVE_SALTS):
    other = {
        chemical.ID: float(stream.imass[chemical.ID])
        for chemical in stream.chemicals
        if chemical.ID not in _LIQUOR_IDS and chemical.ID not in passive_salts and float(stream.imass[chemical.ID]) != 0.0
    }
    if other:
        raise RuntimeError(
            f"{unit_ID}: the NaOH-Na2CO3-H2O liquor model cannot handle {other}."
        )
    return tuple(float(stream.imass[ID]) for ID in _LIQUOR_IDS)


def _solid_na2co3_kgph(stream):
    if stream.phases and "s" in stream.phases:
        return float(stream.imass["s", "Na2CO3"])
    return float(stream.imass["Na2CO3"]) if stream.phase == "s" else 0.0


def aqueous_naoh_enthalpy_correction_kJph(stream):
    """
    Enthalpy of the dissolved NaOH in ``stream`` as NaOH(aq) minus
    ThermoSTEAM's value [kJ/h].

    ThermoSTEAM represents dissolved NaOH as pure (subcooled molten) liquid
    NaOH. In reality dissolving solid NaOH releases the heat of solution
    (att.yaml downstream.naoh_heat_of_solution_kJ_per_kg, infinite dilution,
    the same reference as the C1 aqueous-ion basis), which has to be paid
    back when the NaOH leaves the solution in U2. A single constant is used,
    so the heat of concentration of the recycle liquor in EC1 is lumped into
    this term and is not charged to EC1 separately.
    """
    naoh = float(stream.imass["NaOH"])
    if naoh <= 0.0:
        return 0.0
    T = float(stream.T)
    NaOH = stream.chemicals["NaOH"]
    real = -naoh * _NAOH_HEAT_OF_SOLUTION_kJ_per_kg          # relative to solid NaOH
    native = naoh / _MW_NAOH * (NaOH.H("l", T) - NaOH.H("s", T))
    return real - native


class NaOHEvaporator(bst.Unit):
    """
    EC1: single-effect vacuum evaporator for the NaOH-Na2CO3-H2O recycle
    liquor, operated at a fixed boiling temperature, with Na2CO3 salting-out.

    Only water in excess of ``max_water_kgph`` is evaporated; that limit is
    set by the system so the liquor reaches the target NaOH/(NaOH + H2O)
    after the fresh aqueous-NaOH makeup (including its water) added in M1. If the liquor already
    holds less water, nothing is evaporated.

    Simple model (no electrolyte property correlations):
    * the vapor condenses at the boiling temperature minus a constant
      boiling-point elevation; the operating pressure is the water vapor
      pressure at that temperature;
    * process duty = latent heat of the evaporated water at the boiling
      temperature + sensible heat of the liquor; the heat of concentration
      and of Na2CO3 crystallization (together about 6 % of the duty) are
      neglected (see ``aqueous_naoh_enthalpy_correction_kJph``);
    * all but a fixed fraction of the Na2CO3 crystallizes (Na2CO3 is almost
      insoluble in concentrated caustic) and stays in the slurry;
    * vapor is condensed at its saturation temperature (cooling utility).

    The concentrate is returned at 1 atm by its extraction pump, whose
    work (<0.1 W at 1 kg/h dry feed) is neglected. Vacuum-system power
    and equipment cost are not modeled.

    outs: [0] slurry concentrate (l + s), [1] condensate.
    """

    line = "NaOH evaporator"
    _N_ins = 1
    _N_outs = 2

    def _init(self, T, heat_loss_fraction, max_water_kgph=float("inf"),
              boiling_point_elevation_K=None, na2co3_dissolved_fraction=None, extra_inorganic_solutes=()):
        self.T = float(T)
        self.heat_loss_fraction = float(heat_loss_fraction)
        _att_add_proxy_exchanger(self, "evaporator", 1.0 / (1.0 + self.heat_loss_fraction))
        _att_add_proxy_exchanger(self, "condenser")
        self.max_water_kgph = float(max_water_kgph)
        self.passive_salts = (*_PASSIVE_SALTS, *extra_inorganic_solutes)
        self.boiling_point_elevation_K = float(
            _ATT_DOWNSTREAM["ec1_boiling_point_elevation_K"]
            if boiling_point_elevation_K is None else boiling_point_elevation_K
        )
        self.na2co3_dissolved_fraction = float(
            _ATT_DOWNSTREAM["ec1_na2co3_dissolved_fraction"]
            if na2co3_dissolved_fraction is None else na2co3_dissolved_fraction
        )
        if not 0.0 <= self.na2co3_dissolved_fraction <= 1.0:
            raise ValueError("na2co3_dissolved_fraction must be between 0 and 1.")

    def _run(self):
        feed = self.ins[0]
        concentrate, condensate = self.outs
        water_in, naoh, carbonate = _liquor_masses(feed, self.ID, self.passive_salts)
        if _solid_na2co3_kgph(feed) > 0.0:
            raise RuntimeError(f"{self.ID}: feed must be a clear liquor.")
        if water_in <= 0.0:
            raise RuntimeError(f"{self.ID}: feed contains no water.")

        water_out = min(water_in, self.max_water_kgph)
        evaporated = water_in - water_out
        T = self.T if evaporated > 0.0 else float(feed.T)
        x_out = naoh / (naoh + water_out)

        dissolved = carbonate * self.na2co3_dissolved_fraction
        crystals = carbonate - dissolved

        concentrate.empty()
        concentrate.phases = ("l", "s")
        concentrate.imass["l", "Water"] = water_out
        concentrate.imass["l", "NaOH"] = naoh
        concentrate.imass["l", "Na2CO3"] = dissolved
        concentrate.imass["s", "Na2CO3"] = crystals
        for ID in self.passive_salts:
            concentrate.imass["l", ID] = float(feed.imass[ID])
        concentrate.T = T
        concentrate.P = 101325.0

        condensate.empty()
        if evaporated > 0.0:
            T_condensation = T - self.boiling_point_elevation_K
            P = float(feed.chemicals["Water"].Psat(T_condensation))
            condensate.imass["Water"] = evaporated
            condensate.phase = "l"
            condensate.T = T_condensation
        else:
            P = None
            T_condensation = None
        condensate.P = 101325.0

        self._operating_pressure_Pa = P
        self._condensation_temperature_K = T_condensation
        self._evaporated_water_kgph = evaporated
        self._outlet_naoh_wt_frac_naoh_water = x_out
        self._na2co3_crystals_kgph = crystals
        self._na2co3_dissolved_kgph = dissolved

    def _design(self):
        feed = self.ins[0]
        evaporated = self._evaporated_water_kgph
        T_in, T = float(feed.T), float(self.outs[0].T)
        Water = feed.chemicals["Water"]

        latent = evaporated * (Water.H("g", T) - Water.H("l", T)) / Water.MW
        # Integrate the native component heat capacities exactly. Freezing
        # Cp at the colder inlet understated reheating after C1 moved to 70 C.
        heated_feed = feed.copy()
        heated_feed.T = T
        sensible = float(heated_feed.H - feed.H)                # kJ/h
        duty = latent + sensible

        condenser = 0.0
        if evaporated > 0.0:
            T_c = self._condensation_temperature_K
            condenser = -evaporated * (Water.H("g", T) - Water.H("l", T_c)) / Water.MW

        # Do not introduce an unvalidated molten-salt crystallization heat
        # merely to force native Hnet closure. Record the native phase offset
        # separately: actual concentrated-aqueous crystallization enthalpy is
        # part of the existing electrolyte-property limitation.
        dissolved = self.outs[0].copy()
        dissolved.phase = "l"
        self._unmodelled_native_salt_phase_kJph = float(self.outs[0].H - dissolved.H)

        # Evaporator heating (water evaporating at the operating temperature)
        # and condenser (water condensing at the condensation temperature)
        # are carried by auxiliary exchangers that BioSTEAM's
        # HeatExchangerNetwork can match. The condenser exchanger is costed;
        # the evaporator's heating surface is inside the evaporator
        # correlation costed in _cost() (the exchanger itself has zero cost).
        evaporator_hx = condenser_hx = None
        if duty > 0.0:
            evaporator_hx = _att_proxy_exchanger(self, "evaporator", duty, T, latent=True, costed=False)
        if condenser < 0.0:
            condenser_hx = _att_proxy_exchanger(
                self, "condenser", condenser, self._condensation_temperature_K,
                latent=True,
            )

        self._heat_duty_kJph = duty
        self._condenser_duty_kJph = condenser
        self._utility_heat_duty_kJph = sum(
            hu.duty for hx in (evaporator_hx, condenser_hx) if hx is not None
            for hu in hx.heat_utilities if hu.duty > 0.0
        )
        self._heat_loss_kJph = self._utility_heat_duty_kJph - max(duty, 0.0)
        self._specific_heat_kJ_per_kg_water = (
            duty / evaporated if evaporated > 0.0 else 0.0
        )
        P = self._operating_pressure_Pa
        self.design_results.update({
            "Evaporated water": evaporated,
            "Operating temperature": T,
            "Operating pressure": P if P is not None else 0.0,
            "Boiling-point elevation": (
                self.boiling_point_elevation_K if P is not None else 0.0
            ),
            "Outlet NaOH/(NaOH+H2O)": self._outlet_naoh_wt_frac_naoh_water,
            "Na2CO3 crystals": self._na2co3_crystals_kgph,
            "Process heat duty": duty,
            "Condenser duty": condenser,
            "Unmodelled native salt phase enthalpy": self._unmodelled_native_salt_phase_kJph,
        })
        self._units = {
            "Evaporated water": "kg/hr", "Operating temperature": "K",
            "Operating pressure": "Pa", "Boiling-point elevation": "K",
            "Outlet NaOH/(NaOH+H2O)": "-", "Na2CO3 crystals": "kg/hr",
            "Process heat duty": "kJ/hr", "Condenser duty": "kJ/hr",
            "Unmodelled native salt phase enthalpy": "kJ/hr",
        }

    _F_BM_default = {"Forced-circulation evaporator": 2.45, "Vacuum system": 1.0}

    def _cost(self):
        """Forced-circulation evaporator (Seider et al.) and the vacuum system for air in-leakage."""
        e = _EQUIPMENT["EC1"]
        hx = self.hxn_evaporator
        steam = [hu for hu in hx.heat_utilities if hu.duty > 0.0]
        if steam:
            Q = sum(hu.unit_duty for hu in steam)                      # kJ/h
            dT = steam[0].agent.T - float(self.T)
            area_m2 = Q / (e["U_W_per_m2_K"] * 3.6 * dT)
            # Seider et al. forced-circulation evaporator, A in ft2 (150-8000 ft2 per unit), CE 500.
            area_ft2 = area_m2 * 10.7639
            n = max(1, ceil(area_ft2 / 8000.0))
            lnA = log(area_ft2 / n)
            self.baseline_purchase_costs["Forced-circulation evaporator"] = (
                n * bst.CE / 500.0 * exp(8.2986 + 0.5329 * lnA - 0.000196 * lnA * lnA))
            self.design_results["Evaporator area"] = area_m2
            self._units["Evaporator area"] = "m2"
            liquor_m3ph = float(self.ins[0].F_mass) / e["liquor_density_kg_per_m3"]
            vessel_m3 = liquor_m3ph * e["vessel_holdup_h"] / e["vessel_fill_fraction"]
            vacuum = compute_vacuum_system_power_and_cost(0.0, 0.0, self._operating_pressure_Pa, vessel_m3)
            self.baseline_purchase_costs["Vacuum system"] = vacuum["Cost"]
            self.add_power_utility(vacuum["Work"])
