"""
Splitwise integration for posting T-Mobile bill expenses.

Handles:
  - OAuth authentication with token caching
  - Creating shared expense with unequal splits
  - Creating per-member equipment expenses
  - Deduplication by description + date
"""
import json
from datetime import date
from pathlib import Path

from splitwise import Splitwise, Expense, User as SwUser
from splitwise.user import ExpenseUser

from calculator import SplitResult

TOKEN_FILE = Path(__file__).parent / ".splitwise_token"


def get_splitwise_client(consumer_key: str, consumer_secret: str) -> Splitwise:
    """Create authenticated Splitwise client with cached OAuth token."""
    s = Splitwise(consumer_key, consumer_secret)

    if TOKEN_FILE.exists():
        token = json.loads(TOKEN_FILE.read_text())
        s.setOAuth2AccessToken(token)
        # Verify token is still valid
        try:
            s.getCurrentUser()
            return s
        except Exception:
            print("  Cached token expired, re-authenticating...")

    # OAuth2 flow
    url, state = s.getOAuth2AuthorizeURL("http://localhost:8080")
    print(f"\nOpen this URL in your browser to authorize:\n  {url}\n")
    redirect_url = input("Paste the full redirect URL here: ").strip()

    # Extract code from redirect
    from urllib.parse import urlparse, parse_qs
    code = parse_qs(urlparse(redirect_url).query).get("code", [None])[0]
    if not code:
        raise ValueError("Could not extract authorization code from URL")

    token = s.getOAuth2AccessToken(code, "http://localhost:8080")
    s.setOAuth2AccessToken(token)
    TOKEN_FILE.write_text(json.dumps(token))
    print("  Token saved for future use.\n")

    return s


def _resolve_user_ids(
    sw: Splitwise, group_id: int, splits: list[SplitResult]
) -> dict[str, int]:
    """Map Splitwise email -> user ID within the group."""
    group = sw.getGroup(group_id)
    group_members = group.getMembers()

    email_to_id = {}
    for member in group_members:
        email = member.getEmail()
        if email:
            email_to_id[email.lower()] = member.getId()

    mapping = {}
    for s in splits:
        email_lower = s.email.lower()
        if email_lower in email_to_id:
            mapping[s.email] = email_to_id[email_lower]
        else:
            print(f"  WARNING: No Splitwise user found for {s.name} ({s.email})")

    return mapping


def _check_duplicate(
    sw: Splitwise, group_id: int, description: str, expense_date: str
) -> bool:
    """Check if an expense with the same description and date already exists.

    Normalizes dates to YYYY-MM-DD to avoid format mismatches between
    what we send and what the Splitwise API returns.
    """
    target_date = expense_date[:10]  # "2025-09-26T00:00:00Z" -> "2025-09-26"
    expenses = sw.getExpenses(
        group_id=group_id,
        limit=200,
        dated_after=target_date[:7] + "-01",
    )
    for exp in expenses:
        exp_date = (exp.getDate() or "")[:10]
        if exp.getDescription() == description and exp_date == target_date:
            return True
    return False


def post_shared_expense(
    sw: Splitwise,
    group_id: int,
    splits: list[SplitResult],
    billing_month: str,
    expense_date: date,
    dry_run: bool = True,
) -> bool:
    """Post the shared charges (base plan + services) as one group expense.

    Returns True if the expense was created (or already existed), False on error.
    """
    description = f"T-Mobile Plan - {billing_month}"
    date_str = expense_date.strftime("%Y-%m-%dT00:00:00Z")

    if _check_duplicate(sw, group_id, description, date_str):
        print(f"  SKIP: '{description}' already exists for {expense_date}")
        return True

    user_ids = _resolve_user_ids(sw, group_id, splits)
    payer = next(s for s in splits if s.is_payer)
    payer_id = user_ids.get(payer.email)
    if not payer_id:
        raise ValueError(f"Payer {payer.name} not found in Splitwise group")

    total_shared = sum(s.shared_charge for s in splits)

    expense = Expense()
    expense.setDescription(description)
    expense.setCost(str(round(total_shared, 2)))
    expense.setGroupId(group_id)
    expense.setDate(date_str)
    expense.setCurrencyCode("USD")

    users = []
    for s in splits:
        uid = user_ids.get(s.email)
        if not uid:
            continue
        eu = ExpenseUser()
        eu.setId(uid)
        eu.setPaidShare(str(round(total_shared, 2)) if s.is_payer else "0.00")
        eu.setOwedShare(str(round(s.shared_charge, 2)))
        users.append(eu)

    expense.setUsers(users)

    if dry_run:
        print(f"\n  [DRY RUN] Would create: '{description}'")
        print(f"    Total: ${total_shared:.2f}, Date: {expense_date}")
        for s in splits:
            print(f"    {s.name}: owes ${s.shared_charge:.2f} ({s.num_lines} lines)")
        return True
    else:
        result, errors = sw.createExpense(expense)
        if errors:
            print(f"  ERROR creating shared expense: {errors}")
            return False
        else:
            print(f"  Created: '{description}' (${total_shared:.2f})")
            return True


def post_equipment_expenses(
    sw: Splitwise,
    group_id: int,
    splits: list[SplitResult],
    billing_month: str,
    expense_date: date,
    dry_run: bool = True,
) -> bool:
    """Post equipment credit expenses — payer owes person for each non-payer line.

    Equipment on the T-Mobile bill represents credits returned to the payer's account.
    The payer needs to pay each person back for their line's equipment credit.

    Returns True if all expenses were created successfully, False if any failed.
    """
    user_ids = _resolve_user_ids(sw, group_id, splits)
    payer = next(s for s in splits if s.is_payer)
    payer_id = user_ids.get(payer.email)
    all_ok = True

    for s in splits:
        # Skip payer's own lines and zero charges
        if s.is_payer or s.equipment_charge == 0:
            continue

        uid = user_ids.get(s.email)
        if not uid:
            continue

        amount = abs(s.equipment_charge)
        description = f"T-Mobile Equipment Credit - {s.name} - {billing_month}"
        date_str = expense_date.strftime("%Y-%m-%dT00:00:00Z")

        if _check_duplicate(sw, group_id, description, date_str):
            print(f"  SKIP: '{description}' already exists")
            continue

        expense = Expense()
        expense.setDescription(description)
        expense.setCost(str(round(amount, 2)))
        expense.setGroupId(group_id)
        expense.setDate(date_str)
        expense.setCurrencyCode("USD")

        # Reverse entry: payer owes the member (credit went to payer's account)
        users = []
        eu_member = ExpenseUser()
        eu_member.setId(uid)
        eu_member.setPaidShare(str(round(amount, 2)))
        eu_member.setOwedShare("0.00")
        users.append(eu_member)

        eu_payer = ExpenseUser()
        eu_payer.setId(payer_id)
        eu_payer.setPaidShare("0.00")
        eu_payer.setOwedShare(str(round(amount, 2)))
        users.append(eu_payer)

        expense.setUsers(users)

        if dry_run:
            print(f"  [DRY RUN] Would create: '{description}' — ${amount:.2f} (you owe {s.name})")
        else:
            result, errors = sw.createExpense(expense)
            if errors:
                print(f"  ERROR creating equipment expense for {s.name}: {errors}")
                all_ok = False
            else:
                print(f"  Created: '{description}' (${amount:.2f})")

    return all_ok
