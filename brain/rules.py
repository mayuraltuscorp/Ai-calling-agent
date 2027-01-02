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
    r"|\bnumber (?:\S+ ){0,3}(?:hata|delete|remove|nikal)"
    # Marathi and Gujarati, which the speech service writes in Hindi letters: "मला call करू नका", "मने फरी call ना करता".
    r"|\b(?:call|phone|message|contact)s? (?:\S+ )?(?:करू|करु) (?:नका|नको)|\b(?:call|phone)s? नको"
    r"|\b(?:call|phone|message) (?:na करता|(?:na|nahi) करशो|करशो (?:na|nahi))|\bnumber (?:\S+ ){0,3}काढ", re.I)
# "Should I stop calling my customers?" is about their business, not about us.
_ABOUT_OTHERS = re.compile(
    r"\b(?:call|calling|phone|phoning|contact|contacting|calls from|message|messaging)\s+(?:\w+\s+){0,2}"
    r"(?:customers?|clients?|leads?|vendors?|suppliers?|staff|employees)\b"
    r"|(?<!your )\b(?:staff|team|customers?|clients?|vendors?|suppliers?|employees|managers?|son|partner|they|he|she) "
    r"(?:\w+ )?(?:never|don'?t|do not) (?:call|phone|contact|message)\b", re.I)
# "I don't want calls or messages through my mail" is about the email address.
_ABOUT_MAIL = re.compile(r"\b(?:do not|don'?t|no) (?:\w+ ){0,3}(?:calls?|messages?)(?: (?:or|and) \w+)? (?:through|on|by|via|in|to) "
                         r"(?:my |the |your )?e?[ -]?mails?\b", re.I)
# "Don't call now, call tomorrow" is a callback.
_NOW = re.compile(r"\b(now|today|abhi|aaj)\b|आत्ता|सध्या|हमणा|अत्यारे|आता (मला )?(call|phone)", re.I)
_LATER = re.compile(r"call (me )?(back|later|tomorrow|next|after|on)|(later|tomorrow|next week) call"
                    r"|(baad|kal|parso|agle)\b.{0,20}\b(call|phone|baat)|(call|phone).{0,10}\b(kal|baad|parso)\b"
                    r"|(उद्या|नंतर|काले|पछी) .{0,20}(call|phone|कर)", re.I)
_FOREVER = re.compile(r"\b(again|ever|never|dobara|phir|kabhi)\b|remove|unsubscribe", re.I)
_WRONG = re.compile(r"\bwrong number|\bgalat number", re.I)

# Speech to text mixes scripts ("मुझे दोबारा call मत करना"), so these words are read in Roman letters.
_ROMAN = {word: roman for roman, words in {
    "call": "कॉल काल", "phone": "फोन", "message": "मैसेज", "number": "नंबर नम्बर", "mat": "मत", "nahi": "नहीं नही",
    "na": "ना न", "karna": "करना", "karo": "करो", "kar": "कर", "karein": "करें", "kijiye": "कीजिए कीजिये",
    "kijiyega": "कीजिएगा कीजियेगा", "band": "बंद", "aana": "आना", "hata": "हटा हटाओ हटाइए हटाएं", "delete": "डिलीट",
    "remove": "रिमूव", "nikal": "निकाल निकालो", "dobara": "दोबारा दुबारा", "phir": "फिर", "kabhi": "कभी",
    "abhi": "अभी", "aaj": "आज", "kal": "कल", "parso": "परसों", "baad": "बाद", "baat": "बात", "agle": "अगले",
    "pareshan": "परेशान", "disturb": "डिस्टर्ब", "wrong": "रॉन्ग रॉंग राँग", "galat": "गलत चुकीचा चुकीचं खोटो",
}.items() for word in words.split()}


