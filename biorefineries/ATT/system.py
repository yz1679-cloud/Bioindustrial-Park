# Bioindustrial-Park: BioSTEAM's Premier Biorefinery Models and Results
# Copyright (C) 2026-, Yu Zhou,
#                      Yalin Li <mailto.yalin.li@gmail.com>
#
# This module is under the UIUC open-source license. See
# github.com/BioSTEAMDevelopmentGroup/biosteam/blob/master/LICENSE.txt
# for license details.


import biosteam as bst
from biorefineries.ATT.units._heat_recovery import HeatExchangerNetwork

from biorefineries.ATT._chemicals import create_chemicals
from biorefineries.ATT.utils import (
    make_sargassum_feed,
    load_assumptions,
    get_feedstock_type_params,
)
from biorefineries.ATT.units._att import (
    ATTReactor,
    CausticizationReactor,
    NaOHEvaporator,
    ATTDrumDryer,
    ATTCompressor,
    ATTMolecularSieve,
    ATTPSA,
    ATTScrubber,
    ATTGasSolidSeparator,
    ATTCaptureSolidsCooler,
    ATTResidueSplit,
    ATTSaltCrystallizer,
    ATTReeLeach,
    ATTReePrecipitation,
    ATTReeRoaster,
    ATTRoasterCarbonation,
    ree_thermo,
    aqueous_naoh_enthalpy_correction_kJph,
    _SARGASSUM_DRY_IDS,
)
from biorefineries.ATT.units._cement import (
    CEMENT, CEMENT_MINERALS, SOLUBLE_SALTS, CementCakeWash, CementCondensateSplit,
    CementLimePreparation, CementSystem,
    active_lime_supply_kgph, cement_thermo, cement_thermo_scope,
)

__all__ = ("calculate_att_ccs_case", "create_att_system", "create_att_cement_system",
           "get_att_feed_dry_composition", "get_att_press_retention", "get_att_reference_dry_feed_kgph")

_ATT_DATA = load_assumptions("att.yaml")["att"]
_FEEDSTOCK_DATA = load_assumptions("feedstock.yaml")

_ATT_FEED_PREP = _ATT_DATA["feed_preparation"]
_ATT = _ATT_DATA["reactor"]
_ATT_U3 = _ATT_DATA["gas_treatment"]
_ATT_DOWNSTREAM = _ATT_DATA["downstream"]
if "heat_recovery" not in _ATT_DATA:
    raise KeyError(
        "Missing 'att.heat_recovery' in biorefineries/ATT/data/att.yaml. "
        "Install the data file as data/att.yaml (not under a versioned filename)."
    )
_ATT_HEAT_RECOVERY = _ATT_DATA["heat_recovery"]
_COST_YEAR = load_assumptions("tea.yaml")["cost_year"]


def get_att_feed_dry_composition(ash_fraction=None):
    """Apply the ATT presscake ash assay to the NLR organic component ratios."""
    if ash_fraction is None:
        ash_fraction = float(_ATT_FEED_PREP["presscake_ash_wt_frac_dry"])
    if not 0.0 <= ash_fraction < 1.0:
        raise ValueError("ATT presscake dry ash fraction must be in [0, 1)")
    source = _FEEDSTOCK_DATA["feedstock_type"][_ATT_FEED_PREP["presscake_feedstock_type"]]["dry_composition"]
    scale = (1.0 - ash_fraction) / sum(value for ID, value in source.items() if ID != "Ash")
    return {ID: ash_fraction if ID == "Ash" else value * scale for ID, value in source.items()}


def get_att_press_retention():
    """
    Fraction of each pseudo-component that stays in the presscake: the share
    of dry solids kept by the press (preprint Table 2) times the ratio of the
    pressed to the fresh composition, capped at 1.
    """
    types = _FEEDSTOCK_DATA["feedstock_type"]
    fresh = types[_ATT_FEED_PREP["feedstock_type"]]["dry_composition"]
    pressed = types[_ATT_FEED_PREP["presscake_feedstock_type"]]["dry_composition"]
    recovery = float(_ATT_FEED_PREP["press"]["solids_recovery"])
    return {ID: min(1.0, recovery * pressed[ID] / fresh[ID]) for ID in fresh}


def get_att_reference_dry_feed_kgph():
    """
    Dry presscake fed to the ATT plant at the NLR preprint scale (3 million wet
    t/yr of fresh Sargassum, att.yaml feed_preparation.scale): the dry
    presscake that the same Sargassum leaves at a biostimulant plant.
    """
    from biorefineries.ATT.utils import OPERATING_DAYS_PER_YEAR
    fresh = _FEEDSTOCK_DATA["feedstock_type"][_ATT_FEED_PREP["feedstock_type"]]
    wet_kgph = float(_ATT_FEED_PREP["scale"]["wet_feed_tonnes_per_year"]) * 1e3 / (OPERATING_DAYS_PER_YEAR * 24.0)
    dry = wet_kgph * (1.0 - float(fresh["moisture_frac"]))
    retention = get_att_press_retention()
    return dry * sum(retention[ID] * x for ID, x in fresh["dry_composition"].items())


def _att_thermo():
    """Use the existing ATT chemical package or initialize it on first use."""
    try:
        chemicals = bst.settings.get_chemicals()
    except RuntimeError:
        chemicals = None
    if chemicals is None or "ResidueCH" not in chemicals:
        create_chemicals(include_att=True)
        chemicals = bst.settings.get_chemicals()
    if "CalciumOxalateMonohydrate" not in chemicals:
        bst.settings.set_thermo(ree_thermo(bst.settings.thermo))
    return bst.settings.thermo


