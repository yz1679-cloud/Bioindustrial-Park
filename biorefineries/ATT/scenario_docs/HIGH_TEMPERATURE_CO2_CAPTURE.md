# High-temperature CO2 capture: engineering basis and limitations

The active gas path is U2 -> SCRUB -> F3 -> U3HX -> U3C -> U3D -> U3K,
with the existing optional PSA path unchanged. SCRUB receives the complete
hot U2 gas, including its steam, and as-received waste lime. F3 separates
gas and dry solids at the bed temperature. Its gas goes to the existing
heat exchanger and condenser; its solids go through SC3 to the existing
scrubber_cake product. U3D dehydration and U3K compression specifications
are unchanged. D3, wet filtration, SF, the filtrate recycle and exclusive
scrubbing makeup water are removed because there is no wet cake to dewater
or dry. No separate lime pre-drying is introduced.

U2 delivers gas at 500 C. SCRUB solves for a common adiabatic outlet
temperature for the gas and solids. Capture remains 99% of incoming CO2,
with 1.1 mol Ca(OH)2 supplied per mol captured CO2. Ca(OH)2 conversion is
therefore 1/1.1. The model uses the net reaction Ca(OH)2 + CO2 -> CaCO3 + H2O.
These fixed conversions at the calculated outlet temperature are engineering
assumptions pending experimental validation. Particle collection and
residence time also require validation.

The restored shared lime basis is 40 wt% water and dry solids containing
92 wt% Ca(OH)2, 4 wt% CaCO3 and 4 wt% inert minerals. The as-received paste
contains 55.2 wt% Ca(OH)2, 2.4 wt% CaCO3 and 2.4 wt% inert minerals. SCRUB
and C1 dose against active Ca(OH)2. The model tracks the incoming CaCO3 in
the coproduct and the inert minerals in the non-saleable portion.

All incoming gas moisture, lime moisture and carbonation water leave SCRUB
as vapor. Dry solids retain no free water at the specified bed conditions;
there is no arbitrary 1 wt% moisture addition. Downstream equilibrium
condensation is recalculated. U3C condensate and EC1 condensate still feed
the existing water pool, dissolver, washes and REO recovery takeoffs.
U3D removed water retains its existing disposition. SC3 cools dry solids
to 70 C, the former D3 product-temperature basis, without changing their
composition or adding a drying operation.

SCRUB solves Hnet(out) = Hnet(in) at inlet gas pressure using the prescribed
gas and solid flows. Formation enthalpy, dry-lime heating, liquid-water
sensible heat, vaporization and vapor sensible heat enter once. The model
checks the water partial pressure against saturation before dry separation.
SCRUB has zero external heating and cooling. F3 passes the solved phase
temperatures to SC3 and U3HX. SC3 duty is the dry-solids enthalpy change.
U3HX and U3C use their existing thermodynamic models on the revised gas state.

The HXN receives the revised U3HX and SC3 cooling duties. SC3 uses a
virtual H2 caloric carrier over its actual temperature interval, scaled
to the solids enthalpy change. A 1e-6 mol/mol trace of virtual water supports
the equilibrium solver and stays vapor. The carrier's intermediate heat
capacity approximates the solids profile. External heat displaces only the
existing eligible sinks. RO1 retains its implicit heat recovery, 900 C
roasting, 200 C exhaust and 90 C solids, and remains outside the HXN.

The HXN groups heat recipients whose target temperatures agree within
1e-6 K. Isothermal loads take priority within a group, so the D0 latent
load precedes C1 sensible heating at their shared target. Unit identifiers
resolve the remaining ties. The network retains the existing 10 K minimum
approach and serial matching method. RO1 fossil CO2 is counted from the
modeled oxalate carbon converted during roasting, separate from the
cradle-to-gate oxalic acid supply factor.

SCRUB costing uses a vertical vessel with the former 0.5 h contact time
transferred to solids holdup. Density, fill fraction, aspect ratio and hot
alloy factor reuse the existing U2 engineering basis. Wall weight uses
SS316 density with the existing Inconel-600 cost factor. The adiabatic bed
has no furnace or utility exchanger allowance. F3 uses native
vertical Flash gas-disengagement/shell sizing with zero liquid holdup and
surge time and the same hot alloy cost allowance. It is an ideal gas-solid
separator with complete solids recovery, preserving the original solids
recovery assumption; the gas-liquid sizing correlation is a shell-cost
analogy and does not establish particle collection performance. SC3 uses
the existing solids-cooler heat-transfer coefficient and material basis.
Bed internals, filtration elements, erosion, fouling, pressure drop,
elevated-temperature allowable stress, insulation and hot solids discharge
hardware are not separately designed or costed. Equipment costs are
screening estimates, not vendor estimates or a validated hot-bed design.
The bed holdup calculation does not establish gas superficial velocity,
bed voidage or contacting geometry. Small shell sizes can extrapolate
below the native vessel correlation bounds; this adds cost uncertainty.

The comparison runner reuses existing S1, marine S2 and industrial S3
calculations for REO Off and On. It freezes the pre-change model before
editing, including source hashes and software versions. It also freezes
the existing workbook-derived CCS parameters and policy assumptions, then
calls calculate_att_ccs_case with each newly calculated S3 baseline, main
CI, residual combustion-only CO2 and H2 production. The existing 45V tier,
45Q storage threshold and discounted credit calculations are recalculated;
the incentives remain mutually exclusive. Material and utility prices,
emission factors and credit methodologies are unchanged. No regulatory
research, sensitivity analysis, optimization or comprehensive-report
regeneration is part of this change.

Run `python -m biorefineries.ATT.analyses.capture_comparison --stage adiabatic`
to write the six-case comparison and CCS results in `results/adiabatic_capture/`.
The primary baseline is the frozen isothermal snapshot in
`results/high_temperature_capture/updated.json`. The historical comparison
also uses its `original.json` wet-capture snapshot. Main GWP100 includes
the existing GCC and REO displacement. The potential beach-decomposition
case applies the existing beach credit to that same basis.

Implementation: units/_att.py contains SCRUB, F3 and SC3; system.py connects
the revised train; data/att.yaml contains the capture, lime and stream bases.
The comparison runner is analyses/capture_comparison.py. Physical checks
are in test/test_att_hot_capture.py and the reported-result pins are in
test/test_att_baseline.py.