def normalise(text: str) -> str:
    text = re.sub("[\u2018\u2019\u02bc\u0060\u00b4]", "'", text)
    text = unicodedata.normalize("NFC", text).replace("\u093c", "")  # no dots below Hindi letters
    text = re.sub(r"[\s,.!?;:\u0964]+", " ", text).strip()
    return " ".join(_ROMAN.get(word, word) for word in text.split())


SHORT_YES = set("yes yeah yep ya ok okay hmm hm haan han ji right sure achha accha theek thik hai "
                "हाँ हां जी ओके अच्छा ठीक है हम्म येस यस यश".split())  # "yes" was once heard as the name "यश"
_TIME = re.compile(
    r"\b(at|around|after|by|before) \d|\d ?(am|pm|a m|p m)\b|\b(tomorrow|day after|morning|afternoon|evening|noon|(mon|tues|wednes|thurs|fri|satur|sun)day|next week|weekend"
    r"|in (\w+ ){1,2}(hours?|minutes?)|o'?clock|baje|kal|parso|subah|dopahar|shaam|hafte|(som|mangal|budh|guru|shukra|shani|ravi)vaa?r)\b"
    r"|बजे|सुबह|दोपहर|शाम|हफ्ते|(घंटे|मिनट) (बाद|में)|(सोम|मंगल|बुध|गुरु|शुक्र|शनि|रवि)वार", re.I)


def only_yes(text: str) -> bool:
    words = re.sub(r"[^\w\s\u0900-\u0963]", " ", text.lower().replace("[unclear]", " ")).split()
    return bool(words) and set(words) <= SHORT_YES


_FINISHED = re.compile(r"\b(bye|that'?s all|that is all|nothing( else)?|no|nope|nahi|bas|alvida)\b|(?<![\u0900-\u097f])बस(?![\u0900-\u097f])|नमस्ते|बाय", re.I)  # not in सबसे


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


def says_today(text: str) -> bool:
    return bool(re.search(r"\b(today|aaj)\b", normalise(text), re.I))


def right_day(text: str, day: date, today: date) -> bool:
    """Does the day the model understood match the words? "Day after at 4" must not become next month."""
    clean = normalise(text)
    if day == today and says_today(text):
        return True
    named = {today + timedelta(days=(i - today.weekday()) % 7) for i, p in enumerate(_DAYS) if p.search(clean)}
    if today in named:  # "Wednesday" said on a Wednesday can mean both
        named.add(today + timedelta(days=7))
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


def names_a_time(text: str, asked_when: bool = False) -> bool:
    """A follow-up is saved only if the caller really named a day or time. "4" and "today" count if we just asked when."""
    clean = normalise(text)
    return bool(_TIME.search(clean) or asked_when and (_numbers(clean, every_word=True) or says_today(text)))


def stop_request(raw: str) -> str | None:
    """"opt_out", "wrong_number" or None. When in doubt it stops: a wrong call cannot be undone."""
    text = normalise(raw)
    if _WRONG.search(text):
        return "wrong_number"
    if not _STOP.search(_ABOUT_OTHERS.sub(" ", _ABOUT_MAIL.sub(" ", text))):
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
    "free": r"(?<!you )(?<!you are )(?<!you're )(?<!आप )\bfree\b(?! up| time)|फ्री|मुफ्त|no extra cost",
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
    line = re.sub(r"(\d):00\b", r"\1", line)  # "10:00 AM" is 10 and not also 0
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
_MONEY = re.compile(r"(कितन[ेाी]|kitn[eai]) (पैसे|पैसा|खर्चा?|रुपये|रुपए|paise|paisa|kharcha?|rupaye) (लग|आ|हो|दे|lag|aa|ho|de)", re.I)  # "कितने पैसे लगेंगे?"
_TERMS = re.compile(r"discount|refund|guarantee|instal|emi\b|free|less|reduce|orientation|include|worth|too (?:high|much)|expensive|कम|महंग|वापस|किस्त|डिस्काउंट|फ्री", re.I)