def create_att_system(
    dry_sargassum_kgph=1.0,
    ree_recovery=None,
    ree_grade=None,
    ree_params=None,
    psa=None,
    co2_scrubber=None,
    feedstock_dry_composition=None,
    *,
    _cement_lime=False,
):
    """
    Build the alkaline thermal treatment (ATT) process.

    Parameters
    ----------
    dry_sargassum_kgph : float
        Dry-presscake scaling basis [kg dry solids/h]: the ATT plant receives the
        presscake of a biostimulant plant (normally a waste). The actual inlet
        stream is constructed from the feedstock.yaml wet-feed composition
        and therefore has a larger wet mass flow. The gross NaOH is
        naoh_kg_per_kg_dry x the dry Sargassum reaching M1.
    ree_recovery : bool or None
        REE recovery from ATT insoluble ash (att.yaml downstream.ree_recovery): the washed cake is leached with HCl (LC1), the REE
        are precipitated from the filtrate with oxalic acid (LC2), and the oxalates are calcined (RO1). Spent leachate goes to separate
        treatment and the kiln exhaust goes to its own lime contactor (RO1C). The seaweed is assumed to carry the REE already
        (att.yaml seaweed_TREE_ppm); the AMD capture section (soak, screen, press) is NOT modeled. Needs the char yield.
        None uses att.yaml downstream.ree_recovery.enabled (default true).
    ree_grade : float or None
        Optional REO grade objective (0 < x <= 1) for sensitivities. It can
        limit calcium precipitation. The default uses the calculated grade.
    ree_params : dict or None
        Overrides of other att.yaml downstream.ree_recovery keys (e.g. a seaweed soaked in a concentrated REE solution:
        ``analyses.ree_sensitivity.concentrated_soak_params``). Unknown keys raise.
    co2_scrubber : bool or None
        Capture CO2 directly from U2's hot gas in SCRUB with as-received waste lime.
        F3 separates the dry solids before U3HX/U3C; SC3 cools the solids for sale.
        The lime feed is ``scrubber_lime`` (priced like ``lime``). None uses att.yaml
        downstream.co2_scrubber.enabled (ATT Scenario 1: True).
    psa : bool or None
        Purify the compressed gas in a PSA (U3P, 90 % H2 recovery, tail gas burned) or not. None uses
        att.yaml gas_treatment.psa_enabled (ATT Scenario 1: False; the scrubbed, dried and
        compressed gas leaves as h2_product).
    feedstock_dry_composition : dict or None
        Optional dry presscake mass fractions for composition sensitivities.
        Applied before the ash split; moisture and all other inputs retain
        their configured values. The supplied fractions must sum to one.
        Neither the supplied mapping nor baseline feedstock data are mutated.

    Returns
    -------
    sys : bst.System
        ATT process system.
    """

    # --------------------------------------------------------------
    # Thermodynamic property package
    # --------------------------------------------------------------
    # Reuse an ATT thermo already set; otherwise (none, or another SaBRe
    # pathway's chemicals without the ATT species) create the ATT one.
    _att_thermo()
    # All equipment is costed at the cost-year CEPCI of tea.yaml (2020 USD).
    bst.CE = float(_COST_YEAR["reference_CE"])

    cement_recycles, cement_preparations = {}, {}
    extra_cement_solutes = ("K2SO4",) if _cement_lime else ()

    def prepare_cement_lime(ID, lime_ID):
        if not _cement_lime:
            return bst.Stream(lime_ID), None, []
        unit = CementLimePreparation(
            f"SL_{ID}",
            ins=(bst.Stream(f"ckd_{ID}", phase="s"), bst.Stream(f"cbpd_{ID}", phase="s"),
                 bst.Stream(f"slaking_water_{ID}", phase="l"), cement_recycles[ID]),
            outs=(lime_ID, f"cement_brine_{ID}"))
        cement_preparations[ID] = unit
        return unit.outs[0], unit.dose, [unit]

    # --------------------------------------------------------------
    # ATT case selection
    # --------------------------------------------------------------
    att_case_data = _ATT["cases"][_ATT["baseline_case"]]

    # --------------------------------------------------------------
    # The ATT presscake ash assay sets the dry ash fraction. The NLR
    # presscake supplies moisture and the relative organic composition.
    # --------------------------------------------------------------
    feed_params = get_feedstock_type_params(
        _FEEDSTOCK_DATA,
        _ATT_FEED_PREP["presscake_feedstock_type"],
    )

    raw_moisture_frac = float(
        feed_params["moisture_frac"]
    )

    fresh_feed_kgph = (
        dry_sargassum_kgph
        / (1.0 - raw_moisture_frac)
    )

    if feedstock_dry_composition is None:
        composition = get_att_feed_dry_composition()
    else:
        composition = dict(feedstock_dry_composition)
        if (set(composition) != set(feed_params["dry_composition"])
                or any(not 0.0 <= float(x) <= 1.0 for x in composition.values())
                or abs(sum(composition.values()) - 1.0) > 1e-10):
            raise ValueError("Dry composition override must contain the baseline species, nonnegative fractions summing to one")
    raw_feed = make_sargassum_feed(
        fresh_feed_kgph=fresh_feed_kgph,
        moisture_frac=raw_moisture_frac,
        dry_composition=composition,
    )

    raw_feed.ID = "att_sargassum_feed"

    # Seaweed ash split (user decision 2026-11-03, collaborator's metal contents): part of the ash is insoluble minerals (Ca, Mg;
    # they stay in the char), the rest is soluble K and Na salts, here all as KCl and NaCl.
    ash_cfg = _ATT_FEED_PREP["ash_split"]
    ash_kgph0 = float(raw_feed.imass["Ash"])
    shares = {"Ash": float(ash_cfg["insoluble_share_of_ash"]), "NaCl": float(ash_cfg["NaCl_share_of_ash"]), "KCl": float(ash_cfg["KCl_share_of_ash"])}
    if abs(sum(shares.values()) - 1.0) > 1e-6:
        raise ValueError("att.yaml feed_preparation.ash_split: the shares of the ash must add up to 1")
    for ID, share in shares.items():
        raw_feed.imass[ID] = share * ash_kgph0
    salt_cfg = _ATT_DOWNSTREAM["salt_crystallizer"]
    char_cfg = _ATT_DOWNSTREAM["char"]
    ree_cfg = dict(_ATT_DOWNSTREAM.get("ree_recovery", {}))
    if ree_grade is not None:
        if not 0.0 < float(ree_grade) <= 1.0:
            raise ValueError("ree_grade must be in (0, 1]")
        ree_cfg["product_REO_wt_frac"] = float(ree_grade)
    for k, v in (ree_params or {}).items():
        if k not in ree_cfg:
            raise KeyError(f"unknown ree_recovery parameter {k!r}")
        ree_cfg[k] = v
    use_ree = (bool(ree_cfg.get("enabled", False)) if ree_recovery is None else bool(ree_recovery))
    if _cement_lime:
        for ID in ("SCRUB", *(("RO1C",) if use_ree else ()), "C1"):
            cement_recycles[ID] = bst.Stream(f"condensate_to_cement_{ID}")
    # Both cases receive the same presscake. Express its TREE as oxide
    # equivalent within the insoluble ash, and switch only recovery on/off.
    tree_kgph = dry_sargassum_kgph * float(ree_cfg["seaweed_TREE_ppm"]) * 1e-6
    reo_kgph = tree_kgph * float(ree_cfg["REO_per_TREE"])
    if not 0.0 <= reo_kgph <= float(raw_feed.imass["Ash"]):
        raise ValueError("Presscake REO must fit within its insoluble ash")
    raw_feed.imass["REO"] = reo_kgph
    raw_feed.imass["Ash"] -= reo_kgph
    # Express the existing LC1 calcium bound at the feed boundary for both cases.
    # CaO is an assay equivalent. Its actual mineral form is unresolved.
    ca_fraction = float(_ATT_FEED_PREP["raw_ash_cation_assay_wt_pct_dry"]["Ca"]) / 100.0
    cao_equivalent = dry_sargassum_kgph * ca_fraction * raw_feed.chemicals.CaO.MW / 40.078
    raw_feed.imass["CaO"] = min(float(raw_feed.imass["Ash"]), cao_equivalent)
    raw_feed.imass["Ash"] -= raw_feed.imass["CaO"]

    # --------------------------------------------------------------
    # D0 - Thermal drying before ATT.
    #
    # Mechanical pressing is used only to reach the 75 wt% moisture
    # press-cake baseline. A native BioSTEAM DrumDryer then removes
    # additional water until the Sargassum reaches the ATT-process
    # assumption of 50 wt% moisture.
    #
    # Steam is used here as a provisional utility representation so
    # BioSTEAM calculates the thermodynamic heat demand without
    # hard-coding a heat duty. Any later heat-integration credit will
    # be added only after the relevant hot/cold streams are defined.
    # --------------------------------------------------------------
    dryer_air = bst.Stream("dryer_air")
    dryer_backup_fuel = bst.Stream("dryer_backup_fuel")

    # Drying-air flow: sized so the exhaust leaves at the target relative
    # humidity at the dryer temperature. The installed BioSTEAM (2.53) takes
    # the exhaust RH directly (DrumDryer RH: y_water = RH * Psat(T) / P,
    # air = water * (1 - y) / y); the SaBRe copy passed the equivalent
    # kg-air/kg-water ratio R, which this DrumDryer does not accept.
    _dryer_cfg = _ATT_FEED_PREP["dryer"]

    D0 = ATTDrumDryer(
        "D0",
        ins=(
            raw_feed,
            dryer_air,
            dryer_backup_fuel,
        ),
        outs=(
            "att_moisture_adjusted_sargassum",
            "dryer_exhaust",
            "dryer_emissions",
        ),
        split={"Water": 1.0},
        moisture_content=_ATT_FEED_PREP[
            "att_sargassum_moisture_wt_frac"
        ],
        T=_ATT_FEED_PREP[
            "dryer_temperature_K"
        ],
        P=101325.0,
        utility_agent="Steam",
        RH=float(_dryer_cfg["exhaust_relative_humidity"]),
        length_to_diameter=float(_dryer_cfg["drum_length_to_diameter"]),
        max_drum_diameter_m=float(_dryer_cfg["max_drum_diameter_m"]),
    )

    # --------------------------------------------------------------
    # ATT NaOH requirement (ATT Scenario 1)
    #
    #     gross NaOH = naoh_kg_per_kg_dry (1.0) x dry Sargassum reaching M1
    #
    # "Dry Sargassum" is every feedstock solid leaving D0 (ash included,
    # water excluded); the recycle liquor and the fresh NaOH join later in
    # M1 and are not part of it. Gross NaOH is recycled + fresh NaOH. The
    # gas yields stay on the daf basis in U2 and are not rescaled by it.
    # --------------------------------------------------------------
    naoh_kg_per_kg_dry = float(
        att_case_data[
            "naoh_kg_per_kg_dry"
        ]
    )

    naoh_recycle = bst.Stream("naoh_recycle")
    fresh_naoh_solid = bst.Stream(
        "fresh_naoh_solid",
        phase="l",  # Historical ID retained; purchased 50 wt% aqueous NaOH.
        T=_ATT_FEED_PREP["fresh_naoh_temperature_K"],
        P=101325.0,
    )

    # --------------------------------------------------------------
    # Initial recycle guess for sequential-modular convergence
    #
    # With the NaOH recovered downstream of U2, an exactly empty
    # recycle stream would send zero NaOH to the first U2 pass. That would
    # generate zero Na2CO3, D1 would add zero dissolution water, and F1
    # could not satisfy a 30 wt% water cake while retaining representative
    # mother liquor. This is only a startup/tear-stream issue, not a
    # steady-state process infeasibility.
    #
    # Seed the recycle with the gross NaOH requirement and enough water to
    # make the initial NaOH-only liquor meet the total-liquor concentration
    # target. Na2CO3 is initialized at zero and is determined by recycle
    # convergence.
    # --------------------------------------------------------------
    initial_naoh_kgph = (
        naoh_kg_per_kg_dry
        * dry_sargassum_kgph
    )
    initial_target_naoh_wt_frac = float(
        _ATT_DOWNSTREAM["recycle_naoh_wt_frac"]
    )
    initial_water_kgph = (
        initial_naoh_kgph
        * (1.0 - initial_target_naoh_wt_frac)
        / initial_target_naoh_wt_frac
    )

    naoh_recycle.imass["NaOH"] = initial_naoh_kgph
    naoh_recycle.imass["Water"] = initial_water_kgph
    naoh_recycle.imass["Na2CO3"] = 0.0
    naoh_recycle.phase = "l"
    naoh_recycle.T = _ATT_DOWNSTREAM["concentration_temperature_K"]
    naoh_recycle.P = 101325.0

    # --------------------------------------------------------------
    # M1 - ATT feed preparation
    #
    # M1 combines the conditioned Sargassum with the recycle liquor (EC1
    # concentrate) and fresh aqueous NaOH makeup. Effective fresh NaOH =
    # gross requirement minus recovered NaOH; solution water joins M1 too.
    # --------------------------------------------------------------
    M1 = bst.Mixer(
        "M1",
        ins=(
            D0 - 0,
            naoh_recycle,
            fresh_naoh_solid,
        ),
        outs=("att_feed",),
    )

    @M1.add_specification(run=True)
    def adjust_naoh_solution_makeup():
        required_naoh_kgph = required_gross_naoh_kgph()
        recovered_naoh_kgph = float(naoh_recycle.imass["NaOH"])
        fresh_naoh_kgph = max(required_naoh_kgph - recovered_naoh_kgph, 0.0)

        fresh_naoh_solid.empty()
        fresh_naoh_solid.imass["NaOH"] = fresh_naoh_kgph
        fresh_naoh_solid.imass["Water"] = fresh_naoh_kgph * (
            1.0 / float(_ATT_FEED_PREP["fresh_naoh_wt_frac"]) - 1.0
        )
        fresh_naoh_solid.phase = "l"
        fresh_naoh_solid.T = _ATT_FEED_PREP["fresh_naoh_temperature_K"]
        fresh_naoh_solid.P = 101325.0

        M1._required_gross_naoh_kgph = required_naoh_kgph
        M1._recovered_naoh_kgph = recovered_naoh_kgph
        M1._fresh_naoh_makeup_kgph = fresh_naoh_kgph

        # M1 is adiabatic, so the true U2 feed enthalpy is ThermoSTEAM's
        # value plus the existing aqueous reference correction of both
        # NaOH-bearing liquid feeds. Fresh solution is already dissolved;
        # its dissolution heat is not released a second time in M1.
        U2.aqueous_feed_enthalpy_correction_kJph = sum(
            aqueous_naoh_enthalpy_correction_kJph(stream)
            for stream in (naoh_recycle, fresh_naoh_solid)
        )

    # --------------------------------------------------------------
    # U2 - ATT reactor
    # --------------------------------------------------------------
    # PSA tail gas is the fuel input of the U2 furnace; its stream is created here because the PSA (U3P)
    # that makes it comes later in the flowsheet (a thermal-only loop: the gas does not enter the reaction).
    tail_gas_fuel = bst.Stream("u3_tail_gas", phase="g")
    U2 = ATTReactor(
        "U2",
        ins=(M1 - 0, tail_gas_fuel),
        outs=(
            "att_gas",
            "att_residue",
        ),
        sargassum_feed=D0.outs[0],
        extra_inorganic_solutes=extra_cement_solutes,
    )

    # --------------------------------------------------------------
    # U3 - ATT gas treatment train
    #
    # Current sequence:
    #
    #   U2 hot gas/steam
    #       -> U3HX cooling / partial condensation
    #       -> U3C equilibrium gas/liquid separation
    #       -> U3D native molecular-sieve dehydration
    #       -> U3P idealized PSA surrogate
    #           -> raw H2 product -> U3K compressor -> H2 product
    #           -> PSA tail gas (future combustion / heat recovery)
    #
    # Native BioSTEAM units are used wherever possible:
    #   * HXutility for U2-to-U3 cooling / partial condensation
    #   * Flash for equilibrium gas/liquid separation
    #   * MolecularSieve for reduced-order gas dehydration
    #   * Splitter for the current idealized PSA material balance
    #   * IsothermalCompressor for H2 product compression
    #
    # The dryer and PSA are deliberately reduced-order placeholders
    # because adsorbent, PSA cycle, recovery/purity, and regeneration
    # specifications have not yet been provided by collaborators.
    # --------------------------------------------------------------

    # U3HX cools the captured gas/steam after F3, before U3C separation.
    # The native HXutility calculates the full enthalpy change, including
    # condensation, for the existing heat exchanger network.
    # Hot gas-solid capture precedes all gas heat recovery and condensation.
    scrub_cfg = _ATT_DOWNSTREAM["co2_scrubber"]
    co2_scrubber = bool(scrub_cfg["enabled"] if co2_scrubber is None else co2_scrubber)
    SCRUB = F3 = SC3 = None
    if co2_scrubber:
        scrub_lime, dose_scrub, scrub_slaker = prepare_cement_lime("SCRUB", "scrubber_lime")
        SCRUB = ATTScrubber(
            "SCRUB", ins=(U2 - 0, scrub_lime),
            outs=("capture_gas_solids",),
            co2_capture=float(scrub_cfg["co2_capture"]),
            lime_excess=float(scrub_cfg["lime_excess"]),
            tau_h=float(scrub_cfg["solids_tau_h"]), prepare_lime=dose_scrub,
            extra_lime_solids=(*CEMENT_MINERALS, *SOLUBLE_SALTS) if _cement_lime else ())
        F3 = ATTGasSolidSeparator(
            "F3", ins=SCRUB - 0, outs=("u3_scrubbed_gas", "capture_hot_solids"),
            Q=0., vessel_type="Vertical", vessel_material="Stainless steel 316",
            holdup_time=0., surge_time=0.)
        # Same high-temperature alloy allowance as the existing ATT vessel.
        from biosteam.units.design_tools.specification_factors import pressure_vessel_material_factors
        F3.F_M['Vertical pressure vessel'] = pressure_vessel_material_factors[
            _ATT_DATA['inventory']['equipment_sizing']['U2_vessel']['material']]
        SC3 = ATTCaptureSolidsCooler("SC3", ins=F3 - 1, outs=("scrubber_cake",),
                                    T=float(_ATT_FEED_PREP["dryer_temperature_K"]))

    U3HX = bst.HXutility(
        "U3HX",
        ins=(F3 - 0) if F3 is not None else (U2 - 0),
        outs=("u3_cooled_multiphase",),
        T=float(
            _ATT_U3["condenser_temperature_K"]
        ),
        rigorous=True,
        cool_only=True,
        estimate_pressure_drop=False,
        U=float(_ATT_HEAT_RECOVERY["U3HX_heat_transfer_coefficient_kW_per_m2_per_K"]),
        material=_ATT_HEAT_RECOVERY["cooler_material"],
    )

    # U3C - Native equilibrium flash / gas-liquid separator.
    #
    # U3HX provides the cooling duty. U3C then separates the cooled
    # multiphase stream into wet gas and condensate at the same target
    # temperature and pressure.
    U3C = bst.Flash(
        "U3C",
        ins=U3HX - 0,
        outs=(
            "u3_wet_gas",
            "u3_condensate",
        ),
        T=float(
            _ATT_U3["condenser_temperature_K"]
        ),
        P=float(
            _ATT_U3["condenser_pressure_Pa"]
        ),
    )

    # U3D - Native BioSTEAM molecular-sieve gas dryer.
    #
    # We keep the same reduced-order material specification used in the U3 train:
    # all non-water gases pass to the dry-gas outlet and Water is removed
    # according to the YAML split. The improvement here is that U3D is now
    # represented by BioSTEAM's native MolecularSieve equipment rather than a
    # generic Splitter, so utility/design/cost bookkeeping is available.
    #
    # IMPORTANT: BioSTEAM's built-in MolecularSieve cost correlation was
    # developed for ethanol/water dehydration. Material separation is useful
    # here, but equipment cost/utility results remain provisional for ATT gas
    # service until a gas-dryer specification is available.
    dryer_split = {
        ID: 1.0
        for ID in U2.outs[0].chemicals.IDs
    }
    dryer_split["Water"] = float(
        _ATT_U3[
            "dryer_water_to_dry_gas_fraction"
        ]
    )

    U3D = ATTMolecularSieve(
        "U3D",
        ins=U3C - 0,
        outs=(
            "u3_dry_gas",
            "u3_dryer_removed_water",
        ),
        split=dryer_split,
        regeneration_T_K=float(_ATT_HEAT_RECOVERY["u3d_regeneration_temperature_K"]),
    )

    # U3P - Idealized PSA surrogate using a native component Splitter.
    # H2 recovery is specified explicitly; all non-H2 gases report to
    # the tail-gas branch in the baseline.
    psa_split = {
        ID: float(
            _ATT_U3[
                "psa_non_h2_to_product_fraction"
            ]
        )
        for ID in U2.outs[0].chemicals.IDs
    }
    psa_split["H2"] = float(
        _ATT_U3["psa_h2_recovery"]
    )

    psa = bool(_ATT_U3["psa_enabled"] if psa is None else psa)

    # U3K - Native BioSTEAM compressor of the dried gas to the H2 delivery
    # pressure (= PSA feed pressure when there is a PSA). Pressure/efficiency
    # are provisional and live in att.yaml. Without a PSA its outlet is the product.
    U3K = ATTCompressor(
        "U3K",
        ins=U3D - 0,
        outs=("u3_compressed_gas" if psa else "h2_product",),
        P=float(
            _ATT_U3["h2_product_pressure_Pa"]
        ),
        eta=float(
            _ATT_U3[
                "h2_compressor_efficiency"
            ]
        ),
        vle=False,
        compressor_type=_ATT_U3["h2_compressor_type"],
        intercooler_T_K=float(_ATT_HEAT_RECOVERY["u3k_interstage_temperature_K"]),
    )

    # U3P - PSA surrogate at the PSA feed pressure; the H2 product leaves at
    # that pressure and the tail gas is let down to the burner pressure (U3V).
    U3P = U3V = None
    if psa:
        U3P = ATTPSA(
            "U3P",
            ins=U3K - 0,
            outs=(
                "h2_product",
                "u3_tail_gas_high_pressure",
            ),
            split=psa_split,
            anchor_installed_cost_usd=float(_ATT_U3["psa_cost"]["anchor_installed_cost_usd"]),
            anchor_capacity_t_H2_per_day=float(_ATT_U3["psa_cost"]["anchor_capacity_t_H2_per_day"]),
            exponent=float(_ATT_U3["psa_cost"]["exponent"]),
            cost_factor=float(_ATT_U3["psa_cost"]["cost_factor"]),
        )

        U3V = bst.IsenthalpicValve(
            "U3V",
            ins=U3P - 1,
            outs=tail_gas_fuel,
            P=float(_ATT_U3["tail_gas_pressure_Pa"]),
        )

    # --------------------------------------------------------------
    # RC1 - Post-ATT RESIDUE cooling to 90 degC
    #
    # Current resolved process interpretation:
    # - The hot U2 gas/steam stream is handled by the U3 gas-treatment
    #   train above and is NOT cooled in RC1.
    # - Only the solid ATT residue is cooled from 500 degC to 90 degC
    #   before dissolution / filtration / causticization.
    #
    # RC1 uses native BioSTEAM HXutility for thermodynamic duty/state
    # calculation. Its generic shell-and-tube costing should NOT be
    # treated as the final solid-cooler equipment cost.
    #
    # The rejected residue heat is reported only as PHYSICAL HEAT
    # AVAILABLE. It is not yet credited as usable process heat.
    # --------------------------------------------------------------
    residue_cooling_target_K = float(
        _ATT_HEAT_RECOVERY[
            "residue_cooling_target_temperature_K"
        ]
    )

    RC1 = bst.HXutility(
        "RC1",
        ins=U2 - 1,
        outs=("cooled_att_residue",),
        T=residue_cooling_target_K,
        rigorous=bool(
            _ATT_HEAT_RECOVERY[
                "residue_cooler_rigorous_vle"
            ]
        ),
        cool_only=True,
        estimate_pressure_drop=bool(
            _ATT_HEAT_RECOVERY[
                "solid_cooler_estimate_pressure_drop"
            ]
        ),
        U=float(_ATT_HEAT_RECOVERY["RC1_heat_transfer_coefficient_kW_per_m2_per_K"]),
        material=_ATT_HEAT_RECOVERY["cooler_material"],
    )

    # RS1 - the insoluble char of the water dissolution is att.yaml downstream.char.yield_g_per_g_dry_feed g/g of the dry feed; the rest of the lumped residual carbon of U2
    # is not tracked (att.yaml downstream.char).
    RS1 = ATTResidueSplit(
        "RS1", ins=RC1 - 0, outs=("att_residue_to_D1", "att_residue_untracked"),
        char_yield=float(char_cfg["yield_g_per_g_dry_feed"]),
        dry_feed_kgph=lambda: sum(float(D0.outs[0].imass[ID]) for ID in _SARGASSUM_DRY_IDS),
        char_species=char_cfg["species"])

    # --------------------------------------------------------------
    # D1 - Dissolution
    #
    # Dissolve Na2CO3 in the ATT residue before filtration.
    #
    # NOTE:
    # The current dissolution-water ratio is taken from the collaborator
    # process assumptions. Its source/basis should still be retained and
    # verified before final publication.
    # --------------------------------------------------------------
    # Dissolution water is first taken from the process condensates (EC1
    # evaporator condensate, recycled from the previous iteration, and the
    # U3C gas condensate); fresh water only makes up the rest and any
    # condensate in excess of the demand leaves as wastewater.
    dissolution_water = bst.Stream(
        "dissolution_water",
        Water=0.0,
        units="kg/hr",
    )
    ec1_condensate = bst.Stream("ec1_condensate", Water=0.0, units="kg/hr")
    dissolution_water_kg_per_kg_Na2CO3 = float(
        _ATT_DOWNSTREAM["dissolution_water_kg_per_kg_Na2CO3"]
    )

    wash_settings = _ATT_DOWNSTREAM["f2_washing"]
    ratio = float(wash_settings["wash_ratio_kg_per_kg_dry_cake"])
    # The F2 wash liquor (dilute NaOH / Na2CO3) is recycled to the dissolver, where it replaces condensate / fresh
    # dissolution water. The condensate in excess of the dissolver demand (clean water: no solutes) is the wash water.
    wash_liquor = bst.Stream("f2_wash_liquor", Water=0.0, units="kg/hr")
    condensate_to_wash = bst.Stream("condensate_to_wash", Water=0.0, units="kg/hr")
    # F1 (ash/residue cake) wash: the same ideas, settings in downstream.f1_washing.
    f1_cfg = _ATT_DOWNSTREAM["f1_washing"]
    f1_ratio = float(f1_cfg["wash_ratio_kg_per_kg_dry_cake"])
    condensate_to_f1_wash = bst.Stream("condensate_to_f1_wash", Water=0.0, units="kg/hr")

    W3 = bst.Mixer(
        "W3",
        ins=(U3C - 1, ec1_condensate),
        outs=("condensate_pool",),
    )

    SW = bst.Splitter(
        "SW",
        ins=W3 - 0,
        outs=("condensate_to_D1", "condensate_surplus"),
        split=1.0,
    )

    @SW.add_specification(run=True)
    def send_condensate_to_dissolution():
        demand_kgph = dissolution_water_kg_per_kg_Na2CO3 * max(
            float(RC1.outs[0].imass["Na2CO3"]), 0.0
        )
        demand_kgph = max(demand_kgph - float(wash_liquor.imass["Water"]), 0.0)
        pool_kgph = float(SW.ins[0].F_mass)
        SW.split = min(1.0, demand_kgph / pool_kgph) if pool_kgph > 0.0 else 1.0

    SX = bst.Splitter("SX", ins=SW - 1, outs=(condensate_to_wash, "condensate_surplus_f1"), split=0.0)

    @SX.add_specification(run=True)
    def send_surplus_to_wash():
        original = F2.outs[0]          # the cake of the previous iteration (F2 is defined below)
        demand_kgph = (W2.water_demand() if _cement_lime
                       else ratio * float(original.F_mass - original.imass["Water"]))
        surplus_kgph = float(SX.ins[0].F_mass)
        SX.split = min(1.0, demand_kgph / surplus_kgph) if surplus_kgph > 0.0 else 0.0

    SY = bst.Splitter("SY", ins=SX - 1, outs=(condensate_to_f1_wash, "excess_condensate"), split=0.0)

    @SY.add_specification(run=True)
    def send_surplus_to_f1_wash():
        original = F1.outs[0]          # the cake of the previous iteration (F1 is defined below)
        demand_kgph = f1_ratio * float(original.F_mass - original.imass["Water"])
        surplus_kgph = float(SY.ins[0].F_mass)
        SY.split = min(1.0, demand_kgph / surplus_kgph) if surplus_kgph > 0.0 else 0.0

    condensate_to_leach = bst.Stream("condensate_to_leach", Water=0.0, units="kg/hr") if use_ree else None
    SZ = None
    if use_ree:       # the condensate that nothing else needs is the water of the REE leach (clean water at about 52 C)
        SY.outs[1].ID = "condensate_surplus_leach"
        SZ = bst.Splitter("SZ", ins=SY - 1, outs=(condensate_to_leach, "excess_condensate"), split=0.0)

        @SZ.add_specification(run=True)
        def send_surplus_to_leach():
            demand_kgph = LC1.water_demand_kgph()     # uses the cake of the previous iteration
            surplus_kgph = float(SZ.ins[0].F_mass)
            SZ.split = min(1.0, demand_kgph / surplus_kgph) if surplus_kgph > 0.0 else 0.0

    cement_condensate_path = []
    if _cement_lime:
        surplus = (SZ if use_ree else SY).outs[1]
        surplus.ID = "condensate_surplus_cement"
        SCW = CementCondensateSplit("SCW", ins=surplus,
                                    outs=("excess_condensate", *cement_recycles.values()),
                                    preparations=cement_preparations)
        cement_condensate_path.append(SCW)

    D1 = bst.MixTank(
        "D1",
        ins=(
            RS1 - 0,
            SW - 0,
            dissolution_water,
            wash_liquor,
        ),
        outs=("dissolved_att_slurry",),
        tau=float(_ATT_DOWNSTREAM["dissolution_tau_h"]),
    )

    @D1.add_specification(run=True)
    def adjust_dissolution_water():
        att_residue = D1.ins[0]

        na2co3_kgph = max(
            float(att_residue.imass["Na2CO3"]),
            0.0,
        )
        demand_kgph = dissolution_water_kg_per_kg_Na2CO3 * na2co3_kgph
        recycled_water_kgph = float(wash_liquor.imass["Water"])

        dissolution_water.empty()
        makeup_kgph = demand_kgph - float(D1.ins[1].F_mass) - recycled_water_kgph
        dissolution_water.imass["Water"] = makeup_kgph if makeup_kgph > 1e-6 else 0.0      # no roundoff dust

    # --------------------------------------------------------------
    # F1 - First filtration (native BioSTEAM PressureFilter)
    #
    # Insoluble ATT residue is retained in the cake. The retained liquid is modeled as MOTHER LIQUOR, not
    # pure water: Water, Na2CO3, and NaOH are entrained in the same
    # proportion as the surrounding liquid phase.
    #
    # The 30 wt% cake-moisture target is retained for F1. The fraction
    # of mother liquor entrained is solved dynamically each run so that
    # the native filter reaches this water fraction while preserving the
    # liquid-phase composition in the retained liquor.
    #
    # Native SolidsSeparator convention:
    #   outs[0] = retentate / cake
    #   outs[1] = permeate / filtrate
    # --------------------------------------------------------------
    mother_liquor_IDs = (
        "Water",
        "Na2CO3",
        "NaOH",
        "NaCl",
        "KCl",
        *extra_cement_solutes,
    )
    filtration_solids_recovery = float(
        _ATT_DOWNSTREAM[
            "filtration_solids_recovery"
        ]
    )

    def make_initial_filter_split(chemicals):
        return {
            ID: (
                0.0
                if ID in mother_liquor_IDs
                else filtration_solids_recovery
            )
            for ID in chemicals.IDs
        }

    def add_mother_liquor_entrainment_spec(
        unit,
        target_cake_water_wt_frac,
        solids_recovery=filtration_solids_recovery,
    ):
        target = float(target_cake_water_wt_frac)

        @unit.add_specification(run=True)
        def adjust_mother_liquor_entrainment():
            feed = unit.ins[0]

            water_kgph = float(
                feed.imass["Water"]
            )
            dissolved_nonwater_kgph = sum(
                float(feed.imass[ID])
                for ID in mother_liquor_IDs
                if ID != "Water"
            )
            insoluble_feed_kgph = max(
                float(feed.F_mass)
                - water_kgph
                - dissolved_nonwater_kgph,
                0.0,
            )
            insoluble_solids_kgph = (
                solids_recovery
                * insoluble_feed_kgph
            )

            # If r is the fraction of mother liquor retained in the
            # cake, enforcing the target water fraction x gives:
            #
            #   x = r*W / [S + r*(W + D)]
            #
            # where W is liquid water, D is dissolved non-water solute,
            # and S is insoluble dry solids. Therefore:
            #
            #   r = x*S / [W - x*(W + D)]
            denominator = (
                water_kgph
                - target
                * (
                    water_kgph
                    + dissolved_nonwater_kgph
                )
            )

            if insoluble_solids_kgph <= 0.0:
                retained_liquor_fraction = 0.0
            elif denominator <= 0.0:
                raise ValueError(
                    f"{unit.ID}: target cake moisture cannot be "
                    "reached while retaining mother liquor at the "
                    "feed-liquid composition."
                )
            else:
                retained_liquor_fraction = (
                    target
                    * insoluble_solids_kgph
                    / denominator
                )

            # Zero-wash refiltration can give 1 + roundoff at identical moisture.
            if -1e-12 <= retained_liquor_fraction <= 1.0 + 1e-12:
                retained_liquor_fraction = min(1.0, max(0.0, retained_liquor_fraction))
            if not 0.0 <= retained_liquor_fraction <= 1.0:
                raise ValueError(
                    f"{unit.ID}: calculated mother-liquor retention "
                    f"fraction {retained_liquor_fraction:.6g} is "
                    "outside [0, 1]."
                )

            # Water split is handled by the native BioSTEAM moisture
            # specification. Dissolved solutes use the same retained
            # fraction so the cake liquid remains representative mother
            # liquor rather than pure water. All other components are
            # treated as insoluble solids and retained in the cake.
            for ID in feed.chemicals.IDs:
                if ID == "Water":
                    unit.isplit[ID] = 0.0
                elif ID in mother_liquor_IDs:
                    unit.isplit[ID] = (
                        retained_liquor_fraction
                    )
                else:
                    unit.isplit[ID] = (
                        solids_recovery
                    )

            unit._mother_liquor_retention_fraction = (
                retained_liquor_fraction
            )

    F1 = bst.PressureFilter(
        "F1",
        ins=D1 - 0,
        outs=(
            "att_char",
            "carbonate_solution",
        ),
        split=make_initial_filter_split(
            D1.outs[0].chemicals
        ),
        moisture_content=_ATT_DOWNSTREAM[
            "f1_cake_moisture_wt_frac"
        ],
    )

    add_mother_liquor_entrainment_spec(
        F1,
        _ATT_DOWNSTREAM[
            "f1_cake_moisture_wt_frac"
        ],
    )

    # --------------------------------------------------------------
    # F1 cake wash: the residue cake is re-slurried with condensate and fresh water in W1 and
    # refiltered in F1R at the F1 cake moisture; the wash liquor (dissolved Na2CO3 / NaOH of the cake moisture) is
    # combined with the F1 filtrate in MC, so it is causticized and its sodium is recovered. The cake is not dried.
    # --------------------------------------------------------------
    f1_moisture = float(_ATT_DOWNSTREAM["f1_cake_moisture_wt_frac"])
    F1.outs[0].ID = "att_char_unwashed"
    F1.outs[1].ID = "f1_filtrate"
    f1_wash_water = bst.Stream("f1_wash_water", Water=0.0, phase="l", T=float(f1_cfg["temperature_K"]))
    W1 = bst.MixTank("W1", ins=(F1 - 0, f1_wash_water, condensate_to_f1_wash),
                     outs=("f1_wash_slurry",), tau=float(f1_cfg["contact_time_h"]))

    @W1.add_specification(run=True)
    def adjust_f1_wash_feed():
        original = F1.outs[0]
        dry_cake = float(original.F_mass - original.imass["Water"])
        from_condensate = float(condensate_to_f1_wash.imass["Water"])
        f1_wash_water.empty()
        makeup = f1_ratio * dry_cake - from_condensate                                   # fresh makeup only
        f1_wash_water.imass["Water"] = makeup if makeup > 1e-6 else 0.0                 # no roundoff dust
        f1_wash_water.phase = "l"
        f1_wash_water.T = float(f1_cfg["temperature_K"])

    F1R = bst.PressureFilter(
        "F1R", ins=W1 - 0, outs=("att_char", "f1_wash_liquor"),
        split={ID: 0.0 if ID in mother_liquor_IDs else 1.0 for ID in F1.outs[0].chemicals.IDs},
        moisture_content=f1_moisture)
    add_mother_liquor_entrainment_spec(F1R, f1_moisture, solids_recovery=1.0)
    MC = bst.Mixer("MC", ins=(F1 - 1, F1R - 1), outs=("carbonate_solution",))
    carbonate_solution = MC - 0

    # Spent LC2 liquor goes to separate treatment. RO1C treats the kiln
    # exhaust on a separate gas line from U2 and SCRUB.
    LC1 = LC2 = RO1 = RO1C = None
    if use_ree:
        att_char_unleached = F1R.outs[0]
        att_char_unleached.ID = "att_char_unleached"
        shared = ("cake_moisture_wt_frac", "REO_per_TREE", "REE_molar_mass", "scale_reagents_with_REE", "reagent_excess")
        leach = ("hcl_mol_per_kg_char", "leach_liquor_kg_per_kg_char", "leach_tau_h", "hcl_mol_per_mol_REE", "overall_recovery")
        precipitation = ("oxalic_mol_per_kg_char", "oxalate_solution_kg_per_kg_char", "oxalate_tau_h",
                         "oxalate_per_REE", "precipitate_wash_efficiency")
        LC1 = ATTReeLeach(
            "LC1", ins=(att_char_unleached, bst.Stream("fresh_hcl"), bst.Stream("leach_water"), condensate_to_leach),
            outs=("ree_leach_filtrate", "leach_co2", "oxalate_solution_water", "att_char"),
            sargassum_feed=raw_feed,
            oxalate_water_demand=lambda cake, solids: LC2.oxalate_water_demand_kgph(cake, solids),
            **{k: float(ree_cfg[k]) for k in shared + leach})
        LC2 = ATTReePrecipitation(
            "LC2", ins=(LC1 - 0, bst.Stream("fresh_oxalic_acid"), LC1 - 2),
            outs=("roaster_feed", "spent_leachate"),
            leach=LC1,
            requested_grade=float(ree_cfg["product_REO_wt_frac"])
            if ree_grade is not None or "product_REO_wt_frac" in (ree_params or {}) else None,
            **{k: float(ree_cfg[k]) for k in shared + precipitation})
        RO1 = ATTReeRoaster(
            "RO1", ins=(LC2 - 0, bst.Stream("roaster_air")), outs=("ree_product", "roaster_exhaust"),
            temperature_K=float(ree_cfg["roaster_temperature_K"]), excess_air=float(ree_cfg["roaster_excess_air"]),
            heat_loss_fraction=float(ree_cfg["roaster_heat_loss_fraction"]), area_m2_per_t_per_day=float(ree_cfg["roaster_area_m2_per_t_per_day"]),
            refractory_factor=float(ree_cfg["roaster_refractory_factor"]))
        capture_cfg = _ATT_DOWNSTREAM["roaster_carbonation"]
        roaster_lime, dose_roaster, roaster_slaker = prepare_cement_lime("RO1C", "roaster_capture_lime")
        RO1C = ATTRoasterCarbonation(
            "RO1C", ins=(RO1 - 1, roaster_lime),
            outs=("roaster_capture_vent", "roaster_capture_residue"),
            prepare_lime=dose_roaster,
            **{k: float(capture_cfg[k]) for k in
               ("temperature_K", "pressure_drop_Pa", "blower_efficiency", "co2_capture", "lime_excess", "tau_h")})

    # --------------------------------------------------------------
    # C1 - Causticization
    #
    # Na2CO3 + Ca(OH)2 -> 2 NaOH + CaCO3
    #
    # Ca(OH)2 requirement is calculated automatically.
    # --------------------------------------------------------------
    lime, dose_c1, c1_slaker = prepare_cement_lime("C1", "lime")
    C1 = CausticizationReactor(
        "C1",
        ins=(
            carbonate_solution,
            lime,
        ),
        outs=("causticized_slurry",),
        conversion=_ATT_DOWNSTREAM["causticization_conversion"],
        lime_equiv=_ATT_DOWNSTREAM["lime_equiv"],
        target_temperature_K=_ATT_DOWNSTREAM["causticization_temperature_K"],
        prepare_lime=dose_c1,
        slurry_transfer_pressure_rise_Pa=CEMENT["c1"]["slurry_transfer_pressure_rise_Pa"] if _cement_lime else 0.0,
    )

    # --------------------------------------------------------------
    # F2 - Second filtration (native BioSTEAM RotaryVacuumFilter)
    #
    # CaCO3 and residual Ca(OH)2 are retained as the mineral cake.
    # The 25 wt% cake-moisture target is retained. As in F1, cake liquid
    # is treated as entrained mother liquor, so NaOH and residual Na2CO3
    # leave with the cake in proportion to the retained liquid water.
    #
    # A pressure-filter alternative (12-14 wt% moisture in the reviewed
    # CaCO3 literature) can be evaluated later. The present baseline
    # intentionally avoids extra dewatering beyond the ~25 wt% target.
    # --------------------------------------------------------------
    F2 = bst.RotaryVacuumFilter(
        "F2",
        ins=C1 - 0,
        outs=(
            "caco3_cake",
            "naoh_carbonate_liquor",
        ),
        split=make_initial_filter_split(
            C1.outs[0].chemicals
        ),
        moisture_content=_ATT_DOWNSTREAM[
            "f2_cake_moisture_wt_frac"
        ],
    )

    add_mother_liquor_entrainment_spec(
        F2,
        _ATT_DOWNSTREAM[
            "f2_cake_moisture_wt_frac"
        ],
    )

    # Single mixed washing stage, followed by native refiltration.
    # Fresh water dilutes the original cake mother liquor. The refilter
    # retains representative diluted liquor at the configured cake moisture.
    # No Ca(OH)2 dissolution or arbitrary sodium-removal efficiency is imposed.
    F2.outs[0].ID = "f2_unwashed_cake"
    wash_water = bst.Stream("f2_wash_water", Water=0.0, phase="l",
                            T=float(wash_settings["temperature_K"]))
    if _cement_lime:
        W2 = CementCakeWash("W2", ins=(F2 - 0, wash_water, condensate_to_wash),
                            outs=("caco3_cake", wash_liquor), solutes=mother_liquor_IDs)
        f2_wash_path = [W2]
    else:
        W2 = bst.MixTank("W2", ins=(F2 - 0, wash_water, condensate_to_wash),
                         outs=("f2_wash_slurry",), tau=float(wash_settings["contact_time_h"]))

        @W2.add_specification(run=True)
        def adjust_wash_feed():
            original = F2.outs[0]
            dry_cake = float(original.F_mass - original.imass["Water"])
            from_condensate = float(condensate_to_wash.imass["Water"])
            wash_water.empty()
            makeup = ratio * dry_cake - from_condensate
            wash_water.imass["Water"] = makeup if makeup > 1e-6 else 0.0
            wash_water.phase = "l"
            wash_water.T = float(wash_settings["temperature_K"])

        F2R = bst.RotaryVacuumFilter(
            "F2R", ins=W2 - 0, outs=("caco3_cake", wash_liquor),
            split={ID: 0.0 if ID in mother_liquor_IDs else 1.0 for ID in F2.outs[0].chemicals.IDs},
            moisture_content=float(_ATT_DOWNSTREAM["f2_cake_moisture_wt_frac"]))
        add_mother_liquor_entrainment_spec(
            F2R, _ATT_DOWNSTREAM["f2_cake_moisture_wt_frac"], solids_recovery=1.0)
        f2_wash_path = [W2, F2R]

    # --------------------------------------------------------------
    # D2 - drying of the wet F2 CaCO3 cake before sale (att.yaml downstream.caco3_drying): the same ATT drum dryer
    # as D0, steam heated, drying air sized for the exhaust relative humidity, the dryer settings of feed_preparation.
    # The cake keeps the ID caco3_cake; F3 solids are already dry and cooled in SC3.
    # --------------------------------------------------------------
    dry_cfg = _ATT_DOWNSTREAM["caco3_drying"]

    def cake_dryer(ID, cake, air_ID, product_ID):
        wet_ID = product_ID + "_wet"
        cake.ID = wet_ID
        return ATTDrumDryer(
            ID, ins=(cake, bst.Stream(air_ID), bst.Stream(air_ID.replace("_air", "_backup_fuel"))),
            outs=(product_ID, air_ID.replace("_air", "_exhaust"), air_ID.replace("_air", "_emissions")),
            split={"Water": 1.0}, moisture_content=float(dry_cfg["product_moisture_wt_frac"]),
            T=_ATT_FEED_PREP["dryer_temperature_K"], P=101325.0, utility_agent="Steam",
            RH=float(_dryer_cfg["exhaust_relative_humidity"]),
            length_to_diameter=float(_dryer_cfg["drum_length_to_diameter"]),
            max_drum_diameter_m=float(_dryer_cfg["max_drum_diameter_m"]))

    if not _cement_lime:
        f2_wash_path.append(cake_dryer("D2", F2R.outs[0], "caco3_dryer_air", "caco3_cake"))

    # The original F2 filtrate and NaOH loop are unchanged. The wash liquor is recycled to the dissolver D1;
    # it is never routed to EC1.
    sp1_feed = F2 - 1

    # --------------------------------------------------------------
    # SP1 - Whole-liquor purge / recycle split
    #
    # The earlier model selectively recycled NaOH + water while sending
    # all residual Na2CO3 to purge. That separation had no defined
    # physical basis.
    #
    # The revised baseline uses BioSTEAM's native Splitter and applies
    # the same split to every dissolved component. The reported 95%
    # NaOH recycling value is provisionally interpreted as 95% of the
    # whole filtrate liquor recycled and 5% purged.
    #
    # This gives residual Na2CO3 a real system outlet and allows its
    # recycle concentration to be determined by steady-state convergence.
    # --------------------------------------------------------------
    liquor_recycle_fraction = float(_ATT_DOWNSTREAM["whole_liquor_recycle_fraction"])
    if not 0.0 < liquor_recycle_fraction < 1.0:
        raise ValueError("SP1 recycle fraction must be strictly between 0 and 1")

    SP1 = bst.Splitter(
        "SP1",
        ins=sp1_feed,
        outs=(
            "liquor_to_concentrator",
            "liquor_purge",
        ),
        split=liquor_recycle_fraction,
    )

    # --------------------------------------------------------------
    # Gross NaOH requirement (1 kg NaOH / kg DRY Sargassum)
    #
    # Dry Sargassum = the feedstock solids of the D0 outlet (the same
    # species U2 counts as dry feed, ash included). D0 is upstream of M1,
    # so no recycle liquor, fresh NaOH or other process chemical is in it.
    # --------------------------------------------------------------
    def required_gross_naoh_kgph():
        conditioned_sargassum = D0.outs[0]
        dry_feed_kgph = sum(
            float(conditioned_sargassum.imass[ID])
            for ID in _SARGASSUM_DRY_IDS
            if ID in conditioned_sargassum.chemicals
        )
        return naoh_kg_per_kg_dry * dry_feed_kgph

    # --------------------------------------------------------------
    # EC1 - Recycle-liquor evaporator (single effect, vacuum, 90 C)
    #
    # Only the water in excess of what the target concentration allows
    # after the fresh NaOH makeup (added in M1) is evaporated:
    #
    #     water_max = gross NaOH * (1 - x) / x - fresh solution water
    #     x = NaOH/(NaOH + H2O)
    #
    # No evaporation if the liquor already holds less water. EC1 is a simple
    # model: latent-heat duty, constant boiling-point elevation and a fixed
    # dissolved fraction of Na2CO3 (att.yaml downstream.ec1_*).
    # --------------------------------------------------------------
    if _ATT_DOWNSTREAM["recycle_naoh_concentration_basis"] != "naoh_plus_water":
        raise ValueError(
            "EC1 requires recycle_naoh_concentration_basis='naoh_plus_water'."
        )
    target_naoh_wt_frac = float(_ATT_DOWNSTREAM["recycle_naoh_wt_frac"])

    ec1_T = float(_ATT_DOWNSTREAM["concentration_temperature_K"])
    EC1 = NaOHEvaporator(
        "EC1",
        ins=SP1 - 0,
        outs=("ec1_concentrate", ec1_condensate),
        T=ec1_T,
        heat_loss_fraction=_ATT_DOWNSTREAM["heat_loss_fraction"],
        extra_inorganic_solutes=extra_cement_solutes,
    )

    @EC1.add_specification(run=True)
    def set_ec1_water_limit():
        EC1.max_water_kgph = max(0.0,
            required_gross_naoh_kgph()
            * (1.0 - target_naoh_wt_frac)
            / target_naoh_wt_frac
            - float(fresh_naoh_solid.imass["Water"])
        )

    # XL1 - salt crystallizer on the EC1 concentrate: the NaCl and KCl of the seaweed ash leave as a salt cake; the clarified liquor
    # is the NaOH recycle.
    XL1 = ATTSaltCrystallizer(
        "XL1", ins=EC1 - 0, outs=(naoh_recycle, "salt_cake"), removal=float(salt_cfg["removal_fraction"]),
        cake_liquor_wt_frac=float(salt_cfg["cake_liquor_wt_frac"]), tau_h=float(salt_cfg["vessel_tau_h"]))

    # --------------------------------------------------------------
    # System
    # --------------------------------------------------------------
    path = [
        D0,
        M1,
        U2,
        *([*scrub_slaker, SCRUB, F3, SC3] if SCRUB is not None else []),
        U3HX,
        U3C,
        U3D,
        U3K,
        *([U3P, U3V] if psa else []),
        RC1,
        RS1,
        W3,
        SW,
        SX,
        SY,
        *([SZ] if SZ is not None else []),
        *cement_condensate_path,
        D1,
        F1,
        W1,
        F1R,
        MC,
        *([LC1, LC2, RO1, *roaster_slaker, RO1C] if LC1 is not None else []),
        *c1_slaker,
        C1,
        F2,
        *f2_wash_path,
        SP1,
        EC1,
        XL1,
    ]

    # Not matched: the fired heaters of U2 and the REE roaster (fuel-fired, no process stream pair) and the solids
    # cooler RC1. The HXN flashes every stream it matches and RC1's stream is all solid (no boiling point), so it
    # fails; a water proxy would misstate a 500 -> 90 C sensible duty. Its 1.6 MW is cooled with cooling water.
    HXN = HeatExchangerNetwork(
        "HXN", T_min_app=float(_ATT_HEAT_RECOVERY["minimum_approach_temperature_K"]),
        ignored=[U2, RC1, *([RO1] if RO1 is not None else [])])

    system_cls = CementSystem if _cement_lime else bst.System
    sys = system_cls(
        "att_s4" if _cement_lime else "att_sys",
        path=path,
        recycle=(naoh_recycle, ec1_condensate, tail_gas_fuel, wash_liquor, condensate_to_wash,
                 condensate_to_f1_wash, *([condensate_to_leach] if use_ree else []), *cement_recycles.values()),
        # The makeup/concentration specification is nonlinear.
        # Aitken acceleration can overshoot to nonphysical intermediate
        # recycle compositions (e.g., too little water at F1), so use the
        # unaccelerated fixed-point method for robust positive-flow
        # convergence.
        method="fixedpoint",
        # The tear stream is the EC1 concentrate (recovered NaOH only); the
        # fresh NaOH makeup in M1 closes the loop. BioSTEAM's default
        # tolerances (1 kmol/h, 1 %) are far too loose at the 1 kg/h basis
        # and would stop the iteration before the makeup has converged.
        molar_tolerance=1e-9,
        relative_molar_tolerance=1e-7,
        facilities=(HXN,),
    )

    return sys


