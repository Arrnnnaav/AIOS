"""Pre-egress DLP: scrub sensitive entities out of text before it leaves the
device -- a shared export, or a prompt bound for a cloud/BYOK model -- and keep
a reversible placeholder map *locally* so a model's reply can be rehydrated.

This is Orbyn's answer to the enterprise "LLM gateway" pattern (redact before
transmission, restore on the response): the method is grounded in a teardown of
Microsoft Purview Endpoint DLP (endpointdlp.dll / MipDlp.dll, REA 2026-10-19 --
regex content classification behind Allow/Block blanket policy) and Microsoft
Presidio's recognizer set. D186.

Rule 6: a raw value is NEVER logged or returned in the audit. The map that can
restore values stays with the caller and is never part of what leaves. `audit`
reports category counts only, so telemetry/logs carry no PII.

ponytail: regex recognizers with a Luhn gate on card numbers -- a deliberate,
known ceiling (no ML/NER, no checksum on SSN/IBAN). Covers email, card, SSN,
provider/bearer keys, PEM private-key blocks, JWTs, IBAN, IP, phone. Free-text
passwords ("the password is swordfish") stay out of reach of regex and are the
known residual gap. It favours over-redaction (a false positive only replaces a
non-secret with a placeholder; a false negative leaks). Upgrade path: add
Presidio/GLiNER as a second pass if recall ever matters more than staying local
and dependency-free.
"""

from __future__ import annotations

import re

