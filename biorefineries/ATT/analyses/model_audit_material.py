"""Excel reconstruction of ATT material balances and six-case reporting bases."""

from collections import defaultdict

from openpyxl.utils import get_column_letter, quote_sheetname

from .avoided_emissions import reference_rows


REL_TOL = 1e-8
ABS_TOL = 1e-6
CLOSURE_TOL = 1e-7


def _case(flag):
    return "REO On" if flag == "True" else "REO Off"


class StreamTable:
    """References to simulated stream components and spreadsheet atom flows."""

    def __init__(self, book, data, elements, chemistry_rows, unit_ports=False):
        self.name = "Unit Streams" if unit_ports else "Boundary Streams"
        self.atom_columns = {element: get_column_letter(12 + i) for i, element in enumerate(elements)}
        self.references = {}
        self.model_values = {}
        self.blocks = {}
        rows = []
        for flag, details in data["details"].items():
            first = len(rows) + 5
            base = details["base"]
            for record in base["unit_streams" if unit_ports else "external"]:
                i = len(rows) + 5
                component = record["component"]
                direction = ("input" if record["port"].startswith("in") else "output") if unit_ports else record["direction"]
                qualifier = record["unit"] if unit_ports else record["category"]
                port = record["port"] if unit_ports else None
                stream = record["stream"]
                included = "No" if unit_ports and qualifier == "U2" and port == "in1" else "Yes"
                role = record.get("note", record.get("basis"))
                if unit_ports and stream == "att_gas" and component == "CO2":
                    role = "Unchanged specified yield in the active U2 closure. See close_att_u2_balance."
                key = (flag, qualifier, port, stream, component) if unit_ports else (flag, stream, component)
                self.references[key] = i
                self.model_values[key] = record["kg_per_h"]
                atoms = []
                if component != "TOTAL":
                    j = chemistry_rows[component]
                    atoms = [
                        f"=G{i}/'Chemistry'!$C${j}*'Chemistry'!${get_column_letter(n + 4)}${j}"
                        for n in range(len(elements))
                    ]
                rows.append([
                    _case(flag), qualifier, port, stream, direction, component, record["kg_per_h"],
                    record["T_C"], record.get("P_kPa"), included, role, *atoms,
                ])
            self.blocks[flag] = first, len(rows) + 4
        note = (
            "TOTAL is the exported port mass. Component rows give the detailed flows. "
            "U2 furnace inlet is marked outside the process-material boundary. Sum after selecting one port, direction and unit."
            if unit_ports else
            "TOTAL is the exported stream mass. Component rows are the basis for the independent material and atom sums. "
            "Fuel in utility ledgers is outside this process-stream boundary."
        )
        book.table(self.name, [
            "Case", "Unit" if unit_ports else "Category", "Port", "Stream", "Direction", "Component",
            "Model kg/h", "Temperature °C", "Pressure kPa", "In material balance?", "Modeled role",
            *(f"{el} kmol atoms/h" for el in elements),
        ], rows, note=note)

    def cell(self, *key):
        i = self.references.get(key)
        return f"{quote_sheetname(self.name)}!$G${i}" if i else "0"

    def model(self, *key):
        return self.model_values.get(key, 0.0)

    def sum(self, flag, column="G", **criteria):
        first, last = self.blocks[flag]
        sheet = quote_sheetname(self.name)

        def span(col):
            return f"{sheet}!${col}${first}:${col}${last}"

        args = [span(column)]
        for criterion, value in criteria.items():
            args.extend([span(criterion), f'"{value}"'])
        return f"SUMIFS({','.join(args)})"


def _match_status(row, calc="D", exported="E", delta="F", epsilon="G"):
    return f'=IF(ABS({delta}{row})<=MAX({epsilon}{row},ABS({exported}{row})*{REL_TOL}),"PASS","FAIL")'


class MaterialChecks:
    """A readable vertical calculation chain with formula and runtime columns."""

    def __init__(self, flag, rows):
        self.flag = flag
        self.rows = rows

    def put(self, item, unit, expression, model=None, method="", epsilon=ABS_TOL):
        row = len(self.rows) + 5
        value = "=" + expression if isinstance(expression, str) else expression
        if model is None:
            self.rows.append([_case(self.flag), item, unit, value, None, None, None, None, method])
        else:
            self.rows.append([
                _case(self.flag), item, unit, value, model, f"=D{row}-E{row}", epsilon,
                _match_status(row), method,
            ])
        return f"D{row}"


