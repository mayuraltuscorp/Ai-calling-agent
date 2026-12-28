"""Checks that must not depend on a language model.

stop_request()  "don't call me again" ends the call at once, whatever the model thinks.
unsupported()   catches prices, promises and discounts that are not in facts.yaml.

The Hindi patterns still need a review by a native speaker.
"""
import re
import unicodedata
from datetime import date, timedelta

# ---- requests to stop calling --------------------------------------------------------

_CALL = r"(?:call|calling|phone|phoning|ring|ringing|contact|contacting|message|messaging)"
_BOTHER = r"(?:bother|bothering|disturb|disturbing|harass|harassing|spam|spamming)"
_NOT = r"(?:do not|don'?t|dont|never|stop|quit)"
_GAP = r"(?:(?:you|ever|please|want|to|keep|again|dare|even|try|start) ){0,4}"
_KAR = r"(?:kar|kijiye|kijiyega|karna|karo|karein|kariye|kariyega)"

_STOP = re.compile(
    rf"\b{_NOT} {_GAP}(?:{_CALL}|{_BOTHER})\b"
    r"|\bstop (?:these|the|all|your) calls"
    r"|\bno (?:more )?(?:phone )?calls\b"
    r"|\b(?:do not|don'?t|dont) (?:want|need|like) (?:\w+ ){0,3}calls\b"
    r"|\b(?:remove|delete|lose|erase|drop) (?:my |this )?(?:phone )?number"
    r"|\b(?:remove|take|delete|drop) (?:me|my \w+|this number) (?:from|off|out of) (?:your|the|this) "
    r"(?:\w+ )?(?:list|database|records|system|crm)"
    r"|unsubscribe|\bopt(?:ing)? ?out\b|\bdnd\b"
    rf"|\b(?:call|phone) (?:mat|nahi|nahin|na) {_KAR}"
    rf"|\b(?:mat|nahi|nahin) (?:call|phone) {_KAR}"
    r"|\b(?:call|phone)s? (?:karna |aana )?band (?:kar|kijiye|karo)"
    r"|\b(?:pareshan|disturb) (?:mat|na)\b|\bmat (?:pareshan|disturb)"
    r"|\bnumber (?:\S+ ){0,3}(?:hata|delete|remove|nikal)", re.I)
# "Should I stop calling my customers?" is about their business, not about us.
_ABOUT_OTHERS = re.compile(
    r"\b(?:call|calling|phone|phoning|contact|contacting|calls from|message|messaging)\s+(?:\w+\s+){0,2}"
    r"(?:customers?|clients?|leads?|vendors?|suppliers?|staff|employees)\b"
    r"|(?<!your )\b(?:staff|team|customers?|clients?|vendors?|suppliers?|employees|managers?|son|partner|they|he|she) "
    r"(?:\w+ )?(?:never|don'?t|do not) (?:call|phone|contact|message)\b", re.I)
# "Don't call now, call tomorrow" is a callback.
_NOW = re.compile(r"\b(now|today|abhi|aaj)\b", re.I)
_LATER = re.compile(r"call (me )?(back|later|tomorrow|next|after|on)|(later|tomorrow|next week) call"
                    r"|(baad|kal|parso|agle)\b.{0,20}\b(call|phone|baat)|(call|phone).{0,10}\b(kal|baad|parso)\b", re.I)
_FOREVER = re.compile(r"\b(again|ever|never|dobara|phir|kabhi)\b|remove|unsubscribe", re.I)
_WRONG = re.compile(r"\bwrong number|\bgalat number", re.I)

# Speech to text mixes scripts ("मुझे दोबारा call मत करना"), so these words are read in Roman letters.
_ROMAN = {word: roman for roman, words in {
    "call": "कॉल काल", "phone": "फोन", "message": "मैसेज", "number": "नंबर नम्बर", "mat": "मत", "nahi": "नहीं नही",
    "na": "ना न", "karna": "करना", "karo": "करो", "kar": "कर", "karein": "करें", "kijiye": "कीजिए कीजिये",
    "kijiyega": "कीजिएगा कीजियेगा", "band": "बंद", "aana": "आना", "hata": "हटा हटाओ हटाइए हटाएं", "delete": "डिलीट",
    "remove": "रिमूव", "nikal": "निकाल निकालो", "dobara": "दोबारा दुबारा", "phir": "फिर", "kabhi": "कभी",
    "abhi": "अभी", "aaj": "आज", "kal": "कल", "parso": "परसों", "baad": "बाद", "baat": "बात", "agle": "अगले",
    "pareshan": "परेशान", "disturb": "डिस्टर्ब", "wrong": "रॉन्ग", "galat": "गलत",
}.items() for word in words.split()}


