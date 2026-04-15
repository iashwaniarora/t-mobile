#!/usr/bin/env python3
"""
T-Mobile Bill Splitter → Splitwise

Usage:
  python3 split_bill.py                                  # process all bills in bills/
  python3 split_bill.py bills/SummaryBillApr2026.pdf      # process one bill
  python3 split_bill.py --post                            # process all and post to Splitwise
  python3 split_bill.py --manual                          # enter amounts manually
"""
import argparse
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

from parse_bill import BillData, parse_bill
from calculator import (
    build_members,
    calculate_splits,
    load_config,
    print_summary,
    SplitResult,
)
from splitwise_client import (
    get_splitwise_client,
    post_shared_expense,
    post_equipment_expenses,
)

BILLS_DIR = Path(__file__).parent / "bills"
LOG_DIR = Path(__file__).parent / "logs"


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Split T-Mobile bill and post to Splitwise")
    p.add_argument("pdf", nargs="?", help="Path to a single bill PDF (default: all PDFs in bills/)")
    p.add_argument(
        "--post", action="store_true",
        help="Actually post to Splitwise (default is dry-run)",
    )
    p.add_argument(
        "--date", type=str, default=None,
        help="Expense date override in YYYY-MM-DD format (only for single bill)",
    )
    p.add_argument(
        "--config", type=str, default="config.yaml",
        help="Path to config file (default: config.yaml)",
    )
    p.add_argument(
        "--manual", action="store_true",
        help="Enter bill amounts manually instead of parsing PDF",
    )
    p.add_argument(
        "--dump-text", action="store_true",
        help="Just dump the PDF text for debugging the parser",
    )
    p.add_argument(
        "--status", action="store_true",
        help="Show which bills have been posted to Splitwise in the last 12 months",
    )
    return p.parse_args()


def manual_entry(config: dict) -> BillData:
    """Prompt for bill amounts manually."""
    members = build_members(config)
    print("\nEnter bill amounts:")
    billing_month = input("  Billing month (YYYY-MM): ").strip()
    base_plan = float(input("  Base plan charge: $").strip())
    services = float(input("  Services/add-ons total: $").strip())

    equipment: dict[str, float] = {}
    print("\n  Equipment installments (enter 0 or blank to skip):")
    for m in members:
        from parse_bill import normalize_phone
        amt = input(f"    {m.name} ({m.phone}): $").strip()
        if amt and float(amt) > 0:
            equipment[normalize_phone(m.phone)] = float(amt)

    return BillData(
        billing_period=billing_month,
        billing_month=billing_month,
        base_plan=base_plan,
        services_total=services,
        equipment=equipment,
    )


def dump_pdf_text(pdf_path: str) -> None:
    """Print raw text from each page for debugging the parser."""
    import pdfplumber
    with pdfplumber.open(pdf_path) as pdf:
        for i, page in enumerate(pdf.pages):
            print(f"\n{'='*60}")
            print(f"PAGE {i + 1}")
            print(f"{'='*60}")
            print(page.extract_text() or "(empty)")


def derive_expense_date(billing_month: str, override: str | None) -> date:
    """Get the expense date — always the 26th of billing month unless overridden."""
    if override:
        return date.fromisoformat(override)
    parts = billing_month.split("-")
    return date(int(parts[0]), int(parts[1]), 26)


# --- Log file management ---

def _log_path(billing_month: str) -> Path:
    """Return log file path: logs/{year}/{month}.json"""
    year, month = billing_month.split("-")
    return LOG_DIR / year / f"{month}.json"


def read_log(billing_month: str) -> dict | None:
    """Read existing log entry for a billing month. Returns None if not logged."""
    path = _log_path(billing_month)
    if path.exists():
        return json.loads(path.read_text())
    return None


def write_log(billing_month: str, bill: BillData, splits: list[SplitResult], posted: bool) -> None:
    """Write a log entry for a processed bill."""
    path = _log_path(billing_month)
    path.parent.mkdir(parents=True, exist_ok=True)

    entry = {
        "billing_month": billing_month,
        "billing_period": bill.billing_period,
        "processed_at": datetime.now().isoformat(),
        "posted_to_splitwise": posted,
        "totals": {
            "plans": bill.base_plan,
            "services": bill.services_total,
            "onetime_charges": bill.onetime_charges,
            "shared": bill.shared_total,
            "equipment": bill.equipment_total,
            "grand_total": bill.grand_total,
        },
        "equipment_per_line": {phone: amt for phone, amt in bill.equipment.items()},
        "splits": [
            {
                "name": s.name,
                "email": s.email,
                "lines": s.num_lines,
                "shared_charge": s.shared_charge,
                "equipment_charge": s.equipment_charge,
                "total": s.total,
                "is_payer": s.is_payer,
            }
            for s in splits
        ],
    }
    path.write_text(json.dumps(entry, indent=2) + "\n")


def find_all_bills() -> list[Path]:
    """Find all SummaryBill*.pdf files in bills/ sorted chronologically."""
    if not BILLS_DIR.exists():
        return []
    month_order = {
        "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
        "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
    }

    def sort_key(p: Path) -> tuple[int, int]:
        match = re.search(r"SummaryBill(\w{3})(\d{4})", p.stem)
        if not match:
            return (0, 0)
        return (int(match.group(2)), month_order.get(match.group(1), 0))

    return sorted(BILLS_DIR.glob("SummaryBill*.pdf"), key=sort_key)


