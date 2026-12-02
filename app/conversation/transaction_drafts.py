"""Read-only transaction interpretation for the typed trader workflow."""

import re
from unicodedata import category

from app.conversation.parser import NAME, parse
from app.db.ledger import to_kobo


NUMBER = r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]{1,2})?"


def money(field):
    return rf"(?:\u20a6\s*|NGN\s+)?(?P<{field}>{NUMBER})(?: naira)?"

SALE = re.compile(
    rf"{NAME} bought (?:goods|provisions|rice) (?:for|worth) {money('total')}"
    rf"(?:(?: and paid |\. (?:he|she|they) paid )(?:(?P<full>everything|in full)|{money('paid')}))?",
    re.I,
)
REPAYMENT = re.compile(
    rf"{NAME} (?:paid back {money('back')}|paid(?: me)? {money('debt')} "
    rf"(?:for (?:his|her|their) debt|from (?:his|her|their) outstanding balance))", re.I,
)
EXPENSE = re.compile(
    rf"I spent {money('amount')} on (?P<category>fuel|transport|rent|supplies)(?: today)?", re.I,
)


def interpret(text):
    """Return a bounded proposal, with canonical amount strings for validation."""
    if any(category(char).startswith("C") or category(char) in {"Zl", "Zp"} for char in text):
        return None
    body = " ".join(text.split()).removesuffix(".")
    for kind, pattern in (("sale", SALE), ("repayment", REPAYMENT), ("expense", EXPENSE)):
        matched = pattern.fullmatch(body)
        if matched is None:
            continue
        fields = matched.groupdict()
        if kind == "sale":
            return kind, {"name": fields["name"], "total": fields["total"],
                          "paid": fields["total"] if fields["full"] else fields["paid"]}
        if kind == "repayment":
            return kind, {"name": fields["name"], "amount": fields["back"] or fields["debt"]}
        return kind, {"category": fields["category"].lower(), "amount": fields["amount"]}

    # Preserve the tested conversation grammar as a fallback without enabling its commands.
    legacy = parse(body)
    if legacy and legacy.intent in {"sale", "repayment", "expense"}:
        fields = dict(legacy.fields)
        if "reference" in fields:
            return None
        for key in ("total", "paid", "amount"):
            if key + "_kobo" in fields:
                whole, fraction = divmod(fields.pop(key + "_kobo"), 100)
                fields[key] = f"{whole}.{fraction:02}"
        return legacy.intent, {key: fields.get(key) for key in {
            "sale": ("name", "total", "paid"), "repayment": ("name", "amount"),
            "expense": ("category", "amount"),
        }[legacy.intent]}
    return None


def draft(text, find_customers, *, interpreter=interpret):
    """Validate the interpreter's untrusted proposal and resolve identities in scope."""
    result = {"status": "needs_details", "currency": "NGN", "confirmation_required": True}
    try:
        proposal = interpreter(text)
        if proposal is None:
            return {**result, "issues": {"text": "Use one sale, repayment or expense with an amount in naira."}}
        if type(proposal) is not tuple or len(proposal) != 2:
            raise ValueError("Malformed proposal")
        kind, fields = proposal
        expected = {"sale": {"name", "total", "paid"}, "repayment": {"name", "amount"},
                    "expense": {"category", "amount"}}
        if type(kind) is not str or kind not in expected or type(fields) is not dict or set(fields) != expected[kind]:
            raise ValueError("Unsupported proposal")
        amounts = {}
        issues = {}
        for field in expected[kind] - {"name", "category"}:
            value = fields[field]
            if value is None:
                issues[field] = "Enter " + ("the amount already paid, or zero if nothing was paid." if field == "paid"
                                             else "the amount in naira.")
                continue
            if type(value) is not str or not re.fullmatch(NUMBER, value):
                raise ValueError("Malformed amount")
            amount = to_kobo(value.replace(",", ""))
            if amount == 0 and field != "paid":
                raise ValueError("Zero amount")
            amounts[field + "_kobo"] = amount
        if kind == "sale" and "total_kobo" in amounts and "paid_kobo" in amounts:
            if amounts["paid_kobo"] > amounts["total_kobo"]:
                return {**result, "issues": {"paid": "The amount paid cannot exceed the sale total."}}
            amounts["balance_kobo"] = amounts["total_kobo"] - amounts["paid_kobo"]
    except ValueError:
        return {**result, "issues": {"amount": "Enter a valid naira amount with up to two decimal places."}}

    result = {**result, "kind": kind, **amounts, "issues": issues}
    if kind == "expense":
        expense_category = fields["category"]
        if expense_category not in ("fuel", "transport", "rent", "supplies"):
            return {**result, "issues": {"category": "Use a supported expense category."}}
        result["category"] = expense_category
        issues["description"] = "Add a short expense description."
    else:
        name = fields["name"]
        if type(name) is not str or len(name) > 150 or not re.fullmatch(NAME, name):
            issues["customer"] = "Choose the customer in the form."
        else:
            result["customer_name"] = name
            customers = find_customers(name)
            if len(customers) == 1:
                result["customer_id"] = customers[0]
            elif customers:
                issues["customer"] = "More than one customer has this name. Select the correct one."
            else:
                issues["customer"] = "No exact customer match. Search and select the correct customer."
    if not issues:
        result["status"] = "ready_for_review"
    return result