# (category, pattern). ORDER MATTERS: most specific first so a card is not
# eaten by the loose phone pattern, etc. Each match becomes a stable
# placeholder [CATEGORY_n] (n per distinct original value within one scrub).
#: Names that say a value is a secret. "pin" and "pass" only as their own
#: word part (DB_PIN, pass=), never inside one ("spinning", "compass").
_SECRET_NAME = (
    r"(?:password|passwd|passphrase|passcode|pwd|secret|token|credentials?|"
    r"api[_-]?key|access[_-]?key|private[_-]?key|(?<![A-Za-z])(?:pin|pass)(?![A-Za-z]))"
)

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    # PEM FIRST so the whole key block goes before EMAIL eats an address inside
    # it. `.*?` is lazy and bounded by the END anchor -> linear, no ReDoS.
    (
        "PEM",
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
            re.DOTALL,
        ),
    ),
    ("JWT", re.compile(r"(?<![A-Za-z0-9])eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b")),
    # postgres://name:password@host: the password only, up to the last "@", so
    # one with "/" or "@" goes whole. Before EMAIL, which would take the "@" and
    # the password's end as an address (review of D219). Never past a quote.
    ("KEY", re.compile(r"""://[^\s/@:"']{0,100}:(?!\[[A-Z]+_\d+\]@)(?P<key>[^\s"\\<>]{1,500})(?=@)""")),
    # Starts only where a run of address characters starts (scrub repeats
    # the pass for addresses that follow one another): a start inside a run
    # without "@" retried to its end, so "a-" * 50k took 24 s (review 25 Nov).
    ("EMAIL", re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+\.[\w.-]+\b")),
    # address:password, as credential lists and URLs write it. After EMAIL, so
    # the address may already be a placeholder; a port or git@host:path is none.
    (
        "KEY",
        re.compile(
            r"(?:\[EMAIL_\d+\]|\[email\]|(?<![\w.+-])(?!git@)[\w.+-]+@[\w-]+\.[\w.-]+):"
            r"(?!\d{1,5}(?!\w))(?!\[[A-Z]+_\d+\])(?P<key>[^\s\"'\\,;]{3,200})"
        ),
    ),
    # Each provider's own token shape: the prefix then a separator (or, for
    # AWS, upper-case and digits). A bare "gho"/"sk" start is a word, not a
    # key: "ghostcursor-investor-deck-content" was hidden as a key in 9 of 239
    # recorded control names (docs/evidence/scrub-on-screen-names-2026-11-15.md).
    # Also Groq gsk_, NVIDIA nvapi-, Tavily tvly-, Hugging Face hf_, Google
    # AIza and AWS temporary ASIA keys (review 15 Nov).
    (
        "KEY",
        re.compile(
            r"(?<![A-Za-z0-9])(?:(?:sk|pk|rk)[-_]|gh[pousr]_|github_pat_|xox[baprs]-|gsk_|nvapi-|tvly-|hf_|glpat-|npm_|xai-|pplx-|r8_)[-_A-Za-z0-9]{16,}(?<![-_])"
            # A Google key may end in "-", after which \b never holds; the
            # fixed length has no shorter match to fall back to (review 15 Nov).
            r"|(?<![A-Za-z0-9])A(?:KI|SI)A[0-9A-Z]{16}(?![A-Za-z0-9])|(?<![A-Za-z0-9])AIza[-_A-Za-z0-9]{35}(?![-_A-Za-z0-9])"
        ),
    ),
    # explicit bearer/authorization credential (case-insensitive prefix)
    # An AWS secret access key has no prefix of its own: hidden where it is
    # named (aws_secret_access_key = ..., SecretAccessKey: ...).
    (
        "KEY",
        re.compile(
            r"(?i)(?:(?<=secret_access_key)|(?<=secretaccesskey))(?:[\s\"':=]|\\[\"nrt])+(?P<key>[A-Za-z0-9/+=]{40})(?![A-Za-z0-9/+=])"
        ),
    ),
    ("KEY", re.compile(r"(?i)(?<![A-Za-z0-9])(?:bearer|authorization:?)\s+[A-Za-z0-9._~+/=-]{8,}")),
    # A value assigned to a name that says it is a secret, however short:
    # DB_PASSWORD=prod_admin_2024, "api_key": "abc123", token: xyz (live run
    # 16 Oct). Only the value goes; the name stays. Every quantifier is
    # bounded (no ReDoS) and a placeholder already there is left alone.
    # Quoted first, so a value with spaces goes whole (review 26 Nov). A try
    # starts only on a letter or digit after a non-one: from every position,
    # a run of 50,000 dashes took 0.6 s.
    (
        "KEY",
        re.compile(
            r"(?i)(?<![A-Za-z0-9])(?=[A-Za-z0-9])[A-Za-z0-9_.-]{0,40}?" + _SECRET_NAME
            + r"[A-Za-z0-9_.-]{0,40}(?:\\?[\"'])?[ \t]{0,3}[:=][ \t]{0,3}"
            r"(?P<quote>\\?[\"'])(?!\[[A-Z]+_\d+\])(?P<key>[^\"'\\\n]{1,200})(?=(?P=quote))"
        ),
    ),
    (
        "KEY",
        re.compile(
            r"(?i)(?<![A-Za-z0-9])(?=[A-Za-z0-9])[A-Za-z0-9_.-]{0,40}?" + _SECRET_NAME
            + r"[A-Za-z0-9_.-]{0,40}(?:\\?[\"'])?[ \t]{0,3}[:=][ \t]{0,3}(?:\\?[\"'])?"
            # The value may hold braces; only closing brackets at its very
            # end stay, so JSON keeps its "}" (review 26 Nov: excluding them
            # everywhere let "password={hunter2}" through in the clear).
            r"(?!\[[A-Z]+_\d+\])(?P<key>[^\s\"'\\,;]{3,200}?)(?=[}\]]{0,8}(?:[\s\"'\\,;]|$))"
        ),
    ),
    # In a sentence: "the password is swordfish" (a value no pattern of its
    # own would know). Words that describe the password rather than give it
    # are left alone.
    (
        "KEY",
        re.compile(
            r"(?i)(?<![A-Za-z0-9])(?:password|passcode|passphrase|pin)[ \t]{1,3}(?:is|was)[ \t]{1,3}[\"']?"
            r"(?!(?:incorrect|wrong|required|invalid|missing|empty|too|not|set|correct|"
            r"expired|changed|needed|a|an|the|now|still|being|case)\b)"
            r"(?P<key>[^\s\"',;]{3,200}?)(?=[.!?]?(?:[\s\"',;]|$))"
        ),
    ),
    ("IBAN", re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}[A-Z0-9]{11,30}(?![A-Za-z0-9])")),
    # as printed on statements: groups of four, e.g. GB82 WEST 1234 5698 7654 32
    (
        "IBAN",
        re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?: [A-Z0-9]{4,}){3,7}(?: [A-Z0-9]{1,3})?(?![A-Za-z0-9])"),
    ),
    ("SSN", re.compile(r"(?<![A-Za-z0-9])\d{3}-\d{2}-\d{4}(?![A-Za-z0-9])")),
    ("CARD", re.compile(r"(?<![A-Za-z0-9])(?:\d[ -]?){12,18}\d(?![A-Za-z0-9])")),  # Luhn-gated below
    ("IP", re.compile(r"(?<![A-Za-z0-9])(?:\d{1,3}\.){3}\d{1,3}(?![A-Za-z0-9])")),
    ("PHONE", re.compile(r"\+?\d[\d ()-]{7,}\d")),
]


