"""Plain-English questions about a statement -> exact filters, without an LLM.

The rule that keeps this honest: every word in the question must be understood. Whatever is left after
removing amounts, dates, direction and filler must match narration text in this statement. If it does
not, `parse` says so and the caller falls back to Claude or text search instead of guessing.
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from rapidfuzz import fuzz, process as rf

from . import query
from .query import Filters
from .statement import MONTHS

_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_CUR = r"(?:₹|\$|€|£|rs\.?|inr|usd|rupees?)?\s*"
_NUM = _CUR + r"(\d[\d,]*(?:\.\d+)?)\s*(k|thousand|l|lakhs?|lacs?|cr|crores?|m|million)?(?![\w-])(?:\s*(?:rupees|rs|inr|/-))?"
_MULT = {"k": 1e3, "t": 1e3, "l": 1e5, "c": 1e7, "m": 1e6}
_DAY = r"(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)?"

STOP = set("""a an the of in on at for by with and or is are was were be been do does did have has had i me my mine we our you your it its this that these
those there any all every each please can could would show list find get fetch give display tell see view extract search what which when where how much many
transaction transactions txn txns entry entries statement record records account bank from to into money amount amounts total sum value worth between during
within made make person name named called particular only just also details detail so far up us value paid pay ever about than transfers transfer payments payment
got get happened occur occurred dated date happen um uh okay ok hey""".split())


@dataclass
class Parsed:
    filters: Filters
    intent: str = "list"            # list | sum | count | average | top | people | balance | opening | closing | net
    limit: int | None = None
    understood: bool = False
    unknown: str = ""
    suggestions: list[str] = field(default_factory=list)
    on: str | None = None
    yes_if: str | None = None      # for "net": which side being larger makes the answer yes


def _amount(n: str, unit: str | None) -> int:
    return min(round(float(n.replace(",", "")) * (_MULT[unit[0].lower()] if unit else 1) * 100), 10**15)


class _Text:
    """Consumes what it recognises, so what remains is what was not understood."""

    def __init__(self, s): self.s = s
    def take(self, pat):
        m = re.search(pat, self.s, re.I)
        if m:
            self.s = self.s[:m.start()] + " \x00 " + self.s[m.end():]
        return m


def _month_span(y, m): return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


def _dates(t: _Text, lo: date, hi: date) -> tuple[date | None, date | None]:
    def year_for(m, d=1):
        for y in range(hi.year, lo.year - 1, -1):
            a, b = _month_span(y, m)
            if a <= hi and b >= lo:
                return y
        return hi.year

    def mon(s): return MONTHS[s[:3].lower()]
    ONE = [
        (r"(\d{4})-(\d{1,2})-(\d{1,2})", lambda g: (date(int(g[0]), int(g[1]), int(g[2])),) * 2),
        (r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2})", lambda g: (date(int(g[2]) + (2000 if len(g[2]) == 2 else 0), int(g[1]), int(g[0])),) * 2),
        (rf"{_DAY}\s+(?:of\s+)?{_MON}(?:,?\s+(\d{{4}}))?", lambda g: (date(int(g[2]) if g[2] else year_for(mon(g[1])), mon(g[1]), int(g[0])),) * 2),
        (rf"{_MON}\s+(\d{{1,2}})(?:st|nd|rd|th)?(?!\d)(?:,?\s+(\d{{4}}))?", lambda g: (date(int(g[2]) if g[2] else year_for(mon(g[0])), mon(g[0]), int(g[1])),) * 2),
        (rf"{_MON}[\s,]+(\d{{4}})", lambda g: _month_span(int(g[1]), mon(g[0]))),
        (rf"{_MON}", lambda g: _month_span(year_for(mon(g[0])), mon(g[0]))),
        (r"(20\d{2})", lambda g: (date(int(g[0]), 1, 1), date(int(g[0]), 12, 31))),
    ]

    def one(s):
        for pat, f in ONE:
            if m := re.fullmatch(pat, s.strip(), re.I):
                return f(m.groups())
        return None

    # "5 to 10 March" and "March 5 to 10": the month is said once but belongs to both days
    link = r"\s*(?:to|and|till|until|through|-|–)\s*"
    for pat, d1, d2, mo, yr in ((rf"\b(?:from\s+|between\s+|on\s+)?{_DAY}{link}{_DAY}\s+(?:of\s+)?{_MON}(?:,?\s+(\d{{4}}))?(?!\w)", 1, 2, 3, 4),
                                (rf"\b(?:from\s+|between\s+|on\s+)?{_MON}\s+{_DAY}{link}{_DAY}(?!\s*{_MON})(?:,?\s+(\d{{4}}))?(?![\w/.-])", 2, 3, 1, 5)):
        if m := t.take(pat):
            y = int(m[yr]) if m[yr] else year_for(mon(m[mo]))
            return date(y, mon(m[mo]), int(m[d1])), date(y, mon(m[mo]), int(m[d2]))

    any_date = "(?:" + "|".join(re.sub(r"\((?!\?)", "(?:", p) for p, _ in ONE) + ")"
    if m := t.take(rf"\b(?:from|between)\s+({any_date})\s+(?:to|and|till|until|through|-)\s+({any_date})(?!\w)"):
        a, b = one(m[1]), one(m[2])
        return a[0], b[1]
    if m := t.take(rf"\b(?:since|after|from|starting)\s+({any_date})(?:\s+onwards?)?(?!\w)"):
        a = one(m[1])
        if m[0].lower().startswith("from") and "onward" not in m[0].lower() and a[0] != a[1]:
            return a  # "from March" means in March
        return (a[1] + timedelta(1) if m[0].lower().startswith("after") else a[0]), None
    if m := t.take(rf"\b(before|until|till|up\s*to|by)\s+({any_date})(?!\w)"):
        a = one(m[2])
        return None, a[0] - timedelta(1) if m[1].lower() == "before" else a[1]
    end = min(hi, date.today()) if lo <= date.today() else hi
    if m := t.take(r"\b(?:in\s+)?(?:the\s+)?(?:last|past|previous)\s+(\d+)\s+(day|week|month)s?\b"):
        return end - timedelta(int(m[1]) * {"day": 1, "week": 7, "month": 30}[m[2].lower()] - 1), end
    if t.take(r"\b(?:in\s+)?(?:the\s+)?last\s+month\b"):
        ref = end if hi < date.today() else end.replace(day=1) - timedelta(1)
        return _month_span(ref.year, ref.month)
    if t.take(r"\bthis\s+month\b"):
        return _month_span(end.year, end.month)
    # bare "may" is usually a verb; require a preposition or a neighbour that makes it a date
    if m := t.take(rf"\b(?:in|on|during|for|of|dated)\s+(?:the\s+month\s+of\s+)?({any_date})(?!\w)") or t.take(rf"(?<![\w/.,-])({any_date.replace('|may|', '|')})(?![\w/-])"):
        return one(m[1])
    return None, None


_OUT, _IN = r"(?:spend(?:ing)?|spent|pay(?:ing)?\s+out|paid\s+out)", r"(?:earn(?:ed|ing)?|make|making|made|get|got|receiv(?:e|ed|ing)|sav(?:e|ed|ing))"
_THAN = r"\s+more\s+(?:money\s+)?than\s+(?:what\s+)?(?:i\s+)?(?:am\s+)?"
_NET = (rf"\b(?P<out>{_OUT}{_THAN}{_IN}|overspen(?:t|d|ding)|in\s+the\s+red)\b|\b(?P<in>{_IN}{_THAN}{_OUT}|(?:am|did|do|have)\s+i\s+(?:sav(?:e|ed|ing)(?:\s+(?:any\s+)?money)?))\b"
        r"|\b(?:how\s+much\s+(?:did|have)\s+i\s+saved?|net\s+(?:change|flow|savings?|cash\s*flow|amount)|(?:income|earnings|money\s+in|credits)\s+(?:vs\.?|versus|against|compared\s+(?:to|with))\s+(?:my\s+)?(?:spending|expenses|expenditure|money\s+out|debits))\b")


def parse(question: str, doc_id: str, stmt: dict) -> Parsed:
    q = re.sub(r"[?!\"“”‘’]|'s\b|\.(?=\s*$)", " ", question.strip())
    t = _Text(re.sub(r"\s+", " ", q))
    f = Filters()
    p = Parsed(f)
    lo = date.fromisoformat(stmt["first_day"]) if stmt.get("first_day") else date.today()
    hi = date.fromisoformat(stmt["last_day"]) if stmt.get("last_day") else date.today()
    seen = False

    # dates first: they contain digits that would otherwise look like amounts
    try:
        a, b = _dates(t, lo, hi)
    except ValueError:
        return p
    if a or b:
        f.date_from, f.date_to = a and a.isoformat(), b and b.isoformat()
        seen = True

    if m := t.take(_NET):  # income against spending; anything else in the question makes it one for the language model
        p.intent, p.yes_if = "net", "out" if m["out"] else "in" if m["in"] else None
        p.understood = not [w for w in re.findall(r"[\w@.\-]+", t.s) if w.lower().strip(".-") not in STOP | {"am", "money"}]
        return p

    # amounts
    if m := t.take(rf"\bbetween\s+{_NUM}\s+(?:and|to|-)\s+{_NUM}"):
        f.min, f.max = _amount(m[1], m[2] or m[4]), _amount(m[3], m[4])
    if m := t.take(rf"(?:\b(?:over|above|more\s+than|greater\s+than|bigger\s+than|larger\s+than|exceeding|exceeds?)|(?<![<>=])>(?!=))\s*{_NUM}"):
        f.min = _amount(m[1], m[2]) + 1
    if m := t.take(rf"(?:\b(?:at\s+least|minimum(?:\s+of)?|min)|>=)\s*{_NUM}"):
        f.min = _amount(m[1], m[2])
    if m := t.take(rf"(?:\b(?:under|below|less\s+than|smaller\s+than)|(?<![<>=])<(?!=))\s*{_NUM}"):
        f.max = _amount(m[1], m[2]) - 1
    if m := t.take(rf"(?:\b(?:at\s+most|up\s*to|maximum(?:\s+of)?|max)|<=)\s*{_NUM}"):
        f.max = _amount(m[1], m[2])
    if f.min is None and f.max is None and (m := t.take(rf"\b(?:exactly|of|worth|for|equal\s+to)\s+{_NUM}")):
        f.min = f.max = _amount(m[1], m[2])
    seen = seen or f.min is not None or f.max is not None

    # intent
    if t.take(r"\bopening\s+balance\b"): p.intent, seen = "opening", True
    elif t.take(r"\b(closing|final|ending|current|last|latest)\s+balance\b"): p.intent, seen = "closing", True
    elif t.take(r"\bbalance\b"):
        p.intent, seen = ("balance" if f.date_to else "closing"), True
        p.on, f.date_from, f.date_to = f.date_to, None, None
    elif t.take(r"\b(who|whom)\b(?=.*\b(most|highest|biggest|largest|maximum)\b)|\b(top|biggest|main)\s+(people|senders?|receivers?|payees?|counterpart(?:y|ies)|merchants?)\b"):
        t.take(r"\b(the\s+)?(most|highest|biggest|largest|maximum)\b")
        p.intent, seen = "people", True
    elif m := t.take(r"\b(?:(top)|(largest|biggest|highest|maximum)|(smallest|lowest|minimum))(?:\s+(\d+))?\b") or t.take(r"\b(\d+)\s+(largest|biggest|highest|smallest|lowest)\b"):
        s, seen, p.intent = m[0].lower(), True, "top"
        p.limit = int(re.search(r"\d+", s)[0]) if re.search(r"\d", s) else (10 if "top" in s else 1)
        f.sort = "smallest" if re.search("small|low|minimum", s) else "largest"
    elif m := t.take(r"\b(?:the\s+)?(latest|newest|most\s+recent|last|first|oldest|earliest)(?:\s+(\d+))?(?=\s+\w)"):
        p.intent, p.limit, seen = "top", int(m[2] or 1), True
        f.sort = "oldest" if m[1].lower() in ("first", "oldest", "earliest") else "newest"
    elif t.take(r"\b(average|avg|mean)\b"): p.intent, seen = "average", True
    elif t.take(r"\b(how\s+many|count(\s+of)?|number\s+of)\b"): p.intent, seen = "count", True
    elif t.take(r"\b(how\s+much|total|sum(\s+of)?)\b"): p.intent, seen = "sum", True

    # direction. "X paid me" is money in; "paid X" is money out.
    s = t.s
    name = r"(?:(?!\b(?:i|we|me)\b)[^\x00])+?"
    PAY = r"(?:pay|pays|paid|send|sends|sent|give|gave|given|transfer|transferred|credit|credited|deposit|deposited)"
    if re.search(rf"\b{PAY}\s+(?:to\s+)?(?:me|us|my\s+account)\b", s, re.I):
        t.take(rf"\b{PAY}\s+(?:to\s+)?(?:me|us|my\s+account)\b"); f.direction = "in"
    elif re.search(rf"\b(?:i|we)\s+(?:have\s+)?{PAY}\b", s, re.I):
        t.take(rf"\b(?:i|we)\s+(?:have\s+)?{PAY}\b"); f.direction = "out"
    else:
        cin = r"\b(credits?|credited|received|receive|receipts?|incoming|inflows?|deposits?|deposited|money\s+in|paid\s+in|earned|income)\b"
        cout = r"\b(debits?|debited|spent|spend|spending|sent|withdrawals?|withdrawn|withdrew|outgoing|outflows?|money\s+out|paid\s+(?:out|to)|expenses?|expenditure|purchases?|(?:payments?|transferr?(?:ed|s)?|transactions?)[\s\x00]+to)\b"
        i, o = re.search(cin, s, re.I), re.search(cout, s, re.I)
        while t.take(cin) or t.take(cout):
            pass
        if i and not o: f.direction = "in"
        elif o and not i: f.direction = "out"
        elif not i and not o and re.search(r"\b(did\s+i|i)\b.*\b(pay|paid)\b|^\s*(?:\x00\s*)?paid\b|\bpaid\s+(?!by\b)\w", s, re.I): f.direction = "out"
        elif not i and not o and re.search(r"\bpaid\s+by\b", s, re.I): f.direction = "in"
        seen = seen or bool(i or o)
    seen = seen or f.direction is not None or bool(re.search(r"\b(transactions?|txns?|payments?|transfers?|entries)\b", s, re.I))

    # whatever is left should name someone or something in the narration
    names = []
    for part in re.split(r"\x00|,|&|\band\b|\bor\b|\bplus\b", t.s):
        words = [w for w in re.findall(r"[\w@.\-]+", part) if w.lower().strip(".-") not in STOP and re.search(r"\w", w)]
        if words:
            names.append(" ".join(words))
    if names:
        bad = [n for n in names if not query.summary(doc_id, Filters(who=[n]))["n"]]
        if bad:
            p.unknown = bad[0]
            parties = [r["party"] for r in query.people(doc_id, Filters())]
            if len(bad[0].split()) <= 3:
                p.suggestions = [m[0] for m in rf.extract(bad[0].upper(), parties, scorer=fuzz.WRatio, score_cutoff=78, limit=3)]
            f.who = [n for n in names if n not in bad]
            return p
        f.who = names
        seen = True
    p.understood = seen
    return p


# ------------------------------------------------------------ answers

def name(s: str) -> str:
    """A name as people write it: McDonald's keeps one capital after the apostrophe, unlike str.title()."""
    return " ".join(w.lower() if i and w in ("AND", "OF", "THE") else w[:1] + w[1:].lower() for i, w in enumerate(s.upper().split(" ")))