def about_our_price(sentence: str) -> bool:
    return bool(_PRICE.search(sentence) or re.search(r"\bpay\b", sentence, re.I))


# The first step into both programs. PSO is the Productivity Shastra orientation, BSSO the Business Scale-Up Shastra orientation.
ORIENTATION = r"orientation|ओरिएंटेशन|ओरियंटेशन|पीएसओ|बीएसएसओ|\b(?:pso|p s o|bsso|b s s o|bso)\b"


def names_the_program(text: str) -> bool:
    """The 6 weeks or 6 months that come after the orientation."""
    return bool(re.search(r"\b(program\w*|course|cohort|batch|full fees?|6 (?:weeks?|months?)|six (?:weeks?|months?))\b|प्रोग्राम|कोर्स|हफ्ते|महीने", text, re.I))


def asks_the_price(text: str) -> bool:
    return bool(_PRICE.search(text) or _MONEY.search(text)) and not _TERMS.search(text) and len(text.split()) <= 14


def asks_the_orientation_price(text: str) -> bool:
    """Not "the fee after the orientation": that is the program. "These sessions" are the orientations we just presented."""
    return bool(re.search(ORIENTATION + r"|\bsessions?\b|सेशन", text, re.I) and len(text.split()) <= 14 and (
        _PRICE.search(text) or re.search(r"\b(free|paid|pay|how much|kitne)\b|फ्री|मुफ्त|कितने (का|की|में)|कितना (पैसा|लगे)|पैसे", text, re.I))
        and not re.search(r"\b(after|program|i am free|i'm free)\b|के बाद", text, re.I))


_HINDI, _ENGLISH_NAME = r"(?:hindi|हिंदी|हिन्दी)", r"(?:english|इंग्लिश|अंग्रेजी|अंग्रेज़ी)"


def asks_for_language(text: str) -> str | None:
    """"hi" or "en" if they ask for that language, or say that they do not understand the other one."""
    def wanted(this: str, other: str) -> bool:
        return bool(re.search(rf"\b(?:speak|talk|continue|explain|tell me)\b.{{0,15}}\b{this}|{this} (?:में|mein|me)(?!\w).{{0,20}}(?:बात|बोल|बता|समझा|baat|bol|bata)"
                              rf"|{other}.{{0,12}}(?:नहीं|nahi)", text, re.I)
                    and not re.search(rf"(?:n't|\bnot|\bno).{{0,20}}\b{this}", text, re.I)
                    or re.search(rf"(?:n't|\bnot).{{0,12}}(?:speak|understand|know).{{0,12}}{other}", text, re.I))
    return "hi" if wanted(_HINDI, _ENGLISH_NAME) else "en" if wanted(_ENGLISH_NAME, _HINDI) else None


def asks_who_calls(text: str) -> bool:
    return len(text.split()) <= 14 and bool(re.search(r"किस (बारे|चीज़|चीज|सिलसिले|विषय) (में|के)|क्यों (call|कॉल|फोन|फ़ोन)|कौन (बोल|बात)|कहाँ से (बोल|बात|call|कॉल)|\bwho (is this|are you|is calling)\b"
                          r"|\bwhat (is|are) (this|you) (call |calling |talking )?about\b|\bwhy (are you|did you) call|\bwhere are you calling from\b"
                          r"|\bkis baare me|\bkaun bol", text, re.I))


def is_busy(text: str) -> bool:
    return bool(re.search(r"\bbusy\b|\bin a meeting\b|\bdriving\b|\bcall (me )?(back|later)\b|\b(not|no) (a good )?time\b|\b(can't|cannot) (talk|speak)\b|\bnot free\b|बिज़ी|बिजी|व्यस्त|meeting में|मीटिंग में|बाद में", text, re.I))


