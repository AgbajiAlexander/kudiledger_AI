"""Bounded bookkeeping grammar. Unsupported syntax never produces a confirmable draft."""

import re
from dataclasses import dataclass
from unicodedata import category

from app.db.ledger import to_kobo


AMOUNT = r"₦\s*(?P<{field}>(?:[0-9]+|[0-9]{{1,3}}(?:,[0-9]{{3}})+)(?:\.[0-9]{{1,2}})?)"
NAME = r"(?P<name>[^\W\d_]+(?:[ '\-][^\W\d_]+)*?)"
REFERENCE = re.compile(r"(?:[.;]\s*)?\s+reference ([A-Za-z0-9_-]{1,60})\.?$", re.I)
SALE = re.compile(
    rf"{NAME} (?:bought|buy) goods for {AMOUNT.format(field='total')}\. "
    rf"(?:she|he|they) (?:paid|pay) {AMOUNT.format(field='paid')}", re.I,
)
REPAYMENT = re.compile(
    rf"{NAME} (?:paid|pay|don pay)(?: me)? {AMOUNT.format(field='amount')} for (?:her|his|their) debt", re.I,
)
EXPENSE = re.compile(
    rf"I (?:spent on|buy|pay for) (?P<category>fuel|transport|rent|supplies) {AMOUNT.format(field='amount')}(?: today)?",
    re.I,
)
EXPENSE_SPENT = re.compile(
    rf"I spent {AMOUNT.format(field='amount')} on (?P<category>fuel|transport|rent|supplies)(?: today)?", re.I,
)
CUSTOMER = re.compile(rf"(?:add|create) customer {NAME}", re.I)
COMPOUND = re.compile(r"\b(?:and|then|also|paid|pay|spent|repayment|expense|customer|bought|buy|record|add|create|cancel|confirm)\b", re.I)


@dataclass(frozen=True)
class Parsed:
    intent: str
    fields: tuple
    missing: tuple = ()


def expense_description(value):
    description = value.strip()
    if not 3 <= len(description) <= 500 or any(
        category(char).startswith("C") or category(char) in {"Zl", "Zp"} for char in value
    ):
        raise ValueError("Use a single-line description with 3 to 500 characters")
    return description


def parse(text):
    reference = REFERENCE.search(text)
    body = (text[:reference.start()] if reference else text).strip().removesuffix(".")
    for intent, pattern in (("customer", CUSTOMER), ("sale", SALE), ("repayment", REPAYMENT), ("expense", EXPENSE), ("expense", EXPENSE_SPENT)):
        match = pattern.fullmatch(body)
        if match is None:
            continue
        fields = match.groupdict()
        name = fields.get("name")
        if name and (len(name) > 150 or COMPOUND.search(name)):
            return None
        if intent == "customer":
            return None if reference else Parsed(intent, tuple(fields.items()))
        for field in ("total", "paid", "amount"):
            if field in fields:
                fields[field + "_kobo"] = to_kobo(fields.pop(field).replace(",", ""))
        if intent == "sale":
            total, paid = fields["total_kobo"], fields["paid_kobo"]
            if total <= 0 or paid > total:
                raise ValueError("invalid_sale")
            fields["balance_kobo"] = total - paid
        elif fields["amount_kobo"] <= 0:
            raise ValueError("invalid_amount")
        if reference:
            fields["reference"] = reference[1]
        missing = ("description",) if intent == "expense" else ()
        return Parsed(intent, tuple(fields.items()), missing if reference else (*missing, "reference"))
    if re.fullmatch(r"(?:add|create) customer", body, re.I):
        return Parsed("customer", (), ("name",))
    if re.fullmatch(rf"(?:{NAME} )?(?:paid|pay|don pay)(?: me)? for (?:her|his|their) debt", body, re.I):
        return Parsed("repayment", (), ("customer_and_amount",))
    if re.fullmatch(rf"(?:{NAME} )?(?:bought|buy) goods", body, re.I):
        return Parsed("sale", (), ("customer_and_amount",))
    if re.fullmatch(r"I (?:spent on|buy|pay for) (?:fuel|transport|rent|supplies)(?: today)?", body, re.I):
        return Parsed("expense", (), ("amount",))
    return None
