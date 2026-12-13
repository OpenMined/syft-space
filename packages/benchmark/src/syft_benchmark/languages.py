"""Telling the language of a text by its function words.

The question asked is not "what language is this at all" but "which of the
languages we know does the text look like", and the share of frequent function
words answers it without a model or a separate library. Used by generation
(an item in another language than its article is dropped), by the grounding
check (which words carry no content) and by fill-in matching (which leading
words are articles).
"""

from __future__ import annotations

import re

_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)

# The share of function words below which we take the language to be a
# different one. The threshold is low: technical documentation has noticeably
# fewer function words than prose.
_HIT_THRESHOLD = 0.08

# How many words are enough to judge the language by.
_MIN_WORDS = 12

# The most frequent function words of each language, lowercase. Elided forms
# ("l'", "d'", "dell'") are split off by ``_WORD_RE`` and appear as one-letter
# or short words.
_FUNCTION_WORDS: dict[str, str] = {
    "en": """
        the of and to a in is it that for was on are as with be by at this have
        from or an not but his they he she her we you i which their has had were
        been its there can will would all one if so what when who more no about
        out up than them into some could other these then our also only how
        after any most us may do does did over such between should through those
        each both very where while because before under again my him me your
        just being here why own
    """,
    "ru": """
        и в во не что он на я с со как а то все всё она так его но да ты к у же
        вы за бы по только ее её мне было вот от меня еще ещё нет о об из ему
        теперь когда даже ли если уже или ни быть был него до вас вам ведь там
        потом себя ничего ей может они тут где есть надо ней для мы тебя их чем
        была сам чтобы без чего раз тоже себе под будет тогда кто этот этого это
        эти этой того при были также который которые которая которых после
        между более свой своей том
    """,
    "de": """
        der die das und in zu den von mit sich des auf für ist im dem nicht ein
        eine als auch es an er hat aus bei sie nach wird einer um am sind noch
        wie einem über einen so zum war haben nur oder aber vor zur bis mehr
        durch man dass sein wurde sei kann ich wir ihr werden diese dieser
        dieses wenn schon seine ihre unter gegen sehr hier alle wieder was
        zwischen ohne weil denn also doch wo nun
    """,
    "fr": """
        le la les de des du un une et en à au aux est que qui dans pour pas sur
        ne se ce cette ces il elle ils elles nous vous je on avec par plus son
        sa ses leur leurs mais ou comme été être sont ont a y tout tous aussi
        bien sans entre après avant sous très même lui dont où si peut fait
        avait était encore notre votre qu d l n s c j
    """,
    "es": """
        de la que el en y a los del se las por un para con no una su al lo como
        más pero sus le ya o este sí porque esta entre cuando muy sin sobre
        también me hasta hay donde quien desde todo nos durante todos uno les ni
        contra otros ese eso ante ellos e esto mí antes algunos qué unos yo otro
        otras otra él tanto esa estos mucho cual poco ella es son fue ser ha han
        era está están había sido puede tiene cada según
    """,
    "it": """
        di e il la che in a per un è del non una con i si da le al della dei
        sono lo gli come ma più anche nel alla delle ha se o questo questa ci
        nella era suo sua loro tra fra ad degli dal ed essere stato hanno dopo
        quando cui sul sulla molto tutti tutto ancora già dove perché così
        quindi mentre solo ne l d all dell nell sull questi quella quello aveva
        fu può ogni sempre senza prima poi noi voi lui lei io
    """,
    "pt": """
        de a o que e do da em um para é com não uma os no se na por mais as dos
        como mas foi ao ele das tem à seu sua ou ser quando muito há nos já está
        eu também só pelo pela até isso ela entre era depois sem mesmo aos ter
        seus quem nas me esse eles estão você tinha foram essa num nem suas meu
        às minha têm numa pelos elas havia seja qual será nós são sobre este
        esta isto ainda pode onde porque então assim
    """,
    "nl": """
        de en van het een in is dat op te zijn met voor niet aan er die ook als
        bij door of om wordt maar worden hij ze zij naar uit nog tot dan over
        wel kan was werd al hun heeft hebben deze dit we wij je ik meer geen na
        zo onder wat waar omdat tussen tegen zou moet alleen haar hem ons mijn
        men toen nu veel zich want zonder sinds hoe wie
    """,
    # Indonesian; the hedges ("sekitar", "hampir") carry no content either.
    "id": """
        yang dan di ke dari untuk dengan ini itu pada dalam tidak akan juga atau
        adalah oleh sebagai karena ada telah sudah bisa dapat kami kita mereka
        saya dia ia tersebut para bahwa namun tetapi tapi jika saat lebih masih
        hanya belum agar sejak hingga sampai antara setelah sebelum kepada bagi
        seperti secara harus sangat ketika serta pun lagi tak yakni yaitu
        menjadi merupakan sekitar hampir sebanyak bahkan pernah sedang atas
        terhadap tentang melalui tanpa maupun lalu kemudian
    """,
}