def _write_boundary(book, data, external, ports, elements):
    mass_rows = []
    atom_rows = []
    unit_rows = []
    unit_elements = []
    checks = {str(row["ree_enabled"]): row for row in data["balances"]}
    for flag, case_data in data["details"].items():
        base = case_data["base"]
        live = base["audit"]
        summary = checks[flag]
        for direction in ("input", "output"):
            i = len(mass_rows) + 5
            components = external.sum(flag, E=direction, F="<>TOTAL")
            totals = external.sum(flag, E=direction, F="TOTAL")
            mass_rows.append([
                _case(flag), "Plant boundary " + direction, "kg/h", "=" + components,
                summary[f"mass_{'in' if direction == 'input' else 'out'}_kgph"],
                f"=D{i}-E{i}", ABS_TOL, _match_status(i),
                f"Total-record cross-check is the SUMIFS on Boundary Streams for direction {direction} and component TOTAL.",
            ])
            i = len(mass_rows) + 5
            mass_rows.append([
                _case(flag), "Boundary stream total " + direction, "kg/h", "=" + totals,
                summary[f"mass_{'in' if direction == 'input' else 'out'}_kgph"],
                f"=D{i}-E{i}", ABS_TOL, _match_status(i), "Inventory totals are kept separate from component rows.",
            ])
        i = len(mass_rows) + 5
        mass_rows.append([
            _case(flag), "Plant boundary relative closure (out − in) / in", "fraction",
            f"=(D{i-2}-D{i-4})/D{i-4}", summary["mass_relative_error"],
            f"=D{i}-E{i}", CLOSURE_TOL,
            f'=IF(AND(ABS(D{i})<=G{i},ABS(F{i})<=G{i}),"PASS","FAIL")',
            "Overall physical stream balance. The unit streams include internal recycles that are already excluded here.",
        ])
        for element in elements:
            i = len(atom_rows) + 5
            mass_col = external.atom_columns[element]
            atom_rows.append([
                _case(flag), element, "=" + external.sum(flag, mass_col, E="input"),
                "=" + external.sum(flag, mass_col, E="output"), f"=D{i}-C{i}",
                live["boundary_atoms"]["input"][element], live["boundary_atoms"]["output"][element],
                f"=E{i}/MAX(1,ABS(C{i}))", CLOSURE_TOL,
                f'=IF(AND(ABS(H{i})<=I{i},ABS(C{i}-F{i})<=I{i}*MAX(1,ABS(F{i})),'
                f'ABS(D{i}-G{i})<=I{i}*MAX(1,ABS(G{i}))),"PASS","FAIL")',
            ])
        ports_by_unit = defaultdict(lambda: defaultdict(list))
        for entry in base["unit_streams"]:
            if entry["component"] == "TOTAL" and not (entry["unit"] == "U2" and entry["port"] == "in1"):
                ports_by_unit[entry["unit"]][entry["port"][:2]].append(entry["stream"])
        for unit in base["unit_balances"]:
            i = len(unit_rows) + 5
            unit_id = unit["unit"]
            kwargs = {"B": unit_id, "J": "Yes", "F": "TOTAL"}
            unit_rows.append([
                _case(flag), unit_id, unit["type"], ", ".join(ports_by_unit[unit_id]["in"]),
                ", ".join(ports_by_unit[unit_id]["ou"]), "=" + ports.sum(flag, E="input", **kwargs),
                "=" + ports.sum(flag, E="output", **kwargs), f"=G{i}-F{i}", f"=H{i}/MAX(1,ABS(F{i}))",
                unit["mass_in_kgph"], unit["mass_out_kgph"], unit["mass_relative_error"], CLOSURE_TOL,
                f'=IF(AND(ABS(I{i})<=M{i},ABS(F{i}-J{i})<=M{i}*MAX(1,ABS(J{i})),'
                f'ABS(G{i}-K{i})<=M{i}*MAX(1,ABS(K{i}))),"PASS","FAIL")',
            ])
            for el in elements:
                i = len(unit_elements) + 5
                col = ports.atom_columns[el]
                unit_elements.append([
                    _case(flag), unit_id, el,
                    "=" + ports.sum(flag, col, B=unit_id, E="input", J="Yes"),
                    "=" + ports.sum(flag, col, B=unit_id, E="output", J="Yes"),
                    f"=E{i}-D{i}", f"=F{i}/MAX(1,ABS(D{i}))",
                    unit.get(f"{el}_relative_error"), CLOSURE_TOL,
                    f'=IF(ABS(G{i})<=I{i},"PASS","FAIL")',
                ])
    sheet = book.table("Mass Balance", (
        "Case", "Reconciliation", "Unit", "Excel", "Model", "Excel − model", "Tolerance", "Status", "Method",
    ), mass_rows, note="Physical flows are shared by S1–S3 within each REO recovery setting. Open Boundary Streams for each feed and outlet.")
    book.count_checks(sheet, "H")
    sheet = book.table("Unit Mass Balance", (
        "Case", "Unit", "Class", "Inlets", "Outlets", "Excel in kg/h", "Excel out kg/h", "Out − in kg/h",
        "Scaled relative closure", "Model in kg/h", "Model out kg/h", "Model relative error", "Tolerance", "Status",
    ), unit_rows, note="Balances use every implemented material port. The denominator floor is 1 kg/h for idle units.")
    book.count_checks(sheet, "N")
    sheet = book.table("Element Balance", (
        "Case", "Element", "Excel in kmol atoms/h", "Excel out kmol atoms/h", "Out − in kmol atoms/h",
        "Model in kmol atoms/h", "Model out kmol atoms/h", "Scaled relative closure", "Tolerance", "Status",
    ), atom_rows, note="Component mass divided by model molecular weight times formula atom count. Ash and lumped REO have no assigned atoms. Denominator floor is 1 kmol atoms/h for absent species.")
    book.count_checks(sheet, "J")
    sheet = book.table("Unit Element Balance", (
        "Case", "Unit", "Element", "Excel in kmol atoms/h", "Excel out kmol atoms/h",
        "Out − in kmol atoms/h", "Excel scaled closure", "Model relative error", "Tolerance", "Status",
    ), unit_elements, note="Elemental checks use the included unit ports and formula atom coefficients. The exported model error is shown where inventory reports that element. The Excel denominator floor is 1 kmol atoms/h.")
    book.count_checks(sheet, "J")


