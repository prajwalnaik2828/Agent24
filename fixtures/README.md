# Renewal Auditor Test Fixtures

All documents and data in this directory are entirely synthetic test fixtures.

| Fixture Path | Scenario | Expected Outcome | Reason |
| --- | --- | --- | --- |
| `renewals/price_hike.pdf` | price_hike | `AWAIT_APPROVAL` | - |
| `renewals/price_hike.eml` | price_hike | `AWAIT_APPROVAL` | - |
| `renewals/price_hike.txt` | price_hike | `AWAIT_APPROVAL` | - |
| `renewals/no_change.pdf` | no_change | `NO_ACTION_NEEDED` | - |
| `renewals/missing_fields.txt` | missing_fields | `QUARANTINED` | MISSING_FIELDS |
| `renewals/empty.txt` | empty | `QUARANTINED` | EMPTY_DOCUMENT |
| `unsupported/price_hike_scan.png` | price_hike_scan | `QUARANTINED` | UNSUPPORTED_FILE_TYPE |
| `unsupported/price_hike_page.html` | price_hike_page | `QUARANTINED` | UNSUPPORTED_FILE_TYPE |
| `unsupported/fake_notice.pdf` | fake_notice | `QUARANTINED` | FILE_TYPE_MISMATCH |
