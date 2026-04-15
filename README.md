# T-Mobile Bill Splitter

Automates splitting a T-Mobile family plan bill among 7 Splitwise members (10 lines: 3 couples + 4 singles) and posting expenses to Splitwise.

## How It Works

1. **Download** your T-Mobile bill PDFs from my.t-mobile.com and drop them in `bills/`
2. **Run** `python3 split_bill.py` — parses all bills, calculates splits, writes log files
3. **Review** the dry-run output, then run with `--post` to push to Splitwise
4. **Logs** are written to `logs/{year}/{month}.json` — already-posted bills are skipped on re-runs

### Bill Breakdown Logic

The T-Mobile bill has three charge categories:

| Category | How it's split | Splitwise entry |
|----------|---------------|-----------------|
| **Plans** ($224.65) | Divided by 10 lines. Couples pay 2 shares, singles pay 1. | One group expense, unequal split |
| **Services** ($12.43) | Same as Plans — added together then divided by 10. | Included in the group expense above |
| **One-time charges** ($0.66) | Same as Services — added to shared total and divided by 10. | Included in the group expense above |
| **Equipment** (-$12.51) | Per-line device installments. Spouse's equipment rolls to partner. | Separate "X owes Ashwani" expense per person |

**Shared cost** = Plans + Services + One-time charges → divided by 10 lines

**Equipment rules:**
- Payer's own lines (720-532-6589, 949-432-6589): skipped (credits stay with you)
- Positive amounts on other lines: posted as "person owes payer" (device installment)
- Negative amounts on other lines: posted as "payer owes person" (T-Mobile credited your account for their device promo, so you owe them that money back)

## Project Structure

```
tmobile/
├── bills/                   ← Drop bill PDFs here (SummaryBill{Mon}{Year}.pdf)
├── logs/                    ← Auto-generated per year/month (gitignored)
│   ├── 2024/
│   │   ├── 10.json
│   │   ├── 11.json
│   │   └── 12.json
│   └── 2025/
│       ├── 01.json
│       └── ...
├── config.yaml              ← Phone→person mapping, Splitwise keys (PRIVATE, gitignored)
├── config.yaml.template     ← Template to copy and fill in
├── requirements.txt         ← Python dependencies
├── split_bill.py            ← CLI entry point
├── parse_bill.py            ← PDF parser (pdfplumber, reads page 2 summary table)
├── calculator.py            ← Split math (shared ÷ 10 lines, equipment routing)
├── splitwise_client.py      ← Splitwise OAuth + expense creation + dedup
├── .splitwise_token         ← Cached OAuth token (auto-created, gitignored)
└── .gitignore
```

## Setup

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

Dependencies: `pdfplumber`, `splitwise`, `pyyaml`

### 2. Configure config.yaml

```bash
cp config.yaml.template config.yaml
# Edit config.yaml with real names, emails, phone numbers
```