SYMBOL = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}


def money(v: int, cur: str) -> str:
    n, frac = divmod(abs(v), 100)
    if cur == "INR" and n > 999:
        head, tail = str(n)[:-3], str(n)[-3:]
        s = re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", head) + "," + tail
    else:
        s = f"{n:,}"
    return f"{'-' if v < 0 else ''}{SYMBOL.get(cur, cur + ' ' if cur else '')}{s}.{frac:02d}"


def nice_day(d: str) -> str:
    x = date.fromisoformat(d)
    return f"{x.day} {x:%b %Y}"


def _scope(f: Filters) -> str:
    s = ""
    if f.who:
        s += " matching " + " or ".join(f"“{w}”" for w in f.who)
    if f.date_from and f.date_to:
        s += f" on {nice_day(f.date_from)}" if f.date_from == f.date_to else f" from {nice_day(f.date_from)} to {nice_day(f.date_to)}"
    elif f.date_from:
        s += f" since {nice_day(f.date_from)}"
    elif f.date_to:
        s += f" up to {nice_day(f.date_to)}"
    return s


def _names(f: Filters) -> str:
    return " or ".join(w if any(c.isupper() for c in w) else name(w) for w in f.who)


def _when(f: Filters) -> str:
    return _scope(Filters(date_from=f.date_from, date_to=f.date_to))