def spoken_name(raw) -> str:
    """A name from the CRM as the agent can say it, "" if it is none: "RAHUL K. SHARMA (expo)" is "Rahul K Sharma"."""
    name = " ".join(re.sub(r"[^\w\s'’&\u0900-\u0dff-]|_", " ", re.sub(r"\(.*?\)", " ", str(raw or ""))).split())
    if len(re.findall(r"[^\W\d]", name)) < 2 or re.search(r"\d", name) or len(name.split()) > 6 or re.fullmatch(
            r"(na|n a|nil|none|null|no name|not known|unknown|test|lead|customer)", name, re.I):
        return ""
    return " ".join(word.capitalize() if word.isupper() and len(word) > 2 else word for word in name.split())


def asks_who_is_there(text: str) -> bool:
    """No answer yet to "am I speaking with ...?": "hello?", "who is this?" or only noise."""
    words = text.replace("[unclear]", " ")
    if not re.search(r"\w", words) or re.fullmatch(r"(\W*(hello|hi|हेलो|हैलो|हलो)\W*)+", words, re.I):
        return True
    return len(words.split()) <= 14 and not re.search(r"\bspeaking\b|बोल रह[ाी] (हूँ|हूं)", words, re.I) and bool(
        re.search(r"\bwho\b|\byour name\b|कौन(?! ?स[ाीे])|\bkaun\b", words, re.I))


def refuses(text: str) -> bool:
    """"Not interested" as the first answer: a no to the call, not to the name."""
    return bool(re.search(r"\b(no|not|don'?t|nahi)\b.{0,20}\b(interest(ed)?|need|want|required?)\b"
                          r"|(interest|इंटरेस्ट|चाहिए|चाहिये|ज़रूरत|जरूरत).{0,12}(नहीं|nahi)|(नहीं|nahi).{0,12}(interest|इंटरेस्ट|चाहिए|चाहिये|ज़रूरत|जरूरत)", text, re.I))


def will_come(text: str) -> bool | None:
    """The answer to "will you be able to join?". None: not clear."""
    if is_question(text):
        return None
    if says_no(text) or refuses(text) or re.search(r"\b(can't|cannot|can not|won't|will not|unable|not able|not possible|not coming)\b|नहीं|मुश्किल", text, re.I):
        return False
    return True if says_yes(text) or re.search(
        r"\b(will|i'll|we'll|i'm|i am|we are) (\w+ )?(be there|com(e|ing)|join(ing)?|attend(ing)?)\b|\b(definitely|of course)\b|आऊँगा|आऊंगा|आऊँगी|आऊंगी|आएँगे|आएंगे"
        r"|(join|attend) कर(ूँ|ूं|ें|े)ग|ज़रूर|जरूर|पक्का", text, re.I) else None


def permits(line: str) -> bool:
    """A line that allows somebody something at the orientation."""
    return bool(re.search(r"\b(can|may|could|allowed to|welcome to|free to)\b.{0,30}\b(join|bring|attend|come|accompany)\b|\b(is|are) (also )?(welcome|allowed)\b"
                          r"|(ला|आ|(join|attend) कर|लेकर आ) सकत|allowed है", line, re.I))


def founder_leads(line: str) -> bool:
    """A line in which CA Manan Vasa takes the session in person, and not his team."""
    return bool(re.search(r"(manan vasa|मनन वासा|मनन वसा)(?!\s*('s|’s|की) (team|टीम))", line, re.I) and re.search(
        r"\b(leads?|led|hosts?|hosted|takes?|conducts?|conducted|runs?|present)\b|लेंगे|करेंगे|कराएँगे|कराएंगे", line, re.I))


