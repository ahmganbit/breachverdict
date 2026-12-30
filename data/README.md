# BreachVerdict — HHS OCR breach snapshot

This folder contains the local data used for instant screening:

- `hhs_breach_reports.csv` — cleaned breach reports from both tabs of the
  official HHS OCR Breach Portal: **Under Investigation** and **Archive**.
- `metadata.json` — retrieval time, counts, source URL, latest report date, and
  SHA-256 of the CSV.

## Source

U.S. Department of Health and Human Services, Office for Civil Rights,
[Breach Portal: Notice to the Secretary of HHS Breach of Unsecured Protected
Health Information](https://ocrportal.hhs.gov/ocr/breach/breach_report.jsf).

HHS publishes reports affecting 500 or more individuals. The list covers
covered entities and business associates; it is not a complete list of every
third-party software vendor that may have been involved in a breach. The portal
states no license or terms; it is a public federal government dataset.

## Current snapshot

- Reports: **8,203**
- Under investigation: **679**
- Archived: **7,524**
- Latest report dated: **25 November 2026**
- Retrieved: **30 December 2026**

## Refresh

From the project root, with the virtual environment active:

```powershell
python breach_data.py --refresh
```

The refresh uses the portal's own CSV export for both tabs, validates the
expected columns, and replaces the snapshot atomically. Raw exports are not
kept in git. See `data/metadata.json` for the current SHA-256.

## Automatic refresh

The running app checks `retrieved_at` and starts one background refresh when
the snapshot is at least 30 days old (`HHS_AUTO_REFRESH_DAYS=30` by default).
Scans continue using the existing snapshot while HHS is contacted. A failed
download leaves the previous snapshot untouched and waits 60 minutes before
trying again (`HHS_REFRESH_RETRY_MINUTES=60`). Set
`HHS_AUTO_REFRESH_DAYS=0` to require manual refreshes only.