def _size(f: Filters, cur: str) -> str:
    if f.min is not None and f.min == f.max:
        return f" of exactly {money(f.min, cur)}"
    lo = f" of {money(f.min, cur)} or more" if f.min is not None and f.min % 100 == 0 else f" over {money(f.min - 1, cur)}" if f.min is not None else ""
    hi = f" of {money(f.max, cur)} or less" if f.max is not None and f.max % 100 == 0 else f" under {money(f.max + 1, cur)}" if f.max is not None else ""
    return lo + (" and" if lo and hi else "") + hi


def say(p: Parsed, doc_id: str, stmt: dict, a: dict) -> str:
    """The same answer as a person would put it. Every figure comes from the query, in bold."""
    f, cur = p.filters, stmt.get("currency", "")
    b = lambda v: f"**{money(v, cur)}**"
    if p.intent in ("opening", "closing"):
        v = stmt.get(p.intent)
        return f"The {p.intent} balance is {b(v)}." if v is not None else f"This statement does not print its {p.intent} balance."
    if p.intent == "balance":
        return f"Your balance at the end of {nice_day(p.on)} was {b(a['row']['balance'])}." if a.get("row") else f"The statement has no balance on or before {nice_day(p.on)}."
    if p.intent == "net":
        t = query.summary(doc_id, f)
        i, o = t["sum_in"], t["sum_out"]
        yes = "" if not p.yes_if else "Yes. " if (o > i if p.yes_if == "out" else i > o) else "No. "
        gap = f"You spent {b(o - i)} more than came in" if o > i else f"{b(i - o)} more came in than went out" if i > o else "The same amount came in as went out"
        return f"{yes}{gap}{_when(f)}: {money(i, cur)} in and {money(o, cur)} out."
    if p.intent == "people":
        rows = query.people(doc_id, f)
        key = {"in": "sum_in", "out": "sum_out"}.get(f.direction)
        tot = lambda r: r[key] if key else r["sum_in"] + r["sum_out"]
        rows = sorted(rows, key=tot, reverse=True)[:5]
        if not rows:
            return "I could not find any names in these transactions."
        n = lambda r: f"{r['n']} payment{'' if r['n'] == 1 else 's'}"
        lead = {"in": "Most of your money came from", "out": "You paid the most to"}.get(f.direction, "You dealt the most with")
        t = f"{lead} **{name(rows[0]['party'])}**: {b(tot(rows[0]))} in {n(rows[0])}{_when(f)}."
        return t + (" Next come " + ", ".join(f"{name(r['party'])} ({money(tot(r), cur)})" for r in rows[1:]) + "." if rows[1:] else "")
    s = query.summary(doc_id, f)
    who, when, size = _names(f), _when(f), _size(f, cur)
    kind = {"in": "credit", "out": "debit"}.get(f.direction, "transaction")
    link = {"in": " from ", "out": " to "}.get(f.direction, " with ")
    if not s["n"]:
        return f"There are no {kind}s{size}{link + who if who else ''}{when}."
    n = lambda k: f"{k} payment{'' if k == 1 else 's'}"
    if p.intent == "average":
        return f"The average {kind}{link + who if who else ''}{when} is {b(round((s['sum_in'] + s['sum_out']) / s['n']))}, over {s['n']} of them."
    if p.intent == "top":
        rows = query.transactions(doc_id, f, p.limit)
        r = rows[0]
        word = {"largest": "largest", "smallest": "smallest", "newest": "most recent", "oldest": "first"}[f.sort]
        way = {1: " from ", 0: " to ", None: ", "}[r["credit"]]
        one = f"{b(r['amount'])}{way + name(r['party']) if r['party'] else ''}" + (f" on {nice_day(r['day'])}" if r["day"] else "")
        return f"The {word} {kind}{link + who if who else ''} was {one}." if len(rows) == 1 else f"Here are the {len(rows)} {word} {kind}s{link + who if who else ''}{when}. The top one is {one}."
    net = ""
    if s["n_in"] and s["n_out"]:
        d = s["sum_in"] - s["sum_out"]
        net = f" Overall you {'received' if d >= 0 else 'paid out'} {money(abs(d), cur)} more than you {'paid out' if d >= 0 else 'received'}."
        t = f"You received {b(s['sum_in'])} in {n(s['n_in'])} and paid out {b(s['sum_out'])} in {n(s['n_out'])}{size}{', all matching ' + who if who else ''}{when}."
    elif s["n_in"] or s["n_out"]:
        inn = bool(s["n_in"])
        t = f"You {'received' if inn else 'paid'} {b(s['sum_in'] + s['sum_out'])}{(' from ' if inn else ' to ') + who if who else ('' if inn else ' out')} in {n(s['n_in'] + s['n_out'])}{size}{when}."
        if s["n"] > 1:
            r = query.transactions(doc_id, Filters(**{**f.__dict__, "sort": "largest"}), 1)[0]
            t += f" The largest was {money(r['amount'], cur)}" + (f" on {nice_day(r['day'])}" if r["day"] else "") + (f", {name(r['party'])}" if not who and r["party"] else "") + "."
    else:
        t = f"I found {s['n']} transactions{when}, but the statement does not make clear whether they are credits or debits."
    if s["n_mismatched"]:
        t += f" Note that {s['n_mismatched']} of these rows {'does' if s['n_mismatched'] == 1 else 'do'} not agree with the printed running balance."
    return t + net