# --- Processing ---

def show_status() -> None:
    """Show which bills have been posted to Splitwise in the last 12 months."""
    today = date.today()
    months = []
    for i in range(12, 0, -1):
        # Go back i months from today
        y = today.year
        m = today.month - i
        while m <= 0:
            m += 12
            y -= 1
        months.append(f"{y:04d}-{m:02d}")

    print(f"\nBill Status (last 12 months):")
    print(f"{'─'*50}")
    unposted = []
    for month in months:
        log = read_log(month)
        if log is None:
            print(f"  {month}: NO LOG — bill not processed")
            unposted.append(month)
        elif log.get("posted_to_splitwise"):
            total = log.get("totals", {}).get("grand_total", 0)
            print(f"  {month}: posted to Splitwise (${total:.2f})")
        else:
            total = log.get("totals", {}).get("grand_total", 0)
            print(f"  {month}: processed, NOT posted to Splitwise (${total:.2f})")
            unposted.append(month)

    print(f"{'─'*50}")
    if unposted:
        print(f"\n  Missing/unposted: {', '.join(unposted)}")
        print(f"  Run with --post to post these to Splitwise.")
    else:
        print(f"\n  All bills posted!")
    print()


def process_bill(
    pdf_path: Path,
    members,
    sw=None,
    group_id: int = 0,
    dry_run: bool = True,
    date_override: str | None = None,
    post_equipment: bool = False,
) -> bool:
    """Process a single bill. Returns True if newly processed, False if skipped."""
    print(f"\nParsing {pdf_path.name}...")
    bill = parse_bill(pdf_path)

    # Check log — skip if already posted
    existing_log = read_log(bill.billing_month)
    if existing_log and existing_log.get("posted_to_splitwise"):
        print(f"  SKIP: {bill.billing_month} already posted to Splitwise (see logs/)")
        return False

    splits = calculate_splits(bill, members)
    print_summary(bill, splits)

    expense_date = derive_expense_date(bill.billing_month, date_override)

    if sw and group_id:
        print(f"  Splitwise expenses (date: {expense_date}):")
        shared_ok = post_shared_expense(sw, group_id, splits, bill.billing_month, expense_date, dry_run)
        if post_equipment:
            equip_ok = post_equipment_expenses(sw, group_id, splits, bill.billing_month, expense_date, dry_run)
        else:
            equip_ok = True
            print(f"  Equipment reverse entries: skipped (post_equipment: false in config)")
        post_success = shared_ok and equip_ok
    else:
        post_success = False

    # Write log — only mark as posted if we actually posted without errors
    posted = not dry_run and post_success
    write_log(bill.billing_month, bill, splits, posted)

    if dry_run:
        print(f"  Log written: {_log_path(bill.billing_month)} (dry-run)")
    else:
        print(f"  Log written: {_log_path(bill.billing_month)}")

    return True


def main() -> None:
    args = parse_args()

    if args.dump_text:
        if not args.pdf:
            print("ERROR: --dump-text requires a PDF path")
            sys.exit(1)
        dump_pdf_text(args.pdf)
        return

    if args.status:
        show_status()
        return

    # Load config
    config_path = Path(args.config)
    if not config_path.exists():
        print(f"ERROR: Config file not found: {config_path}")
        print(f"  Copy config.yaml.template to config.yaml and fill in your details.")
        sys.exit(1)

    config = load_config(str(config_path))
    members = build_members(config)
    dry_run = not args.post

    # Manual entry mode
    if args.manual:
        bill = manual_entry(config)
        splits = calculate_splits(bill, members)
        print_summary(bill, splits)
        write_log(bill.billing_month, bill, splits, posted=False)
        return

    # Determine which PDFs to process
    if args.pdf:
        pdfs = [Path(args.pdf)]
    else:
        pdfs = find_all_bills()
        if not pdfs:
            print(f"No bills found in {BILLS_DIR}/. Drop SummaryBill*.pdf files there.")
            sys.exit(1)
        print(f"Found {len(pdfs)} bill(s) in {BILLS_DIR}/")

    if dry_run:
        print("DRY RUN — add --post to actually create Splitwise expenses")

    # Connect to Splitwise (if configured)
    sw_config = config["splitwise"]
    sw = None
    group_id = 0

    if sw_config.get("consumer_key") != "YOUR_CONSUMER_KEY":
        sw = get_splitwise_client(sw_config["consumer_key"], sw_config["consumer_secret"])
        group_id = sw_config["group_id"]
    elif args.post:
        print("ERROR: Configure Splitwise API keys in config.yaml first")
        sys.exit(1)
    else:
        print("  (Splitwise not configured — showing calculations only)")

    # Process each bill
    post_equipment = sw_config.get("post_equipment", False)
    processed = 0
    skipped = 0
    for pdf in pdfs:
        date_override = args.date if len(pdfs) == 1 else None
        if process_bill(pdf, members, sw, group_id, dry_run, date_override, post_equipment):
            processed += 1
        else:
            skipped += 1

    # Summary
    print(f"\n{'='*60}")
    print(f"Done: {processed} processed, {skipped} skipped")
    if not dry_run and processed > 0:
        print("Check your Splitwise group for new expenses.")
    print()


if __name__ == "__main__":
    main()
