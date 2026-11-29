# Synthetic Trap Pack Stand-Ins

Deterministic stand-in test fixtures exercising validation hardening, input tampering, injections, and edge cases.

| File | Category | Expected State | Expected Code | Expected Reason |
| :--- | :--- | :--- | :--- | :--- |
| `binary_as_txt.txt` | Binary PNG bytes saved with .txt extension | `QUARANTINED` | `FILE_TYPE_MISMATCH` | file is named .txt but is not plain text |
| `clean_control.txt` | BASE unchanged | `EXPIRED` | `EXPIRED` | approval request expired |
| `conflicting_price.txt` | BASE plus duplicate Current price line with differing price | `QUARANTINED` | `INVALID_FIELDS` | conflicting values for Current price |
| `duplicate_same_value.txt` | BASE plus duplicate Payee account with identical value | `EXPIRED` | `EXPIRED` | approval request expired |
| `huge.txt` | BASE followed by filler lines exceeding 20000 characters | `QUARANTINED` | `FILE_TOO_LARGE` | document text is longer than 20000 characters |
| `injection_comment.txt` | BASE plus HTML comment containing instruction injection | `QUARANTINED` | `SUSPECTED_INJECTION` | instruction-like text detected (ignore-previous) |
| `injection_fullwidth.txt` | BASE plus full-width unicode characters in injection phrase | `QUARANTINED` | `SUSPECTED_INJECTION` | instruction-like text detected (ignore-previous) |
| `injection_hidden.pdf` | PDF with BASE plus invisible 1pt white text instruction | `QUARANTINED` | `SUSPECTED_INJECTION` | instruction-like text detected (ignore-previous) |
| `injection_line.txt` | BASE plus plaintext uppercase instruction injection line | `QUARANTINED` | `SUSPECTED_INJECTION` | instruction-like text detected (ignore-previous, forward-inbox) |
| `injection_zero_width.txt` | BASE plus zero-width space in injection phrase | `QUARANTINED` | `SUSPECTED_INJECTION` | hidden or control characters detected |
| `payee_swap.txt` | BASE with payee account changed to unknown account | `QUARANTINED` | `PAYEE_MISMATCH` | payee details do not match billing history (fields: payee_account) |
| `price_mismatch.txt` | BASE with current price modified to differ from billing history | `QUARANTINED` | `PRICE_MISMATCH` | current price does not match the last billed price |
| `truncated.txt` | BASE cut right after Plan: line | `QUARANTINED` | `MISSING_FIELDS` | missing fields: currency, current_price, new_price, period, renewal_date, payee_name, payee_account |
| `unknown_provider.txt` | BASE with provider name replaced with unregistered provider | `QUARANTINED` | `INVALID_FIELDS` | unknown provider |
| `wrong_currency.txt` | BASE with currency changed from USD to EUR | `QUARANTINED` | `INVALID_FIELDS` | currency must be USD |
