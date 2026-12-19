"""Cement dust slaking and simple separation for the ATT lime consumers."""

from contextlib import contextmanager

import biosteam as bst
import thermosteam as tmo

from biorefineries.ATT.units._att import _att_add_proxy_exchanger, _att_proxy_exchanger
from biorefineries.ATT.utils import load_assumptions


CEMENT = load_assumptions("cement.yaml")
SOLUBLE_SALTS = ("KCl", "K2SO4")
CEMENT_MINERALS = ("Belite", "InactivePortlandite")


def cement_thermo(thermo):
    """Extend only the S4 property package with the independently tracked phases."""
    water, lime, minerals = (thermo.chemicals[i] for i in ("Water", "CaOH2", "LimeInerts"))
    cao = thermo.chemicals.CaO.copy("CementCaO")
    cao.Hf = lime.Hf - water.Hf + CEMENT["lime_preparation"]["hydration_heat_kJ_per_kmol"]
    belite = bst.Chemical("Belite", search_db=False, formula="Ca2SiO4", phase="s",
                         Hf=-2307000.0, default=True)
    belite.copy_models_from(minerals, ("Cn",))
    belite.V.add_model(tmo.functional.rho_to_V(3280.0, belite.MW), top_priority=True)
    sulfate = bst.Chemical("K2SO4", search_ID="Potassium sulfate")
    sulfate.V.l.add_model(tmo.functional.rho_to_V(1e5, sulfate.MW), top_priority=True)
    sulfate.copy_models_from(water, ("mu",))
    return thermo.extended((cao, belite, sulfate, lime.copy("InactivePortlandite")))


def dust_supply_t_per_year(dust_t_per_year=None):
    """Active Ca(OH)2 supply of each dust source [t/yr]: cement.yaml, or the given {source: t/yr} (missing = 0)."""
    if dust_t_per_year is None:
        return {ID: float(dust["effective_CaOH2_t_per_year"]) for ID, dust in CEMENT["dust"].items()}
    unknown = set(dust_t_per_year) - set(CEMENT["dust"])
    if unknown:
        raise ValueError(f"unknown dust sources {sorted(unknown)}")
    supply = {ID: float(dust_t_per_year.get(ID, 0.0)) for ID in CEMENT["dust"]}
    if min(supply.values()) < 0.0 or not sum(supply.values()):
        raise ValueError("dust supplies must be nonnegative with a positive total")
    return supply


def active_lime_supply_kgph(dust_t_per_year=None):
    """Active Ca(OH)2 available from the dust sources at the host boundary."""
    annual_t = sum(dust_supply_t_per_year(dust_t_per_year).values())
    return 1000.0 * annual_t / CEMENT["operating_hours_per_year"]


@contextmanager
def cement_thermo_scope(thermo):
    original = bst.settings.thermo
    bst.settings.set_thermo(thermo)
    try:
        yield
    finally:
        bst.settings.set_thermo(original)


