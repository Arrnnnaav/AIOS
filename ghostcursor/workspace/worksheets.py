"""Worksheets for the desk work behind YC's Winter 2027 hardware requests:
a parts list against a US-content target (Robots Made in America), quotes
against need-by dates (Data Center Supply Chain), a machine's loan (Wall
Street for the Physical Buildout) and a mission against launch prices (Space
Access). Plain arithmetic on the person's own numbers: no model, nothing sent,
nothing saved.
"""

from __future__ import annotations

import csv
import datetime
import io
import math
import re

MAX_ROWS = 2000


def number(value, what: str, *, low: float = 0.0, high: float = 1e15) -> float:
    """A person's number: "$1,200", "8%" and "1200" all read."""

    text = str(value if value is not None else "").strip()
    cleaned = text.replace("$", "").replace("%", "").strip()
    if "," in cleaned and not re.fullmatch(r"[-+]?\d{1,3}(?:,\d{2,3})*,\d{3}(?:\.\d*)?", cleaned):
        # "12,5" is twelve and a half to many people, never 125.
        raise ValueError(f"{what}: write {text[:30]!r} with a point for decimals")
    cleaned = cleaned.replace(",", "")
    try:
        out = float(cleaned)
    except ValueError:
        raise ValueError(f"{what}: {text[:30]!r} is not a number") from None
    if not math.isfinite(out) or not low <= out <= high:
        raise ValueError(f"{what} must be from {low:g} to {high:g}")
    return out


def read_rows(text: str, need: tuple[str, ...]) -> list[dict[str, str]]:
    """The rows of a CSV whose first line names its columns."""

    lines = str(text).lstrip("\ufeff").strip()  # \ufeff: a byte-order mark
    if not lines:
        raise ValueError("choose a CSV file with a heading line")
    reader = csv.DictReader(io.StringIO(lines), skipinitialspace=True)
    names = [" ".join(str(n or "").split()).lower() for n in reader.fieldnames or []]
    if missing := [n for n in need if n not in names]:
        raise ValueError(
            "the first line must name these columns: "
            + ", ".join(need)
            + f" (missing {', '.join(missing)})"
        )
    reader.fieldnames = names
    rows = []
    try:
        for row in reader:
            clean = {
                k: str(v or "").strip() for k, v in row.items() if isinstance(k, str)
            }
            if any(clean.values()):
                rows.append(clean)
            if len(rows) > MAX_ROWS:
                raise ValueError(f"at most {MAX_ROWS} rows")
    except csv.Error as exc:
        raise ValueError("that CSV could not be read") from exc
    if not rows:
        raise ValueError("there are no rows under the heading line")
    return rows


def _cell(text: str) -> str:
    return " ".join(str(text).split()).replace("|", "/")[:80]


def _table(head, rows) -> list[str]:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    return out + ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]


def _usd(value: float) -> str:
    return ("-" if round(value) < 0 else "") + f"${abs(value):,.0f}"


_US = {
    "us",
    "usa",
    "u.s.",
    "u.s.a.",
    "united states",
    "united states of america",
    "domestic",
}


def us_content(fields: dict, text: str) -> str:
    target = number(fields.get("target"), "Target share", low=0.0, high=100.0)
    total, home, unknown, foreign = 0.0, 0.0, [], []
    for n, row in enumerate(read_rows(text, ("part", "cost", "origin")), 2):
        each = number(row["cost"], f"Row {n} cost")
        count = (
            number(row["quantity"], f"Row {n} quantity") if row.get("quantity") else 1.0
        )
        cost = each * count
        total += cost
        if row["origin"].lower() in _US:
            home += cost
        elif row["origin"]:
            foreign.append((cost, row["part"], row["origin"]))
        else:
            unknown.append((cost, row["part"], "not stated"))
    if total <= 0:
        raise ValueError("the parts cost nothing in total; check the cost column")
    share = 100 * home / total
    met = share > target
    out = [
        "# US content",
        "",
        f"**{share:.1f}%** of {_usd(total)} of parts is US-made. The target is more than {target:g}%: "
        + ("**met**." if met else "**not met**."),
    ]
    if not met:
        need, got, swaps = total * target / 100 - home, 0.0, []
        for cost, part, origin in sorted(unknown + foreign, reverse=True):
            if got > need:
                break
            swaps.append((part, origin, _usd(cost)))
            got += cost
        out += [
            "",
            f"Move more than {_usd(need)} of parts to US makers. Fewest parts, largest first:",
            "",
        ]
        out += _table(("Part", "Made in", "Cost"), swaps)
    if unknown:
        out += [
            "",
            f"{len(unknown)} part(s) state no origin and were counted as not US-made. Ask the supplier.",
        ]
    out += [
        "",
        "Rules differ on what counts as a part's cost and origin. Confirm with the rule you must meet.",
    ]
    return "\n".join(out) + "\n"


