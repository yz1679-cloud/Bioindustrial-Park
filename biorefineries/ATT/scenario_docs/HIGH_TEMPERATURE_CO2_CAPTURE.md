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

The bed operates at 500 C. Capture remains 99% of incoming CO2, with 1.1
mol Ca(OH)2 supplied per mol captured CO2; Ca(OH)2 conversion therefore
remains 1/1.1. The net reaction is Ca(OH)2 + CO2 -> CaCO3 + H2O. The
fixed-conversion reaction is an engineering model transferred to high
temperature, not an experimentally validated reaction mechanism. No
Ca(OH)2 decomposition or new kinetics are included. Capture, particle
collection and residence time require experimental validation.

The specified waste lime has 40 wt% water; its dry solids are 92 wt%
Ca(OH)2 and 8 wt% inert minerals. This replaces the former 4 wt% CaCO3
and 4 wt% inert split. The single shared lime definition applies to both
existing lime users; C1 stoichiometry, conversion and dosing are unchanged.
Consequently, the comparison includes the directly affected carbonate
coproduct revenue, inert disposal and GCC displacement inventory as well
as the change in gas treatment. It is not a sequence-only comparison.

All incoming gas moisture, lime moisture and carbonation water leave SCRUB
as vapor. Dry solids retain no free water at the specified bed conditions;
there is no arbitrary 1 wt% moisture addition. Downstream equilibrium
condensation is recalculated. U3C condensate and EC1 condensate still feed
the existing water pool, dissolver, washes and REO recovery takeoffs.
U3D removed water retains its existing disposition. SC3 cools dry solids
to 70 C, the former D3 product-temperature basis, without changing their
composition or adding a drying operation.

SCRUB process heat equals Hnet(out) minus Hnet(in). Formation enthalpy,
lime heating, liquid-water sensible heat, vaporization and vapor sensible
heat are included once. Diagnostic heat components sum to this net duty;
they are not separate utilities. No thermal self-sufficiency is imposed.
The existing downstream heat-loss allowance applies to positive heating.
SC3 duty is the dry-solids enthalpy change. U3HX and U3C use their existing
thermodynamic models with the revised gas inventory.

The HXN algorithm, minimum approach and S2/S3 external waste-heat assumptions
are unchanged. Auxiliary H2 caloric carriers allow high-temperature duties
to enter the existing equilibrium HXN without attempting a solids flash
or using liquid water above its critical temperature. These carriers are
virtual and create no process feed, product, H2 demand or LCA burden. A
1 K numerical span represents the bed's isothermal net duty, above the
bed temperature for a sink and below it for a source. A 1e-6 mol/mol trace
of virtual water supports the equilibrium solver and stays vapor. SC3
uses a sensible gas carrier over its actual temperature interval, scaled
to the actual solids enthalpy change. Its intermediate heat-capacity
profile is an approximation. The integrated network checks enthalpy and
temperature feasibility on these carriers; detailed solids-side exchanger
design remains unavailable. External heat displaces only the existing
eligible sinks; it is not assigned automatically to the capture bed.

SCRUB costing uses a vertical vessel with the former 0.5 h contact time
transferred to solids holdup. Density, fill fraction, aspect ratio and hot
alloy factor reuse the existing U2 engineering basis. Wall weight uses
SS316 density with the existing Inconel-600 cost factor. The auxiliary
heating/cooling cost uses the existing BioSTEAM correlations. F3 uses native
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

Generated results, heat/utility and TEA/LCA comparison tables, supplemental
CCS/incentive comparison, stream compositions, equipment and balance audits:
results/high_temperature_capture/capture_comparison.html and
results/high_temperature_capture/capture_comparison.xlsx. Full original and
updated snapshots and the frozen supplemental inputs are in that folder.
These supersede the wet-capture configuration for this comparison only;
the existing comprehensive report has deliberately not been regenerated.

Implementation: units/_att.py contains SCRUB, F3 and SC3; system.py connects
the revised train; data/att.yaml contains the capture, lime and stream bases.
analyses/heat_duty.py includes positive capture heating and analyses/tea.py
handles removal of the exclusive wet-scrubbing water feed. The comparison
runner and its default destination are analyses/capture_comparison.py and
analyses/paths.py. Physical checks are in test/test_att_hot_capture.py and
the affected reported-result pins are in test/test_att_baseline.py.
