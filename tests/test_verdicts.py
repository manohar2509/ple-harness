"""The list of limits that the small checks settle, and the table of verdicts that comes back: pure functions."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stages.verdicts as verdicts

TASK = "Lay out the feeders. A feeder shall not exceed 90 m, and no feeder may cross the plant room."
CLAUSES = [
    {"doc": "docs/Design_Standard_Rev3.pdf", "clause": "4.2", "why": "project", "near": 1,
     "text": "Supports. Feeders are supported every 3 m, and within 0.5 m of each end. Trays need 300 mm of headroom."},
    {"doc": "docs/Design_Standard_Rev3.pdf", "clause": "4.3", "why": "project", "near": 1, "text": "Feeders shall keep 5 m from the boiler."},
    {"doc": "docs/General_Spec.pdf", "clause": "7.1", "why": "words", "near": 0, "text": "Labels are not less than 20 mm high."},
]


def report(register=(), lines=(), rules=("A feeder shall not exceed 90 m.", "No feeder may cross the plant room.")):
  return {"task_rules": list(rules), "register": [list(r) for r in register],
          "limits_summary": {str(i): {"limit": limit, "source": source, "tested": 3, "bounds": [], "side": ""} for i, (limit, source) in enumerate(lines)}}


def row(limit="L01", item="F1", value="80 m", bound="<= 90 m", verdict="MEETS", stated="-", why="", part="feeders.csv"):
  return {"limit": limit, "item": item, "from": part, "value": value, "bound": bound, "stated": stated, "verdict": verdict, "why": why}


def listed(*args):
  """The list without the harness's own limit, which heads every list that is not empty."""
  items = verdicts.limit_list(*args)
  assert not items or items[0]["source"] == "the harness" and all(i["source"] != "the harness" for i in items[1:])
  return items[1:]