def normalise(text: str) -> str:
    text = re.sub("[\u2018\u2019\u02bc\u0060\u00b4]", "'", text)
    text = unicodedata.normalize("NFC", text).replace("\u093c", "")  # no dots below Hindi letters
    text = re.sub(r"[\s,.!?;:\u0964]+", " ", text).strip()
    return " ".join(_ROMAN.get(word, word) for word in text.split())


SHORT_YES = set("yes yeah yep ya ok okay hmm hm haan han ji right sure achha accha theek thik hai "
                "हाँ हां जी ओके अच्छा ठीक है हम्म येस".split())
_TIME = re.compile(
    r"\b(at|around|after|by|before) \d|\d ?(am|pm|a m|p m)\b|\b(tomorrow|day after|morning|afternoon|evening|noon|(mon|tues|wednes|thurs|fri|satur|sun)day|next week|weekend"
    r"|in (\w+ ){1,2}(hours?|minutes?)|o'?clock|baje|kal|parso|subah|dopahar|shaam|hafte|(som|mangal|budh|guru|shukra|shani|ravi)vaa?r)\b"
    r"|बजे|सुबह|दोपहर|शाम|हफ्ते|(घंटे|मिनट) (बाद|में)|(सोम|मंगल|बुध|गुरु|शुक्र|शनि|रवि)वार", re.I)


def only_yes(text: str) -> bool:
    words = re.sub(r"[^\w\s\u0900-\u0963]", " ", text.lower()).split()
    return bool(words) and set(words) <= SHORT_YES


_FINISHED = re.compile(r"\b(bye|that'?s all|that is all|nothing( else)?|no|nope|nahi|bas|alvida)\b|बस|नमस्ते|बाय", re.I)


def is_finished(text: str) -> bool:
    """A short "no, that is all". Only meaningful after "Anything else?"."""
    return len(text.split()) <= 7 and "?" not in text and bool(_FINISHED.search(normalise(text)))


_DAYS = [re.compile(p, re.I) for p in (
    r"\bmonday|\bsomvaa?r|सोमवार", r"\btuesday|\bmangalvaa?r|मंगलवार", r"\bwednesday|\bbudhvaa?r|बुधवार",
    r"\bthursday|\bguruvaa?r|गुरुवार", r"\bfriday|\bshukravaa?r|शुक्रवार", r"\bsaturday|\bshanivaa?r|शनिवार",
    r"\bsunday|\b(ravi|it)vaa?r|रविवार")]


def right_day(text: str, day: date, today: date) -> bool:
    """Does the day the model understood match the words? "Day after at 4" must not become next month."""
    clean = normalise(text)
    named = {today + timedelta(days=(i - today.weekday()) % 7 or 7) for i, p in enumerate(_DAYS) if p.search(clean)}
    if re.search(r"\bday after\b|\bparso\b", clean, re.I):
        named.add(today + timedelta(days=2))
    if re.search(r"(?<!after )\btomorrow\b|\bkal\b", clean, re.I):
        named.add(today + timedelta(days=1))
    if named:
        return day in named
    return day <= today + timedelta(days=14)


def names_a_time(text: str, asked_when: bool = False) -> bool:
    """A follow-up is saved only if the caller really named a day or time. "4" counts if we just asked when."""
    clean = normalise(text)
    return bool(_TIME.search(clean) or asked_when and _numbers(clean, every_word=True))


def stop_request(raw: str) -> str | None:
    """"opt_out", "wrong_number" or None. When in doubt it stops: a wrong call cannot be undone."""
    text = normalise(raw)
    if _WRONG.search(text):
        return "wrong_number"
    if not _STOP.search(_ABOUT_OTHERS.sub(" ", text)):
        return None
    if _NOW.search(text) and _LATER.search(_STOP.sub(" ", text)) and not _FOREVER.search(text):
        return None
    return "opt_out"


# ---- claims that are not in the facts ------------------------------------------------