def comes_and_asks(text: str) -> bool | None:
    """The same answer inside a question: "yes I will come, how long is it?" None: they only ask, so nobody knows yet whether they come."""
    if re.search(r"\b(i|we) (can't|cannot|can not|won't|will not|am not|are not)\b|नहीं.{0,6}(आ|join|attend)", text, re.I):
        return False
    return True if re.match(r"\W*(?:\[unclear\]\W*)?(और |and )?(yes|yeah|yep|sure|ok|okay|हाँ|हां|जी)(?!\w)(?! but)", text, re.I) or re.search(
        r"\b(i|we)('ll| will|'m| am|'re| are) (\w+ )?(be there|com(e|ing)|join(ing)?|attend(ing)?)\b|आऊँगा|आऊंगा|आऊँगी|आऊंगी|आएँगे|आएंगे", text, re.I) else None


def asks_where(text: str) -> str:
    """In a reminder call: "link" if they need the joining link, "place" if they ask where it is, else ""."""
    if asks_where_the_number_is_from(text) or re.search(r"\b(calling|your office|based)\b|बोल रह|आप.{0,8}office|आपका ऑफिस|call कर रह", text, re.I):
        return ""  # about us, not about the orientation
    if re.search(r"\blink\b|लिंक|\bhow (do|can|will|should|to) (i |we )?(join|attend)\b|(कैसे|kaise) (join|attend)|(join|attend) (कैसे|kaise)", text, re.I):
        has_it = re.search(r"\b(got|have|received)\b|मिल (गया|गई|चुका)", text, re.I) and not is_question(text) and not re.search(r"\bnot\b|n't|\bnever\b|नहीं", text, re.I)
        return "" if has_it else "link"
    return "place" if re.search(r"\bwhere\b|\b(location|venue|which place|online|offline|zoom|google meet)\b|कहाँ|कहां|किधर|लोकेशन|वेन्यू|ऑनलाइन|ऑफ़?लाइन", text, re.I) else ""


def tells_to_register(line: str) -> bool:
    """A line that sends somebody to the registration. In a reminder call they have registered already."""
    return bool(re.search(r"\bregister(?!ed)|\bregistration\b|\b(once|after|when|if)\b.{0,20}\bregistered\b|\bsign(ing)? up\b|\bapply(ing)? (for|to join)\b|\bbook (a|your) (seat|spot)\b"
                          r"|रजिस्ट(र|्रेशन)", line, re.I))


def is_unknown_here(text: str) -> bool:
    """Nobody at this number knows the person we asked for."""
    return bool(re.search(r"\bno ?(one|body)\b.{0,12}\b(by|of|with) (this|that) name\b|\bno ?(one|body) (named|called)\b|\bno such (person|name)\b|\bthere(?:'s| is) no \w+( \w+)? (?:at|on) this number\b"
                          r"|\b(don't|do not) know (him|her|this person|that person|who that is)\b|(इस|उस) नाम (का|की|के|से) .{0,12}कोई .{0,15}नहीं|(उनको|उन्हें|इनको) नहीं जानत", text, re.I))


def offers_to_talk(text: str) -> bool:
    """Somebody else has the phone and wants to hear it: "he is out, but you can tell me"."""
    return bool(re.search(r"\b(you can|please) (tell|talk to|speak to|speak with|talk with) me\b|\btell me\b|\bI('m| am) (also )?(the|his|her|a) (business )?(owner|partner|director|proprietor)\b"
                          r"|मुझे (ही )?(बता|बोल)|मुझसे (ही )?बात|मैं (ही |भी )?(owner|partner|मालिक|पार्टनर)", text, re.I))


_THIRD_PERSON = re.compile(
    r"\b(he|she|they)('s| is| are|'re) (not|out|away|busy|in a|travel)|\bnot (here|available|in the office)\b"
    r"|\b(his|her|their) (wife|husband|father|mother|brother|sister|son|daughter|assistant|secretary|colleague|partner|manager)\b"
    r"|(वो|वह|सर|मैडम|sir|madam) .{0,20}(नहीं|बाहर|busy|meeting)"
    r"|(उनका|उनकी|उनके|इनका|इनकी) .{0,12}(बेटा|बेटी|भाई|बहन|पत्नी|पति|पापा|wife|husband|son|daughter|brother|sister|assistant|manager|partner|staff)", re.I)


