"""Build the Excel audit from the current comprehensive report model run.

Run from the repository root:
    python -m biorefineries.ATT.analyses.model_audit

Requires openpyxl. Excel recalculates the workbook on opening.
"""

import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter, quote_sheetname
from openpyxl.worksheet.hyperlink import Hyperlink

from . import comprehensive_report
from .paths import ATT_ROOT, results_root


NAVY = "17354B"
TEAL = "27665E"
LIGHT = "EDF4F5"
BLUE = "17588C"
RED = "9C1D15"
NUMBER = "#,##0.000000;[Red](#,##0.000000);0"
RESULT_NAME = "ATT_Model_Audit.xlsx"


def process_snapshot(system):
    """Capture quantities that require live streams or library objects."""
    from . import inventory, lca, scenarios

    streams = inventory._streams(system)
    units = inventory._units(system)
    chemistry = [
        dict(id=c.ID, formula=c.formula or "", mw=c.MW, atoms=dict(c.atoms))
        for c in streams["att_sargassum_feed"].chemicals
    ]
    elements = sorted({e for c in chemistry for e in c["atoms"]})
    boundary_atoms = {
        direction: {e: sum(s.get_atomic_flow(e) for s in group) for e in elements}
        for direction, group in (
            ("input", system.feeds),
            ("output", inventory._boundary_products(system)),
        )
    }
    return dict(
        chemistry=chemistry,
        boundary_atoms=boundary_atoms,
        water=inventory.get_att_water_balance(system),
        sodium_calcium=inventory.get_att_sodium_calcium_ledger(system),
        equipment=inventory.get_att_equipment_inventory(system),
        lca_inventory=lca.get_att_gwp_contributions(
            system, lca.apply_att_gwp(system, overrides=scenarios.lca_overrides()),
        ),
        reactor_daf_kgph=units["U2"]._daf_sargassum_kgph,
        reactor_dry_kgph=units["U2"]._dry_sargassum_kgph,
    )


