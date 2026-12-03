"""Read-only transaction interpretation for the typed trader workflow."""

import re
from unicodedata import category

from app.conversation.parser import NAME, parse
from app.db.ledger import to_kobo


NUMBER = r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]{1,2})?"


SMALL = dict(zip(
    ("zero one two three four five six seven eight nine ten eleven twelve thirteen "
     "fourteen fifteen sixteen seventeen eighteen nineteen").split(),
    range(20), strict=True,
))
TENS = dict(zip("twenty thirty forty fifty sixty seventy eighty ninety".split(), range(20, 100, 10), strict=True))
WORD = "|".join((*SMALL, *TENS, "hundred", "thousand", "and"))
WORDS = rf"(?:{WORD})(?:[ -](?:{WORD})){{0,11}}"


def _under_hundred(words):
    if len(words) == 1 and words[0] in SMALL:
        return SMALL[words[0]]
    if words and words[0] in TENS:
        if len(words) == 1:
            return TENS[words[0]]
        if len(words) == 2 and 1 <= SMALL.get(words[1], 0) <= 9:
            return TENS[words[0]] + SMALL[words[1]]
    raise ValueError("Unsupported number words")


def _under_thousand(words):
    if len(words) >= 2 and words[1] == "hundred" and 1 <= SMALL.get(words[0], 0) <= 9:
        tail = words[2:]
        remainder = _under_hundred(tail[1:] if tail[0:1] == ["and"] else tail) if tail else 0
        if tail and not remainder:
            raise ValueError("Unsupported number words")
        return SMALL[words[0]] * 100 + remainder
    return _under_hundred(words)


def _amount(value):
    if value is None or re.fullmatch(NUMBER, value):
        return value
    if not re.fullmatch(r"[a-z ]+(?:-[a-z ]+)*", value.lower()):
        raise ValueError("Unsupported number words")
    # Hyphens are allowed only inside conventional tens-and-units words.
    for token in value.lower().split():
        if "-" in token:
            parts = token.split("-")
            if len(parts) != 2 or parts[0] not in TENS or not 1 <= SMALL.get(parts[1], 0) <= 9:
                raise ValueError("Unsupported number words")
    words = value.lower().replace("-", " ").split()
    if "thousand" not in words:
        return str(_under_thousand(words))
    pivot = words.index("thousand")
    thousands = _under_thousand(words[:pivot])
    tail = words[pivot + 1:]
    conjunction = tail[:1] == ["and"]
    remainder = _under_thousand(tail[1:] if conjunction else tail) if tail else 0
    if not thousands or (tail and not remainder) or (conjunction and remainder >= 100):
        raise ValueError("Unsupported number words")
    return str(thousands * 1000 + remainder)


def money(field):
    return rf"(?:\u20a6\s*|NGN\s+)?(?P<{field}>{NUMBER}|{WORDS})(?: naira)?"

SALE = re.compile(
    rf"{NAME} bought (?:goods|provisions|rice) (?:for|worth) {money('total')}"
    rf"(?:(?: and |\. (?:he|she|they) )(?:(?P<zero>paid nothing|made no payment|did not pay(?: anything)?|never pay)"
    rf"|(?:paid|don pay) (?:(?P<full>everything|in full)|(?:only )?{money('paid')}(?: upfront| as deposit)?)))?",
    re.I,
)
REPAYMENT = re.compile(
    rf"{NAME} (?:(?:paid back|don pay back) {money('back')}|(?:paid(?: me)?|don pay(?: me)?|brought) {money('debt')} "
    rf"(?:for (?:his|her|their) debt|towards (?:his|her|their) debt|from (?:his|her|their) outstanding balance))", re.I,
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
            total = _amount(fields["total"])
            paid = "0" if fields["zero"] else total if fields["full"] else _amount(fields["paid"])
            return kind, {"name": fields["name"], "total": total, "paid": paid}
        if kind == "repayment":
            return kind, {"name": fields["name"], "amount": _amount(fields["back"] or fields["debt"])}
        return kind, {"category": fields["category"].lower(), "amount": _amount(fields["amount"])}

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
