# Tests

They run the real `serve.py` and the real OpenAI client against a fake model
server, with a real shell and real task-side scripts. No model, key or network.

```bash
python3 tests/run_scenarios.py      # about 250 scripted runs of the whole loop
python3 tests/test_checks.py        # checks.py on small generated files
python3 tests/test_intake.py        # intake.py (needs pypdf, python-docx, openpyxl for some cases)
```

`run_scenarios.py` needs no environment variables. The first scripted runs were
recorded before the ledger gate and the reviewer's shell guard existed, so it
starts with `LEDGER_REQUIRED` and `REVIEW_BASH_GUARD` off; every later scenario
sets the flags it needs. `PROFILE=production` leaves the harness defaults on
instead (the oldest runs then differ, by design). `GOLDEN_OUT=file.json` writes
every request and answer, to compare two versions of the harness.