def supply(fields: dict, text: str, *, today: datetime.date | None = None) -> str:
    today = today or datetime.date.today()
    buffer = number(fields.get("buffer"), "Safety weeks", high=104)
    items: dict[tuple, list[tuple]] = {}  # one need: this item by this date
    for n, row in enumerate(
        read_rows(text, ("item", "supplier", "lead weeks", "needed by", "price")), 2
    ):
        try:
            needed = datetime.date.fromisoformat(row["needed by"])
        except ValueError:
            raise ValueError(f"Row {n}: write the date as 2027-03-31") from None
        weeks = number(row["lead weeks"], f"Row {n} lead weeks", high=1000)
        price = number(row["price"], f"Row {n} price")
        order_by = needed - datetime.timedelta(days=round(7 * (weeks + buffer)))
        items.setdefault((row["item"].lower(), needed), []).append(
            (order_by, price, row["supplier"], row["item"], needed)
        )
    rows, late, single = [], 0, []
    for quotes in items.values():
        in_time = [q for q in quotes if q[0] >= today]
        # In time: the cheapest. Otherwise the one that is least late.
        best = (
            min(in_time, key=lambda q: q[1])
            if in_time
            else max(quotes, key=lambda q: q[0])
        )
        left = (best[0] - today).days
        late += left < 0
        if len({q[2].lower() for q in quotes}) == 1 and best[3] not in single:
            single.append(best[3])
        state = (
            f"LATE by {-left} days"
            if left < 0
            else ("order this month" if left <= 30 else "on time")
        )
        rows.append(
            (
                best[0],
                best[3],
                best[2],
                _usd(best[1]),
                best[0].isoformat(),
                best[4].isoformat(),
                state,
            )
        )
    rows.sort(key=lambda r: r[0])
    chase = [
        (r[1], r[2], r[5], (today - r[0]).days) for r in rows if (r[0] - today).days <= 30
    ]
    out = [
        "# Order plan",
        "",
        f"{len(rows)} item(s), **{late} already late** with every supplier quoted.",
        "",
    ]
    out += _table(
        ("Item", "Best quote", "Price", "Order by", "Needed by", "State"),
        [r[1:] for r in rows],
    )
    if single:
        out += [
            "",
            "Only one supplier quoted, so one delay stops you: "
            + ", ".join(_cell(s) for s in single)
            + ".",
        ]
    out += [
        "",
        f"Order-by dates include {buffer:g} safety week(s). Best quote: the cheapest that arrives in time.",
    ]
    if chase:
        out += ["", "## Messages to send", ""]
    for item, supplier, needed, behind in chase:
        out += [
            f"**To {_cell(supplier)}**",
            "",
            f"We need {_cell(item)} by {needed}. "
            + (
                "Your quoted lead time is too long for that. What is the soonest you can "
                "ship, and can part of the order come earlier?"
                if behind > 0
                else "Please confirm you can still meet that date and hold your price."
            ),
            "",
        ]
    return "\n".join(out) + "\n"


