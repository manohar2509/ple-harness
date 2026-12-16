# Tests

They run the real `serve.py` and the real OpenAI client against a fake model
server, with a real shell and real task-side scripts. No model, key or network.

```bash
python3 tests/run_scenarios.py      # about 250 scripted runs of the whole loop
python3 tests/test_checks.py        # checks.py on small generated files
python3 tests/test_intake.py        # intake.py (needs pypdf, python-docx, openpyxl for some cases)
```

`run_scenarios.py` sets `LEDGER_REQUIRED=0` itself only if you pass it in the
environment: the first runs were recorded without that gate, so run it as
`LEDGER_REQUIRED=0 python3 tests/run_scenarios.py` to match them. The reviewer's
shell guard is also off there: `REVIEW_BASH_GUARD=0`. Scenarios for a flag set
it themselves. `GOLDEN_OUT=file.json` writes every request and answer, to compare
two versions of the harness.