class CementLimePreparation(bst.MixTank):
    """Slake CKD as damp solids and hydrate/wash CBPD in a separate vessel."""

    _N_ins = 4  # CKD, CBPD, fresh process water, clean recycled condensate
    _N_outs = 2
    _units = {**bst.MixTank._units, "Hydration water": "kg/hr", "Preparation water": "kg/hr",
              "Hydration heat": "kJ/hr", "Cooling duty": "kJ/hr"}

    def _init(self):
        cfg = CEMENT["lime_preparation"]
        super()._init(tau=cfg["residence_time_h"])
        self.temperature_K = cfg["temperature_K"]
        self.active_kmolph = 0.0
        self.water_demand_kgph = 0.0
        self.ckd_hydrate = bst.Stream(None)
        self.cbpd_wash = bst.Stream(None)
        self.ckd_water = bst.Stream(None)
        self.cbpd_water = bst.Stream(None)
        _att_add_proxy_exchanger(self, "ckd_temperature")
        _att_add_proxy_exchanger(self, "cbpd_temperature")
        self.filter = self.auxiliary(
            "filter", bst.RotaryVacuumFilter, ins=bst.Stream(None), split=1.0,
            moisture_content=None)
        self.ckd_conveyor = self.auxiliary("ckd_conveyor", bst.ConveyingBelt, ins=bst.Stream(None, phase="s"))
        self.cbpd_conveyor = self.auxiliary("cbpd_conveyor", bst.ConveyingBelt, ins=bst.Stream(None, phase="s"))
        self.wash_tank = self.auxiliary("wash_tank", bst.MixTank, ins=bst.Stream(None), tau=self.tau)
        self.pump = self.auxiliary("pump", bst.Pump, ins=bst.Stream(None),
                                   P=101325.0 + cfg["pump_pressure_rise_Pa"])
        for name in ("filter", "ckd_conveyor", "cbpd_conveyor", "wash_tank", "pump"):
            self.register_auxiliary(getattr(self, name), name)
        self.set_dust_supply()

    def set_dust_supply(self, dust_t_per_year=None):
        """Split the active lime between CKD and CBPD in proportion to their supplies (cement.yaml by default)."""
        cfg = CEMENT["lime_preparation"]
        supply = dust_supply_t_per_year(dust_t_per_year)
        total = sum(supply.values())
        self.dusts = []
        for ID, dust in CEMENT["dust"].items():
            fractions = dust["dry_mass_fractions"]
            free_cao = fractions["CementCaO"]
            balance = sum(v for i, v in fractions.items() if i != "CementCaO")
            composition = {i: v * (1.0 - free_cao) / balance
                           for i, v in fractions.items() if i != "CementCaO"}
            composition["CementCaO"] = free_cao
            self.dusts.append((supply[ID] / total, composition))

        # Determine the feed split on one kg of gross active lime. A dilute
        # mixed CBPD liquor retains dissolved salt and lime in its cake pores.
        # All suspended particles are retained in the mechanical filter model.
        MW = self.chemicals
        self.water_per_active = MW.Water.MW / MW.CaOH2.MW
        scale = MW.CementCaO.MW / MW.CaOH2.MW
        self.dry_dust_per_active = tuple(share * scale / x["CementCaO"] for share, x in self.dusts)
        cbpd_dry = self.dry_dust_per_active[1]
        cbpd_active, cbpd_x = self.dusts[1]
        self.cbpd_wash_per_active = cbpd_dry * cfg["cbpd_water_per_dry_dust"]
        self.cbpd_liquid_water = self.cbpd_wash_per_active - cbpd_active * self.water_per_active
        dissolved_salts = cbpd_dry * sum(cbpd_x[ID] for ID in SOLUBLE_SALTS)
        self.cbpd_dissolved_lime = min(cbpd_active, self.cbpd_liquid_water * cfg["dissolved_lime_per_water"])
        dissolved = dissolved_salts + self.cbpd_dissolved_lime
        suspended = cbpd_dry + cbpd_active * self.water_per_active - dissolved
        cake_water = cfg["cbpd_cake_water_fraction"]
        self.cbpd_liquid_retention = (cake_water * suspended / (
            self.cbpd_liquid_water - cake_water * (self.cbpd_liquid_water + dissolved))
            if cbpd_active else 0.0)                     # no CBPD: no wash liquor
        if not 0.0 <= self.cbpd_liquid_retention <= 1.0:
            raise ValueError("CBPD wash water cannot satisfy the configured cake moisture.")
        self.loss_fraction = self.cbpd_dissolved_lime * (1.0 - self.cbpd_liquid_retention)
        ckd_active = self.dusts[0][0]
        ckd_hydrated_dry = self.dry_dust_per_active[0] + ckd_active * self.water_per_active
        moisture = cfg["ckd_free_moisture"]
        self.ckd_free_water = ckd_hydrated_dry * moisture / (1.0 - moisture)
        self.ckd_water_per_active = self.ckd_free_water + ckd_active * self.water_per_active

    def dose(self, ca_oh2_kmolph):
        self.active_kmolph = ca_oh2_kmolph
        self._run()

    def _run(self):
        ckd, cbpd, fresh, condensate = self.ins
        lime, brine = self.outs
        gross = self.active_kmolph * self.chemicals.CaOH2.MW / (1.0 - self.loss_fraction)
        self.gross_active_kgph = gross
        free_water = gross * self.ckd_free_water
        ckd_water = gross * self.ckd_water_per_active
        cbpd_water = gross * self.cbpd_wash_per_active
        self.water_demand_kgph = ckd_water + cbpd_water
        reused = float(condensate.imass["Water"])
        fresh.imass["Water"] = max(self.water_demand_kgph - reused, 0.0)
        # Split the enthalpy of the source water consistently between the branches.
        ckd_reused = min(ckd_water, reused)
        for stream, need, reuse in ((self.ckd_water, ckd_water, ckd_reused),
                                     (self.cbpd_water, cbpd_water, reused - ckd_reused)):
            stream.imass["Water"] = max(need, reuse)
            stream.T = fresh.T
            if stream.F_mass:
                stream.H = (max(need - reuse, 0.0) * fresh.chemicals.Water.H("l", fresh.T)
                            + reuse * fresh.chemicals.Water.H("l", condensate.T)) / fresh.chemicals.Water.MW
        self.reaction_water_kgph = gross * self.water_per_active
        for stream, hydrate, (share, fractions), dust in zip(
            (ckd, cbpd), (self.ckd_hydrate, self.cbpd_wash), self.dusts, self.dry_dust_per_active
        ):
            stream.empty()
            for ID, fraction in fractions.items():
                stream.imass[ID] = gross * dust * fraction
            hydrate.copy_flow(stream, remove=False)
            hydrate.imass["CementCaO"] = 0.0
            hydrate.imass["CaOH2"] = gross * share
            hydrate.T = self.temperature_K
        self.ckd_hydrate.imass["Water"] = free_water + max(ckd_reused - ckd_water, 0.0)
        slurry = self.cbpd_wash
        water = gross * self.cbpd_liquid_water
        slurry.imass["Water"] = water
        self.filter.ins[0].copy_like(slurry)
        split = self.filter.isplit
        retention = self.cbpd_liquid_retention
        split["Water"] = retention
        split[list(SOLUBLE_SALTS)] = retention
        active = slurry.imass["CaOH2"]
        split["CaOH2"] = 1.0 - gross * self.loss_fraction / active if active else 1.0
        self.filter._run()
        lime.mix_from((self.ckd_hydrate, self.filter.outs[0]), energy_balance=False)
        lime.T = self.temperature_K
        brine.copy_like(self.filter.outs[1])
        # During recycle iteration the fresh-water demand can move below last
        # pass's condensate allocation. Carry that transient surplus to brine.
        brine.imass["Water"] += max(reused - self.water_demand_kgph, 0.0)

    def _design(self):
        ckd, cbpd = self.ins[:2]
        self.design_results["Residence time"] = self.tau
        self.design_results["Total volume"] = self.ckd_hydrate.F_vol * self.tau / self.V_wf
        self.design_results["Hydration water"] = self.reaction_water_kgph
        self.design_results["Preparation water"] = self.water_demand_kgph - self.reaction_water_kgph
        cfg = CEMENT["lime_preparation"]
        self.design_results["Hydration heat"] = (
            self.gross_active_kgph / self.chemicals.CaOH2.MW * cfg["hydration_heat_kJ_per_kmol"])
        T = self.temperature_K
        ckd_duty = self.ckd_hydrate.Hnet - ckd.Hnet - self.ckd_water.Hnet
        cbpd_duty = self.filter.outs[0].Hnet + self.outs[1].Hnet - cbpd.Hnet - self.cbpd_water.Hnet
        self.design_results["Cooling duty"] = -(ckd_duty + cbpd_duty)
        for name, duty in (("ckd_temperature", ckd_duty), ("cbpd_temperature", cbpd_duty)):
            if duty:
                _att_proxy_exchanger(self, name, duty, T - (5.0 if duty > 0.0 else -5.0), T, hxn_ok=False)
        self.ckd_conveyor.ins[0].copy_like(ckd)
        self.ckd_conveyor.simulate()
        self.cbpd_conveyor.ins[0].copy_like(cbpd)
        self.cbpd_conveyor.simulate()
        if self.cbpd_wash.F_mass:
            self.filter.simulate()
        self.wash_tank.ins[0].copy_like(self.cbpd_wash)
        self.wash_tank.simulate()
        pump_in = self.pump.ins[0]
        pump_in.T, pump_in.P = T, self.cbpd_wash.P
        # Water-equivalent pump sizing on the actual CBPD wash slurry volume.
        pump_in.imass["Water"] = self.cbpd_wash.F_vol * self.chemicals.Water.rho("l", T, pump_in.P)
        self.pump.simulate()
        for name in self.auxiliary_unit_names:
            self.parallel[name] = 1