#: Vowel signs and other marks that belong to a word but are no letter to
#: ``re``: without them a Hindi or Thai word falls to pieces.
MARKS = "\u0300-\u036f\u064b-\u065f\u0900-\u0963\u0970-\u0dff\u0e31-\u0e4e"

#: Chinese, Japanese and Thai put no space between words.
_UNSPACED = re.compile(r"[\u0e00-\u0e7f\u3040-\u30ff\u3400-\u9fff]{2,}")


def pairs(text: str) -> set[str]:
    """Every two characters next to each other in such a script, so part of a
    sentence can be found. Only for finding: two facts with other numbers or a
    "not" share nearly all of them (review of D209)."""

    return {run[i : i + 2] for run in _UNSPACED.findall(text) for i in range(len(run) - 1)}


#: Only dates as 2027-03-31 (and the hour after one): no phone number, and often
#: the point of the sentence. With any other digit or a "+" it may be a phone.
_DATES = re.compile(r"(?:(?:19|20)\d\d-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])[ ()-]*)+(?:(?<= )\d{1,2})?")
_BIRTH = re.compile(r"(?i)\b(?:born|birth\w*|dob|d\.o\.b)\b")


#: The patterns that need a secret-like word, and a cheap test for one: text
#: without any (most of it) skips them.
_NEEDS_NAME = frozenset(p for _, p in _PATTERNS if "password|passwd|passphrase" in p.pattern or "(?:password|passcode" in p.pattern)
_NAME_HINT = re.compile(r"(?i)pass|pwd|secret|token|credential|api[_-]?key|access[_-]?key|private[_-]?key|pin")

#: Credentials and identifiers that have no business at rest in a local store
#: (the Company Brain, knowledge.sqlite, scrubs these on write). Contact details -- email, phone, IP -- are
#: legitimate company facts and stay; they are scrubbed on egress instead.
SECRETS = frozenset({"PEM", "JWT", "KEY", "IBAN", "SSN", "CARD"})


#: An address anywhere, for the one that directly follows a replaced one.
_EMAIL_AT = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+\b")


def _each_email(text: str, replace) -> str:
    """Every address replaced, in linear time: a search starts only where a
    run of address characters starts, and an address that follows the last
    one directly (a+b@x.io joined by "+") is matched in place."""

    pattern = dict(_PATTERNS)["EMAIL"]
    out, last = [], 0
    while (found := pattern.search(text, last)) is not None:
        out += [text[last : found.start()], replace(found)]
        last = found.end()
        while (chained := _EMAIL_AT.match(text, last)) is not None:
            out.append(replace(chained))
            last = chained.end()
    return "".join(out) + text[last:]


def _card_in(run: str) -> str:
    """The card number inside a longer run of digit groups, or ""."""

    groups = list(re.finditer(r"\d+", run))
    for size in range(len(groups), 0, -1):
        for first in range(len(groups) - size + 1):
            part = run[groups[first].start() : groups[first + size - 1].end()]
            if 13 <= sum(c.isdigit() for c in part) <= 19 and _luhn_ok(part):
                return part
    return ""


def _luhn_ok(digits: str) -> bool:
    """Luhn checksum -- gates CARD so plain long digit runs (order numbers,
    IDs) are not blanket-redacted as payment cards."""

    ds = [int(c) for c in digits if c.isdigit()]
    if not 13 <= len(ds) <= 19:
        return False
    total, parity = 0, len(ds) % 2
    for i, d in enumerate(ds):
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


_PLACEHOLDER = re.compile(r"\[[A-Z]+_\d+\]")

MAX_TERMS, MAX_TERM_CHARS, MAX_TERM_WORDS = 200, 80, 8


def clean_terms(values, limit: int = MAX_TERMS) -> tuple[str, ...]:
    """Private words as they are kept: text of 2 to 80 characters, spaces
    collapsed, one of each whatever the capitals, at most 200. Anything
    else in ``values`` is dropped, not an error (a hand-edited file)."""

    out: dict[str, str] = {}
    for value in values if isinstance(values, (list, tuple)) else ():
        if not isinstance(value, str):
            continue
        term = " ".join(value.split())
        if (
            2 <= len(term) <= MAX_TERM_CHARS
            and term.count(" ") < MAX_TERM_WORDS  # many gaps: a slow pattern
            and not _PLACEHOLDER.search(term)
            # an edge backslash would match half of an escaped quote in JSON
            and chr(92) not in (term[0], term[-1])
        ):
            out.setdefault(term.casefold(), term)
    return tuple(out.values())[:limit]