class AuditBook:
    """Consistent worksheet layout and a roll-up of registered formula checks."""

    def __init__(self):
        self.workbook = Workbook()
        self.workbook.remove(self.workbook.active)
        self.workbook.properties.title = "ATT model audit"
        self.workbook.properties.subject = "Material balance, TEA, LCA and energy"
        self.workbook.calculation.fullCalcOnLoad = True
        self.checks = []

    def table(self, name, headers, rows=(), note=""):
        sheet = self.workbook.create_sheet(name)
        sheet.append([name])
        sheet.append([note])
        sheet.append([])
        sheet.append(list(headers))
        for row in rows:
            sheet.append([self._value(value) for value in row])
        return sheet

    @staticmethod
    def _value(value):
        if isinstance(value, (list, dict, tuple)):
            return json.dumps(value, ensure_ascii=False)
        if value in ("REE product sales", "REE sales"):
            return "REO revenue"
        return value

    def count_checks(self, sheet, column, first=5, last=None):
        end = last if last is not None else sheet.max_row
        if end >= first:
            address = f"${column}${first}:${column}${end}"
            self.checks.append((sheet.title, address))
            for label, color in (("PASS", TEAL), ("FAIL", RED)):
                sheet.conditional_formatting.add(
                    address.replace("$", ""),
                    CellIsRule(operator="equal", formula=[f'"{label}"'], font=Font(color=color, bold=True)),
                )

    def style(self):
        for sheet in self.workbook:
            sheet.sheet_view.showGridLines = False
            sheet.sheet_view.zoomScale = 90
            sheet.freeze_panes = "C5" if sheet.max_column >= 6 else "A5"
            sheet.sheet_properties.pageSetUpPr.fitToPage = True
            sheet.print_title_rows = "1:4"
            sheet.page_setup.orientation = "landscape"
            sheet.page_setup.fitToWidth = 1
            sheet.page_setup.fitToHeight = 0
            last = get_column_letter(sheet.max_column)
            sheet.auto_filter.ref = f"A4:{last}{sheet.max_row}"
            title_end = min(sheet.max_column, 5)
            sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=title_end)
            sheet.merge_cells(start_row=2, start_column=1, end_row=2, end_column=title_end)
            sheet["A1"].font = Font(name="Calibri", size=21, color=NAVY, bold=True)
            sheet["A2"].alignment = Alignment(wrap_text=True, vertical="center")
            sheet["A2"].font = Font(name="Calibri", size=11, color=TEAL)
            if sheet.title != "Overview":
                cell = sheet["A3"]
                cell.value = "Return to Overview"
                cell.hyperlink = Hyperlink(ref="A3", location="'Overview'!A1")
                cell.style = "Hyperlink"
            sheet.row_dimensions[1].height = 33
            sheet.row_dimensions[2].height = 38
            sheet.row_dimensions[4].height = 34
            sheet.sheet_properties.tabColor = (
                "83591C" if sheet.title.startswith(("TEA", "DCF")) else
                TEAL if sheet.title.startswith(("LCA", "Energy")) else NAVY
            )
            widths = []
            number_formats = []
            for col_idx, cells in enumerate(sheet.iter_cols(min_row=4), 1):
                label = str(cells[0].value or "")
                strings = [len(c.value) for c in cells[1:]
                           if c.data_type == "s" and isinstance(c.value, str)]
                width = min(58, max(14, len(label) + 2, min(max(strings, default=0) + 2, 54)))
                widths.append(width)
                use_exponent = any(x in label.lower() for x in ("error", "tolerance", "closure"))
                number_formats.append(
                    "#,##0" if sheet.title == "Overview" else "0.000E+00" if use_exponent else NUMBER
                )
                sheet.column_dimensions[get_column_letter(col_idx)].width = width
                cells[0].fill = PatternFill("solid", fgColor=NAVY)
                cells[0].font = Font(name="Calibri", bold=True, color="FFFFFF")
                cells[0].alignment = Alignment(vertical="center", wrap_text=True)
            for row in sheet.iter_rows(min_row=5):
                line_count = 1
                for cell, width, number_format in zip(row, widths, number_formats):
                    if cell.row % 2 == 0:
                        cell.fill = PatternFill("solid", fgColor=LIGHT)
                    if cell.data_type == "f":
                        if cell.number_format == "General":
                            cell.number_format = number_format
                        cell.font = Font(name="Calibri", color=TEAL)
                    elif cell.data_type in ("n", "b") and cell.value is not None:
                        if not isinstance(cell.value, bool) and cell.number_format == "General":
                            cell.number_format = number_format
                        cell.font = Font(name="Calibri", color=BLUE)
                    elif cell.hyperlink:
                        cell.style = "Hyperlink"
                    else:
                        cell.font = Font(name="Calibri", color=NAVY)
                    cell.alignment = Alignment(vertical="center", wrap_text=True)
                    if cell.data_type == "s" and cell.value:
                        line_count = max(line_count, 1 + int(len(str(cell.value)) / (width * 0.9)))
                sheet.row_dimensions[row[0].row].height = min(160, 14 * line_count + 4)

    def save(self, destination):
        self.style()
        destination.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=destination.parent, suffix=".xlsx", delete=False) as file:
            temporary = Path(file.name)
        try:
            self.workbook.save(temporary)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)


def _provenance(book, data):
    record = data["provenance"]
    rows = [
        ("Model Git branch", record["branch"], None),
        ("Model Git commit", record["commit"], None),
        ("Working tree", record["working_tree_state"], record["working_tree_status"]),
        ("Generated in UTC", record["generated_utc"], None),
    ]
    rows.extend(("Dependency version", name, version) for name, version in record["versions"].items())
    rows.extend(("SHA-256", filename, digest) for filename, digest in record["input_sha256"].items())
    sources = list((ATT_ROOT / "reference_data").glob("*.xlsx"))
    sources.extend(Path(__file__).parent.glob("model_audit*.py"))
    rows.extend(
        ("SHA-256", path.relative_to(ATT_ROOT).as_posix(), hashlib.sha256(path.read_bytes()).hexdigest())
        for path in sorted(sources)
    )
    book.table("Run Provenance", ("Record", "Item", "Details"), rows,
               note="Values were collected by the comprehensive report's current model workflow. File fingerprints identify inputs and audit code.")