def _write_components(book, data, external, ports, chemistry):
    rows = []
    for flag, detail in data["details"].items():
        stream_components = {r["component"] for r in detail["base"]["external"] if r["component"] != "TOTAL"}
        for item in chemistry:
            ID = item["id"]
            if ID not in stream_components:
                continue
            i = len(rows) + 5
            incoming = external.sum(flag, E="input", F=ID)
            outgoing = external.sum(flag, E="output", F=ID)
            formed = ports.sum(flag, E="output", F=ID, J="Yes")
            consumed = ports.sum(flag, E="input", F=ID, J="Yes")
            rows.append([
                _case(flag), ID, item["formula"], "=" + incoming, "=" + outgoing, f"=E{i}-D{i}",
                f"={formed}-{consumed}", f"=F{i}-G{i}", ABS_TOL,
                f'=IF(ABS(H{i})<=MAX(I{i},MAX(ABS(D{i}),ABS(E{i}))*{REL_TOL}),"PASS","FAIL")',
            ])
    sheet = book.table("Component Balance", [
        "Case", "Species", "Model formula", "Boundary in kg/h", "Boundary out kg/h",
        "Boundary net kg/h", "Net formed across units kg/h", "Residual kg/h", "Tolerance kg/h", "Status",
    ], rows, note="Reaction changes species inventories. A positive net species flow is formation, not an elemental closure error. This check reconciles process-wide formation against the simulated unit ports.")
    book.count_checks(sheet, "J")