def create_att_cement_system(ree_recovery=True, dust_t_per_year=None, dry_feed_kgph=None):
    """Simulate S4. REO On runs at its maximum dry-presscake throughput, in kg/h,
    set by the active lime supply. REO Off runs at the common feed of all cases
    (att.yaml att_s1.dry_feed_kgph, the REO On feed), with the supply as a cap.
    For the scale sensitivity only: dust_t_per_year {CKD, CBPD: active Ca(OH)2 t/yr} replaces the cement.yaml
    supplies (and the CKD:CBPD split), and dry_feed_kgph fixes the feed, with the supply as a cap."""
    from scipy.optimize import brentq

    reference = float(_ATT_DATA["scenarios"]["att_s1"]["dry_feed_kgph"])
    available = active_lime_supply_kgph(dust_t_per_year)
    # Build near the target feed so that the recycle starts close to it (the base cases build at the reference).
    if dry_feed_kgph is not None:
        start = float(dry_feed_kgph)
    elif dust_t_per_year is not None:
        start = reference * available / active_lime_supply_kgph()
    else:
        start = reference
    with bst.Flowsheet("att_s4"), cement_thermo_scope(cement_thermo(_att_thermo())):
        sys = create_att_system(start, ree_recovery=ree_recovery, psa=False,
                                co2_scrubber=True, _cement_lime=True)
    sys.operating_hours = CEMENT["operating_hours_per_year"]
    feed = sys.path[0].ins[0]
    reference_mol = feed.mol.copy()
    lime_units = [u for u in sys.units if isinstance(u, CementLimePreparation)]
    for unit in lime_units:
        unit.set_dust_supply(dust_t_per_year)
    ree_on = any(u.ID == "LC1" for u in sys.units)
    solve = ree_on and dry_feed_kgph is None
    last_dry = None

    def residual(dry_kgph):
        nonlocal last_dry
        feed.mol = reference_mol * (dry_kgph / start)
        # More of the sodium stays in the loop with staged washing, so the
        # fixed-point recycle needs more passes at the existing tolerance.
        sys.set_tolerance(mol=1e-13 * dry_kgph, rmol=1e-13, T=1e-5, rT=1e-5,
                          maxiter=400, method="fixedpoint")
        sys.simulate(design_and_cost=False)
        last_dry = dry_kgph
        return sum(u.gross_active_kgph for u in lime_units) - available

    if solve:
        # Start near the root and verify a sign-changing bracket using simulated demand.
        demand = residual(start) + available
        estimate = start * available / demand
        low, high = 0.99 * estimate, 1.01 * estimate
        while residual(low) > 0.0:
            low *= 0.5
        while residual(high) < 0.0:
            high *= 2.0
        dry = brentq(residual, low, high, xtol=1e-8)
        if dry != last_dry:
            residual(dry)
    else:
        residual(start)
    sys.simulate()
    used = sum(u.gross_active_kgph for u in lime_units)
    if solve and abs(used - available) > 1e-5:
        raise RuntimeError(f"S4 active lime demand {used:.8f} kg/h differs from supply {available:.8f} kg/h.")
    if used > available + 1e-5:
        raise RuntimeError(f"S4 active lime demand {used:.8f} kg/h exceeds supply {available:.8f} kg/h.")
    c1 = next(u for u in sys.units if u.ID == "C1")
    slurry = c1.outs[0]
    liquor = sum(slurry.imass[ID] for ID in ("Water", "NaOH", "Na2CO3", "NaCl", "KCl", "K2SO4"))
    suspended = 1.0 - liquor / slurry.F_mass
    if suspended > CEMENT["c1"]["maximum_suspended_solids_fraction"]:
        raise RuntimeError(f"S4 C1 suspended solids are {suspended:.1%}, above the slurry handling limit.")
    return sys


