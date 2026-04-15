"""
T-Mobile bill PDF parser.

Extracts from the BILL SUMMARY table on page 2:
  (a) Plans total
  (b) Equipment per line
  (c) Services total
  (d) One-time charges (if present)

Billing month is derived from the filename: SummaryBill{Mon}{Year}.pdf
"""
import re
from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber

MONTH_NAMES = {
    "Jan": "01", "Feb": "02", "Mar": "03", "Apr": "04",
    "May": "05", "Jun": "06", "Jul": "07", "Aug": "08",
    "Sep": "09", "Oct": "10", "Nov": "11", "Dec": "12",
}


@dataclass
class BillData:
    billing_period: str   # e.g. "Mar 2026"
    billing_month: str    # e.g. "2026-03" (for Splitwise date)
    base_plan: float      # Plans total from summary
    services_total: float # Services total from summary
    onetime_charges: float = 0.0  # One-time charges (split evenly like services)
    equipment: dict[str, float] = field(default_factory=dict)  # normalized phone -> amount

    @property
    def shared_total(self) -> float:
        return self.base_plan + self.services_total + self.onetime_charges

    @property
    def equipment_total(self) -> float:
        return sum(self.equipment.values())

    @property
    def grand_total(self) -> float:
        return self.shared_total + self.equipment_total


def normalize_phone(phone: str) -> str:
    """Strip a phone number to last 10 digits for consistent matching."""
    digits = re.sub(r"\D", "", phone)
    return digits[-10:] if len(digits) >= 10 else digits


def _month_from_filename(pdf_path: Path) -> tuple[str, str]:
    """Derive billing month from filename like SummaryBillMar2026.pdf.

    Returns (period_label, YYYY-MM).
    """
    match = re.search(r"SummaryBill(\w{3})(\d{4})", pdf_path.stem)
    if not match:
        raise ValueError(
            f"Cannot derive month from filename '{pdf_path.name}'. "
            f"Expected format: SummaryBill{{Mon}}{{Year}}.pdf (e.g. SummaryBillMar2026.pdf)"
        )
    mon_name = match.group(1)
    year = match.group(2)
    mon_num = MONTH_NAMES.get(mon_name)
    if not mon_num:
        raise ValueError(f"Unknown month abbreviation: {mon_name}")
    return f"{mon_name} {year}", f"{year}-{mon_num}"


def _parse_dollar(s: str) -> float | None:
    """Parse a dollar amount like '$5.95', '-$13.13', or return None for '-'."""
    s = s.strip()
    if s == "-" or s == "":
        return None
    # Handle negative: -$13.13
    s = s.replace("$", "").replace(",", "")
    return float(s)


def _has_onetime_column(page2_text: str) -> bool:
    """Detect whether the table has a One-time charges column."""
    for line in page2_text.split("\n"):
        if "One-time" in line or "One-Time" in line:
            return True
    return False


def _parse_summary_table(page2_text: str) -> tuple[dict, list[dict]]:
    """Parse the BILL SUMMARY table from page 2 text.

    Handles two formats:
      5-col: Plans Equipment Services Total
      6-col: Plans Equipment Services One-time-charges Total

    Returns (totals_row, line_rows).
    """
    lines = page2_text.split("\n")
    has_onetime = _has_onetime_column(page2_text)

    totals_row = None
    line_rows = []
    in_table = False

    for line in lines:
        stripped = line.strip()

        # Detect the Totals row
        if stripped.startswith("Totals"):
            in_table = True
            parts = stripped.split()
            # 5-col: Totals $224.65 -$12.51 $12.43 $224.57
            # 6-col: Totals $218.66 -$13.13 $12.30 $0.66 $218.49
            totals_row = {
                "plans": _parse_dollar(parts[1]),
                "equipment": _parse_dollar(parts[2]),
                "services": _parse_dollar(parts[3]),
                "onetime": _parse_dollar(parts[4]) if has_onetime else None,
                "total": _parse_dollar(parts[-1]),  # always last column
            }
            continue

        if not in_table:
            continue

        # Account row: Account $123.87 - $12.43 $136.30
        if stripped.startswith("Account"):
            # Skip — account-level charges are included in totals
            continue

        # Phone line row: (404) 512-3347 Voice $5.95 - - $5.95
        phone_match = re.match(r"\((\d{3})\)\s+(\d{3}-\d{4})", stripped)
        if phone_match:
            phone = normalize_phone(phone_match.group(0))
            # Split remaining parts after phone+type
            rest = stripped[phone_match.end():].strip()
            parts = rest.split()
            # parts: ['Voice', '$5.95', '-', '-', '$5.95']           (5-col)
            #    or: ['Voice', '$5.95', '$0.62', '-', '$6.57']       (5-col)
            #    or: ['Voice', '$5.95', '-', '-', '-', '$5.95']      (6-col)
            if len(parts) >= 5 and parts[0] == "Voice":
                line_rows.append({
                    "phone": phone,
                    "plans": _parse_dollar(parts[1]),
                    "equipment": _parse_dollar(parts[2]),
                    "services": _parse_dollar(parts[3]),
                    "total": _parse_dollar(parts[-1]),  # always last
                })
            continue

        # If we hit DETAILED CHARGES, the table is over
        if "DETAILED CHARGES" in stripped:
            break

    return totals_row, line_rows


def parse_bill(pdf_path: str | Path) -> BillData:
    """Parse a T-Mobile bill PDF and extract charge breakdown.

    Reads the BILL SUMMARY table from page 2 for all amounts.
    Derives billing month from the filename.
    """
    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        raise FileNotFoundError(f"Bill PDF not found: {pdf_path}")

    billing_period, billing_month = _month_from_filename(pdf_path)

    # Extract text from page 2 (0-indexed: page index 1)
    with pdfplumber.open(pdf_path) as pdf:
        if len(pdf.pages) < 2:
            raise ValueError("Bill PDF has fewer than 2 pages — unexpected format")
        page2_text = pdf.pages[1].extract_text() or ""

    totals, line_rows = _parse_summary_table(page2_text)

    if not totals:
        raise ValueError("Could not find BILL SUMMARY Totals row on page 2")

    # Build equipment dict from per-line rows
    equipment: dict[str, float] = {}
    for row in line_rows:
        if row["equipment"] is not None and row["equipment"] != 0.0:
            equipment[row["phone"]] = row["equipment"]

    bill = BillData(
        billing_period=billing_period,
        billing_month=billing_month,
        base_plan=totals["plans"],
        services_total=totals["services"] or 0.0,
        onetime_charges=totals["onetime"] or 0.0,
        equipment=equipment,
    )

    # Validate: our parsed total should match the bill's stated total
    expected_total = totals["total"]
    if expected_total and abs(bill.grand_total - expected_total) > 0.02:
        print(
            f"  WARNING: Parsed total ${bill.grand_total:.2f} differs from "
            f"bill total ${expected_total:.2f}"
        )

    return bill
