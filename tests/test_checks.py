import os, subprocess, sys, tempfile, time, zipfile, json
sys.path.insert(0, os.environ.get("HARNESS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))); import checks
def xlsx(path, sheet, shared=""):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml", "<workbook/>")
        z.writestr("xl/worksheets/sheet1.xml", f"<worksheet><sheetData>{sheet}</sheetData></worksheet>")
        z.writestr("xl/sharedStrings.xml", f"<sst>{shared}</sst>")
def run(d, instruction=""):
    subprocess.run(checks.command(d, START, instruction), shell=True)
    return json.load(open(checks.REPORT_PATH))
res = []
def check(n, ok, detail=""):
    res.append(ok); print(("PASS " if ok else "FAIL ") + n + (f" [{detail}]" if detail else ""))
d = tempfile.mkdtemp(); START = tempfile.mkdtemp() + "/start"; open(START, "w").close(); time.sleep(1.1)
xlsx(d + "/a.xlsx", '<row><c r="A1"><f>SUM(B1:B2)</f></c><c r="A2"><f>1+1</f><v>2</v></c><c r="A3" t="e"><v>#REF!</v></c><c r="A4" t="s"><v>0</v></c></row>', "<si><t>Value was #N/A in the old file</t></si>")
r = run(d); print(r)
check("formula without value is flagged", any("1 formula cell(s) have no stored value" in x for x in r))
check("error cell is flagged", any("#REF!" in x for x in r))
d = tempfile.mkdtemp(); START = tempfile.mkdtemp() + "/start"; open(START, "w").close(); time.sleep(1.1)
xlsx(d + "/b.xlsx", '<row><c r="A1"><f>1+1</f><v>2</v></c><c r="A2" t="s"><v>0</v></c><c r="A3"/></row>', "<si><t>Shown as #N/A or #DIV/0! in the source</t></si>")
check("prose with error words and cached formulas are clean", run(d) == [], str(run(d)))
d = tempfile.mkdtemp(); os.makedirs(d + "/output"); open(d + "/start", "w").close(); time.sleep(1.1)
for i in range(120): open(d + f"/f{i:03d}.txt", "w").write("ok")
open(d + "/output/zzz.txt", "w").write("TODO later")
checks.CHECK_MAX_FILES = 100  # the default is 400; a smaller cap needs fewer files to show the order
r = run(d, "Write `output/zzz.txt`.")
check("named files are checked first, ahead of the 100-file cap", any("zzz.txt" in x and "placeholder" in x for x in r), str(r)[:100])
r2 = run(d, "")
check("without naming it, the file cap leaves it out", not any("zzz.txt" in x and "placeholder" in x for x in r2))
check("and says it did not look", any(x.startswith("UNKNOWN: ") and "not inspected" in x for x in r2), str(r2)[-160:])
print(f"{sum(res)}/{len(res)}")
d = tempfile.mkdtemp(); os.makedirs(d + "/output"); open(d + "/start", "w").close(); time.sleep(1.1)
open(d + "/output/p.txt", "w").write("Cost: TBA\n")
check("TBA is a placeholder", any("p.txt" in x and "placeholder" in x for x in run(d, "")), str(run(d, "")))
# a guide specification's fill-in blanks left in place: "[_____]", even when Word splits it across runs
d = tempfile.mkdtemp(); os.makedirs(d + "/output"); START = tempfile.mkdtemp() + "/start"; open(START, "w").close(); time.sleep(1.1)
with zipfile.ZipFile(d + "/output/spec.docx", "w") as z:
    z.writestr("word/document.xml", '<w:document><w:body>'
               '<w:p><w:r><w:t>Rated voltage: [</w:t></w:r><w:r><w:t>_____</w:t></w:r><w:r><w:t>] V</w:t></w:r></w:p>'
               '<w:p><w:r><w:t>Interrupting rating [ ___ ] kA</w:t></w:r></w:p></w:body></w:document>')
open(d + "/output/notes.md", "w").write("- [ ] review later\n- [x] done\nUse snake__case and x[__] in code.\n")
r = run(d, "")
check("template blanks are flagged and counted", any("spec.docx" in x and "2 unfilled template blank(s)" in x for x in r), str(r))
check("checkboxes and double underscores are not blanks", not any("notes.md" in x and "template blank" in x for x in r), str(r))

raise SystemExit(0 if all(res) else 1)