def is_somebody_else(text: str) -> bool:
    """The answer to "am I speaking with ...?" when it is another person. "No, I am busy" is not one."""
    if is_busy(text) and not _THIRD_PERSON.search(text) or refuses(text) or re.search(
            r"\bcall me\b|\bI('m| am) not (free|available)|\bI (can't|cannot|don't have)\b|मेरे पास .{0,12}नहीं", text, re.I):
        return False
    return says_no(text) or bool(re.match(r"\W*(no|nahi|नहीं)(?!\w)", text, re.I) or _THIRD_PERSON.search(text))


def will_not_tell(text: str) -> bool:
    """They do not want to talk about their business. "I cannot share work with my team" is a challenge, not a refusal."""
    return len(text.split()) <= 20 and not re.search(r"\b(did|could)(n't| not)|\b(work|staff|team|employees?|tasks?)\b", text, re.I) and bool(re.search(
        r"\b(i|we)\b.{0,14}(not|n't).{0,25}\b(tell|share|disclose|discuss|reveal)\b|\bwhy (should|do|would) (i|you) (tell|share|need|want|ask)|none of your business"
        r"|(नहीं|क्यों) (बताऊ|बताना|बताएँ|बताएं|बताने|share)|share नहीं", text, re.I))


def decides_later(text: str) -> bool:
    """"I will check my calendar and tell you tomorrow": asking for the time again would only annoy them."""
    return bool(re.search(r"\b(confirm|let you know|tell you|inform you|get back to you)\b.{0,30}\b(later|tomorrow|timing|the time)\b"
                          r"|\b(check|look at|see)\w*\b.{0,12}\b(calendar|schedule|diary)\b|(calendar|schedule).{0,15}(check|देख)"
                          r"|(बाद में|कल|फिर).{0,15}(बता(?!इ)|confirm|कन्फर्म)", text, re.I)) and not (
        re.search(r"\d|o'?clock|बजे", text) or re.search(r"\blet me (just )?(check|see|look)|hold on|one (second|minute|moment)", text, re.I)
        and not re.search(r"\b(later|tomorrow)\b", text, re.I))  # they look now, and then say it


def wants_details(text: str) -> bool:
    return bool(re.search(r"\b(share|send|mail|give)\b.{0,40}\b(details?|brochure|information)\b.{0,25}\b(e.?mail|mail|whats.?app|message)\b"
                          r"|\b(send|mail)\b.{0,20}\b(details?|brochure)\b|(details?|brochure|जानकारी).{0,25}भेज", text, re.I))


_SOFTWARE = re.compile(r"\bsoftwares?\b|\b(erp|wms|crm|hrms|saas)\b|सॉफ्टवेयर|सॉफ़्टवेयर", re.I)


def asks_the_software_price(text: str) -> bool:
    return bool(_SOFTWARE.search(text) and _PRICE.search(text)) and len(text.split()) <= 14


def asks_our_software(text: str) -> bool:
    """"Which software do you offer?", not "which software do you mean?" and not what they use themselves."""
    return bool(_SOFTWARE.search(text) and len(text.split()) <= 14 and re.search(
        r"\b(do|can|will|would) (you|altus)\b.{0,25}\b(provide|offer|have|make|build|sell|give|develop|support)\b|\b(you|altus) (provide|offer|make|build|sell|give|develop)\b"
        r"|आप.{0,30}(देते|देती|बनाते|बनाती|provide|offer|मिल)", text, re.I) and not re.search(r"\b(we|i) (use|have|already)\b", text, re.I))


def asks_our_areas(text: str) -> bool:
    return bool(re.search(r"\b(domains?|areas?|fields?)\b|क्षेत्र|डोमेन", text, re.I) and re.search(r"\b(you|your)\b|आप", text, re.I)
                and re.search(r"\b(which|what)\b|कौन|किन|किस|क्या", text, re.I)) and len(text.split()) <= 14