def _write_process_checks(book, data, external, ports, chemi):
    current = {r["parameter"]: r["value"] for r in data["assumptions"]}
    rows = []
    for flag, details in data["details"].items():
        base = details["base"]
        live = base["audit"]
        report_dry = next(r["dry_feed_kgph"] for r in data["functional"] if str(r["ree_enabled"]) == flag)
        check = MaterialChecks(flag, rows).put
        config = lambda path: current["att." + path]
        boundary = lambda ID, c="TOTAL": external.cell(flag, ID, c)
        signal = lambda unit, port, ID, c="TOTAL": ports.cell(flag, unit, port, ID, c)
        model = lambda unit, port, ID, c="TOTAL": ports.model(flag, unit, port, ID, c)
        mw = lambda chem: f"'Chemistry'!$C${chemi[chem]}"
        feed = boundary("att_sargassum_feed")
        water = boundary("att_sargassum_feed", "Water")
        wet = check("As-received wet presscake", "kg/h", feed, method="ATT boundary stream att_sargassum_feed")
        moisture = check("Presscake moisture", "mass fraction", f"{water}/{wet}",
                         method="Feed Water / total presscake. Separate fresh reference has a different material boundary.")
        dry = check("Presscake dry solids, including ash", "kg/h", f"{wet}*(1-{moisture})",
                    report_dry, "Current report dry-feed throughput counts only incoming presscake solids.")
        ash = check("Total presscake ash including salts and REO", "kg/h",
                    "+".join(boundary("att_sargassum_feed", c) for c in ("Ash", "NaCl", "KCl", "REO")),
                    method="The formula-free Ash surrogate is just the insoluble portion. See ATTReactor._run.")
        check("Dry-basis ash fraction", "mass fraction", f"{ash}/{dry}", method="All ash / dry presscake")
        check("Dry ash-free presscake", "kg/h", f"{dry}-{ash}", live["reactor_daf_kgph"],
              "Dry ash-free feed equals dry feed minus all ash. See Gas Yield Calculations for the reported gas slate.")
        returned_salts = check("NaCl and KCl returned to M1", "kg/h",
                               "+".join(signal("M1", "in1", "naoh_recycle", c) for c in ("NaCl", "KCl")),
                               method="U2 includes these returned salts in dry species and in ash. They cancel on the DAF basis.")
        check("U2 inlet dry-feed variable (includes recycled salts)", "kg/h", f"{dry}+{returned_salts}",
              live["reactor_dry_kgph"],
              "The internal reactor variable counts returned NaCl/KCl. It differs from dry presscake at the plant boundary.")
        target = check("D0 dried feed target moisture", "mass fraction",
                       config("feed_preparation.att_sargassum_moisture_wt_frac"),
                       method="data/att.yaml feed_preparation.att_sargassum_moisture_wt_frac")
        product = "att_moisture_adjusted_sargassum"
        dried = check("D0 conditioned feed", "kg/h", f"{dry}/(1-{target})", model("D0", "out0", product),
                      "Dry solids divided by post-dryer solids fraction.")
        check("D0 net water evaporated", "kg/h", f"{water}-({dried}-{dry})",
              model("D0", "out1", "dryer_exhaust", "Water") - model("D0", "in1", "dryer_air", "Water"),
              "D0 exhaust minus inlet air water. Useful drying heat also depends on state, air and heat integration.")

        dosage = check("Gross NaOH dose per dry feed", "kg/kg dry",
                       config("reactor.cases.Ni-CatATT_1to1.naoh_kg_per_kg_dry"),
                       method="data/att.yaml; gross dose includes recycled and fresh NaOH.")
        gross = check("Gross NaOH entering U2", "kg/h", f"{dry}*{dosage}",
                      model("U2", "in0", "att_feed", "NaOH"), "system.py required_gross_naoh_kgph")
        recycle = check("NaOH returned after EC1 and XL1", "kg/h",
                        signal("M1", "in1", "naoh_recycle", "NaOH"),
                        method="Internal recycle. See detailed Unit Streams for gross liquor and EC1 concentrate.")
        makeup = check("NaOH makeup at M1", "kg/h", f"MAX(0,{gross}-{recycle})",
                       base["products"]["fresh_naoh_kgph"],
                       "Separate from any REE neutralization NaOH and from gross caustic dose.")
        check("Effective NaOH recovery from makeup", "fraction", f"1-{makeup}/{gross}",
              next(r["value"] for r in live["sodium_calcium"] if r["item"].startswith("Effective")),
              "Includes all modeled loop losses. Whole-liquor split and C1 conversion are different quantities.")
        check("REE neutralization NaOH", "kg/h", boundary("leachate_naoh", "NaOH"),
              method="Boundary-only NaOH for leachate neutralization, absent with REO Recovery Off.")
        check("NaOH loss in liquor purge", "kg/h", boundary("liquor_purge", "NaOH"),
              method="Opening the recycle boundary reveals purge and salt cake loss.")
        check("NaOH loss with XL1 salt cake", "kg/h", boundary("salt_cake", "NaOH"),
              method="NaOH in entrained liquor of the salt cake.")
        check("NaOH leaving in the marketable CaCO₃ cake stream", "kg/h", boundary("caco3_cake", "NaOH"),
              method="Component mass. Saleable product is accounted on contained CaCO₃ only.")
        u2_x = check("U2 NaOH-to-carbonate conversion (specified)", "fraction",
                     config("reactor.material_balance.naoh_to_na2co3_conversion"),
                     method="data/att.yaml reactor.material_balance. Workbook 261023 B15 is an assumed condition.")
        u2_na2_in = signal("U2", "in0", "att_feed", "Na2CO3")
        check("U2 carbonate formed (net of returned carbonate)", "kg/h",
              f"{gross}/{mw('NaOH')}*{u2_x}/2*{mw('Na2CO3')}",
              model("U2", "out1", "att_residue", "Na2CO3") - model("U2", "in0", "att_feed", "Na2CO3"),
              "Two mol NaOH per mol Na₂CO₃. Recycle carbonate is reported separately.")
        check("U2 gross carbonate already present in feed", "kg/h", u2_na2_in,
              method="Inlet carbonate includes crystallized and dissolved recycled carbonate.")
        c1_x = check("C1 causticization conversion (specified)", "fraction", config("downstream.causticization_conversion"),
                     method="data/att.yaml downstream.causticization_conversion")
        c1_lime = check("C1 lime equivalence (specified)", "mol/mol Na₂CO₃", config("downstream.lime_equiv"),
                        method="Pure Ca(OH)₂ dosing factor. Wet waste-lime paste includes water and other solids.")
        feed_carb = signal("C1", "in0", "carbonate_solution", "Na2CO3")
        reacted = check("C1 carbonate converted", "kmol/h", f"{feed_carb}/{mw('Na2CO3')}*{c1_x}",
                        (model("C1", "in0", "carbonate_solution", "Na2CO3")
                         - model("C1", "out0", "causticized_slurry", "Na2CO3"))
                        / next(c["mw"] for c in data["audit_chemistry"] if c["id"] == "Na2CO3"),
                        "C1 reaction Na₂CO₃ + Ca(OH)₂ → 2 NaOH + CaCO₃.")
        check("C1 pure Ca(OH)₂ feed", "kg/h", f"{feed_carb}/{mw('Na2CO3')}*{c1_lime}*{mw('CaOH2')}",
              model("C1", "in1", "lime", "CaOH2"), "Base the lime dose on total carbonate entering C1.")
        check("C1 pure Ca(OH)₂ consumed", "kg/h", f"{reacted}*{mw('CaOH2')}",
              (model("C1", "in0", "carbonate_solution", "CaOH2") + model("C1", "in1", "lime", "CaOH2")
               - model("C1", "out0", "causticized_slurry", "CaOH2")), "One mole per mol carbonate reacted.")
        check("C1 NaOH formation", "kg/h", f"2*{reacted}*{mw('NaOH')}",
              (model("C1", "out0", "causticized_slurry", "NaOH")
               - model("C1", "in0", "carbonate_solution", "NaOH") - model("C1", "in1", "lime", "NaOH")),
              "Subtract NaOH already present in C1 inlet streams.")
        check("C1 CaCO₃ net formation", "kg/h", f"{reacted}*{mw('CaCO3')}",
              (model("C1", "out0", "causticized_slurry", "CaCO3")
               - model("C1", "in0", "carbonate_solution", "CaCO3") - model("C1", "in1", "lime", "CaCO3")),
              "Subtract inlet CaCO₃, including carbon introduced with lime.")
        check("Contained CaCO₃ leaving in both product cakes", "kg/h",
              boundary("caco3_cake", "CaCO3") + "+" + boundary("scrubber_cake", "CaCO3"),
              base["products"]["caco3_component_kgph"], "Inventory sums C1 and scrubber routes after filtration/drying.")
        check("SP1 whole-liquor recycle fraction", "fraction",
              f"{signal('SP1', 'out0', 'liquor_to_concentrator')}/"
              f"({signal('SP1', 'out0', 'liquor_to_concentrator')}+{boundary('liquor_purge')})",
              config("downstream.whole_liquor_recycle_fraction"), "SP1 splits the whole liquid filtrate, including carbonate.")
        check("Contained REO in marketed stream", "kg/h", boundary("ree_product", "REO"),
              base["products"]["reo_component_kgph"],
              "The model tracks contained oxide, with product purity and commercial equivalence unverified.")
    sheet = book.table("Material Calculations", [
        "Case", "Calculation or input", "Unit", "Excel", "Model or configured check", "Excel − model",
        "Abs. tolerance", "Status", "Source or method",
    ], rows, note="Numerical reconciliation uses the larger of the displayed absolute tolerance and 10⁻⁸ × |model value|. An empty status indicates an input or intermediate.")
    book.count_checks(sheet, "H")