The config maps each of the 10 phone lines to a person:
- **7 Splitwise members** have `splitwise_email` (used to match Splitwise user IDs)
- **3 spouses** have `spouse_of: "Partner Name"` (charges roll into partner's share)
- **1 payer** has `is_payer: true` (you — the one who pays T-Mobile)

### 3. Set up Splitwise API

1. Go to https://secure.splitwise.com/apps/new
2. Register an app (name: anything, homepage: `http://localhost:8080`)
3. Copy `consumer_key` and `consumer_secret` into `config.yaml`
4. Set `group_id` (find it in the Splitwise group URL: `splitwise.com/groups/{ID}`)
5. First run with `--post` will open a browser for OAuth — authorize and paste the redirect URL

### 4. Current member mapping

| Name | Phone | Role | Lines |
|------|-------|------|-------|
| Ashwani Arora | 720-532-6589 | Payer | 2 (+ Sangya) |
| Sangya Khanna | 949-432-6589 | Spouse of Ashwani | — |
| Sameer | 404-960-6404 | Member | 2 (+ Mano) |
| Mano | 484-475-4476 | Spouse of Sameer | — |
| Nishant | 404-992-4507 | Member | 2 (+ Ravneet) |
| Ravneet | 919-717-7273 | Spouse of Nishant | — |
| Santhana | 404-512-3347 | Member | 1 |
| rahuldubey0 | 971-344-7971 | Member | 1 |
| Prakhar | 678-697-8784 | Member | 1 |
| vaibhav chopra | 614-943-9473 | Member | 1 |

## Usage

### PDF filename convention

Bills must be named: `SummaryBill{Mon}{Year}.pdf`

Examples: `SummaryBillMar2026.pdf`, `SummaryBillApr2026.pdf`

The billing month is derived from the filename (not from inside the PDF).

### Commands

```bash
# Process ALL bills in bills/ folder (dry run)
python3 split_bill.py

# Process ALL bills and post to Splitwise
python3 split_bill.py --post

# Process a single bill (dry run)
python3 split_bill.py bills/SummaryBillMar2026.pdf

# Post a single bill to Splitwise
python3 split_bill.py bills/SummaryBillMar2026.pdf --post

# Override the expense date (single bill only)
python3 split_bill.py bills/SummaryBillMar2026.pdf --post --date 2026-04-26

# Enter amounts manually (skip PDF parsing)
python3 split_bill.py --manual

# Debug: dump raw PDF text to tune the parser
python3 split_bill.py bills/SummaryBillMar2026.pdf --dump-text

# Check which months have been posted to Splitwise (last 12 months)
python3 split_bill.py --status
```

### Log files

Every processed bill creates a JSON log at `logs/{year}/{month}.json` containing:
- Billing month, totals, per-line equipment, and per-person splits
- Whether it was posted to Splitwise
- Timestamp of processing

Bills already posted to Splitwise (logged with `"posted_to_splitwise": true`) are **automatically skipped** on re-runs, preventing duplicates. To reprocess, delete the log file.

### Duplicate prevention

Expenses are protected against double-posting by two independent layers:

1. **Local log check** — Before processing a bill, `split_bill.py` reads `logs/{year}/{month}.json`. If `posted_to_splitwise: true`, the bill is skipped entirely. The log is only marked `true` when the Splitwise API confirms all expenses were created without errors.

2. **Splitwise API check** — Before creating each expense, `splitwise_client.py` queries the Splitwise group for existing expenses with the same description and date. Dates are normalized to `YYYY-MM-DD` before comparison to avoid format mismatches. Up to 200 recent expenses are checked, filtered by month.

This means even if you delete a local log file and re-run, the Splitwise API check will still catch duplicates.

### Check bill status

```bash
# Show which bills have been posted in the last 12 months
python3 split_bill.py --status
```

Output shows each month's status: posted, processed but not posted, or no log at all. Useful for spotting months you forgot to post.

### Example dry-run output

```
Parsing bills/SummaryBillMar2026.pdf...

============================================================
T-Mobile Bill Split — Mar 2026
============================================================
  Base plan:       $  224.65
  Services:        $   12.43
  Shared total:    $  237.08  (÷ 10 lines)
  Equipment total: $  -12.51
  Grand total:     $  224.57

  Per-line share:  $   23.71

────────────────────────────────────────────────────────────
  Name                 Lines    Shared     Equip     Total
  ──────────────────── ───── ───────── ───────── ─────────
  Ashwani Arora            2 $   47.42 $  -13.13 $   34.29 (payer)
  Nishant                  2 $   47.42 $    0.00 $   47.42
  Prakhar                  1 $   23.71 $    0.00 $   23.71
  Sameer                   2 $   47.42 $    0.62 $   48.04
  Santhana                 1 $   23.71 $    0.00 $   23.71
  rahuldubey0              1 $   23.71 $    0.00 $   23.71
  vaibhav chopra           1 $   23.71 $    0.00 $   23.71
  ──────────────────── ───── ───────── ───────── ─────────
  TOTAL                                          $  224.59

DRY RUN — add --post to actually create Splitwise expenses
```

## Splitwise Expense Details

### Shared expense (1 per month)
- **Description**: `T-Mobile Plan - 2026-03`
- **Total**: Plans + Services (e.g. $237.08)
- **Split**: Unequal — couples owe 2x per-line share, singles owe 1x
- **Date**: 26th of billing month
- **Dedup**: Skips if same description + date already exists

### Equipment expenses (0-N per month)
- **Positive** (device installment): `T-Mobile Equipment - {Name} - 2026-03` — person owes payer
- **Negative** (promo credit): `T-Mobile Equipment Credit - {Name} - 2026-03` — payer owes person (T-Mobile credited payer's account for their promo)
- **Skipped for**: Payer's own lines, zero amounts

## PDF Parser Details

The parser reads **page 2** of the T-Mobile bill PDF, specifically the **THIS BILL SUMMARY** table. It handles two table formats:

**5-column** (newer bills, e.g. Mar 2026):
```
Line Type       Plans     Equipment  Services  Total
Totals          $224.65   -$12.51    $12.43    $224.57
```

**6-column** (older bills with one-time charges, e.g. Apr 2025):
```
Line Type       Plans     Equipment  Services  One-time charges  Total
Totals          $218.66   -$13.13    $12.30    $0.66             $218.49
```

The parser always reads Plans (col 2), Equipment (col 3), Services (col 4), and Total (last column). For 6-column bills, One-time charges (col 5) are included in the shared total and split evenly like Services.

- **Totals row**: Extracts Plans and Services totals for the shared cost calculation
- **Phone line rows**: Extracts per-line Equipment charges
- **Account row**: Skipped (included in totals already)
- **Validation**: Compares parsed grand total against the bill's stated total

The parser uses `pdfplumber` to extract text from page 2, then regex to parse each row. `-` means no charge ($0), negative values like `-$13.13` are promo credits.

### If the parser breaks

T-Mobile may change their bill layout. To debug:

```bash
python3 split_bill.py bills/SummaryBillXxx2026.pdf --dump-text
```

This prints raw extracted text from every page. Look for the BILL SUMMARY table on page 2 and adjust the regex patterns in `parse_bill.py:_parse_summary_table()`.

Key areas to check:
- `_parse_summary_table()` — the Totals row pattern and phone line row pattern
- `_month_from_filename()` — if the filename convention changes
- `_parse_dollar()` — if dollar format changes

## Splitwise OAuth Flow

First run with `--post` triggers an interactive OAuth flow:

1. Script prints an authorization URL
2. Open it in your browser, authorize the app
3. Browser redirects to `http://localhost:8080?code=...` (will fail to load — that's fine)
4. Copy the full redirect URL from the browser address bar
5. Paste it back into the terminal

The OAuth token is cached in `.splitwise_token` for future runs. If it expires, the script re-authenticates automatically.

## Troubleshooting

| Problem | Solution |
|---------|----------|
| `ModuleNotFoundError` | Run `pip3 install -r requirements.txt` |
| `Cannot derive month from filename` | Rename PDF to `SummaryBill{Mon}{Year}.pdf` |
| `Could not find BILL SUMMARY Totals row` | Bill format may have changed; run `--dump-text` |
| `Payer not found in Splitwise group` | Check `splitwise_email` in config matches your Splitwise email exactly |
| `WARNING: Parsed total differs from bill total` | Parser may be misreading a field; run `--dump-text` to inspect |
| Splitwise token expired | Delete `.splitwise_token`, re-run with `--post` |
| `SKIP: already exists` | Expense with that description+date already posted (dedup working) |

## Future Improvements

- [ ] Splitwise API setup (register app, get keys, first OAuth)
- [ ] Slack/email notification after posting
- [ ] Auto-download bills from T-Mobile (no public API — would need browser automation)
