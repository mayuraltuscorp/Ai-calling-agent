"""Checks that must not depend on a language model.

stop_request()  "don't call me again" ends the call at once, whatever the model thinks.
unsupported()   catches prices, promises and discounts that are not in facts.yaml.
without_filler() removes "I see", "haan, samajh gayi" and the like from the start of a line.
spoken_email()  understands an email address said or spelled on the phone.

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
    clear = re.search(r"\b(bye|that'?s all|that is all|alvida)\b|बाय|बस इतना", normalise(text), re.I)
    return len(text.split()) <= (12 if clear else 7) and not is_question(text) and bool(_FINISHED.search(normalise(text)))


def is_thanks(text: str) -> bool:
    """"Okay, thank you": the usual end of a call once everything is agreed."""
    return len(text.split()) <= 7 and not is_question(text) and bool(re.search(r"\bthank|धन्यवाद|शुक्रिया|थैंक", text, re.I)) \
        and not re.search(r"\bbut\b|लेकिन|पर ", text, re.I)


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


_NO_NUMBER = re.compile(r"\b(hours?|minutes?|half|noon)\b|घंटे|घंटा|मिनट|दोपहर|\bdopahar\b|डेढ|ढाई", re.I)


def names_the_hour(text: str, hour: int) -> bool:
    """Was this hour really said? "Wednesday" alone must not become Wednesday at 10. "Quarter to five" is 4:45."""
    clean = re.sub(r"\b(15|fifteen) ?(min\w*|मिनट)", "", normalise(text))
    said = {float(number) for number, _ in _numbers(clean, every_word=True)}
    return bool(said & {hour, hour % 12 or 12, (hour + 1) % 12 or 12} or _NO_NUMBER.search(clean))


# ---- situations of a real call. Only clear words count; everything else is left to the model ----

_MACHINE = re.compile(
    r"leave (a|your) message|after the (beep|tone)|voice ?mail|mailbox|(person|number|subscriber|customer) you (are|have) (calling|trying|dialled|dialed)"
    r"|(currently|is) (switched off|not reachable|unavailable)|press (1|one|2|two)\b|जिस (व्यक्ति|नंबर|number|ग्राहक).{0,40}(call|कॉल|संपर्क|सम्पर्क)|बीप के बाद|पहुँच से बाहर|पहुंच से बाहर", re.I)
_BUSY = re.compile(
    r"\b(i'?m|i am|we are|we're) (just |still |currently |right now )?(driving(?! (?!right|now|at|so|and|but|please|sir|call|on|to|sorry))|in (a|the|another) (meeting|hospital|call)|on (a|another) (call|line)|with a (customer|client))\b"
    r"|\bbusy (right )?now\b|\bright now i'?m busy\b|\bcall (me )?(back )?later\b|\b(not a|bad) (good )?time\b|\bcan'?t talk (right )?now\b"
    r"|गाड़ी चला|गाडी चला|(meeting|मीटिंग) में (हूँ|हूं|हु|हैं)|अभी.{0,12}(busy|बिजी|व्यस्त)|(busy|बिजी|व्यस्त).{0,8}अभी|बाद में (call|कॉल|बात|phone|फोन)", re.I)
_BUSY_FIRST = re.compile(r"\b(i'?m|i am|bit|little|very|too|so) busy\b|(busy|बिजी|व्यस्त) (हूँ|हूं|हु)", re.I)  # only as the first answer
_GO_ON = re.compile(r"tell me|go ahead|go on|carry on|continue|quick|बताइए|बताइये|बताओ|बोलिए|बोलिये|बोलो|जल्दी", re.I)
_WAIT = re.compile(
    r"\b(one|1|just a|a) (minute|min|moment|second|sec)\b|\b(hold|hang) on\b|\bplease (hold|wait)\b|(एक|1|दो|2) (मिनट|minute|min|second|सेकंड|सेकेंड)|रुकिए|रुकिये|रुको|रुक जा|होल्ड", re.I)
_NOT_WAIT = re.compile(r"\b(only|have|got|give|take|takes|in|per|every|after|than)\b|सिर्फ|केवल|बस|दे |दूँगा|लगता|लगते|बाद|हर ", re.I)
_BACK = re.compile(r"\b(hello|back|sorry|yes|yeah|continue|go ahead|go on|tell me)\b|हेलो|हैलो|हाँ|हां|जी|बोलिए|बोलो|बताइए|बताओ", re.I)
_ANNOYED = re.compile(
    r"\bwhy (do|are|did) you (people |guys )?(keep |always |again )?(call|disturb|bother)|\bwast(e|ing) (of )?my time\b|\b(stop|don'?t) (disturb|bother|irritat|annoy)\w*"
    r"|\bfed up (of|with) (you|these|your|this) ?(call|people)?|बार बार (call|कॉल|फोन|phone) (क्यों|कर)|(time|टाइम|समय) (waste|वेस्ट|बर्बाद|खराब) (मत|कर रह|क्यों)|परेशान (मत|क्यों|कर रह)|दिमाग (मत|खराब मत)", re.I)


def is_machine(text: str) -> bool:
    return bool(_MACHINE.search(text))


def is_busy(text: str, first: bool) -> bool:
    """Cannot talk now. "I am busy with orders all day" is an answer about the business, unless it opens the call."""
    if len(text.split()) > 14 or _GO_ON.search(text):
        return False
    text = unicodedata.normalize("NFC", text)
    return bool(_BUSY.search(text) or first and len(text.split()) <= 8 and _BUSY_FIRST.search(text))


def goes_on(text: str) -> bool:
    return bool(_GO_ON.search(text))


def asks_to_wait(text: str) -> bool:
    return len(text.split()) <= 8 and "?" not in text and bool(_WAIT.search(text)) and not _NOT_WAIT.search(text)


def did_not_hear(text: str) -> bool:
    return bool(re.fullmatch(r"(sorry|pardon|come again)[ ,.?]*(sorry|pardon)?[ .?]*", text.strip(), re.I))


def is_back(text: str) -> bool:
    return len(text.replace("[unclear]", "").split()) <= 6 and bool(_BACK.search(text))


def is_annoyed(text: str) -> bool:
    return bool(_ANNOYED.search(text))


def not_here(text: str, name: str = "") -> bool:
    """Somebody else took the phone: "sir is not here", "he is out"."""
    who = r"(?:he|she|sir|ma'?am|madam|boss|the owner" + (f"|{re.escape(name)}" if name else "") + r")(?: sir| ji| जी)?"
    hindi = r"(?:sir|madam|boss|सर|मैडम|साहब|मालिक|पापा|भैया|वो" + (f"|{re.escape(name)}" if name else "") + r")(?: ji| जी)?"
    return len(text.split()) <= 14 and bool(
        re.search(rf"\b{who}(?: is|'s) (?:not (?:here|in|available|around|at)|out\b|away|in a meeting|travelling|busy)", text, re.I)
        or re.search(rf"{hindi} (?:अभी |घर पर |office में |ऑफिस में |यहाँ )*(?:नहीं (?:है|हैं)|बाहर (?:है|हैं|गए)|(?:meeting|मीटिंग) में हैं)", text, re.I))


def first_name(raw: str | None) -> str:
    """The name to say on the phone, or "" for an entry that is not a name, such as "zzz" or "Test"."""
    words = [w.strip(".,") for w in (raw or "").split()]
    words = [w for w in words if w.lower() not in {"mr", "mrs", "ms", "miss", "shri", "smt", "dr", "ca", "adv", "er"}]
    name = words[0] if words else ""
    if not 2 <= len(name) <= 20 or name.lower() in {"test", "lead", "demo", "dummy", "unknown", "na", "none", "null", "customer", "client", "sir", "madam", "owner", "abc", "new"}:
        return ""
    if re.fullmatch(r"[\u0900-\u0963]+", name):
        return name
    if not re.fullmatch(r"[A-Za-z]+", name) or not re.search("[aeiouy]", name, re.I):
        return ""
    return name.capitalize() if name.isupper() or name.islower() else name


def company_name(raw) -> str:
    name = " ".join(str(raw or "").split())[:60]
    junk = {"na", "n/a", "none", "null", "test", "demo", "unknown", "abc", "xyz", "self", "company", "business", "no", "nil"}
    return name if len(re.findall(r"[^\W\d_]", name)) >= 3 and name.lower() not in junk and not re.search(r"@|https?:|(.)\1\1", name, re.I) else ""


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
    "free": r"\bfree\b(?! up| time)|फ्री|मुफ्त|no extra cost",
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


# ---- filler words ----------------------------------------------------------------------

_FILLER = re.compile(
    r"^(?:(?:that's |that is |very )?(?:great|good|nice|wonderful)(?: to (?:hear|know)(?: that)?)?|okay|ok|alright|great|right|sure|got it|i see|i understand|i get it|understood|i hear you|absolutely|of course"
    r"|certainly|perfect|wonderful|excellent|good|nice|that makes sense|makes sense|fair enough|noted|well|so|hm+|um+|uh+|ah+|oh"
    r"|thank(?:s| you)(?: for (?:sharing|telling me)(?: that| this)?)?"
    r"|ha+n(?: ji)?|ji(?: ha+n)?|ac+h+a|the+k hai|(?:main |mai )?samajh (?:gayi|gai|sakti hoon|rahi hoon)|samajhti hoon|bilkul"
    r"|हाँ(?: जी)?|हां(?: जी)?|जी(?: हाँ| हां)?|अच्छा|(?:जी,? )?ठीक है|(?:मैं )?समझ (?:गई|गयी|सकती हूँ|रही हूँ)|(?:मैं )?समझती हूँ|बिल्कुल|बिलकुल|धन्यवाद|हम्म|(?:बहुत )?(?:बढ़िया|बढ़िया|अच्छा|अच्छी बात है|खूब)|चलिए)"
    r"(?:\s*[,.!\u0964\u2026\u2013-]+\s*|\s*$)", re.I)


_HESITATION = set("so um uh hmm hm the a and well like but actually तो या और मतलब लेकिन वो अं उम हम्म".split())


def only_hesitation(text: str) -> bool:
    """"तो..." or "so, um": they are about to say something."""
    words = re.sub(r"[^\w\s\u0900-\u0963]", " ", text.replace("[unclear]", " ").lower()).split()
    return bool(words) and set(words) <= _HESITATION


_PRICE = re.compile(r"\b(pric\w*|costs?|fees?|charges?)\b|शुल्क|फीस|फ़ीस|कीमत|क़ीमत|प्राइस", re.I)
_TERMS = re.compile(r"discount|refund|guarantee|instal|emi\b|free|less|reduce|orientation|include|worth|too (?:high|much)|expensive|कम|महंग|वापस|किस्त|डिस्काउंट|फ्री", re.I)


def about_our_price(sentence: str) -> bool:
    return bool(_PRICE.search(sentence) or re.search(r"\bpay\b", sentence, re.I))


def asks_the_price(text: str) -> bool:
    return bool(_PRICE.search(text)) and not _TERMS.search(text) and len(text.split()) <= 14


def asks_the_orientation_date(text: str) -> bool:
    return bool(re.search(r"orientation|ओरिएंटेशन|ओरियंटेशन", text, re.I) and re.search(r"\b(when|date|dates|kab)\b|कब|तारीख|किस दिन", text, re.I)) \
        and len(text.split()) <= 14


def polish(line: str) -> str:
    """The agent speaks as a woman, and a question starts a new sentence, so the voice pauses before it."""
    line = re.sub(r"\s+", " ", line)
    line = re.sub(r"(?<=[a-z]) (?=(?:What|How|Which|Would|Could|Do|Does|Is|Are|Can) (?:you|your|is|are|does|do|the|it|that|would|many|much|of)\b)", ". ", line)
    line = line.replace("समझ गया", "समझ गई")
    line = re.sub(r"(ता|रहा) (हूँ|हूं)", lambda m: {"ता": "ती", "रहा": "रही"}[m[1]] + " हूँ", line)
    line = re.sub(r"(ूँ|ूं|ऊँ|ऊं)गा(?!\w)", r"\1गी", line)
    return re.sub(r"(है|हैं|हूँ|हूं|ेंगे|ेगा|ेगी|सकूँ) (?=(?:क्या (?:आप|मैं|इस|ये|यह)|कृपया) )", "\\1\u0964 ", line)


def without_filler(line: str) -> str:
    before = None
    while line != before:
        before, line = line, _FILLER.sub("", line, count=1)
    return line[:1].upper() + line[1:]


# ---- email addresses -------------------------------------------------------------------

_LETTERS = {word: letter for letter, words in {  # how speech to text writes the names of the letters
    "a": "ए", "b": "be bee बी", "c": "see sea सी", "d": "dee डी", "e": "ई", "f": "eff एफ", "g": "gee जी", "h": "aitch एच",
    "i": "eye आई", "j": "jay जे", "k": "kay के", "l": "el एल", "m": "em एम", "n": "en एन", "o": "oh ओ", "p": "pea पी",
    "q": "queue cue क्यू", "r": "are ar आर", "s": "ess एस", "t": "tea tee टी", "u": "you यू", "v": "vee वी", "w": "डब्ल्यू",
    "x": "ex एक्स", "y": "why वाई", "z": "zed zee जेड"}.items() for word in words.split()}
_SAID = {word: sign for sign, words in {
    "at": "ऐट एट अट", "dot": "डॉट डाट point period", "_": "underscore अंडरस्कोर", "-": "dash hyphen minus डैश", "gmail": "जीमेल जिमेल jimail",
    "yahoo": "याहू", "hotmail": "हॉटमेल", "outlook": "आउटलुक", "com": "कॉम काम", "in": "इन", "co": "को", "the": "द", "rate": "रेट",
    "double": "डबल", "0": "zero ज़ीरो जीरो", "1": "one वन", "2": "two टू", "3": "three थ्री", "4": "four फोर", "5": "five फाइव",
    "6": "six सिक्स", "7": "seven सेवन", "8": "eight एट्थ", "9": "nine नाइन"}.items() for word in words.split()}
_TENS = {"twenty": 2, "thirty": 3, "forty": 4, "fifty": 5, "sixty": 6, "seventy": 7, "eighty": 8, "ninety": 9}
_MAILBOXES = {"gmail", "yahoo", "hotmail", "outlook", "rediffmail", "icloud"}
_ENDINGS = {"com", "in", "co", "org", "net", "biz", "io", "ai", "edu", "gov", "info"}
_NOT_IN_ADDRESS = set("is id email mail my its it's to on use hai hain mera meri yes yeah okay ok so sure send write no the address "
                      "please that actually haan ye yeh and और है हैं मेरा मेरी पर तो हाँ हां ईमेल मेल आईडी यह ये नहीं".split())


_CONSONANTS = dict(zip("कखगघचछजझटठडढणतथदधनपफबभमयरलवशषसह", (
    "k kh g gh ch chh j jh t th d dh n t th d dh n p f b bh m y r l v sh sh s h").split()))
_VOWELS = dict(zip("अआइईउऊएऐओऔऋािीुूेैोौृंँ", "a a i i u u e ai o au ri a i i u u e ai o au ri n n".split()))


def _in_english_letters(word: str) -> str:
    """Speech to text writes many names in Hindi letters: "राहुल" is rahul. The caller confirms the result."""
    letters = ""
    for i, sign in enumerate(word):
        after = word[i + 1:i + 2]
        letters += _CONSONANTS.get(sign, "" if sign == "\u094d" else _VOWELS.get(sign, sign))
        if sign in _CONSONANTS and after and (after in _CONSONANTS or after in "अआइईउऊएऐओऔंँ"):
            letters += "a"
    return letters


def _address_words(text: str) -> list[str]:
    text = unicodedata.normalize("NFC", text.replace("[unclear]", " ")).replace("\u093c", "").lower()
    text = re.sub(r"\bdouble (?:you|u)\b", "w", text).replace("@", " at ").replace(".", " dot ")
    text = re.sub(r"([_-])", r" \1 ", re.sub(r"\be-mail\b", "email", text))
    words = [_SAID.get(w, w) for w in re.sub(r"[,;:!?()\"\u0964]", " ", text).split()]
    text = re.sub(r"\bat the rate(?: of)?\b", "at", " ".join(words))
    text = re.sub(r"\bat(?: at)+\b", "at", text)
    return re.sub(r"\bg mail\b", "gmail", text).split()


def spoken_email(text: str) -> str | None:
    """"rahul dot sharma at the rate gmail dot com" is rahul.sharma@gmail.com. None if it is not a whole address."""
    words = _address_words(text)
    for at in [i for i, word in enumerate(words) if word == "at"][::-1]:
        domain, name, i = "", [], at + 1
        while i < len(words) and words[i] != "dot" and len(name) < 12 and words[i - 1] not in _MAILBOXES:
            name.append(_LETTERS.get(words[i], words[i]) if len(words[i]) == 1 else words[i])
            i += 1
        domain, mailbox = _in_english_letters("".join(name)), bool(name) and name[-1] in _MAILBOXES
        endings = []
        while i < len(words):
            if words[i] == "dot" and i + 1 < len(words) and words[i + 1] in _ENDINGS:
                endings.append(words[i + 1])
                i += 2
            elif mailbox and not endings and words[i] in _ENDINGS:
                endings.append(words[i])
                i += 1
            else:
                break
        if not endings and mailbox:
            endings = ["com"]
        before = []
        for word in reversed(words[:at]):
            if word in _NOT_IN_ADDRESS:
                break
            before.insert(0, word)
        spelled = sum(len(w) == 1 or w in _LETTERS for w in before) >= 2
        user, i = "", 0
        while i < len(before):
            word, following = before[i], before[i + 1] if i + 1 < len(before) else ""
            if word in ("double", "triple") and following:
                user += (_LETTERS.get(following, following)) * (2 if word == "double" else 3)
                i += 1
            elif word in _TENS:
                digit = following.isdigit() and len(following) == 1 and following != "0"
                user += str(_TENS[word]) + (following if digit else "0")
                i += digit
            else:
                user += "." if word == "dot" else _in_english_letters(_LETTERS.get(word, word) if spelled else word)
            i += 1
        address = f"{user.strip('.')}@{domain}.{'.'.join(endings)}"
        if endings and re.fullmatch(r"[a-z0-9][a-z0-9._-]+@[a-z0-9][a-z0-9-]*(\.[a-z]+)+", address) and ".." not in address:
            return address
    return None


def only_domain(text: str) -> str | None:
    """"at gmail dot com" is gmail.com, when nothing was said before it."""
    words = _address_words(text)
    whole = spoken_email("xx " + " ".join(words)) if words[:1] == ["at"] else None
    return whole.split("@")[1] if whole else None


def looks_like_address(text: str) -> bool:
    """An attempt to give an address, perhaps not understood or not finished."""
    words = _address_words(text)
    return bool({"dot", *_MAILBOXES} & set(words[:-1] if words and words[-1] == "dot" else words)
                or (letters := sum(len(w) == 1 or w in _LETTERS for w in words)) >= 4 or letters >= 2 and letters == len(words))


def spell(address: str) -> str:
    """The way a person reads an address back on the phone."""
    signs = {".": "dot", "_": "underscore", "-": "dash"}
    user, domain = address.split("@")
    return ", ".join(signs.get(c, c.upper()) for c in user) + ", at " + " ".join(re.split(r"\s", domain.replace(".", " dot ")))


_NO = {"no", "nope", "nahi", "not", "wrong", "incorrect", "galat", "don't", "dont"}
_YES = SHORT_YES | {"correct", "perfect", "exactly", "can", "sahi", "bilkul", "सही", "बिल्कुल", "बिलकुल", "करेक्ट"}

_ASKS = set("what how why when who which where kya kaise kyun kaun kitna क्या कैसे क्यों कब कौन कौनसा कितना कितनी कहाँ कहां".split())
_ENGLISH = set("the is i to what you my that for and are of it can do we but this how at be have not me".split())


def script_language(text: str) -> str | None:
    """"en" or "hi" when the words leave no doubt, else None. One stray "हम्म" does not make a sentence Hindi."""
    words = text.lower().split()
    hindi = sum(bool(re.search("[\u0900-\u097f]", word)) for word in words)
    if hindi <= 1 and len(_ENGLISH & set(words)) >= 2:
        return "en"
    return "hi" if hindi >= 3 and hindi * 2 >= len(words) else None


def has_english(text: str) -> bool:
    return bool(_ENGLISH & set(text.lower().split()))


def is_question(text: str) -> bool:
    return "?" in text or bool(_ASKS & set(normalise(text).lower().split()))


_PERSON = re.compile(r"\b(talk|speak|connect|meet|call)\b.{0,25}\b(person|someone|somebody|anyone|team|human|colleague|expert|mitul|rohan)\b"
                     r"|(किसी|इंसान|team|मितुल|रोहन)\s.{0,12}baat", re.I)


def program_named(text: str, by_position: bool = False) -> str | None:
    """"ps_" or "bss_" if the caller names one of the programs. "The second one" counts right after the overview."""
    first, second = r"productivity|प्रोडक्टिविटी|\b(?:ps|ph|p s)\b|पीएस|पी एस", r"scale|स्केल|\b(?:bss|b s s)\b|बीएसएस"
    if by_position:
        first, second = first + r"|\bfirst\b|पहला|पहले वाला|पहली", second + r"|\bsecond\b|दूसरा|दूसरे|दूसरी|\blatter\b"
    found = [bool(re.search(pattern, unicodedata.normalize("NFC", text), re.I)) for pattern in (first, second)]
    return None if found[0] == found[1] else "ps_" if found[0] else "bss_"


def wants_a_person(text: str) -> bool:
    return bool(_PERSON.search(normalise(text)))


def says_no(text: str) -> bool:
    words = normalise(text).lower().split()
    return len(words) <= 8 and "?" not in text and bool(_NO & set(words)) and not _ASKS & set(words)


def says_yes(text: str) -> bool:
    words = normalise(text).lower().split()
    return len(words) <= 8 and "?" not in text and bool(_YES & set(words)) and not (_NO | _ASKS | {"but"}) & set(words)