def _write_residue(book, data, external, ports, chemistry_rows):
    rows = []
    ash_yield = next(r["value"] for r in data["assumptions"]
                     if r["parameter"] == "att.downstream.char.yield_g_per_g_dry_feed")
    for flag, details in data["details"].items():
        base = details["base"]
        check = MaterialChecks(flag, rows).put
        col = ports.atom_columns
        pseudo = ("ResidueCH", "ResidueCHO")
        mw = lambda c: f"'Chemistry'!$C${chemistry_rows[c]}"
        atoms = lambda c, e: f"'Chemistry'!${get_column_letter(list(col).index(e)+4)}${chemistry_rows[c]}"
        tracked = {}
        for element in ("C", "H", "O"):
            process_in = ports.sum(flag, col[element], B="U2", E="input", J="Yes")
            process_out = ports.sum(flag, col[element], B="U2", E="output")
            exempt = "+".join(ports.sum(flag, col[element], B="U2", F=c, E="output")
                              for c in ("Water", *pseudo))
            tracked[element] = check(
                "U2 " + element + " remaining before water and pseudo-products", "kmol atoms/h",
                f"{process_in}-({process_out}-({exempt}))",
                method="Except for product water and pseudo-products, U2 outlet inventories are specified by the gas slate, alkali stoichiometry and carried solids.",
            )
        c = tracked["C"]
        h_per_c = f"({atoms('ResidueCH', 'H')}/{atoms('ResidueCH', 'C')})"
        water = check("U2 outlet water from H closure", "kmol/h", f"({tracked['H']}-{h_per_c}*{c})/2",
                      method="Current positive-residual-carbon branch of close_att_u2_balance.")
        check("U2 outlet water from H closure", "kg/h", f"{water}*{mw('Water')}",
              ports.model(flag, "U2", "out0", "att_gas", "Water"), "Compare to the solver's reactor gas outlet.")
        oxygen = f"({tracked['O']}-{water})"
        for component, molar in (
            ("ResidueCHO", f"{oxygen}/{atoms('ResidueCHO','O')}"),
            ("ResidueCH", f"{c}-{oxygen}/{atoms('ResidueCHO','O')}"),
        ):
            check(
                "U2 mass of " + component, "kg/h", f"({molar})*{mw(component)}",
                ports.model(flag, "U2", "out1", "att_residue", component),
                "Two H/C-matched end members represent one unknown organic mixture. The balance does not identify actual molecules.",
            )
        dry = external.cell(flag, "att_sargassum_feed", "TOTAL") + "-" + external.cell(flag, "att_sargassum_feed", "Water")
        char_yield = check("RS1 dry insoluble-char target", "kg/kg dry", ash_yield,
                           method="Engineering selection in data/att.yaml downstream.char.yield_g_per_g_dry_feed.")
        mineral = "+".join(ports.cell(flag, "RS1", "in0", "cooled_att_residue", c) for c in ("Ash", "CharN", "CharS"))
        char = check("RS1 organic char after subtracting insoluble inorganics", "kg/h",
                     f"({dry})*{char_yield}-({mineral})",
                     ports.model(flag, "RS1", "out0", "att_residue_to_D1", "Char"),
                     "Mass target includes Ash, CharN, and CharS. Char then proceeds to separation or leaching.")
        leftover_c = f"({c}-{char}/{mw('Char')}*{atoms('Char','C')})"
        leftover_o = f"({oxygen}-{char}/{mw('Char')}*{atoms('Char','O')})"
        x2 = f"({leftover_o}/{atoms('ResidueCHO','O')})"
        lost_0 = check("RS1 untracked ResidueCH", "kg/h", f"({leftover_c}-{x2})*{mw('ResidueCH')}",
                       external.model(flag, "att_residue_untracked", "ResidueCH"), "RS1 C and O partition after subtracting modeled organic char.")
        lost_2 = check("RS1 untracked ResidueCHO", "kg/h", f"{x2}*{mw('ResidueCHO')}",
                       external.model(flag, "att_residue_untracked", "ResidueCHO"), "No assigned physical destination. The simulator phase is a bookkeeping property.")
        check("RS1 untracked residue combined", "kg/h", f"{lost_0}+{lost_2}",
              external.model(flag, "att_residue_untracked", "TOTAL"),
              "Current baseline excludes its disposal cost, treatment burden and storage credit.")
        for element in ("C", "H", "O"):
            check("RS1 untracked " + element, "kmol atoms/h",
                  f"{lost_0}/{mw('ResidueCH')}*{atoms('ResidueCH',element)}+"
                  f"{lost_2}/{mw('ResidueCHO')}*{atoms('ResidueCHO',element)}",
                  method="Species mass divided by pseudo-species MW times assigned atom count.")
    sheet = book.table("Residue Reconciliation", [
        "Case", "Quantity", "Unit", "Excel", "Model", "Excel − model", "Abs. tolerance", "Status", "Basis and limitation",
    ], rows, note="Tests the positive-carbon branch of the modeled U2 closure and the RS1 split using simulated input and fixed-output species. ResidueCH and ResidueCHO are not experimental identifications.")
    book.count_checks(sheet, "H")