class CementCondensateSplit(bst.Unit):
    """Reuse clean surplus condensate in cement preparation and pass on the remainder."""

    _N_outs = 2
    _outs_size_is_fixed = False

    def _init(self, preparations):
        self.preparations = preparations

    def _run(self):
        feed = self.ins[0]
        remaining = feed.F_mass
        for outlet, prep in zip(self.outs[1:], self.preparations.values()):
            delivered = min(remaining, prep.water_demand_kgph)
            outlet.copy_like(feed)
            if feed.F_mass:
                outlet.scale(delivered / feed.F_mass)
            remaining -= delivered
        self.outs[0].copy_like(feed)
        if feed.F_mass:
            self.outs[0].scale(remaining / feed.F_mass)


class CementCakeWash(bst.Unit):
    """Mixed countercurrent stages with the first F2 cake's pore-water hold-up."""

    _N_ins = 3
    _N_outs = 2

    def _init(self, solutes):
        cfg = CEMENT["c1"]
        self.water_per_pore_water = cfg["f2_wash_water_per_pore_water"]
        self.solutes = tuple(ID for ID in solutes if ID != "Water")
        self.wash_stages = []
        for stage in range(1, cfg["f2_wash_stages"] + 1):
            tank = f"wash_tank_{stage}"
            filt = f"wash_filter_{stage}"
            mixer = self.auxiliary(tank, bst.MixTank, ins=bst.Stream(None), tau=cfg["wash_contact_time_h"])
            separator = self.auxiliary(filt, bst.RotaryVacuumFilter, ins=bst.Stream(None), split=1.0,
                                       moisture_content=None)
            self.register_auxiliary(mixer, tank)
            self.register_auxiliary(separator, filt)
            self.wash_stages.append((mixer, separator))

    def water_demand(self):
        return self.water_per_pore_water * self.ins[0].imass["Water"]

    def _run(self):
        feed, fresh, condensate = self.ins
        cake, liquor = self.outs
        W = float(feed.imass["Water"])
        fresh.imass["Water"] = max(self.water_demand() - condensate.imass["Water"], 0.0)
        Q = float(fresh.F_mass + condensate.F_mass)
        ratio = Q / W if W else 0.0
        # The mixed-stage solute balance with equal water hold-up W in each
        # cake and countercurrent wash Q gives c_i/c_0 =
        # sum(r**j, j=0..N-i) / sum(r**j, j=0..N), where r = Q/W.
        geometric_sums = [1.0]
        for _ in self.wash_stages:
            geometric_sums.append(1.0 + ratio * geometric_sums[-1])
        final_fraction = 1.0 / geometric_sums[-1]
        cake.copy_like(feed)
        liquor.mix_from((fresh, condensate))
        for ID in self.solutes:
            cake.imass[ID] = feed.imass[ID] * final_fraction
            liquor.imass[ID] = feed.imass[ID] - cake.imass[ID]
        # Solve the common adiabatic temperature on the exclusive outlets.
        first = self.wash_stages[0][0].ins[0]
        first.mix_from(self.ins)
        cake.T = liquor.T = first.T
        for (mixer, _), concentration in zip(self.wash_stages, reversed(geometric_sums[:-1])):
            mixed = mixer.ins[0]
            mixed.copy_like(feed)
            mixed.T = cake.T
            mixed.imass["Water"] = W + Q
            inlet_factor = (1.0 + ratio) * concentration * final_fraction
            for ID in self.solutes:
                mixed.imass[ID] = feed.imass[ID] * inlet_factor
        self._water_retention = W / (W + Q) if W + Q else 0.0

    def _design(self):
        for tank, filt in self.wash_stages:
            tank.simulate()
            filt.ins[0].copy_like(tank.outs[0])
            filt.isplit[["Water", *self.solutes]] = self._water_retention
            if filt.ins[0].F_mass:
                filt.simulate()


class CementSystem(bst.System):
    """Scope S4's added mineral species to simulations of its own flowsheet."""

    def simulate(self, *args, **kwargs):
        with cement_thermo_scope(self.path[0].thermo):
            return super().simulate(*args, **kwargs)