def _word(word: str) -> str:
    """A pattern for one word of a private term, as typed or as it reads
    inside JSON text (a backslash or a quote is escaped there)."""

    import json

    plain, quoted = re.escape(word), re.escape(json.dumps(word, ensure_ascii=False)[1:-1])
    return plain if plain == quoted else f"(?:{quoted}|{plain})"


def scrub(
    text: str, categories=None, *, mapping=None, avoid: str = "", terms=(),
    json_text: bool = False,
) -> tuple[str, dict[str, str]]:
    """Return (scrubbed_text, map). Every detected entity is replaced by a
    stable ``[CATEGORY_n]`` placeholder; the map {placeholder: original} lets
    the caller rehydrate a reply later. The same original gets the same
    placeholder within one call. The map NEVER leaves with the text.
    ``categories`` limits the scrub to those categories (e.g. ``SECRETS``).

    ``mapping`` continues an earlier scrub's map, so several texts of one
    request share placeholders (the same original gets the same one, and
    two originals never share one). A placeholder that already occurs in
    ``avoid`` is never issued: it would be confused with text that was
    scrubbed elsewhere and whose original this map does not hold.

    ``terms`` are the person's (or the organisation's) private words --
    names of people, clients, projects -- which no pattern can know.
    Each whole-word occurrence, whatever its capitals, becomes a
    ``[NAME_n]`` placeholder."""

    mapping = {} if mapping is None else mapping
    seen = {original: placeholder for placeholder, original in mapping.items()}
    counts: dict[str, int] = {}
    taken = set(_PLACEHOLDER.findall(avoid))  # one pass, however many there are
    for placeholder in mapping:
        category, _, number = placeholder[1:-1].rpartition("_")
        counts[category] = max(counts.get(category, 0), int(number))

    def _sub(category: str, m) -> str:
        if not isinstance(m, str) and "key" in m.re.groupindex:
            # Only the named part is the secret; the label before it stays.
            return m.group(0)[: m.start("key") - m.start()] + _sub(category, m.group("key"))
        original = m if isinstance(m, str) else m.group(0)
        # "4111 1111 1111 1111 123": the CVC or date that runs on is hidden too.
        if category == "CARD" and not _card_in(original):
            return original  # not a real card: leave it
        if (
            category == "PHONE" and not isinstance(m, str) and _DATES.fullmatch(original)
            and not _BIRTH.search(m.string[max(0, m.start() - 24) : m.start()])
        ):  # fmt: skip
            return original
        if original in seen:
            return seen[original]
        counts[category] = counts.get(category, 0) + 1
        while f"[{category}_{counts[category]}]" in taken:
            counts[category] += 1
        placeholder = f"[{category}_{counts[category]}]"
        seen[original] = placeholder
        mapping[placeholder] = original
        return placeholder

    named = _NAME_HINT.search(text) is not None
    for category, pattern in _PATTERNS:
        if categories is not None and category not in categories:
            continue
        if pattern in _NEEDS_NAME and not named:
            continue  # no secret-like word anywhere: these cannot match
        if category == "EMAIL":
            text = _each_email(text, lambda m: _sub("EMAIL", m))
            continue
        text = pattern.sub(lambda m, c=category: _sub(c, m), text)
    terms = clean_terms(list(terms), 2 * MAX_TERMS)  # a person's and an organisation's
    if terms:
        # After the patterns, so a name inside an email address went with
        # the address; longest first, so "Acme Health" wins over "Acme".
        # The edge of a word is a non-letter: Acme_Plan.pptx and Acme2026
        # are hidden, Acmeville is not. The text may be JSON (a System-Two
        # message): a line break between two words reads backslash-n there,
        # and a word may follow one directly (review 14 Nov).
        words = re.compile(
            r"(?:(?<![^\W\d_])|(?<=\\[nrtfb]))(?:"
            + "|".join(
                # between words: spaces, a hyphen or underscore (a saved
                # workflow is named call-priya-nair; review 15 Nov), or a
                # JSON whitespace escape
                r"(?:[\s_-]|\\[nrtfb])+".join(_word(w) for w in t.split())
                for t in sorted(terms, key=len, reverse=True)
            )
            + r")(?![^\W\d_])",
            re.IGNORECASE,
        )
        def _name(m: re.Match[str]) -> str:
            found, at = m.group(0), m.start()
            slashes = 0
            while at - slashes > 0 and m.string[at - slashes - 1] == chr(92):
                slashes += 1
            # Only JSON text has escapes; in a plain Windows path the whole
            # folder name is the word (C:\\Users\\nina; review 15 Nov).
            if json_text and slashes % 2 and found[0] in "nrtfb" and len(found) > 1:
                # In JSON text this first letter is the end of a line-break
                # escape, not of the word: keep it or the JSON breaks, and
                # hide the rest (review 15 Nov).
                return found[0] + _sub("NAME", found[1:])
            return _sub("NAME", found)

        # Never inside a placeholder already in the text.
        pieces = re.split(r"(\[[A-Z]+_\d+\])", text)
        for i in range(0, len(pieces), 2):
            pieces[i] = words.sub(_name, pieces[i])
        text = "".join(pieces)
    return text, mapping


