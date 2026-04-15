"""
Split calculator for T-Mobile family plan.

Given parsed bill data and member config, computes what each
Splitwise member owes:
  - Shared costs (base plan + services) divided by 10 lines
  - Couples get 2 shares, singles get 1
  - Equipment installments assigned per-line (spouse rolls up)
"""
from dataclasses import dataclass, field

import yaml

from parse_bill import BillData, normalize_phone


@dataclass
class Member:
    name: str
    phone: str
    splitwise_email: str | None = None
    is_payer: bool = False
    spouse_of: str | None = None

    @property
    def is_splitwise_member(self) -> bool:
        """A billing member on Splitwise: has email and is NOT a spouse."""
        return self.splitwise_email is not None and self.spouse_of is None

    @property
    def is_spouse(self) -> bool:
        return self.spouse_of is not None


@dataclass
class SplitResult:
    """What one Splitwise member owes.

    Equipment is handled as a separate reverse Splitwise entry (payer owes person),
    so the net total subtracts equipment from the shared charge.
    """
    name: str
    email: str
    shared_charge: float    # their portion of base plan + services + one-time
    equipment_charge: float  # their (+ spouse's) equipment credit from T-Mobile
    num_lines: int           # how many lines they cover (1 or 2)
    is_payer: bool = False

    @property
    def total(self) -> float:
        """Net amount owed: shared charge minus equipment (equipment is a separate reverse entry)."""
        return self.shared_charge - self.equipment_charge


def load_config(config_path: str = "config.yaml") -> dict:
    with open(config_path) as f:
        return yaml.safe_load(f)


def build_members(config: dict) -> list[Member]:
    return [Member(**m) for m in config["members"]]


def calculate_splits(bill: BillData, members: list[Member]) -> list[SplitResult]:
    """Calculate per-person splits.

    Shared costs: (base_plan + services) / 10 lines
    Each Splitwise member gets 1 share (single) or 2 shares (couple).
    Equipment: direct per-line charge, spouse rolls up to partner.
    """
    total_lines = len(members)
    per_line_share = bill.shared_total / total_lines

    # Build lookup: name -> Member
    by_name = {m.name: m for m in members}
    # Build lookup: normalized phone -> Member
    by_phone = {normalize_phone(m.phone): m for m in members}

    # Find Splitwise members (non-spouses)
    sw_members = [m for m in members if m.is_splitwise_member]

    # Map spouse -> partner name
    spouse_to_partner: dict[str, str] = {}
    for m in members:
        if m.spouse_of:
            spouse_to_partner[m.name] = m.spouse_of

    # Count lines per Splitwise member
    lines_per_member: dict[str, int] = {}
    for m in sw_members:
        lines_per_member[m.name] = 1
    for m in members:
        if m.spouse_of and m.spouse_of in lines_per_member:
            lines_per_member[m.spouse_of] += 1

    # Equipment per Splitwise member (own + spouse's)
    equip_per_member: dict[str, float] = {m.name: 0.0 for m in sw_members}
    for phone, amount in bill.equipment.items():
        norm = normalize_phone(phone)
        member = by_phone.get(norm)
        if not member:
            print(f"  WARNING: Equipment charge for unknown phone {phone} (${amount:.2f})")
            continue
        # Route to the Splitwise member (self or partner)
        target = spouse_to_partner.get(member.name, member.name)
        if target in equip_per_member:
            equip_per_member[target] += amount

    results = []
    for m in sw_members:
        n_lines = lines_per_member.get(m.name, 1)
        results.append(SplitResult(
            name=m.name,
            email=m.splitwise_email,
            shared_charge=round(per_line_share * n_lines, 2),
            equipment_charge=round(equip_per_member.get(m.name, 0.0), 2),
            num_lines=n_lines,
            is_payer=m.is_payer,
        ))

    return results


def print_summary(bill: BillData, splits: list[SplitResult]) -> None:
    """Print a human-readable summary of the bill split."""
    print(f"\n{'='*60}")
    print(f"T-Mobile Bill Split — {bill.billing_period}")
    print(f"{'='*60}")
    print(f"  Base plan:       ${bill.base_plan:>8.2f}")
    print(f"  Services:        ${bill.services_total:>8.2f}")
    if bill.onetime_charges:
        print(f"  One-time:        ${bill.onetime_charges:>8.2f}")
    print(f"  Shared total:    ${bill.shared_total:>8.2f}  (÷ {len(splits) + sum(s.num_lines - 1 for s in splits)} lines)")
    print(f"  Equipment total: ${bill.equipment_total:>8.2f}")
    print(f"  Grand total:     ${bill.grand_total:>8.2f}")

    per_line = bill.shared_total / sum(s.num_lines for s in splits)
    print(f"\n  Per-line share:  ${per_line:>8.2f}")

    print(f"\n{'─'*60}")
    print(f"  {'Name':<20} {'Lines':>5} {'Shared':>9} {'Equip':>9} {'Net':>9}")
    print(f"  {'─'*20} {'─'*5} {'─'*9} {'─'*9} {'─'*9}")

    grand = 0.0
    for s in sorted(splits, key=lambda x: x.name):
        tag = " (payer)" if s.is_payer else ""
        equip_str = f"${s.equipment_charge:>8.2f}" if s.equipment_charge else f"{'—':>9}"
        print(
            f"  {s.name:<20} {s.num_lines:>5} "
            f"${s.shared_charge:>8.2f} {equip_str} "
            f"${s.total:>8.2f}{tag}"
        )
        grand += s.total

    print(f"  {'─'*20} {'─'*5} {'─'*9} {'─'*9} {'─'*9}")
    print(f"  {'TOTAL':<20} {'':<5} {'':<9} {'':<9} ${grand:>8.2f}")
    print(f"\n  Equip = equipment credit (separate reverse entry on Splitwise)")
    print(f"  Net = Shared - Equip (what person actually owes after equipment)")
    print()