_WORDS = {word: str(value) for value, words in {
    1: "one ek एक", 2: "two do दो", 3: "three teen तीन", 4: "four chaar char चार", 5: "five paanch panch पांच",
    6: "six chhe chhah छह छः", 7: "seven saat सात", 8: "eight aath आठ", 9: "nine nau नौ", 10: "ten das दस",
    11: "eleven gyarah ग्यारह", 12: "twelve barah बारह", 15: "fifteen pandrah पंद्रह", 20: "twenty bees बीस",
    25: "twentyfive pachchees पच्चीस", 27: "twentyseven sattaais सत्ताईस", 45: "fortyfive पैंतालीस",
    50: "fifty pachaas पचास", 51: "fiftyone ikyaavan इक्यावन", 97: "ninetyseven sattaanave सत्तानवे", 100: "hundred sau सौ",
}.items() for word in words.split()}
_UNITS = {word: unit for unit, words in {
    "lakh": "lakh lakhs lac lacs लाख", "crore": "crore crores cr करोड", "thousand": "thousand hazaar hazar हजार",
    "percent": "percent % प्रतिशत परसेंट फीसदी", "rupees": "rupees rupee rs रुपये रुपए रुपया",
    "month": "month months mahine mahina महीने महीना महीनों", "week": "week weeks hafte hafta हफ्ते हफ्ता हफ्तों",
    "hour": "hour hours ghante ghanta घंटे घंटा घंटों", "minute": "minute minutes मिनट",
}.items() for word in words.split()}
_PROMISES = {
    "discount": r"discount|concession|special offer|डिस्काउंट|छूट",
    "guarantee": r"guarant\w*|गारंटी|गारन्टी|assur\w+|pakka|पक्का",
    "refund": r"refund\w*|money back|रिफंड|paisa wapas|पैसा वापस|पैसे वापस",
    "free": r"\bfree\b|फ्री|मुफ्त|no extra cost",
    "results": r"\bdoubl\w+|\btripl\w+|दोगुन\w*|दुगन\w*|तिगुन\w*",
}


# "I cannot offer a discount or promise that sales will double" is honest, so it may be said.
_REFUSAL = re.compile(r"\b(?:cannot|can't|can not|do not|don't) (?:offer|give|promise|guarantee|accept|say)\b[^.,?!;\u0964]*"
                      r"|(?:discount|guarantee|डिस्काउंट|छूट|गारंटी)\s+(?:\S+\s+){0,2}नहीं", re.I)
_SIZE = {"crore": 10_000_000, "lakh": 100_000, "thousand": 1000}


def _numbers(text: str, every_word: bool = False) -> set[tuple[str, str]]:
    """"2 lakh 97 thousand" is {("297000", "")} and "6 months" is {("6", "month")}."""
    text = unicodedata.normalize("NFC", text).replace("\u093c", "").replace("\u0901", "\u0902").lower().translate(
        {0x0966 + digit: str(digit) for digit in range(10)})  # Hindi digits
    text = re.sub(r"(\d),(?=\d)", r"\1", text)
    words = re.findall(r"\d+(?:\.\d+)?|%|[^\W\d_]+(?:[\u0900-\u0963]+[^\W\d_]*)*", text)
    found, amount, last_size = set(), 0.0, 0
    for i, word in enumerate([*words, ""]):
        unit = _UNITS.get(words[i + 1], "") if i + 1 < len(words) else ""
        number = word if word[:1].isdigit() else _WORDS.get(word) if unit or every_word else None
        if number is None and _UNITS.get(word) in _SIZE:
            continue
        size = _SIZE.get(unit, 0) if number else 0
        if amount and not (size and size < last_size):  # the amount before this word is complete
            found.add((f"{amount:.0f}", ""))
            amount = 0.0
        if size:
            amount, last_size = amount + float(number) * size, size
        elif number:
            found.add((f"{float(number):g}" if len(number) < 6 else number, "" if unit == "rupees" else unit))
    return found


def unsupported(line: str, facts: str, caller: str) -> str | None:
    """Why this line may not be spoken, or None. Numbers may come from the facts or from the caller,
    but amounts of money only from the facts: "do it for 2 lakh?" must not become our price."""
    said = {(number, unit) for number, unit in _numbers(caller, every_word=True) if float(number) < 1000}
    known = _numbers(facts) | said
    bare = {number for number, _ in known}
    for number, unit in _numbers(line):
        if (number, unit) not in known and (unit or number not in bare):
            return f"number {number} {unit}".strip()
    if re.search(r"wrong information|गलत जानकारी", line, re.I):
        return None  # says that it does not know
    clean = _REFUSAL.sub(" ", unicodedata.normalize("NFC", line).replace("\u093c", ""))
    for name, pattern in _PROMISES.items():
        if re.search(pattern, clean, re.I) and not re.search(pattern, facts, re.I):
            return name
    return None
