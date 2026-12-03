# Internal heat recovery and thermal accounting

C1 operates at 70 °C following the UCLA clarification. Chemistry, conversion,
feed composition, product yields and the separate EC1/RC1 temperatures are
unchanged. The focused three-version comparison and validation are generated
under `results/heat_recovery_correction/`; earlier artifacts are preserved.

`units/_heat_recovery.py` retains BioSTEAM's exchanger costing and utility
accounting. Its temperature-ordered serial allocator uses equilibrium T-P/H-P
calculations and tracks latent capacity as enthalpy at the saturation temperature.
The single-condensable shortcut is inappropriate for water mixed with permanent
gas: a temperature below the water boiling point does not liquefy the whole gas.
Source and sink enthalpy limits are respected and temperature ordering allocates
lower-grade sources to compatible preheating loads. The network remains a serial
exchanger synthesis heuristic; an unrestricted heat-cascade target is an upper
bound, not proof that a particular finite exchanger network attains that bound.

Sensible-only water carriers use sufficient virtual pressure to remain liquid
throughout their specified temperature range, following the existing U3D method.
Carrier pressure is not a change to process-stream pressure or process chemistry.
Latent carriers use the saturated vapor-to-liquid stream enthalpy difference
at their assigned temperature and pressure. The network iterates outlet
enthalpy and vapor quality as well as temperature, pressure and component flow.
Residual utility exchangers retain
the original unit's heat-transfer efficiency, including C1/EC1's heat-loss factor
of 1.05. Boiler efficiency (0.80) and fired-heater efficiency (0.90) apply separately
to convert delivered utility heat to purchased fuel LHV; they are not charged twice.
Process recovery is counted once, on the receiving side. External marine/industrial
waste heat displaces only the residual utility requirement after internal recovery.

Every network rebuild checks equilibrium H-P state consistency, exchanger and
source/sink lifecycle enthalpy closure, and countercurrent temperature profiles
against the 10 K minimum approach. Physical violations and failure to converge
raise explicit errors. Independent
regression tests use a finer profile grid and also check retention of wet-gas heat
recovery and utility-efficiency accounting. These checks supplement mass, element,
recycle and DCF validation; passing a duty-only balance is insufficient.

EC1 sensible reheating is the native component enthalpy difference rather than
inlet heat capacity multiplied by the temperature rise. This exactly integrates
the existing temperature-dependent component heat capacities. It does not add a
concentrated-solution property model, heat of concentration or reaction assumption.
Evaporation and condensation use the same caloric water enthalpy reference.
The energy ledger identifies the native solid/liquid salt reference offset
separately from the unresolved aqueous crystallization heat.

## Concentrated-solution limitation

C1 retains its 298.15 K infinite-dilution aqueous-ion formation reference. Mixed
NaOH/Na2CO3/NaCl/KCl liquor and lime/calcite solids are not represented by a validated
electrolyte excess-enthalpy model. The former uncertainty screening at 90 °C is not
a bound at 70 °C. Native component Cp integration improves numerical thermodynamic
consistency without claiming that pure-component additive Cp is a measured liquor Cp.

The [OxyChem handbook](https://www.oxychem.com/siteassets/documents/chlor-alkali/caustic-soda-handbook.pdf),
Table 3 and Graph 6, gives binary NaOH-water properties. The calorimetry in
[Journal of Chemical & Engineering Data, DOI 10.1021/je010314h](https://doi.org/10.1021/je010314h)
is at 25 °C. Neither alone validates this multicomponent slurry at 70 °C. Applying
either as a complete replacement would introduce unsupported mixing/temperature
assumptions. A defensible electrolyte model requires additional mixed-solution
enthalpy/Cp or validated interaction data and a consistent reference for all units.

Sensitivity calculations use an illustrative Cp perturbation of 0.1 kJ/(kg K)
to show the scale of the C1/EC1 temperature-change terms. This is a sensitivity
input, not an experimental confidence interval or a validated uncertainty bound.
The generated comparison documents the thermal effect separately from the
inherited heat-recovery corrections.