def asks_the_orientation_date(text: str) -> bool:
    return bool(re.search(ORIENTATION, text, re.I) and re.search(r"\b(when|date|dates|kab)\b|कब|तारीख|किस दिन", text, re.I)) \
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


def names_whatsapp(text: str) -> bool:
    return bool(re.search(r"what'?s ?app|व्हाट्स|वॉट्स|वाट्स|वट्स|व्हॉट्स", unicodedata.normalize("NFC", text), re.I))


def not_by_email(text: str) -> bool:
    """They want the details on WhatsApp, or no email at all."""
    return names_whatsapp(text) or bool(_ABOUT_MAIL.search(text) or re.search(
        r"\b(?:do not|don'?t) (?:\w+ ){0,4}e?[ -]?mails?\b|\bno e?[ -]?mails?\b|(?:mail|मेल)(?: \S+){0,2} (?:mat|nahi|मत|नहीं)", text, re.I))


def rather_a_call(text: str) -> bool:
    """"Just call me", when we asked for their email address. "Don't call me" was understood before this."""
    return len(text.split()) <= 10 and not re.search(r"mail|मेल|@", text, re.I) and "?" not in text and bool(re.search(
        r"\b(call|phone|ring) me\b|\bgive me a call\b|(मुझे|मुझको|हमें|mujhe).{0,25}\b(call|phone|कॉल|फोन|फ़ोन).{0,4}(कर|kar)", text, re.I))


def asks_where_the_number_is_from(text: str) -> bool:
    return bool(re.search(r"\b(where|how)\b.{0,30}\b(get|got|have|find|found)\b.{0,20}\b(number|contact|details|data)\b|who gave you.{0,20}(number|contact|details)"
                          r"|(number|नंबर|contact).{0,20}(कहाँ|कहां|कैसे|किसने|किधर|kaha|kaise|kisne)|(कहाँ|कहां|कैसे|किसने|किधर|kaha|kaise|kisne).{0,20}(number|नंबर|contact)"
                          r"|(number|नंबर|contact).{0,20}(कुठून|कोठून|कोणी दि)|(कुठून|कोठून|कोणी).{0,20}(number|नंबर|contact)", text, re.I)  # Marathi
                and re.search(r"\b(my|you)\b|मेरा|मेरे|आप|mera|aap|माझा|माझं|माझे|तुम्हाला|तुम्ही", text, re.I))


def spelled_end(text: str) -> str:
    """The letters that somebody spelled last: "rah" for "no, it's R A H". Empty for fewer than two."""
    letters = ""
    for word in reversed(_address_words(text)):
        if len(word) > 1:
            break
        letters = word + letters
    return letters if len(letters) > 1 else ""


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
_YES = SHORT_YES - {"यश"} | {"correct", "perfect", "exactly", "can", "sahi", "bilkul", "सही", "बिल्कुल", "बिलकुल", "करेक्ट"}

_ASKS = set("what how why when who which where kya kaise kyun kaun kitna क्या कैसे क्यों कब कौन कौनसा कितना कितनी कहाँ कहां".split())
_ENGLISH = set("the is i to what you my that for and are of it can do we but this how at be have not me".split())
_ONLY_ENGLISH = set("i my we our you it and for of this that what not".split())  # not also a Hindi word, as "to" or "me" are


# Marathi and Gujarati words that Hindi does not have. Who speaks these languages is answered in Hindi.
_NEAR_HINDI = set("मी मला माझा माझं माझी माझे माझ्या आम्ही तुम्ही तुम्हाला तुमचा तुमचं आहे आहेत आहात नाही काय कुठून "
                  "मने मारो मारी मारुं अमे तमे तमने तमारो तमारी छे छो छुं नथी हुं शुं".split())