def _ccs_pvaf(rate, years):
    return (1-(1+rate)**(-years))/rate if rate else float(years)


def calculate_att_ccs_case(baseline, common, policies, include_storage_credit_in_45v_ci=False):
    """Apply workbook CCS and separate incentives to a current S3 baseline.

    ``common.ng`` is combustion-only CO2 per kg H2 from residual model fuel.
    Costs and emissions are incremental screening burdens; credits are
    discounted over operating life, with no stacking or process reconfiguration.

    The 45V CI is the net GWP after CCS with the avoided GCC and REO production
    credits added back. By default it also adds back the biogenic carbon storage
    credit (``baseline['storage']``, positive), so it holds no avoided-production
    or storage credit. ``include_storage_credit_in_45v_ci=True`` keeps the storage
    credit in the CI: the method of the source 45V/45Q workbooks. Only the 45V CI
    changes; the net GWP after CCS keeps the storage credit either way.
    """
    c, b = common, baseline
    captured = c['ng']*c['efficiency']
    capture_increment = captured*c['capture_cost']/1000
    transport_increment = captured*c['transport_cost']/1000
    storage_increment = captured*c['storage_cost']/1000
    added_cost = capture_increment+transport_increment+storage_increment
    capture_emissions = captured*c['capture_ef']
    transport_storage_emissions = captured*c['transport_storage_ef']
    added_emissions = capture_emissions+transport_storage_emissions
    avoided = captured-added_emissions
    msp, gwp = b['msp']+added_cost, b['gwp']-avoided
    storage_added_back = 0. if include_storage_credit_in_45v_ci else b['storage']
    ci = gwp+b['gcc']+b['reo']+b['ci_adjustment']+storage_added_back
    tier = 1. if ci<.45 else .334 if ci<1.5 else .25 if ci<2.5 else .2 if ci<=4 else 0.
    results = {}
    for policy, inputs in policies.items():
        p = dict(inputs)
        p['multiplier'] = 5 if p['pwa'] else 1
        if policy == '45V':
            p.update(ci=ci, storage_added_back=storage_added_back, tier=tier, base_rate=.6*tier)
            p['annual_rate'] = p['base_rate']*p['multiplier']
        else:
            annual_stored = captured*c['h2_kgph']*c['hours']/1000
            p.update(annual_stored_t=annual_stored, threshold_met=annual_stored>=p['threshold'])
            p['rate'] = p['base_rate']*p['multiplier'] if p['threshold_met'] and p['other_eligibility'] else 0.
            p['annual_rate'] = captured*p['rate']/1000
        p['annual_total'] = p['annual_rate']*c['h2_kgph']*c['hours']
        p['credit_pvaf'] = _ccs_pvaf(c['discount_rate'], min(c['lifetime'], p['duration']))
        p['lifetime_pvaf'] = _ccs_pvaf(c['discount_rate'], c['lifetime'])
        p['factor'] = p['credit_pvaf']/p['lifetime_pvaf']
        p['levelized'] = p['annual_rate']*p['factor']
        p.update(msp=msp-p['levelized'], gwp=gwp)
        results[policy] = p
    return dict(case=b['case'], baseline=b, common=c, captured=captured,
                residual=c['ng']-captured, transported=captured, stored=captured,
                capture_increment=capture_increment, transport_increment=transport_increment,
                storage_increment=storage_increment, added_cost=added_cost,
                capture_emissions=capture_emissions, transport_storage_emissions=transport_storage_emissions,
                added_emissions=added_emissions, avoided=avoided, msp=msp, gwp=gwp, policies=results)