def write_material(book, data):
    chemistry = data["audit_chemistry"]
    elements = sorted({e for species in chemistry for e in species["atoms"]})
    chemistry_rows = {item["id"]: i for i, item in enumerate(chemistry, 5)}
    book.table("Chemistry", ["Component ID", "Formula", "MW kg/kmol", *elements],
               ([item["id"], item["formula"], item["mw"], *(item["atoms"].get(e, 0) for e in elements)] for item in chemistry),
               note="Compiled ATT thermodynamic species, _chemicals.py and ThermoSTEAM. Above the stream ledgers, element columns are formula coefficients. No formula is assigned to lumped REO or Ash.")
    external = StreamTable(book, data, elements, chemistry_rows)
    ports = StreamTable(book, data, elements, chemistry_rows, unit_ports=True)
    _write_boundary(book, data, external, ports, elements)
    _write_components(book, data, external, ports, chemistry)
    _write_process_checks(book, data, external, ports, chemistry_rows)
    _write_residue(book, data, external, ports, chemistry_rows)
    book.table("Carbon Fate", [
        "Case", "Stream", "Category", "Direction", "Model kg C/h", "Model kg C/kg dry",
    ], ([_case(str(r["ree_enabled"])), r["stream"], r.get("category"), r.get("direction"),
         r["kg_C_per_h_at_sim_basis"], r["kg_C_per_kg_dry"]] for r in data["carbon"]),
               note="Reference ledger from inventory.get_att_carbon_fate. Use Boundary Streams to verify carbon atom totals. Storage eligibility is determined separately in LCA.")
    book.table("Water Ledger", ["Case", "Role", "Stream or process", "Model kg water/kg dry"],
               ([_case(flag), r["group"], r["item"], r["kg_per_kg_dry"]]
                for flag, case in data["details"].items() for r in case["base"]["audit"]["water"]),
               note="Selected water routes from inventory.get_att_water_balance. Component Balance reconciles water across all unit ports, including production and consumption.")
    book.table("Sodium and Calcium Ledger", ["Case", "Route or quantity", "Model value", "Unit"],
               ([_case(flag), r["item"], r["value"], r["unit"]]
                for flag, case in data["details"].items() for r in case["base"]["audit"]["sodium_calcium"]),
               note="Detailed inventory from inventory.get_att_sodium_calcium_ledger, including crystallization, purge and cake losses. Material Calculations independently reconstructs the main relationships.")