def _overview(book, overview, data):
    master = book.workbook["Master Register"]
    counts = (
        ("Mass Balance parameters", "B", "Mass Balance"),
        ("TEA parameters", "B", "TEA"),
        ("LCA parameters", "B", "LCA"),
        ("Direct UCLA experimental data", "I", "A1"),
        ("Consistent with the original design", "J", "B1"),
        ("Modified from the original design", "J", "B2"),
        ("Independent engineering assumptions", "I", "A6"),
        ("Literature-based assumptions", "I", "A5"),
        ("Software internals or defaults", "I", "A7"),
        ("Insufficient source documentation", "I", "A9"),
    )
    for label, column, criterion in counts:
        overview.append([label, f'=COUNTIF(\'Master Register\'!${column}$5:${column}${master.max_row},"{criterion}")', "Master Register"])
    for outcome, title in (("PASS", "Successful reconciliations"), ("FAIL", "Unsuccessful reconciliations")):
        parts = [f'COUNTIF({quote_sheetname(name)}!{cells},"{outcome}")' for name, cells in book.checks]
        overview.append([title, "=" + "+".join(parts), "Counts only cells with an independent calculation check"])
    overview.append(["Model cases", len(data["tables"]["scenario_comparison"]), "REO Recovery On and REO Recovery Off for S1, S2 and S3. Both use the same REE-bearing feedstock."])
    overview.append(["Current model version", data["provenance"]["commit"], "Run Provenance"])
    issues = book.workbook["Issues and Follow-up"]
    for row in list(issues.iter_rows(min_row=5, values_only=True))[:6]:
        overview.append([f"{row[0]} · {row[1]}", row[2], row[5]])
    for sheet in book.workbook:
        if sheet == overview:
            continue
        overview.append(["Open worksheet", sheet.title, None])
        cell = overview.cell(overview.max_row, 2)
        cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"{quote_sheetname(sheet.title)}!A1")


def _prioritize_sheets(workbook):
    names = ("Overview", "Experimental Design vs Model", "Mass Balance", "Material Calculations",
             "Six Configurations", "TEA Calculation Audit", "LCA Calculation Audit", "Energy Calculation Audit",
             "Master Register", "Issues and Follow-up")
    position = 0
    for name in names:
        if name in workbook:
            sheet = workbook[name]
            workbook.move_sheet(sheet, offset=position - workbook.index(sheet))
            position += 1


def write_audit(destination, data):
    """Write the workbook from a comprehensive report snapshot with live audit data."""
    from .model_audit_evidence import write_evidence
    from .model_audit_ledgers import write_ledgers
    from .model_audit_material import write_material, write_scenario_comparison

    data = dict(data, tables=comprehensive_report.clean(comprehensive_report.tables(data)))
    live = {flag: detail["base"]["audit"] for flag, detail in data["details"].items()}
    data["audit_chemistry"] = live["True"]["chemistry"]
    data["audit_lca_inventory"] = {flag: row["lca_inventory"] for flag, row in live.items()}
    data["audit_equipment"] = {flag: row["equipment"] for flag, row in live.items()}
    book = AuditBook()
    overview = book.table(
        "Overview", ("Audit item", "Count or reference", "Notes"),
        note="Start with Experimental Design vs Model and Mass Balance. Blue numbers are imported inputs or model values. Green formulas recalculate from workbook cells.",
    )
    write_evidence(book, data)
    write_material(book, data)
    write_ledgers(book, data)
    write_scenario_comparison(book, data)
    _provenance(book, data)
    _prioritize_sheets(book.workbook)
    _overview(book, overview, data)
    book.save(Path(destination))


def generate(destination=None):
    """Simulate the active cases, then write the linked audit worksheets."""
    if destination is None:
        destination = results_root() / RESULT_NAME
    data = comprehensive_report.collect(audit_snapshot=process_snapshot)
    write_audit(destination, data)
    return Path(destination)


if __name__ == "__main__":
    print(f"Saved {generate().resolve()}")
