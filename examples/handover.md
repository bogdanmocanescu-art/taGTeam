# Handover: add CSV export to the reports page (written 2026-11-20 16:45)

## Questions waiting on the owner
- "Should the export include archived reports, or only active ones?"

## Owner deferrals (do not re-ask)
- Excel (.xlsx) export: later.

## Owner decisions this session
- 2026-11-20 "yes": stream the CSV instead of building it in memory.

## Open
- Export endpoint written and tested (tests/test_export.py, 12 green).
- Button on the reports page not wired yet.

## Next step
Wire the Export button in web/reports.html to GET /reports/export. owner go: no (waits on the archived-reports question)

## Key files/paths/commands
- app/export.py, web/reports.html
- Tests: pytest tests/test_export.py