class TheList(unittest.TestCase):
  def test_the_rules_of_the_task_come_first_then_what_binds_in_the_projects_own_papers(self):
    items = listed(report([
        ("General_Spec.pdf", "7.1", "Label height", "20 mm minimum"),
        ("Design_Standard_Rev3.pdf", "4.2", "Feeders supported every 3 m, within 0.5 m of each end", "3 m; 0.5 m"),
        ("Design_Standard_Rev3.pdf", "4.3", "Distance of feeders from the boiler", "5 m"),
        ("Loads.xlsx", "Sheet 1", "Load of L1", "40 kW")]), CLAUSES, TASK)
    self.assertEqual(["the task", "the task", "Design_Standard_Rev3.pdf, 4.2", "General_Spec.pdf, 7.1", "Design_Standard_Rev3.pdf, 4.3"],
                     [i["source"] for i in items])  # not the load, which is an input
    self.assertEqual("3 m; 0.5 m", items[2]["figures"])
    self.assertIn("within 0.5 m of each end. Trays need", items[2]["clause"])  # the document's words, not the row's alone

  def test_a_row_that_only_names_its_figure_binds_when_its_clause_does(self):
    rows = [("Design_Standard_Rev3.pdf", "4.2", "Trays", "300 mm"), ("General_Spec.pdf", "7.1", "Labels", "20 mm")]
    self.assertEqual(["Labels"], [i["words"] for i in listed(report(rows, rules=()), CLAUSES, TASK)])

  def test_a_prohibition_counts_without_a_figure_and_money_ranks_below_physical(self):
    items = listed(report([
        ("S-1", "10.5", "No deck over framed openings", "deck not placed over framed openings"),
        ("S-1", "10.6", "Thermal effects excluded", "excluded"),
        ("Rates.xlsx", "B2", "Bond rate, minimum", "$25 per 1000"), ("Rates.xlsx", "B3", "Labor units shall not exceed the table", "1.5 MH"),
        ("S-1", "1.1", "Steel strength", "Fy = 40 ksi")], rules=()), [], TASK)
    top = [i for i in items if i["worth"] >= 1.0]
    low = [i for i in items if i["worth"] < 1.0]
    self.assertEqual({"10.5", "10.6"}, {i["source"].split(", ")[1] for i in top})
    self.assertEqual({"B2", "B3"}, {i["source"].split(", ")[1] for i in low})
    self.assertEqual(["10.5", "10.6"], [i["source"].split(", ")[1] for i in items[:2]])

  def test_a_row_on_prices_ranks_below_physical_limits(self):
    papers = [
        {"doc": "S-1.pdf", "clause": "3.1", "why": "project", "text": "Estimates follow the cost guide: labor, subcontracts, overhead, profit, bond and "
         "escalation. They are priced with the local wage determination."},
        {"doc": "S-1.pdf", "clause": "3.2", "why": "project", "text": "Trays are supported every 3 m. The cost of further supports is part of the price of the tray."}]
    rows = [("S-1.pdf", "3.1", "Bottom-up estimate, location factors only as the guide permits", "only as permitted"),
            ("S-1.pdf", "3.2", "Trays supported every 3 m", "3 m"), ("S-1.pdf", "3.3", "Every type must be priced, even if not permitted", "every type")]
    items = listed(report(rows, rules=()), papers, TASK)
    self.assertEqual("S-1.pdf, 3.2", items[0]["source"])
    self.assertGreater(items[0]["worth"], items[-1]["worth"])
    self.assertTrue(all(i["worth"] < 1.0 for i in items[1:]))

  def test_a_rule_of_the_task_that_speaks_of_money_ranks_by_bound(self):
    bound = ["The feeders carry no rental loads above 2 kN.", "At least 2 rental units work 30 ft apart."]
    others = ["For each item (RFP 1.4) the labor and the estimate roll-up to total project cost.", "The bid must be priced."]
    items = listed(report(rules=bound + others), [], TASK)
    self.assertEqual(bound, [i["words"] for i in items])
    self.assertTrue(all(2.0 < i["worth"] < 9.0 for i in items))

  def test_a_rule_on_how_things_are_arranged_counts_without_a_figure_or_a_shall(self):
    rows = [("S-1", "1.3", "Feeders leave at the stub-outs and enter the plant perpendicular to the wall", "within the entry zone"),
            ("S-1", "7.1", "One tray type per room", "1 type"), ("S-1", "10.1", "Each beam carries one section over its full length", "full length"),
            ("S-1", "4.5", "Avoid ratios between 2.8 and 3.2 (jamming)", "2.8; 3.2"), ("S-1", "12", "All openings framed", ""),
            ("S-1", "10.2", "Chord force checked against the schedule", "force <= allowable"), ("S-1", "2.2", "Ampacity", "not less than the setting"),
            ("S-1", "4.1", "Tie-down resists the uplift", "tie-down")]
    inputs = [("S-1", "2.1", "Construction start", "2027-01-04"), ("S-1", "5.2", "Friction in plastic conduit", "0.35"),
              ("S-1", "9.4", "Pier springs at the nearest node", "k in plane of wall"), ("S-1", "1.2", "Precedence: (1) standard > (2) criteria", "1 to 2"), ("Rates of Wages.pdf", "1.6", "Awarded within 90 days", "90")]
    self.assertEqual({r[1] for r in rows}, {i["source"].split(", ")[1] for i in listed(report(rows + inputs, rules=()), [], TASK)})

  def test_a_revision_or_a_number_is_no_prohibition(self):
    self.assertFalse(verdicts.binds("No. 2 bars", "", set()))
    self.assertFalse(verdicts.binds("Groundwater not encountered", "", set()))
    self.assertTrue(verdicts.binds("Snow and live load not combined", "", set()))

  def test_rows_on_one_clause_are_one_limit_unless_they_add_a_figure(self):
    rows = [("A.pdf", "3.1", "Spacing at most 3 m", "3 m"), ("A.pdf", "3.1", "Maximum spacing", "3 m"), ("A.pdf", "3.1", "Edge distance at least 0.2 m", "0.2 m")]
    self.assertEqual({"3 m", "0.2 m"}, {i["figures"] for i in listed(report(rows, rules=()), [], TASK)})

  def test_a_row_read_from_two_files_is_one_limit(self):
    # the register keeps the unit in a column of its own, the list of requirements writes it beside the figure
    rows = [("A.pdf", "3.1", "Fill not more than 40 percent", "40"), ("A.pdf", "5.6", "Drop at most 3 percent", "3 percent"),
            ("A.pdf", "3.1", "Fill not more than 40 percent", "40 percent"), ("A.pdf", "5.6", "Drop at most 3 percent", "3")]
    self.assertEqual([("3.1", "40 percent"), ("5.6", "3 percent")],
                     sorted((i["source"].split(", ")[1], i["figures"]) for i in listed(report(rows, rules=()), [], TASK)))
    both = [("A.pdf", "3.1", "Spacing at most 3 m, at a bend 1 m", "3 m"), ("A.pdf", "3.1", "Spacing at most 3 m, at a bend 1 m", "1 m")]
    self.assertEqual(2, len(listed(report(both, rules=()), [], TASK)))  # two bounds in two rows

  def test_a_size_that_is_set_by_a_method_is_a_limit_as_one_set_by_a_figure(self):
    rows = [("S-1", "5.7", "Where a tray is widened, widen its cover in the same ratio", "width ratio"),
            ("S-1", "5.8", "Bonding strap increased proportionally to the feeder", "area ratio"),
            ("S-1", "5.9", "Breaker per Design Standard Table 9 by the rating of the load", "Table 9"),
            ("S-1", "6.0", "Hangers sized for the wet weight", "wet weight")]
    inputs = [("S-1", "2.1", "Construction start", "2027-01-04"), ("S-1", "2.2", "Load of the pump room", "40 kW"), ("S-1", "2.3", "Finish colour", "grey"),
              ("S-1", "2.4", "Ratings of the pumps", "7.5 kW"), ("S-1", "2.5", "Table of loads", "sheet 2")]
    items = listed(report(rows + inputs + [("S-1", "3.1", "Spacing at most 3 m", "3 m")], rules=()), [], TASK)
    self.assertEqual({r[1] for r in rows} | {"3.1"}, {i["source"].split(", ")[1] for i in items})
    self.assertEqual(1, len({round(i["worth"]) for i in items}))  # not behind the figures, where a long list is cut

  def test_what_only_the_workers_checker_knows_is_added(self):
    items = listed(report(
        [("Design_Standard_Rev3.pdf", "4.3", "Distance from the boiler at least 5 m", "5 m")],
        [("Feeders keep at least 5 m from the boiler", "Design_Standard_Rev3.pdf 4.3"),  # its clause is on the register
         ("A feeder shall not exceed 90 m", "task"),  # a rule of the task
         ("Bend radius at least 0.6 m", "Cable sheet 8.4"), ("Every sheet has the columns of the template, no more", "task")]), CLAUSES, TASK)
    self.assertEqual(["Bend radius at least 0.6 m"], [i["words"] for i in items if i["source"] not in ("the task", "Design_Standard_Rev3.pdf, 4.3")])
    self.assertEqual(4, len(items))

  def test_a_line_on_the_same_clause_number_of_another_document_is_added(self):
    items = listed(report([("Plant Standard PWS [PWS_Rev3.pdf]", "1.3", "Distance from the boiler at least 5 m", "5 m"),
                           ("Cable sheet CS-7 [CS-7.pdf]", "8.4", "Bend radius at least 0.6 m", "0.6 m")],
                          [("Order of papers must not change", "PWS 1.3"), ("Trays keep at least 0.3 m of headroom", "Cable sheet 1.3")], rules=()), [], TASK)
    self.assertEqual({"5 m", "0.6 m", ""}, {i["figures"] for i in items})
    self.assertEqual(["Trays keep at least 0.3 m of headroom"], [i["words"] for i in items if not i["figures"]])

  def test_rulings_in_a_project_file_and_rows_on_a_part_of_the_task_come_before_the_general_rules(self):
    rows = [("General_Spec.pdf", "7.1", "Labels at least 20 mm high", "20 mm"), ("RFI_Log.xlsx", "RFI-3", "No crossing of the spur", ""),
            ("RFI_Log.xlsx", "RFI-5", "No crossing of the room of MB-1", "")]
    items = listed(report(rows, rules=()), CLAUSES, "Lay out the lines from SS-1 to MB-1.")
    self.assertEqual(["RFI-5", "RFI-3", "7.1"], [i["source"].split(", ")[1] for i in items])

  def test_a_delivery_without_a_limit_has_no_list(self):
    self.assertEqual([], verdicts.limit_list(report(rules=()), CLAUSES, TASK))

  def test_a_long_clause_is_cut_to_its_beginning_and_the_places_of_the_figures(self):
    text = "Title of the clause. " + "Filler words stand here. " * 80 + "The encasement extends 5 ft beyond the paving. " + "More filler. " * 60
    cut = verdicts.excerpt(text, {5.0})
    self.assertTrue(cut.startswith("Title of the clause."))
    self.assertIn("extends 5 ft beyond the paving", cut)
    self.assertLess(len(cut), 1000)

  def test_the_list_is_dealt_out_in_equal_slices_of_neighbours(self):
    items = [{"source": f"A.pdf, {n}.1", "words": "w", "figures": "", "clause": ""} for n in range(30, 0, -1)] + [
        {"source": "the task", "words": "rule", "figures": "", "clause": ""}]
    slices = verdicts.cut(items, 4, 12)
    self.assertEqual([11, 10, 10], [len(s) for s in slices])
    self.assertEqual(["the task", "A.pdf, 1.1", "A.pdf, 2.1"], [i["source"] for i in slices[0][:3]])  # 2 before 10
    self.assertEqual([f"L{n:02d}" for n in range(1, 32)], [i["id"] for s in slices for i in s])

  def test_a_list_that_does_not_fit_loses_its_end(self):
    items = [{"source": f"A.pdf, {n}.1", "words": "w", "figures": "", "clause": ""} for n in range(100)]
    slices = verdicts.cut(items, 4, 12)
    self.assertEqual([16, 16, 16, 16], [len(s) for s in slices])
    self.assertEqual("A.pdf, 63.1", slices[-1][-1]["source"])
    self.assertEqual([], verdicts.cut([], 4, 12))