def machine_loan(fields: dict, _text: str = "") -> str:
    price = number(fields.get("price"), "Price", low=1)
    down = number(fields.get("down"), "Down payment", high=100) / 100
    rate = number(fields.get("rate"), "Interest", high=100) / 100
    years = number(fields.get("years"), "Years", low=0.5, high=40)
    revenue = number(fields.get("revenue"), "Yearly income")
    running = number(fields.get("running"), "Yearly running cost")
    loan, months = price * (1 - down), max(1, round(years * 12))
    monthly = rate / 12
    payment = (
        loan / months
        if monthly == 0
        else loan * monthly / (1 - (1 + monthly) ** -months)
    )
    owed = payment * 12
    cash = revenue - running

    def cover(income: float) -> str:
        return "no loan" if owed == 0 else f"{(income - running) / owed:.2f}x"

    out = [
        "# Machine loan",
        "",
        f"Borrow {_usd(loan)} over {months} months: **{_usd(payment)} a month**, {_usd(payment * months - loan)} interest in all.",
        "",
        f"- Cash from the machine each year, before the loan: {_usd(cash)}",
        f"- Debt cover (that cash over a year's payments): **{cover(revenue)}**",
        f"- Pays back its price in: {f'{price / cash:.1f} years' if cash > 0 else 'never at these numbers'}",
        f"- Income needed for 1.25x cover: {_usd(running + 1.25 * owed)} a year",
        "",
        "## If income falls",
        "",
    ]
    out += _table(
        ("Income", "Debt cover", "Cash after the loan"),
        [
            (
                f"-{drop}%" if drop else "as planned",
                cover(revenue * (1 - drop / 100)),
                _usd(revenue * (1 - drop / 100) - running - owed),
            )
            for drop in (0, 10, 25, 50)
        ],
    )
    out += [
        "",
        "Before tax, with no resale value. Lenders set their own cover; 1.25x is only a common yardstick.",
    ]
    return "\n".join(out) + "\n"


def launch(fields: dict, _text: str = "") -> str:
    mass = number(fields.get("mass"), "Mass", low=0.001)
    per_kg = number(fields.get("per_kg"), "Launch price", low=0.01)
    other = number(fields.get("other"), "Other cost")
    revenue = number(fields.get("revenue"), "Income")
    room = revenue - other
    out = ["# Mission at falling launch prices", ""]
    if room <= 0:
        out.append(
            "**Cheaper launch never makes this pay**: the other costs alone are more than the income."
        )
    else:
        even = room / mass
        out.append(
            f"It breaks even at **{_usd(even)} a kilogram**"
            + (
                f", {per_kg / even:.1f} times cheaper than your price today."
                if even < per_kg
                else ", so it already pays at your price today."
            )
        )
    out.append("")
    out += _table(
        ("Launch price", "Per kg", "Launch cost", "Profit per mission"),
        [
            (
                "today" if cut == 1 else f"{cut}x cheaper",
                f"${per_kg / cut:,.2f}",
                _usd(mass * per_kg / cut),
                _usd(room - mass * per_kg / cut),
            )
            for cut in (1, 2, 5, 10, 50, 100)
        ],
    )
    out += [
        "",
        "Insurance, failures and delay are not counted unless you put them in other cost.",
    ]
    return "\n".join(out) + "\n"


#: How pay of each kind becomes a month. Federal SNAP rules say 4.3 and 2.15
#: (7 CFR 273.10(c)(2)); some states use 4.33 and 2.17, so a person may set it.
_MONTHLY = {"weekly": 4.3, "biweekly": 2.15, "twice a month": 2.0, "monthly": 1.0}