STOP_WORDS: dict[str, frozenset[str]] = {
    lang: frozenset(words.split()) for lang, words in _FUNCTION_WORDS.items()
}

# The languages told apart, in the order of preference on a tie.
LANGUAGES: tuple[str, ...] = tuple(STOP_WORDS)

# Weekday names, Monday first, lowercase; each day may have several spellings.
# Indonesian "minggu" is also "week": matched only capitalised (``weekday``).
WEEKDAYS: dict[str, tuple[tuple[str, ...], ...]] = {
    "en": (
        ("monday",), ("tuesday",), ("wednesday",), ("thursday",), ("friday",),
        ("saturday",), ("sunday",),
    ),
    "es": (
        ("lunes",), ("martes",), ("miércoles", "miercoles"), ("jueves",),
        ("viernes",), ("sábado", "sabado"), ("domingo",),
    ),
    "pt": (
        ("segunda-feira",), ("terça-feira", "terca-feira"), ("quarta-feira",),
        ("quinta-feira",), ("sexta-feira",), ("sábado", "sabado"), ("domingo",),
    ),
    "fr": (
        ("lundi",), ("mardi",), ("mercredi",), ("jeudi",), ("vendredi",),
        ("samedi",), ("dimanche",),
    ),
    "de": (
        ("montag",), ("dienstag",), ("mittwoch",), ("donnerstag",), ("freitag",),
        ("samstag", "sonnabend"), ("sonntag",),
    ),
    "it": (
        ("lunedì", "lunedi"), ("martedì", "martedi"), ("mercoledì", "mercoledi"),
        ("giovedì", "giovedi"), ("venerdì", "venerdi"), ("sabato",),
        ("domenica",),
    ),
    "nl": (
        ("maandag",), ("dinsdag",), ("woensdag",), ("donderdag",), ("vrijdag",),
        ("zaterdag",), ("zondag",),
    ),
    "ru": (
        ("понедельник",), ("вторник",), ("среда", "среду"), ("четверг",),
        ("пятница", "пятницу"), ("суббота", "субботу"), ("воскресенье",),
    ),
    "id": (
        ("senin",), ("selasa",), ("rabu",), ("kamis",), ("jumat", "jum'at"),
        ("sabtu",), ("minggu", "ahad"),
    ),
}  # fmt: skip

# Weekday spellings that are also common words, matched only capitalised.
_CAPITAL_ONLY = frozenset({"minggu"})

# Every spelling with its day number (Monday 0).
_WEEKDAY_NUMBERS: dict[str, int] = {
    name: day
    for days in WEEKDAYS.values()
    for day, names in enumerate(days)
    for name in names
}
# Any weekday, as a pattern; ``weekday`` reads a match.
WEEKDAY_PATTERN = (
    r"(?<![\w'-])(?:"
    + "|".join(
        re.escape(name) for name in sorted(_WEEKDAY_NUMBERS, key=len, reverse=True)
    )
    + r")(?![\w'-])"
)


def weekday(word: str) -> int | None:
    """The day number of a weekday name (Monday 0), any known language."""
    lowered = word.lower()
    if lowered in _CAPITAL_ONLY and not word[:1].isupper():
        return None
    return _WEEKDAY_NUMBERS.get(lowered)


def detect_language(
    text: str, prefer: str | None = None, min_words: int = _MIN_WORDS
) -> str | None:
    """Which of the known languages (``LANGUAGES``) the text most resembles.

    Args:
        text: A chunk of the document, or an item's text
        prefer: The language that wins a tie. Related languages share many
            function words (Spanish and French share "de", "la", "que", "en"),
            so a short item can score the same in both; its document's
            language is then the likelier one
        min_words: Fewer words than this get no verdict

    Returns:
        A language code, or None if none of them reached the threshold
    """
    words = [w.lower() for w in _WORD_RE.findall(text)]
    if len(words) < min_words:
        return None

    best: tuple[float, str] | None = None
    for lang, stop in STOP_WORDS.items():
        share = sum(1 for w in words if w in stop) / len(words)
        tie_won = best is not None and share == best[0] and lang == prefer
        if share >= _HIT_THRESHOLD and (best is None or share > best[0] or tie_won):
            best = (share, lang)

    return best[1] if best else None
