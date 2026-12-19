# Bioindustrial-Park: BioSTEAM's Premier Biorefinery Models and Results
# Copyright (C) 2026-, Yu Zhou,
#                      Yalin Li <mailto.yalin.li@gmail.com>
#
# This module is under the UIUC open-source license. See
# github.com/BioSTEAMDevelopmentGroup/biosteam/blob/master/LICENSE.txt
# for license details.

"""
Default output locations of the ATT runners.

All generated results go to ``biorefineries/ATT/results/`` (inside the ATT
project, located from this file, not from the current working directory; the
folder is git-ignored, like the other ``results`` folders). Set the ``ATT_PROJECT_RESULTS_DIR``
environment variable (``RESULTS_ENV``) to use another root; ``run all --out`` (analyses/run.py) sets it for every step, and each step also
accepts ``--out``.
Nothing is ever written to ``data/``.

Layout (keys of ``output_dir``)::

    baseline_1kg/              baseline_1kg   1 kg/h mass and energy audit
    full_scale/mass_energy/    mass_energy    inventory, balances, utilities, LCI
    full_scale/tea/            tea            MSP, CAPEX/OPEX, cases, sensitivities
    full_scale/lca/            lca            GWP100, contributions, scenarios
    full_scale/summary/        summary        consolidated results, final sheets C1-C14
    documentation/             documentation  master model documentation
    documentation/diagrams/    diagrams       process flow diagrams (1 kg/h basis)
    figures/                   figures        S1 and S2 flowsheet diagrams (run.py figures)
    s3_figures/                s3_figures     the 10-page S3 figure PDF (analyses/s3_figures.py)
    s3_results/                s3_results     S3 industrial heat cases and tables (analyses/s3_results.py)
    s4_cement/                 s4_cement      Cement capacity, coproducts and final S1/S3/S4 comparison
    sensitivity/               sensitivity    scale and CaCO3-price sensitivity (analyses/scale_price_sensitivity.py)
    comprehensive_report/      comprehensive_report   the S1/S3/S4 HTML report, figures and figure data
    avoided_emissions/         avoided_emissions      opt-in expanded-CI report, figures and sensitivity
    treatment_report/          treatment_report       treatment-basis screening tables
    validation/                validation     run summary, tests and QC tally
    high_temperature_capture/  capture_comparison  frozen UCLA before/after comparison
    adiabatic_capture/         adiabatic_capture   refinement comparison against the isothermal model
    tables/                    tables         ATT S1/S2 scenario tables (analyses/s2_marine.py and others)
"""
import os
from pathlib import Path

__all__ = ("PROJECT_ROOT", "ATT_ROOT", "RESULTS_ENV", "SUBDIRS", "results_root", "output_dir")

# biorefineries/ATT/analyses/paths.py -> repository root
PROJECT_ROOT = Path(__file__).resolve().parents[3]
# biorefineries/ATT/
ATT_ROOT = Path(__file__).resolve().parents[1]
# The one environment variable that overrides the output root (read here, set by analyses/run.py).
RESULTS_ENV = "ATT_PROJECT_RESULTS_DIR"

SUBDIRS = {
    "capture_comparison": "high_temperature_capture",
    "adiabatic_capture": "adiabatic_capture",
    "baseline_1kg": "baseline_1kg",
    "mass_energy": "full_scale/mass_energy",
    "tea": "full_scale/tea",
    "lca": "full_scale/lca",
    "summary": "full_scale/summary",
    "documentation": "documentation",
    "diagrams": "documentation/diagrams",
    "figures": "figures",
    "s3_figures": "s3_figures",
    "s3_results": "s3_results",
    "s4_cement": "s4_cement",
    "sensitivity": "sensitivity",
    "comprehensive_report": "comprehensive_report",
    "avoided_emissions": "avoided_emissions",
    "treatment_report": "treatment_report",
    "validation": "validation",
    "tables": "tables",
}


def results_root():
    """biorefineries/ATT/results/ (or the RESULTS_ENV environment variable)."""
    env = os.environ.get(RESULTS_ENV)
    if env:
        return Path(env).resolve()
    return ATT_ROOT / "results"


def output_dir(key, root=None):
    """Directory for one result group (see module docstring), under ``root`` or ``results_root()``."""
    return (Path(root) if root is not None else results_root()) / SUBDIRS[key]
