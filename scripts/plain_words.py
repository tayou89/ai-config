"""Tell whether a message asks the user to decide, and list the names in it the user never wrote.

Decision questions written at the end of a reply confused the user when they
named items by labels the session had coined (the 12-01 secret-read tab's five
lines, 2026-11-29 rule reviews): nothing checked a reply that asks in prose,
since the plain-words checks ran only on the desktop app's next-step box and
question dialog. A machine judge of which names are plain was not reliable
(plan-plain-words-closing, 2026-12-01), so this module only collects clues for
the session that wrote the question: whether the text asks a decision, and
which names in it never appear in the user's own words. It reads plain text,
so any AI tool's hook can call it.
"""

from __future__ import annotations

import re

CLOSING_TAIL_LIMIT = 1500
_NAME_TEXT_LIMIT = 4000
_QUOTED_SPANS = (
    re.compile(r"```.*?(?:```|\Z)", re.DOTALL),
    re.compile(r"`[^`\n]*`"),
    re.compile(r"(?m)^\s*>.*$"),
    re.compile(r"[\"“][^\"”\n]{0,120}[\"”]"),
    re.compile(r"‘[^’\n]{0,120}’"),
    re.compile(r"(?<![A-Za-z0-9])'[^'\n]{1,120}'(?![A-Za-z0-9])"),
    re.compile(r"「[^」\n]{0,120}」"),
)
_DECISION_ASK = re.compile(
    r"(?:할|될|볼|드릴|갈|둘|맡길|진행할|고칠|넣을|바꿀|합칠|열|맞을|괜찮을|좋을|원하실|하실|옮길|지울|쓸|살릴|돌릴|미룰|시작할|설치할|추가할|켤|끌|만들|보낼|맡을)까요"
    r"|(?:하|되|괜찮으|좋으|원하)실까요"
    r"|(?:할지|맞는지|괜찮은지|좋을지|될지)[^.?\n]{0,30}(?:알려|말씀|답해|정해|골라)\s?주"
    r"|(?:정해|골라|답해)\s?주(?:세요|십시오|시고|셔야|시면|실\s?수)"
    r"|(?:라고|이라고)\s?(?:답해|말씀해)?\s?(?:주시면|하시면)"
    r"|맡겨\s?주셔야|정해\s?주실\s?(?:것|일)(?!\s?(?:은|는|이|이나)?\s?(?:없|아직\s?없))|맞나요|맞습니까"
    r"|승인(?:해)?\s?(?:부탁|주시|주세요|주십시오)"
    r"|동의하(?:시나요|십니까)|괜찮으신가요|하시겠(?:어요|습니까)"
    r"|\b(?:shall I|should I|do you want me to|would you like me to)\b",
    re.IGNORECASE,
)
_NAME_SPANS = (
    re.compile(r"\*\*([^*\n]{2,40}?)\*\*(?!\s?:)"),
    re.compile(r"[\"“]([^\"”\n]{2,30})[\"”]"),
    re.compile(r"「([^」\n]{2,30})」"),
    re.compile(r"`([^`\n]{2,40})`"),
)
_NAME_SUFFIXES = ("장치", "도구", "탭", "세션", "검사", "모드")
_PLAIN_WORD = re.compile(r"[가-힣A-Za-z0-9]{1,30}")
_TRAILING_PUNCTUATION = re.compile(r"[^가-힣A-Za-z0-9]+$")
_CASE_PARTICLES = ("으로", "로", "을", "를", "이", "가", "은", "는", "의", "에", "와", "과", "도", "만")
_TRAILING_PARTICLES = re.compile(rf"(?:{'|'.join(_CASE_PARTICLES)})+$")
_PARTICLE_ENDING = (*_CASE_PARTICLES, "면", "고", "서", "든")
_PRECEDING_WORDS = 2
_LEADING_PLAIN_WORDS = re.compile(
    r"^(?:(?:이|그|저|그때|그런데|그래서|또|이제|다른|새|각|모든|한|두|이번|지금|같은|앞의|위|아래)\s)+"
)
_NOT_A_NAME = re.compile(rf"[.。!?]$|(?:다|요)$|^(?:{'|'.join(_CASE_PARTICLES)})\s|^(?:또는|그리고|정하실\s?것|추천)$")
_HEADING_LINE = re.compile(r"(?m)^\s*(?:#+\s.*|\*\*[^*\n]+\*\*\s*)$")
_SPACES = re.compile(r"\s+")


def asks_decision(message: str) -> bool:
    return bool(_DECISION_ASK.search(_remove_quoted(message)[-CLOSING_TAIL_LIMIT:]))


def list_unshared_names(texts: list[str], user_texts: list[str], limit: int) -> list[str]:
    said = _normalize(" ".join(user_texts))
    names = [name for text in reversed(texts) for name in _list_names(text[-_NAME_TEXT_LIMIT:])]
    unshared = [name for name in dict.fromkeys(names) if _normalize(name) not in said]

    return unshared[:limit]


def _list_names(text: str) -> list[str]:
    prose = _HEADING_LINE.sub(" ", text)
    spans = [match.group(1) for pattern in _NAME_SPANS for match in pattern.finditer(prose)]
    cleaned = [
        _LEADING_PLAIN_WORDS.sub("", name.strip().rstrip(":：").strip())
        for name in [*spans, *_list_suffix_names(prose)]
    ]

    return [name for name in cleaned if name and name not in _NAME_SUFFIXES and not _NOT_A_NAME.search(name)]


def _list_suffix_names(text: str) -> list[str]:
    words = text.split()
    names = []

    for index, word in enumerate(words):
        core = _TRAILING_PARTICLES.sub("", _TRAILING_PUNCTUATION.sub("", word))

        if _PLAIN_WORD.fullmatch(core) and core.endswith(_NAME_SUFFIXES):
            names.append(" ".join([*_list_preceding_words(words[:index]), core]))
    return names


def _list_preceding_words(words: list[str]) -> list[str]:
    preceding: list[str] = []

    for word in reversed(words[-_PRECEDING_WORDS:]):
        if _PLAIN_WORD.fullmatch(word) and not word.endswith(_PARTICLE_ENDING):
            preceding.insert(0, word)
        else:
            break
    return preceding


def _remove_quoted(text: str) -> str:
    prose = text

    for pattern in _QUOTED_SPANS:
        prose = pattern.sub(" ", prose)
    return prose


def _normalize(text: str) -> str:
    return _SPACES.sub("", text).lower()
