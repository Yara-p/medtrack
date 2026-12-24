# Development guide

## Project layout

| Path | Responsibility |
| --- | --- |
| `app/main.py` | FastAPI startup, security headers, router registration and health check |
| `app/routers/` | HTTP endpoints by feature, including home, reports, review, assistant and PWA |
| `app/services/` | Document processing, validation, persistence, trend calculations and assistant logic |
| `app/models/` | SQLModel tables for accounts, family profiles, reports, results and conversations |
| `app/templates/`, `app/static/` | Jinja templates, browser scripts, styles, icons and vendored libraries |
| `data/*.csv` | Reference terminology, explanations, units, imaging vocabulary and guidance |
| `scripts/` | Initialization, local launch, backup and benchmark utilities |
| `tests/` | Automated checks using synthetic examples and optional local OCR inputs |

## Report lifecycle

The upload routes save originals outside the static directory. The pipeline in `app/services/pipeline.py` processes one report at a time. It selects PDF text or OCR, applies layout-specific parsing and model extraction, and verifies the draft. Interrupted jobs are marked failed on restart and can be retried.

Drafts live in `Report.draft_json`. Confirmation writes structured results through `store_db.py`. Results retain raw and standardized values, report-specific reference intervals and links to source rows when available. Summary categories come from `summary.py`. The optional AI narrative is a separate operation.

Keep the manual entry router ahead of the parameterized report routes. The home and PWA routes are exercised by `tests/test_public_routes.py` without running startup jobs.

## Reference data

Edit the UTF-8 CSV files, then run `python -m scripts.init_db` in the project environment. This validates the reference data and updates standard entries by code. Back up the database before changing reference data or migrations.

Keep measurements with incompatible units separate. The existing D-dimer normalization does not fully distinguish FEU and DDU. Review the original reporting convention before comparing those results.

## Testing and benchmarks

Run commands from the repository root using the project virtual environment.

```powershell
.\.venv\Scripts\python.exe -m scripts.smoke_test
.\.venv\Scripts\python.exe -m pytest -q
```

The smoke test uses an in-memory database. OCR tests using real images are opt-in through `MEDTRACK_OCR_TEST=1` and `tests/fixtures/private/`. They can print recognized text. Keep them out of shared logs. For extraction accuracy evaluation, use the isolated benchmark database and upload directory described in `scripts/bench_seed.py`.

Use fictional identities and values in regression tests. Review staged paths and diffs before pushing. Add newly approved reference CSV files to both ignore lists when needed.