def answer(p: Parsed, doc_id: str, stmt: dict) -> dict:
    a = _figures(p, doc_id, stmt)
    return a | {"text": say(p, doc_id, stmt, a)}


def _figures(p: Parsed, doc_id: str, stmt: dict) -> dict:
    """-> {headline, detail, filters, limit?, row?}"""
    f, cur = p.filters, stmt.get("currency", "")
    m = lambda v: money(v, cur)
    out = {"filters": f.public(), "limit": p.limit}
    if p.intent in ("opening", "closing"):
        v = stmt.get(p.intent)
        return out | {"headline": m(v) if v is not None else "Not printed on this statement", "detail": f"{p.intent.capitalize()} balance"}
    if p.intent == "balance":
        r = query.balance_on(doc_id, p.on, stmt.get("newest_first", False))
        if not r:
            return out | {"headline": "No balance on record", "detail": f"Nothing on or before {nice_day(p.on)}"}
        return out | {"headline": m(r["balance"]), "detail": f"Balance at the end of {nice_day(p.on)}", "row": r}
    if p.intent == "net":
        t = query.summary(doc_id, f)
        return out | {"headline": m(t["sum_in"] - t["sum_out"]), "detail": "Money in less money out"}
    if p.intent == "people":
        rows = query.people(doc_id, f, 5)
        key = "sum_out" if f.direction == "out" else "sum_in" if f.direction == "in" else None
        if not rows:
            return out | {"headline": "No named people or businesses found", "detail": ""}
        tot = lambda r: r[key] if key else r["sum_in"] + r["sum_out"]
        rows.sort(key=tot, reverse=True)
        return out | {"headline": f"{name(rows[0]['party'])}: {m(tot(rows[0]))}",
                      "detail": "Then " + ", ".join(f"{name(r['party'])} {m(tot(r))}" for r in rows[1:]) if rows[1:] else "", "show": "people"}

    s = query.summary(doc_id, f)
    scope = _scope(f)
    n = s["n"]
    if not n:
        return out | {"headline": "No matching transactions", "detail": scope.strip().capitalize()}
    plural = lambda k, w: f"{k} {w}{'' if k == 1 else 's'}"
    if p.intent == "top":
        rows = query.transactions(doc_id, f, p.limit)
        if len(rows) == 1:
            r = rows[0]
            way = {1: "received", 0: "paid out", None: ""}[r["credit"]]
            return out | {"headline": f"{m(r['amount'])} {way}".strip(), "detail": f"{name(r['party']) or r['descr'][:60]}" + (f", {nice_day(r['day'])}" if r["day"] else ""), "row": r}
        return out | {"headline": f"{plural(len(rows), 'transaction')}, {m(sum(r['amount'] for r in rows))} in all", "detail": f"{f.sort.capitalize()} first{scope}"}
    both = s["n_in"] and s["n_out"]
    if p.intent == "average":
        return out | {"headline": m(round((s["sum_in"] + s["sum_out"]) / n)), "detail": f"Average of {plural(n, 'transaction')}{scope}"}
    if p.intent == "count":
        head = plural(n, "transaction") if both else plural(n, "credit" if s["n_in"] else "debit" if s["n_out"] else "transaction")
        det = f"{m(s['sum_in'])} in and {m(s['sum_out'])} out" if both else m(s["sum_in"] + s["sum_out"]) + " in all"
        return out | {"headline": head, "detail": det + scope}
    if both:
        return out | {"headline": f"{m(s['sum_in'])} in, {m(s['sum_out'])} out", "detail": f"{plural(s['n_in'], 'credit')} and {plural(s['n_out'], 'debit')}{scope}"}
    if s["n_in"] or s["n_out"]:
        way, k = ("received", "credit") if s["n_in"] else ("paid out", "debit")
        return out | {"headline": f"{m(s['sum_in'] + s['sum_out'])} {way}", "detail": f"{plural(s['n_in'] + s['n_out'], k)}{scope}"}
    return out | {"headline": plural(n, "transaction"), "detail": scope.strip().capitalize()}