def income(fields: dict, text: str) -> str:
    often = " ".join(str(fields.get("often", "")).lower().split())
    often = {"every two weeks": "biweekly", "every 2 weeks": "biweekly", "semimonthly": "twice a month", "semi-monthly": "twice a month"}.get(often, often)
    if often not in _MONTHLY:
        raise ValueError("paid how often: weekly, biweekly, twice a month or monthly")
    factor = number(fields.get("factor") or _MONTHLY[often], "Multiply by", low=0.1, high=31)
    limit = number(fields["limit"], "Income limit") if str(fields.get("limit") or "").strip() else None
    pays, seen = [], set()
    for n, row in enumerate(read_rows(text, ("pay date", "gross pay")), 2):
        try:
            day = datetime.date.fromisoformat(row["pay date"])
        except ValueError:
            raise ValueError(f"Row {n}: write the date as 2027-03-31") from None
        key = (day, row.get("employer", "").lower())
        if key in seen:
            raise ValueError(f"Row {n}: {day.isoformat()} is there twice; remove the copy")
        seen.add(key)
        pays.append((day, number(row["gross pay"], f"Row {n} gross pay"), row.get("employer", "").lower()))
    jobs: dict[str, list[float]] = {}
    for _, gross, job in pays:
        jobs.setdefault(job, []).append(gross)
    # Each job averaged alone, then added: two jobs are not one job paid less.
    monthly = sum(sum(g) / len(g) * factor for g in jobs.values())
    amounts = [g for _, g, _ in pays]
    out = [
        "# Monthly income",
        "",
        f"**${monthly:,.2f} a month** before tax, from {len(pays)} pay stub(s)"
        + (f" at {len(jobs)} jobs" if len(jobs) > 1 else "")
        + f": the average {often} pay times {factor:g}.",
    ]
    if limit is not None:
        gap = monthly - limit
        out += ["", f"That is ${abs(gap):,.2f} {'over' if gap > 0 else 'under'} the limit of ${limit:,.2f}."]
    out += ["", f"Lowest pay ${min(amounts):,.2f}, highest ${max(amounts):,.2f}, dated {min(d for d, _, _ in pays)} to {max(d for d, _, _ in pays)}."]
    if min(amounts) * 1.25 < max(amounts):
        out += ["", "**The pay goes up and down.** A short run of stubs may not be typical; ask what is usual."]
    out += ["", "Pay that is not regular, self-employment and child support are usually not converted this way. Check your program's rule and its multiplier."]
    return "\n".join(out) + "\n"


#: key: (title, what it does, fields (name, label, starting value), CSV example)
TOOLS = {
    "us_content": (
        "US-made parts",
        "How much of a parts list is US-made, against a target, and which parts to move first.",
        (("target", "Target share, %", "65"),),
        "part,cost,quantity,origin\nMotor,400,6,China\nFrame,900,1,US\nController,650,1,US\n",
        us_content,
    ),
    "supply": (
        "Order plan",
        "When to order each item, what is already late, and what has a single supplier.",
        (("buffer", "Safety weeks", "2"),),
        "item,supplier,lead weeks,needed by,price\nTransformer,Acme Power,150,2029-06-30,900000\nSwitchgear,North Electric,60,2028-01-31,210000\n",
        supply,
    ),
    "income": (
        "Monthly income",
        "What pay stubs come to in a month, and whether that is under a limit.",
        (
            ("often", "Paid: weekly, biweekly, twice a month or monthly", "biweekly"),
            ("factor", "Multiply by (leave empty for the usual rule)", ""),
            ("limit", "Monthly income limit, $ (optional)", ""),
        ),
        "pay date,gross pay,employer\n2027-01-08,820.50,Corner Store\n2027-01-22,790.00,Corner Store\n",
        income,
    ),
    "machine_loan": (
        "Machine loan",
        "What a robot or GPU cluster costs to finance, and what happens if income falls.",
        (
            ("price", "Price, $", "250000"),
            ("down", "Down payment, %", "20"),
            ("rate", "Interest a year, %", "10"),
            ("years", "Years", "4"),
            ("revenue", "Income a year, $", "160000"),
            ("running", "Running cost a year, $", "50000"),
        ),
        "",
        machine_loan,
    ),
    "launch": (
        "Mission cost",
        "The launch price at which a mission starts to pay.",
        (
            ("mass", "Mass, kg", "500"),
            ("per_kg", "Launch price today, $ per kg", "3000"),
            ("other", "Other cost per mission, $", "400000"),
            ("revenue", "Income per mission, $", "900000"),
        ),
        "",
        launch,
    ),
}


def run(tool: str, fields: dict, text: str = "") -> str:
    if tool not in TOOLS:
        raise ValueError("no such worksheet")
    try:
        return TOOLS[tool][4](fields if isinstance(fields, dict) else {}, str(text or ""))
    except ArithmeticError:  # a date or rate too extreme to work with
        raise ValueError("those numbers are too extreme to work out") from None