def write_scenario_comparison(book, data):
    hydrogen = {(row["scenario"], row["ree_enabled"]): row
                for row in data["tables"]["functional_unit_comparison"] if row["basis"] == "per_kg_h2"}
    potential = {(row["scenario"], row["ree_enabled"]): row
                 for row in reference_rows(data, "potential", "per_kg_h2")}
    main = {(row["scenario"], row["ree_enabled"]): row
            for row in reference_rows(data, "main", "per_kg_h2")}
    finance = {(row["scenario"], row["ree_enabled"]): row for row in data["ree_tea"]["cases"]}
    rows = []
    cross_checks = []
    for wet in sorted(data["tables"]["scenario_comparison"], key=lambda r: (r["scenario"], not r["ree_enabled"])):
        scenario, flag = wet["scenario"], wet["ree_enabled"]
        h = hydrogen[scenario, flag]
        hypothetical = potential[scenario, flag]
        eroi = data["s3_report_energy"]["EROI_S3"] if scenario == "S3" and flag else None
        row_number = len(rows) + 5
        rows.append([
            scenario, _case(str(flag)), wet["wet_feed_kgph"], wet["dry_feed_kgph"], wet["operating_hours"],
            wet["h2_component_kgph"], wet["fci_usd"], wet["annual_operating_cost_usd"],
            wet["annual_coproduct_revenue_usd"], wet["net_treatment_cost_usd"],
            wet["hydrogen_msp_usd_per_kg"], h["gross_gwp_kg_co2e"], h["credit_gwp_kg_co2e"],
            h["original_net_gwp_kg_co2e"], -h["gcc_credit"], -h["reo_credit"], h["net_gwp_kg_co2e"],
            -hypothetical["avoided_sargassum_decomposition_emissions"], hypothetical["expanded_CI"],
            wet["waste_heat_delivered_kW"], wet["external_heating_kW"], eroi,
        ])
        base = data["details"][str(flag)]
        checks = [
            ("K", "DCF hydrogen MSP", "USD/kg H₂", finance[scenario, flag]["dcf_msp_usd_per_kg_H2"], "ree_tea_cases.collect_ree_tea"),
            ("Q", "Net GWP100", "kg CO₂e/kg H₂", main[scenario, flag]["expanded_CI"], "avoided_emissions.reference_rows, main"),
            ("S", "GWP100 including potential beach credit", "kg CO₂e/kg H₂", hypothetical["expanded_CI"], "avoided_emissions.reference_rows, potential"),
        ]
        if scenario == "S3":
            s3 = base["industrial"]
            checks += [
                ("K", "S3 hydrogen MSP", "USD/kg H₂", s3["s3_MSP_usd_per_kg_H2"], "s3_industrial.run"),
                ("F", "Contained hydrogen", "kg/h", s3["h2_kg_per_hour"], "s3_industrial.run"),
                ("T", "Utilized useful host heat", "kW", s3["used_average_kW"], "s3_industrial.run"),
                ("U", "Purchased heat", "kW", s3["heating_after_average_kW"], "s3_industrial.run"),
            ]
        if eroi is not None:
            s3_energy = data["s3_report_energy"]
            checks.append(("V", "Operational external-energy EROI", "MJ/MJ",
                           s3_energy["h2_output_MJ_per_kg_dry"] / s3_energy["external_S3_MJ_per_kg_dry"],
                           "headline_results.s3_energy_and_eroi reporting basis"))
        for col, name, unit, value, source in checks:
            i = len(cross_checks) + 5
            cross_checks.append([
                scenario, _case(str(flag)), name, unit, f"='Six Configurations'!{col}{row_number}", value,
                f"=E{i}-F{i}", ABS_TOL,
                f'=IF(ABS(G{i})<=MAX(H{i},ABS(F{i})*{REL_TOL}),"MATCH","DIFFERENCE")', source,
            ])
    book.table("Six Configurations", [
        "Scenario", "Case", "Wet kg/h", "Dry kg/h", "h/year", "Contained H₂ kg/h",
        "Fixed capital USD", "OPEX USD/year", "Coproduct revenue USD/year", "Screening cost USD/t wet",
        "DCF MSP USD/kg H₂", "Gross GWP kg CO₂e/kg H₂", "Storage kg CO₂e/kg H₂",
        "Underlying LCA kg CO₂e/kg H₂", "GCC credit kg CO₂e/kg H₂", "Avoided REO production emissions kg CO₂e/kg H₂",
        "Net GWP100 kg CO₂e/kg H₂", "Potential beach credit kg CO₂e/kg H₂", "With beach kg CO₂e/kg H₂",
        "Useful WHR kW", "Purchased heat kW", "External-energy EROI MJ/MJ",
    ], rows, note="Common current-model report values. The comprehensive report publishes the operational EROI for S3 with REO Recovery On. The separate beach counterfactual is hypothetical. Credits in this table are signed.")
    book.table("Report Cross-check", [
        "Scenario", "Case", "Quantity", "Unit", "Comprehensive result", "Same-run reporting source",
        "Difference", "Abs. tolerance", "Source check", "Report source",
    ], cross_checks, note="Cross-report source checks use the same live model generation. Shared upstream data can produce matching outputs. Independent spreadsheet reconciliations are listed on the calculation worksheets.")