def script_language(text: str) -> str | None:
    """"en" or "hi" when the words leave no doubt, else None. One stray "हम्म" does not make a sentence Hindi."""
    words = text.lower().split()
    hindi = sum(bool(re.search("[\u0900-\u097f\u0a80-\u0aff]", word)) for word in words)
    if hindi >= 2 and _NEAR_HINDI & set(re.sub(r"[,.!?\u0964]", " ", text).split()):
        return "hi"
    if hindi <= 1 and len(_ENGLISH & set(words)) >= 2 or not hindi and len(words) >= 5 and _ONLY_ENGLISH & set(words):
        return "en"
    return "hi" if hindi >= 3 and hindi * 2 >= len(words) else None


_ENGLISH_TIME = set("around at after before pm am today tomorrow morning afternoon evening one two three four five six seven eight nine ten".split())


def has_english(text: str) -> bool:
    return bool((_ENGLISH | _ENGLISH_TIME) & set(text.lower().split()))


_TOPICS = {name: re.compile(words, re.I) for name, words in {  # written without the dots below Hindi letters
    "challenge": r"\b(biggest|main|major|key|real)\b.{0,25}\b(challenges?|problems?|issues?|difficult\w*|struggles?|pain|concerns?|bottlenecks?)\b"
                 r"|(सबसे बड[ीा]|मुख्य).{0,20}(challenge|problem|issue|दिक्कत|समस्या|परेशानी|चुनौती|चिंता|चैलेंज|प्रॉब्लम)"
                 r"|(challenge|problem|दिक्कत|समस्या|परेशानी|चुनौती|चैलेंज|प्रॉब्लम)\w*.{0,15}(क्या|कौन)",
    "business": r"\bwhat (kind|type|sort|line) of (business|company|work)|\bwhat (does|do|is) (your|the) (business|company)\b|\bwhat business\b"
                r"|(business|company|बिजनेस|व्यवसाय|कंपनी) (क्या|किस)|(क्या|किस|कौन सा) (business|बिजनेस|व्यवसाय|काम) (है|कर)",
    "software": r"\b(which|what)\b.{0,30}\b(softwares?|tools?|apps?|automations?)\b|(कौन|क्या|किस).{0,20}(software|tools?\b|सॉफ्टवेयर|सॉफ़्टवेयर|टूल)",
    "time": r"\b(what|which) (day|time)\b|\bwhen (would|should|can|could|shall|is)\b|(कौन ?सा|किस) (दिन|समय|time)|कितने बजे|(?<!\w)कब(?!\w)"}.items()}


def topic(question: str) -> str | None:
    """What a question of ours is about, in whichever words: "challenge", "business", "software" or "time"."""
    question = unicodedata.normalize("NFC", question).replace("\u093c", "")
    return next((name for name, words in _TOPICS.items() if "?" in question and words.search(question)), None)


def is_question(text: str) -> bool:
    return "?" in text or bool(_ASKS & set(normalise(text).lower().split()))


_PERSON = re.compile(r"\b(talk|speak|connect|meet|call)\b.{0,25}\b(person|someone|somebody|anyone|team|human|colleague|expert|mitul|rohan)\b"
                     r"|(किसी|इंसान|team|मितुल|रोहन)\s.{0,12}baat", re.I)


def program_named(text: str, by_position: bool = False) -> str | None:
    """"ps_" or "bss_" if the caller names one of the programs. "The second one" counts right after the overview."""
    first, second = r"productivity|प्रोडक्टिविटी|\b(?:pso?|ph|p s(?: o)?)\b|पीएस|पी एस", r"scale|स्केल|\b(?:bsso?|bso|b s s(?: o)?)\b|बीएसएस"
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
    if only_yes(text) and "?" not in text:
        return True
    return len(words) <= 8 and "?" not in text and bool(_YES & set(words)) and not (_NO | _ASKS | {"but"}) & set(words)
