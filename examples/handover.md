# Handover: add CSV export to the reports page (written 2026-03-04 16:45)

## Questions waiting on the owner
- "Should the export include archived reports, or only active ones?"

## Owner deferrals (do not re-ask)
- Excel (.xlsx) export: later.

## Owner decisions this session
- 2026-03-04 "yes": stream the CSV instead of building it in memory.

## Open
- Export endpoint written and tested (tests/test_export.py, 12 green).
- Button on the reports page not wired yet.

## Next step
Wire the Export button in web/reports.html to GET /reports/export, once the archived-reports question is answered.
owner go: no

## Key files/paths/commands
- app/export.py, web/reports.html
- Tests: pytest tests/test_export.py