def rehydrate(text: str, mapping: dict[str, str]) -> str:
    """Inverse of ``scrub`` for a model's reply: put originals back where the
    model echoed a placeholder. Unknown placeholders are left untouched."""

    for placeholder, original in reversed(mapping.items()):  # an original may hold an earlier one
        text = text.replace(placeholder, original)
    return text


def scrub_tree(value, terms=(), mapping=None, avoid=""):
    """Scrub every string leaf of a JSON-like structure (str / dict / list /
    tuple), returning a scrubbed copy; non-strings pass through. For a one-way
    egress path (no rehydrate), e.g. the System-One/Jev state object -- the
    placeholder map is dropped. Keys are left alone (they are field names, not
    content). One map covers the whole tree: two different originals never
    read as the same placeholder. ``mapping`` shares it with other trees of
    the same request."""

    mapping = {} if mapping is None else mapping
    if isinstance(value, str):
        return scrub(value, terms=terms, mapping=mapping, avoid=avoid)[0]
    if isinstance(value, dict):
        return {k: scrub_tree(v, terms, mapping, avoid) for k, v in value.items()}
    if isinstance(value, tuple):
        return tuple(scrub_tree(v, terms, mapping, avoid) for v in value)
    if isinstance(value, list):
        return [scrub_tree(v, terms, mapping, avoid) for v in value]
    return value


def audit(mapping: dict[str, str]) -> dict[str, int]:
    """Category -> count of distinct values redacted. Safe to log/telemeter:
    it carries no raw value, only how many of each kind were held back."""

    out: dict[str, int] = {}
    for placeholder in mapping:
        category = placeholder[1:].rsplit("_", 1)[0]
        out[category] = out.get(category, 0) + 1
    return out


def _demo() -> None:
    sample = (
        "Email ada@acme.io or ada@acme.io again, call +1 (415) 555-0100, "
        "card 4111 1111 1111 1111, ssn 123-45-6789, key sk-ABCDEFGHIJKLMNOP1234, "
        "ip 10.0.0.5, order number 1234567890123 (not a card)."
    )
    scrubbed, m = scrub(sample)
    # nothing sensitive survives in the scrubbed text
    for raw in (
        "ada@acme.io",
        "4111",
        "123-45-6789",
        "sk-ABCDEFGHIJKLMNOP1234",
        "10.0.0.5",
    ):
        assert raw not in scrubbed, raw
    # the same email twice -> one placeholder (dedupe)
    assert scrubbed.count("[EMAIL_1]") == 2 and "[EMAIL_2]" not in scrubbed
    # the real card is redacted under a CARD tag
    assert m.get("[CARD_1]") == "4111 1111 1111 1111"
    # Luhn gate: a real card passes, a random long run is not a valid card
    assert _luhn_ok("4111111111111111") and not _luhn_ok("1234567890123")
    # a non-card long run is only ever over-redacted (e.g. PHONE), never a CARD
    assert not any(
        v.replace(" ", "") == "1234567890123" and p.startswith("[CARD")
        for p, v in m.items()
    )
    # round-trip restores exactly
    assert rehydrate(scrubbed, m) == sample
    # audit carries counts only, never a raw value
    a = audit(m)
    assert a["EMAIL"] == 1 and a["CARD"] == 1 and a["SSN"] == 1
    assert all(isinstance(v, int) for v in a.values())
    assert "ada@acme.io" not in str(a)
    print("ok", a)


if __name__ == "__main__":
    _demo()