class TheTable(unittest.TestCase):
  def test_a_file_with_tabs_is_read_by_its_header(self):
    text = "verdict\tlimit\titem\tvalue\tbound\tfrom\nBREAKS\tL7\tF2\t95 m\t<= 90 m\tfeeders.csv\nNo id here\t\t\t\t\t\n"
    rows = verdicts.read_table(text)
    self.assertEqual([("L07", "F2", "95 m", "<= 90 m", "BREAKS", "")], [tuple(r[c] for c in ("limit", "item", "value", "bound", "verdict", "why")) for r in rows])

  def test_a_table_in_a_message_is_read_too(self):
    text = """Here are the last lines:
| limit | item | from | value | bound | stated | verdict | why |
|---|---|---|---|---|---|---|---|
| L03, L04 | F1 | feeders.csv | 80 m | <= 90 m | - | **MEETS** | nearest of 2 | measured |
L05 | F2 | - | - | no crossing | - | n/a | no such room
WRONG: F9 is off the list"""
    rows = verdicts.read_table(text)
    self.assertEqual([("L03", "MEETS"), ("L04", "MEETS"), ("L05", "NONE")], [(r["limit"], r["verdict"]) for r in rows])
    self.assertEqual("nearest of 2 | measured", rows[0]["why"])

  def test_commas_and_doubled_quotes_do_no_harm(self):
    rows = verdicts.read_table('limit,item,from,value,bound,stated,verdict,why\nL07,post B-14,"frame.csv, nodes 14 and 15",9.42 m,<= 9.0 m,-,BREAKS,"""not over 9.0 m"""\n')
    self.assertEqual([("L07", "frame.csv, nodes 14 and 15", '"not over 9.0 m"')], [(r["limit"], r["from"], r["why"]) for r in rows])
    self.assertEqual([], verdicts.read_table("L07 was hard, L08 too, but it MEETS, I think.\nWRONG: x, y, z, a, b, c, BREAKS"))

  def test_wide_gaps_and_json_lines_are_read(self):
    wide = ("limit  item  from  value  bound  stated  verdict  why\n"
            "L01    feeder F1    feeders.csv    95 m    <= 90 m    80 m    BREAKS    along the tray\n")
    lines = '{"limit": "L1", "item": "feeder F1", "from": "feeders.csv", "value": "95 m", "bound": "<= 90 m", "stated": "80 m", "verdict": "FAIL", "why": "along the tray"}'
    for text in (wide, lines, "[\n" + lines + ",\n]"):
      with self.subTest(text[:20]):
        self.assertEqual([{"limit": "L01", "item": "feeder F1", "from": "feeders.csv", "value": "95 m", "bound": "<= 90 m", "stated": "80 m",
                           "verdict": "BREAKS", "why": "along the tray"}], verdicts.read_table(text))
    self.assertEqual([], verdicts.read_table('{"limit": 3\n{}\n[1, 2]\nThe check  is  done,  L01  and  L02  MEETS'))

  def test_a_later_line_takes_the_place_of_the_earlier_one(self):
    rows = verdicts.merged([row(value="80 m"), row(item="F2")], [row(value="85 m")])
    self.assertEqual([("F1", "85 m"), ("F2", "80 m")], [(r["item"], r["value"]) for r in rows])

  def test_quantities(self):
    for cell, want in (("<= 400 ft", ("<=", 400.0, "ft")), ("1,558 feet", ("", 1558.0, "ft")), ("36 in minimum", (">=", 36.0, "in")),
                       ("not less than 5 ft", (">=", 5.0, "ft")), ("\u2264 25%", ("<=", 25.0, "%")), ("90 min", ("", 90.0, "min")),
                       ("= 3", ("=", 3.0, "")), ("-0.4 kN/m", ("", -0.4, "kn/m")), ("1/3", None), ("36/7", None), ("1.2 to 2.0 m", None),
                       ("not permitted", None), ("-", None), ("", None), ("<= 8 ft 0 in", ("<=", 8.0, "ft")), ("8'-6\"", ("", 8.5, "ft")),
                       ("5 ft and 12 in", None), ("3 AWG", None), ("<= 1 AWG", None), (">= 20 gage", None), ("22 ga", None), ("#8", None),
                       ("30 psi gauge", ("", 30.0, "psi")), ("5 gal", ("", 5.0, "gal"))):
      self.assertEqual(want, verdicts.quantity(cell), cell)

  def test_the_room_that_a_line_leaves(self):
    for value, bound, want in (("81 m", "<= 90 m", 0.1), ("95.4 m", "<= 90 m", -0.06), ("5.5 m", ">= 5 m", 0.1), ("90.01 m", "<= 90 m", 0.0),
                               ("4", "= 3", -1 / 3), ("80 ft", "<= 90 m", (90.0 - 80.0 * 0.3048) / 90.0), ("80 ft", "<= 90 kg", None),
                               ("12 in", "<= 1 ft", 0.0), ("100 C", "<= 212 F", 0.0), ("80 m", "90 m", None), ("open", "<= 90 m", None),
                               ("0 deg", "guy where > 5 deg", None), ("12 %", "> 25 % needs a derating", None), ("80 m", "<= 90 m without a calculation", 1 / 9)):
      got = verdicts.room(row(value=value, bound=bound))
      self.assertEqual(want is None, got is None, (value, bound))
      if want is not None:
        self.assertAlmostEqual(want, got, 6)

  def items(self):
    return [{"id": "L01", "source": "the task", "words": "A feeder shall not exceed 90 m", "figures": "", "clause": ""},
            {"id": "L02", "source": "A.pdf, 4.2", "words": "Supports", "figures": "3 m; 0.5 m", "clause": ""}]

  def test_what_a_table_lacks_goes_back(self):
    lacking = verdicts.still_open(self.items(), [row(value="95 m"), row(item="F2", value="-")])
    self.assertEqual(["L01, F1: 95 m against <= 90 m is not MEETS.", "L01, F2: no measured value.", "L02: it has no line."], lacking)
    self.assertEqual(["L02: no line on 0.5 m."], verdicts.still_open(self.items(), [row(), row("L02", value="2.9 m", bound="<= 3 m")]))
    self.assertEqual(["L02, F1: 2.9 m against <= 3 m is not BREAKS."],
                     verdicts.still_open(self.items()[1:], [row("L02", value="2.9 m", bound="<= 3 m", verdict="BREAKS"), row("L02", item="end", value="0.4 m", bound="<= 0.5 m")]))

  def test_a_gauge_is_no_number_to_compare(self):
    # 3 AWG is thinner than 1 AWG, and 18 gage is thicker than 20 gage
    rows = [row(value="3 AWG", bound="<= 1 AWG"), row(item="F2", value="18 gage", bound=">= 20 gage"), row(item="F3", value="#8", bound=">= #6", verdict="BREAKS")]
    self.assertEqual([], verdicts.still_open(self.items()[:1], rows))
    self.assertEqual(["", "", "WRONG"], [verdicts._kind(r) for r in rows])

  def test_a_limit_that_applies_to_nothing_is_settled_by_one_line(self):
    self.assertEqual([], verdicts.still_open(self.items(), [row(), row("L02", value="-", bound="-", verdict="NONE", why="no supports are listed")]))
    left = [row(), row("L02", value="-", bound="-", verdict="OPEN")]
    self.assertEqual((1, 0), (len(verdicts.still_open(self.items(), left)), len(verdicts.still_open(self.items(), left, again=True))))
    # a line on one bound of it settles that bound only
    self.assertEqual(["L02: no line on 3 m."], verdicts.still_open(self.items(), [row(), row("L02", value="-", bound="<= 0.5 m", verdict="NONE")]))

  def test_the_findings_come_by_limit_and_the_broken_ones_first(self):
    points = verdicts.findings(self.items(), [
        row(value="88.5 m", verdict="TIGHT"), row(item="F2", value="60 m", stated="55 m", verdict="DIFFERS"), row(item="F5", value="60 m", stated="55 m"),
        row("L02", item="F3", value="3.4 m", bound="<= 3 m", stated="3.0 m", verdict="BREAKS", why='"supported every 3 m"'),
        row("L02", item="F4", value="3.2 m", bound="<= 3 m", verdict="BREAKS")])
    self.assertEqual(3, len(points))
    self.assertEqual('WRONG: Supports [A.pdf, 4.2]. F3 (from feeders.csv): 3.4 m, limit <= 3 m, stated as 3.0 m; F4 (from feeders.csv): 3.2 m,'
                     ' limit <= 3 m. WHY: "supported every 3 m"', points[0])
    self.assertTrue(points[1].startswith("TIGHT: A feeder shall not exceed 90 m [the task]. F1 (from feeders.csv): 88.5 m"), points[1])
    self.assertTrue(points[2].startswith("DIFFERS: ") and "60 m" in points[2] and "stated as 55 m" in points[2], points[2])

  def test_the_numbers_stand_above_the_word_and_a_value_on_its_bound_stays_out(self):
    points = verdicts.findings(self.items(), [row(value="96 m", why="allowed by 4.9"), row(item="F2", value="90 m"), row(item="F3", value="50 m", stated="50.4 m"),
                                              row("L02", verdict="OPEN", value="-"), row("L02", verdict="NONE", value="-")])
    self.assertEqual(1, len(points))
    self.assertTrue(points[0].startswith("WRONG: ") and "96 m" in points[0] and points[0].endswith("WHY: allowed by 4.9"), points[0])

  def test_the_same_shortfall_under_two_documents_is_one_point(self):
    items = [{"id": f"L0{n}", "source": source, "words": "Bearing", "figures": "50 mm", "clause": ""} for n, source in ((1, "A.pdf, 4.2"), (2, "B.pdf, 7"))]
    short = {"item": "J3", "value": "40 mm", "bound": ">= 50 mm", "verdict": "BREAKS"}
    points = verdicts.findings(items, [row("L01", **short), row("L02", **short)])
    self.assertEqual(1, len(points))
    self.assertIn("Bearing [A.pdf, 4.2; B.pdf, 7]. J3", points[0])
    told = [row("L01", **{**short, "item": "joist J3 at its north end"}), row("L02", **{**short, "item": "J3, end plate"})]
    self.assertEqual(1, len(verdicts.findings(items, told)))  # the same item in other words
    for other in ({"item": "J4"}, {"value": "41 mm"}, {"bound": ">= 55 mm"}):
      self.assertEqual(2, len(verdicts.findings(items, [row("L01", **short), row("L02", **{**short, **other})])), other)

  def test_a_long_title_never_hides_the_clause(self):
    long = "Installation Electrical Design Standard for the Whole Site, Revision 3 of June, Part Two and its Annexes [IEDS_Rev3_with_a_long_name.pdf], 5.2"
    items = [{"id": f"L0{n}", "source": source, "words": "Fill", "figures": "40 %", "clause": ""} for n, source in ((1, "Data Sheet [TD-15.pdf], Sec 4.6"), (2, long), (3, "the task"))]
    points = verdicts.findings(items, [row(i["id"], item="S1", value="41.6 %", bound="<= 40 %", verdict="BREAKS") for i in items])
    self.assertEqual(1, len(points))
    self.assertIn(f" [Data Sheet, Sec 4.6; {long[:90]}, 5.2; the task]. ", points[0])

  def test_a_value_that_is_reported_otherwise_is_one_point_under_two_documents(self):
    items = [{"id": f"L0{n}", "source": source, "words": "Tension", "figures": "3000 lb", "clause": ""} for n, source in ((1, "A.pdf, 4.2"), (2, "B.pdf, 7"))]
    first = {"item": "Pull C07-P1, 2 conductors", "value": "2034 lb", "bound": "<= 3000 lb", "stated": "1299 lb", "verdict": "DIFFERS"}
    again = {**first, "item": "C07-P1 (0.006 lb/cmil)", "bound": "<= 6000 lb"}
    self.assertEqual(1, len(verdicts.findings(items, [row("L01", **first), row("L02", **again)])))
    self.assertEqual(2, len(verdicts.findings(items, [row("L01", **first), row("L02", **{**again, "item": "C04-P1"})])))

  def test_two_parts_that_do_not_agree_are_told_one_by_one_with_their_reasons(self):
    items = verdicts.cut(verdicts.limit_list({"task_rules": ["The spacing must not exceed 3 m."]}, []), 1, 12)[0]
    rows = verdicts.read_table("\n".join(f"L01\tpart {n}\tfile {n}\t{n} differences\t= 0 differences\t-\tBREAKS\treason {n}" for n in range(1, 9)))
    told, = verdicts.findings(items, rows, "/tmp/check/verdicts.tsv")
    self.assertIn("part 1 (from file 1): 1 differences (reason 1); part 2", told)
    self.assertIn("(reason 8)", told)
    self.assertNotIn("more", told)
    self.assertNotIn("WHY", told)

  def test_items_with_different_reasons_each_keep_their_own(self):
    item = {"id": "L01", "source": "Standard, 3.6", "words": "Pits within 100 ft of a riser, 400 ft apart", "figures": "100 ft; 400 ft", "clause": ""}
    lines = [row(limit="L01", item="riser P1", value="0 pits", bound="within 100 ft", verdict="TIGHT", why="no pit on the last run"),
             row(limit="L01", item="run B", value="530 ft", bound="<= 400 ft", verdict="TIGHT", why="holds only by the 600 ft allowance")]
    told, = verdicts.findings([item], lines)
    self.assertLess(told.index("no pit on the last run"), told.index("run B"))
    self.assertIn("530 ft, limit <= 400 ft (WHY: holds only by the 600 ft allowance).", told)
    told, = verdicts.findings([item], [{**r, "why": "one reason"} for r in lines])
    self.assertEqual(1, told.count("one reason"))
    self.assertTrue(told.endswith(" WHY: one reason"))
    for name, cut in (("riser P{}", False), ("riser P{} " + "y" * 200, True)):
      told, = verdicts.findings([item], [{**lines[0], "item": name.format(n), "why": f"reason {n} " + "x" * 400} for n in range(9)], "t.tsv")
      self.assertEqual((cut, not cut), (" ... (cut); and 3 more in t.tsv." in told, "reason 5" in told))
      self.assertIn("; and 3 more in t.tsv.", told)
      self.assertNotIn("reason 7", told)

  def test_a_product_of_figures_is_not_asked_for_as_a_bound(self):
    for figures, asked in (("0.006 lb/cmil x 2; 10000 lb", "10000 lb"), ("24 x 36 in", ""), ("3 times the diameter; 12 in", "12 in"),
                           ("5 ft; 12 in", "5 ft, 12 in"), ("1/4 in per ft", "1/4 in per ft"), ("Ghat = 12 * G'; Es = 29,000 ksi", "Es = 29,000 ksi"),
                           ("h / 400", ""), ("Every type listed in 1.4 is priced", ""), ("UFS 3-701-01", ""), ("No. See PWS 5.1", ""), ("5.1 m per PWS 4.2", "5.1 m"), ("within 12 ft", "within 12 ft"), ("8-1/2 x 11 portrait", ""), ("2 kips, 25 plf", "2 kips, 25 plf")):
      item = {"id": "L01", "source": "S 1", "words": "w", "figures": figures}
      points = verdicts.still_open([item], [row(limit="L01", value="7 m", bound="", verdict="MEETS")])
      self.assertEqual([f"L01: no line on {asked}."] if asked else [], points, figures)

  def test_a_spacing_on_its_bound_is_asked_about_once(self):
    item = {"id": "L01", "source": "Vendor 2.3", "words": "Plate spacing", "figures": "8 ft", "clause": "Plates are spaced at not more than 8 ft on centre."}
    on_it = row(item="24 ft panels, 3 plates", value="8.0 ft", bound="<= 8 ft")
    self.assertEqual(["Exactly on the largest spacing allowed: L01 (24 ft panels, 3 plates, 8.0 ft)."], [p.split(" Where")[0] for p in verdicts.still_open([item], [on_it])])
    self.assertEqual([], verdicts.still_open([item], [{**on_it, "bound": "= 8 ft"}]))
    self.assertEqual([], verdicts.still_open([item], [on_it], again=True))
    self.assertEqual([], verdicts.still_open([item], [{**on_it, "value": "7.5 ft"}]))
    self.assertEqual([], verdicts.still_open([{**item, "words": "Duct size", "clause": "", "figures": "5 in"}], [row(item="duct", value="5 in", bound=">= 5 in")]))

  def test_after_the_rework_what_is_broken_stands_and_the_rest_only_where_it_is_new(self):
    before = [row(item="F1", value="95 m", verdict="BREAKS"), row(item="F2", value="96 m", verdict="BREAKS"), row(item="F3", value="89 m", verdict="TIGHT"),
              row(item="F4", value="60 m", stated="55 m", verdict="DIFFERS"), row(item="F6", value="50 m")]
    now = [row(item="feeder F1", value="95 m", verdict="BREAKS"), row(item="F2", value="93 m", verdict="BREAKS"), row(item="F3 to the end", value="88.9 m", verdict="TIGHT"),
           row(item="F4", value="61 m", stated="55 m", verdict="DIFFERS"), row(item="F6", value="89.5 m", verdict="TIGHT")]
    broken, tight = verdicts.findings(self.items()[:1], now, "", before)
    self.assertTrue(broken.startswith("WRONG: ") and "F1 " in broken and "F2 " in broken, broken)
    self.assertTrue(tight.startswith("TIGHT: ") and "F6 " in tight and "F3" not in tight, tight)  # F6 held with room before
    self.assertEqual(3, len(verdicts.findings(self.items()[:1], now)))
    same, = verdicts.findings(self.items()[:1], now[:1], "", before)
    self.assertTrue(same.startswith("WRONG, as before: "), same)
    fixed = [row(item="F1", value="80 m"), row(item="F2", value="80 m")]
    self.assertEqual([], verdicts.findings(self.items()[:1], fixed, "", before))
    # the same item under another limit is another matter
    self.assertEqual(1, len(verdicts.findings(self.items(), [row("L02", item="F3", value="2.95 m", bound="<= 3 m", verdict="TIGHT")], "", before)))

  def test_many_lines_on_one_limit_are_cut(self):
    points = verdicts.findings(self.items()[:1], [row(item=f"F{n}", value="95 m", verdict="BREAKS") for n in range(9)])
    self.assertIn("; and 3 more.", points[0])
    self.assertIn("F5", points[0])
    self.assertNotIn("F6", points[0])


if __name__ == "__main__":
  unittest.main()
