"""Mask the secrets in a text kept or sent as prose: the question log, a mail's title, a hook's notice.

The question log and the shared secret rules each had their own masking, so a fix to one never reached the other: the
decision mail missed "비밀번호를 hunter2로 바꿨다", and the question log's masking broke the shared rules' marks and
read nested JSON wrongly (plan-mask-merge, 2026-12-23). This module is the one masking for prose. It runs the shared
rules (secret_text) on the text as written first, so JSON is read before any prose step changes it; then the label
rules the question log installed on 2026-12-21, with named rules that show prose again. Marks an earlier masking left
are kept as they are, so masking a masked text changes nothing.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import NamedTuple

from secret_text import MASK_MARK_PATTERN, MASK_PREFIX, list_record_spans

MASKED_ANSWER = "[masked: answer to a question about a secret]"
MASK = "[masked]"
# Marks an earlier masking left are written as stand-ins while the label rules run: each ASCII character of the mark
# becomes the character this far into the last private-use plane, which no rule reads as a space or a value's end,
# so a mark stays one word of the same length (reviews of the plan, 2026-12-23).
_STAND_IN_BASE = 0x100000
_ASCII_END = 128
_STAND_IN_TABLE = {code: _STAND_IN_BASE + code for code in range(_ASCII_END)}
_MARK_TABLE = {_STAND_IN_BASE + code: code for code in range(_ASCII_END)}
_STAND_INS = f"{chr(_STAND_IN_BASE)}-{chr(_STAND_IN_BASE + _ASCII_END - 1)}"
# The second brain hands "[masked]" over as this character before it masks a text again (vault_copies.py).
_HANDED_MARK = "\x01"
_MARK_CHARACTERS = f"[{_STAND_INS}{_HANDED_MARK}]"
_MARK_CHARACTER_PATTERN = re.compile(_MARK_CHARACTERS)
_STAND_IN_PATTERN = re.compile(f"[{_STAND_INS}]")
_PRIVATE_PLANES_PATTERN = re.compile("[\U000f0000-\U0010ffff]")
_FIRST_PRIVATE_BLOCK = 0xF0000 // _ASCII_END
_PRIVATE_BLOCK_END = 0x110000 // _ASCII_END
_MARK_PATTERN = re.compile(
    f"{re.escape(MASKED_ANSWER)}|{re.escape(MASK)}|{MASK_MARK_PATTERN.pattern}|{re.escape(_HANDED_MARK)}"
)
_WHOLE_MARKS = frozenset({MASKED_ANSWER.translate(_STAND_IN_TABLE)})
_SHORT_MARKS = frozenset({MASK.translate(_STAND_IN_TABLE), _HANDED_MARK.translate(_STAND_IN_TABLE), _HANDED_MARK})
_MARK_OPENING = MASK_PREFIX[0].translate(_STAND_IN_TABLE)
_MARK_CLOSING = ">".translate(_STAND_IN_TABLE)
_SECRET_WORDS = (
    r"password|passwd|passphrase|pwd|secret|token|api[_ -]?key|access[_ -]?key|client[_ -]?secret|"
    r"private[_ -]?key|authorization|otp|비밀번호|비번|암호|토큰|비밀값|비밀\s?키|접속\s?키|인증\s?번호|인증\s?코드"
)
_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"),
    re.compile(r"(?i)\bbearer\s+\S+"),
    re.compile(r"(?i)\bbasic\s+[A-Za-z0-9+/=]{8,}"),
    re.compile(r"://[^/\s:@]+:[^/\s@]+@"),
    re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{6,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat|glpat|xox[abpors])[-_][A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
)
_LONG_SECRET_PATTERNS = (
    re.compile(r"\b[A-Za-z0-9+/_-]{40,}={0,2}"),
    re.compile(r"\b[0-9a-fA-F]{32,}\b"),
)
_LABEL_WORD = re.compile(rf"(?i)(?:{_SECRET_WORDS})")
_LABEL_QUOTES = "\"'"
_WORD_GROUP = "word"
_CONNECTOR_GROUP = "connector"
_VALUE_GROUP = "value"
# The label rule installed on 2026-12-21 is the base: a label, then ["']?\s*(?:[:=]|은|는|이|가|으로|로)?\s*["']?\s*,
# then the value [^\s"',]+, all masked. Each run of spaces is read whole here, through a lookahead and a
# backreference, since a value never starts with a space; the installed pattern found the same matches but went back
# through the run one space at a time, 0.3 s after a label and 8,000 spaces and growing with the square of the run.
# A value that is itself a key glued to the label (password1:, secretKey:, "password1":, password:=), a key that
# holds another label (secret: (password: X), api_key: secret_key= X), or another label (토큰은 비밀번호가, token
# password) is followed by the real value, which the installed rule left shown; the pattern takes that next word
# along as a nested value, which is always masked. A next word that is a label or key with a value of its own
# (dbPassword: X, access_token = X, 관리자비밀번호는 X, 비밀번호를 X로, password1: X, otp 1234), or the first word of
# a label of two words (api key=X), is left to the next match, which masks that value as the installed rule and the
# later steps do; a word longer than any key is left too, so no label inside it is swallowed. The lookaheads read at
# most that many characters of a word, then the run of spaces after it once.
_VALUE_CHARACTER = r"[^\s\"',]"
_INNER_KEY_GROUP = "inner_key"
_NESTED_GROUP = "nested"
_LONGEST_NESTED_VALUE = 60
_SHORT_WORD = rf"(?={_VALUE_CHARACTER}{{1,{_LONGEST_NESTED_VALUE}}}(?!{_VALUE_CHARACTER}))"
_GLUED_KEY = rf"(?:(?<![\s\"':=은는이가로]){_VALUE_CHARACTER}*[\"']?|(?<=[은는이가로:=]))[:=](?!{_VALUE_CHARACTER})"
_LABEL_AS_VALUE = rf"(?:{_SECRET_WORDS})(?:은|는|이|가|을|를|으로|로|[:=])?(?!{_VALUE_CHARACTER})"
_KEY_WITH_LABEL = rf"{_SHORT_WORD}{_VALUE_CHARACTER}*?(?:{_SECRET_WORDS}){_VALUE_CHARACTER}*[:=](?!{_VALUE_CHARACTER})"
# What the installed rule and the two later steps read after a label before its value.
_LABEL_ENDING = r"(?:[:=]|값(?:은|는|이|가|을|를|으로|로)?|은|는|이|가|을|를|도|만|에서|에|와|과|의|으로|로)"
_LABEL_WITH_OWN_VALUE = (
    rf"{_VALUE_CHARACTER}*?(?:{_SECRET_WORDS})(?:{_LABEL_ENDING}|{_VALUE_CHARACTER}*[:=])?(?!{_VALUE_CHARACTER})"
    rf"[\"']?(?=(?P<own_first_spaces>\s*))(?P=own_first_spaces)[\"']?(?=(?P<own_second_spaces>\s*))(?P=own_second_spaces)"
    rf"{_VALUE_CHARACTER}"
)
# The labels of two words with a space between them (api key, Client Secret, 인증 번호), which start in one word
# and end in the next; the installed rule reads them whole, with their value however it is joined (api key=X).
_SPACED_LABELS = "|".join(
    word.replace("[_ -]?", " ").replace(r"\s?", r"\s")
    for word in _SECRET_WORDS.split("|")
    if "[_ -]?" in word or r"\s?" in word
)
# A word that is only what an earlier masking left of a nested value (db then a mark, a mark in brackets) is not
# one; letters or digits after a mark are (a mark then hunter2), so they are masked (review of the code, 2026-12-23).
_PRIOR_NESTED_MARK = rf"[(\[*`]*[A-Za-z0-9_.-]*{_MARK_CHARACTERS}+[)\]*`“”‘’「」『』]*(?!{_VALUE_CHARACTER})"
_NESTED_VALUE = (
    rf"{_SHORT_WORD}(?!{_PRIOR_NESTED_MARK})(?!{_LABEL_WITH_OWN_VALUE})(?!{_VALUE_CHARACTER}*?(?:{_SPACED_LABELS}))"
    rf"(?P<{_NESTED_GROUP}>{_VALUE_CHARACTER}+)"
)
_LABEL_VALUE_PATTERN = re.compile(
    rf"(?i)(?P<{_WORD_GROUP}>{_SECRET_WORDS})"
    rf"(?P<{_CONNECTOR_GROUP}>[\"']?(?=(?P<first_spaces>\s*))(?P=first_spaces)(?:[:=]|은|는|이|가|으로|로)?"
    rf"(?=(?P<second_spaces>\s*))(?P=second_spaces)[\"']?(?=(?P<third_spaces>\s*))(?P=third_spaces))"
    rf"(?:(?=(?P<{_INNER_KEY_GROUP}>{_GLUED_KEY}|{_LABEL_AS_VALUE}|{_KEY_WITH_LABEL})))?"
    rf"(?P<{_VALUE_GROUP}>{_VALUE_CHARACTER}+)"
    rf"(?({_INNER_KEY_GROUP})(?:(?=(?P<nested_spaces>[\"']?[:=]?[ \t]+[\"']?))(?P=nested_spaces){_NESTED_VALUE})?)"
)
# Two additions mask what the base rule left: the word after "값" (토큰 값은 X, 비밀번호값 "X"), and the word after
# a particle the base rule lacks (비밀번호를 X로, 비밀번호를 'X'로), except after a token's label, where 토큰을 is mostly
# prose.
_VALUE_WORD_PATTERN = re.compile(
    rf"(?i)(?P<{_WORD_GROUP}>{_SECRET_WORDS})"
    rf"(?P<{_CONNECTOR_GROUP}>[ \t]?값(?:은|는|이|가|을|를|으로|로)?[ \t]*(?:[:=][ \t]*)?(?<=[ \t:=])[\"']?)"
    rf"(?P<{_VALUE_GROUP}>{_VALUE_CHARACTER}+)"
)
_PARTICLE_VALUE_PATTERN = re.compile(
    rf"(?i)(?P<{_WORD_GROUP}>(?!token|토큰)(?:{_SECRET_WORDS}))"
    rf"(?P<{_CONNECTOR_GROUP}>(?:을|를|도|만|에서는|에서|에는|에도|에만|엔|에|와|과|의)[ \t]+[\"']?)"
    rf"(?P<{_VALUE_GROUP}>{_VALUE_CHARACTER}+)"
)
# A masked span is shown again only when one of these names a prose shape that the masking cut out of the
# second-brain lessons, the reviews, and the master's checks; none of them asks whether a value looks secret.
_RULE_LABEL = "label word"
_RULE_CONNECTOR = "connector"
_RULE_PARTICLE = "particle"
_RULE_LISTED_WORD = "listed word"
_RULE_COUNTER = "counter"
_RULE_ENCRYPTION = "encryption"
_RULE_TOKEN_COUNT = "token count"
_RULE_MARKS = "marks"
_RULE_MARKDOWN_LINK = "markdown link"
_RULE_GLUED_WORD = "glued word"
_RULE_PACKAGE_VERSION = "package version"
_RULE_WIKILINK = "wikilink"
_RULE_FILE_NAME = "file name"
_RULE_CODE_KEY = "code key"
_RULE_MARK = "mark"
_RULE_GLUED_ENDING = "glued ending"
_RULE_COUNTED_TOKEN = "counted token"
_RULE_QUOTED_LABEL = "quoted label"
_PROSE_NOUNS = (
    "파일|관리자|관리|사용자|사용량|사용|변경|저장|입력|대화|감시|처리|직접|검사|보호|함께|단어|도움말|필요|필수|노출|"
    "명령|정책|규칙|출력|폴더|로그인|도구|생성|문구|인증|자체|문장|다음|기록|재설정|설정|확인|분실|만료|길이|"
    "조건|형식|유출|공유|전달|요구|화면|목록|대신|복잡도|강도|힌트|초기화|가리기|가림|읽기|넣기|찾기|바꾸기|"
    "옮기기|만들기|정하기|보내기|받기|쓰기|이름표|질문|교훈|항목|필드|오류|실패|검증|값|수|세션|표면|비서|요약|"
    "한도|기준|방식|부족|교체|발급|갱신|회전|"
    # Nouns the masking cut out of the notes and the second brain's lessons, 2026-12-23 (plan-mask-merge appendix).
    "권한|종류|기능|인식|합계|접속|단가|모델|쿼리|린트|제외|복사|확장|코드|안내|비중|노트북|브라우저|비교|대부분|시도|시험|구간|재인증|근처|내용|사람|지문|부근|차단|단독|제거|출처|환산식|환산|중간|정규식|워크플로|복제|해제|분류|가정|측정|감소량|감소|참조|배분|부품|채팅|무게|자리|전체|응답|해시|서버|설계|로그|표식|조합|재요청|격리|에이전트|단위|원문|반환|쓰임|호출|연결|별도|복구|수정|선택|보관|묶음|결정|결과|처음|정리|원본|공통값|누출|패턴|일부|예산|자동|저장소|무효|소셜|추출|접근|공식|비용|숫자|계획|낭비|전부|열쇠|포함|개인|캐시|본보기|관련|내보내기|유지|개수|커밋|판단|대기|제안|차이|주간|회수|삭제|요금|소비처|산식|누락|조각|클립보드|거절|경로|규모|계정|개발|추가|정의|구분|수치|분리|점검|존재|디스크|시각|소개|영어|주인|폐기|부분|대역|치환|하나|동시|실제|통째|제한"
)
_PROSE_ENDINGS = (
    "에서|에게|으로|까지|부터|처럼|보다|마다|이나|이랑|하고|하다|한다|했다|하면|하는|하려면|하려고|해야|해서|하기|"
    "하지|합니다|했습니다|해요|하세요|됩니다|됐다|되다|된다|되면|되는|이다|입니다|이에요|예요|이라|이고|이며|"
    "인데|이면|이죠|할까요|될까요|합니까|됩니까|입니까|인가요|인지|하는지|되는지|했는지|됐는지|했던|됐던|하던|되던|"
    "였습니다|이었습니다|였다|이었다|은|는|이|가|을|를|도|만|의|에|로|와|과|나|랑|한|할|해|함|했|된|됨|될|돼|"
    "께서|에는|에서는|으로는|로는|에도|에만|에서도|부터는|까지는|이라는|라는|이라고|라고|이라면|라면|이었고|였고|만으로|만으로는|만큼|씩|대로|라"
)
_PROSE_ENDING = re.compile(rf"(?:{_PROSE_ENDINGS})(?:은|는|도|만|을|를|이|가|요)?")
_PROSE_KOREAN_FORM = re.compile(rf"(?:{_PROSE_NOUNS})(?:{_PROSE_ENDING.pattern})?")
_PROSE_KOREAN_WORDS = frozenset(
    "바꾸면 바꿨다 바꿀 바꿔 바꿔야 바꾼 바꾸고 바꾼다 바뀌면 바뀌었다 없음 없이 없는 없다 없으면 "
    "없습니다 없어 없고 없었습니다 넣고 넣은 넣는 넣어 넣을 넣는다 맞지 맞는 맞으면 맞다 틀리면 틀렸다 틀린 틀려 "
    "잊었다 잊으면 잊은 잊었을 모르면 모른다 모르는 같은 같이 같다 있는 있으면 있다 있음 있고 오지 온다 "
    "오면 받는 받으면 보낸다 쓰는 쓴다 묻는 남지 남는 남기지 섞일 섞인 달라질 다르면 가리지 "
    "가린 가려 가린다 가려진 읽는 읽어 정한다 만든다 찾는 아닙니다 아니다 아니면 아닌 등 칸 창 탭 든 "
    "그대로 바꿀까요 넣을까요 있는지 없는지 맞는지 아끼려면 아낀다 줄인다 줄이면 줄이고 줄일 거둬집니다 빠뜨리지 셉니다 센다 한 "
    # Words the masking cut out of the notes and the second brain's lessons, 2026-12-23 (plan-mask-merge appendix); a
    # word of one syllable is read only after a space (see _is_prose_word).
    "약 더 두 이 그 다 못 맥 앱 판 식 몫 건 합 밖 표 답 준 긴 다시 이미 따로 모두 반드시 먼저 지금 역시 많이 크게 자주 완전히 끝까지 새로 어떤 어느 다른 대한 등의 남짓 미만 최대 매주 그보다 뚜렷이 하나하나 넘는 새게 새면 새지 새더라도 거두기 가르게 들어 들고 들었을 들어가기 늘어남 늘어난 늘었고 늘지 고친 나눈 나누지 나뉘어 고르게 드는 든다고 있어야 있어 있을 있습니다 막기 막는 막음 맞다고 줄면 줄은 줄어든 줄지만 찍힌 아니고 아니지만 만든 만들고 만들거나 만들므로 싣지 실릴 실리지 두지 두고 다룰 생기면 읽을 읽게 읽거나 잃으면 잃은 보일 보이지 보이는 견주지 권하지 풀기 묻게 커지고 지키고 적을 적었다고 세는 세지 받고 걸어 걸지 보고 넣으신 넣으셨을 넣지 붙여 지우며 지우기 지움 지우지 가렸고 가리고 가리는 발급받아 쪼개기 빼는 빼고 내려 미루고 바꾸지 바꿔도 다르다고 달라 달라도 빠졌고 잘린 잡히지 얻으면 남음 놓치는 놓이는 낮추는 셌지만 쓰므로 같으므로 나오므로 오는지를 오는지는 없는지도 사용하거나 찾거나 정리하는 거르는 복사하지 복사해서 반환하지 호출해 혼용돼 복제되는 선택되는지 가정한 배분한 제한한다는 제가 둘은 건이 수만큼 대입인 입력용 비교조차 보내기뿐 발송뿐 잔존 과소 받는다 받아 받을".split()
)
_PROSE_NAMES = re.compile(rf"(?:Claude|GitHub|Codex|Gemini|\.env)(?:{_PROSE_ENDING.pattern})?")
_PROSE_ENGLISH_WORDS = frozenset(
    "an the is are was were be for to of in on at by as and or with from that this it not no must "
    "should will can may manager managers policy policies rule rules reset change changed "
    "changes field fields prompt prompts required protected protection hash hashes input login file files "
    "store stored storage auth authentication strength length expiry expired leak leaks leaked hint hints "
    "entry screen dialog question questions label labels value values check checks error errors "
    "budget expiration revocation santa command code codes rotation scanning".split()
)
_ENDING_GROUP = "ending"
_ENGLISH_WITH_ENDING = re.compile(rf"(?P<english>[A-Za-z]+)(?P<{_ENDING_GROUP}>[가-힣]*)")
_GLUED_PROSE_WORDS = frozenset(
    "passwords passwordless password-protected password's tokens tokenizer tokenizers tokenize tokenized "
    "token_count max_tokens secretary secrets hotpot footpath rootpath".split()
)
_LONE_PARTICLES = frozenset(
    "을 를 도 만 에 에서 의 와 과 에게 까지 부터 처럼 보다 이나 나 랑 이랑 하고 에는 에도 에만 엔 에서는".split()
)
# Endings glued to a label that stands as its own word (토큰당, 토큰이라는, 비밀값으로는), read with the syllable the
# label rule took as its connector.
_GLUED_ENDINGS = frozenset(
    {
        "과",
        "당",
        "도",
        "를",
        "만",
        "별",
        "씩",
        "에",
        "엔",
        "와",
        "을",
        "의",
        "인",
        "까지",
        "로는",
        "만큼",
        "부터",
        "어치",
        "에게",
        "에는",
        "에도",
        "에만",
        "에서",
        "이고",
        "이나",
        "이다",
        "이라",
        "이며",
        "이면",
        "인데",
        "인지",
        "짜리",
        "까지로",
        "만으로",
        "에서는",
        "으로는",
        "이라고",
        "이라는",
        "이라면",
        "이었고",
        "이었다",
        "만으로는",
    }
)
_ENDING_FOLLOWERS = frozenset({"", ","})
# A question that names a label only inside one of these, a code or document file's name, or a count of tokens used
# asks for no secret, so the answer after it is masked as prose rather than whole (2026-12-21 follow-up row). Plural
# names (passwords, tokens) and names a credential's header or field may carry (authorization_header) still ask.
_NAMES_WITHOUT_SECRET = frozenset(
    {
        "footpath",
        "hotpot",
        "max_tokens",
        "rootpath",
        "secretary",
        "token_count",
        "tokenize",
        "tokenized",
        "tokenizer",
        "tokenizers",
    }
)
_NAME_CHARACTERS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.#/-")
_DOCUMENT_FILE_NAME = re.compile(r"[\w./#-]*\.(?:py|ts|tsx|js|md|sh|rs|go)(?:#L\d+)?")
_USAGE_TOKEN_LABELS = frozenset({"토큰", "token"})
_USAGE_BEFORE = re.compile(
    r"(?<![\w.,-])(?:\d+(?:,\d{3})*(?:\.\d+)?(?:[kKmM]|만|천)?|입력|출력|생각|캐시|추론|입출력|디자인|남은|총)[ \t]?$"
)
# A token's value asked after the label (토큰 값을, token value) is a secret, whatever count comes before it.
_TOKEN_VALUE_AFTER = re.compile(r"(?:[ \t]?값(?:은|는|이|가|을|를|으로|로|도|만)?(?![가-힣])|[ \t]value\b)")
_USAGE_AFTER = re.compile(
    r"(?:[은는이가을를의도][ \t]?|[ \t])?"
    r"(?:사용량|개수|수|낭비|비용|요금|한도|단가|예산|소비|절약|감소|증가|길이|요약|자동|당|별|씩|어치|만큼|짜리|"
    r"usage|counts?|budget|limits?|costs?)"
    r"(?:은|는|이|가|을|를|의|도|만|에|로|으로|과|와)?(?![가-힣A-Za-z])"
)
_USAGE_AFTER_WINDOW = 24
_SERVICE_BEFORE = re.compile(
    r"(?:(?i:github|gitlab|slack|figma|notion|discord|telegram|oauth2?|google|openai|anthropic|npm|aws|vercel|"
    r"cloudflare)|봇|웹훅|배포|\b[A-Z][A-Za-z0-9]*)[ \t]?$"
)
_COUNTED_TOKEN_LABEL = "토큰"
_NUMBER_BEFORE = re.compile(r"(?<![\w.,-])\d+(?:,\d{3})*(?:\.\d+)?(?:[kKmM]|만|천)?$")
_COUNTER_VALUE = re.compile(
    rf"(?:\d{{1,4}}|\d{{1,3}}[.~-]\d{{1,3}})(?:단계|자리|번째|번|배|분|초|글자|자|개|회|가지|종류|시간|일)(?:{_PROSE_ENDING.pattern})?"
)
_ENCRYPTION_LABEL = "암호"
_ENCRYPTION_FORM = re.compile(rf"화(?:{_PROSE_ENDING.pattern}|{_COUNTER_VALUE.pattern})?")
_COUNTED_LABELS = frozenset({"token", "토큰"})
_TOKEN_QUALIFIER = re.compile(
    r"(?:\b[A-Z]{2,}|\b(?i:mfa|otp|totp|hotp|api|auth|access|refresh|session|bearer|secret|login|temp|personal)|"
    r"인증|보안|세션|접근|액세스|갱신|리프레시|로그인|접속|일회용|임시|개인용?)[ \t]$"
)
_QUALIFIER_WINDOW = 16
_NAME_JOINERS = "._-"
# Longest first, so a connector ending in 으로 is not read as 로.
_LABEL_SEPARATOR_SYLLABLES = ("으로", "은", "는", "이", "가", "로")
_TOKEN_COUNT = re.compile(r"(?P<number>\d[\d,]*)(?P<unit>[kKmM]|만|천)?(?P<particle>[가-힣]*)")
_COUNT_UNIT_GROUP = "unit"
_COUNT_PARTICLE_GROUP = "particle"
_SPACED_COUNT_PARTICLES = frozenset({"으로", "까지", "이", "가", "에서", "이면"})
_SUBJECT_COUNT_PARTICLES = frozenset({"을", "를", "까지"})
_UNIT_COUNT_PARTICLES = frozenset({"", "을", "를"})
_SUBJECT_CONNECTORS = frozenset({"이", "가"})
_COUNT_WORD_AFTER = re.compile(r"[ \t]+(?:넘|제한|허용|멈|초과|줄|늘|남|요약|한도|이내|이하|이상)")
_ASSIGNING_MARKS = ":=\"'"
_VALUE_WORD = "값"
_ASSIGNED_RULES = frozenset({_RULE_GLUED_WORD, _RULE_CODE_KEY, _RULE_MARK, _RULE_QUOTED_LABEL})
_MARKS_VALUE = re.compile("[-\u2013\u2014\u2192\u2190/|\u00b7>]{1,3}")
_MARKDOWN_LINK_VALUE = re.compile(r"\[[^\]\s]+\]\([^)\s]+\)[가-힣]*")
_LINK_HEAD_GROUP = "head"
_MARKDOWN_LINK_TAIL = re.compile(rf"(?P<{_LINK_HEAD_GROUP}>[^\]\s]*)\]\([^)\s]+\)[가-힣]*")
_OPEN_MARKDOWN_LINK = re.compile(r"\[[^\]\n]*$")
_LINK_TARGET_GROUP = "target"
_WIKILINK_BEFORE = re.compile(rf"\[\[(?P<{_LINK_TARGET_GROUP}>[^\[\]\n]*)$")
_WIKILINK_END = re.compile(r"\]\][가-힣]*$")
_WIKILINK_JOINERS = re.compile(r"[-_/]+")
_LINK_BRACKETS = "[]"
_PACKAGE_LABELS = frozenset({"token", "otp"})
_HYPHEN = "-"
_PACKAGE_NAME_BEFORE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9]*-?$")
_PACKAGE_VERSION = re.compile(rf"-?\d+(?:\.\d+)+\.?(?:{_PROSE_ENDING.pattern})?")
_FILE_NAME = re.compile(r"[A-Za-z0-9_./#-]+")
_FILE_NAME_BEFORE = re.compile(r"[A-Za-z0-9_./#-]*$")
_FILE_NAME_END = re.compile(r"(?i)\.(?:md|py|txt|json|ya?ml|sh|js|ts|toml)(?:#L\d+)?$")
_FILE_NAME_JOINERS = re.compile(r"[/_.#-]+")
_FILE_NAME_WORDS = frozenset(
    "plan plans review reviews mask masks urls url scripts script files file done notes note brief packet budget "
    "report reports test tests".split()
)
_VERSION_TAG = re.compile(r"v\d+")
_TOPIC_GROUP = "topic"
_TOPIC_JOINERS = frozenset({"-", "_"})
_TOPIC_VALUE = re.compile(rf"(?P<{_TOPIC_GROUP}>[-_][A-Za-z0-9_-]*)(?:{_PROSE_ENDING.pattern})?")
_DATE_IN_NAME = re.compile(r"\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])")
_CODE_KEY_TAIL = re.compile(r"[\])]+(?:\.[A-Za-z_]\w*\(\)|\[\d+\])*\.?")
_SENTENCE_MARKS = ".,?!:;"
_CLOSING_PARENTHESIS = ")"
_OPENING_PARENTHESIS = "("
_WRAPPED_WORD = re.compile(
    rf"(?P<open>\*\*|\*|`|\()(?P<inner>[^*`()]+)(?P<close>\*\*|\*|`|\))(?P<{_ENDING_GROUP}>[가-힣]*)"
)
_WRAPPER_PAIRS = {"**": "**", "*": "*", "`": "`", "(": ")"}
_KOREAN_LETTER = re.compile(r"[가-힣ㄱ-ㅎㅏ-ㅣ]")
_KOREAN_SUFFIX = re.compile(r"[가-힣]+$")
_LETTERS_BEFORE = re.compile(r"[A-Za-z_]{1,20}$")
_LONGEST_PROSE_VALUE = 60
# Spans of one step in one text checked against the restore rules; a question holds a few dozen at most.
_MOST_RESTORE_CHECKS = 2000
_CONTEXT_MARKS = re.compile(r"[)\].\d]")
_GLUED_CONNECTORS = ("", "'")
_MARKDOWN_LINK_MIDDLE = "]("
_WIKILINK_CLOSE = "]]"
_FILE_EXTENSION_MARK = "."
_WRAPPER_OPENINGS = "*`("
_LONGEST_NAME = 200
_INSERTED = -1
_SHOWN = 0
_HIDDEN = 1
_WRITTEN_MARK = 2
_STATE_RUN = re.compile(rb"\x00+|\x01+|\x02+")
_COUNT_END_CHARACTERS = frozenset("0123456789kKmM만천")
_ALNUM_RUN = re.compile(r"[^\W_]+")
_LOOK_BACK = 100


class _Piece(NamedTuple):
    """Part of a found span: shown under a named rule, or masked when rule is None."""

    start: int
    end: int
    rule: str | None


class _Kept(NamedTuple):
    """One span's split, its places counted from the span's start, and its rendering."""

    pieces: tuple[_Piece, ...]
    rendered: str


_Decider = Callable[[re.Match[str]], tuple[_Piece, ...]]
_Check = tuple[str, Callable[[re.Match[str]], bool]]


def mask_prose(text: str) -> str:
    """Mask what the shared rules find in the text as written and what the question log's installed rule masked, plus
    Stripe keys (sk_live_, sk_test_), AWS session keys (ASIA), and the word after a key or a label it took for the
    value, after "값", or after a particle it lacked; then show again only a span one of the named prose rules
    recognizes (see _find_restore_rule). Marks an earlier masking left stay as they are."""
    protected = _protect_marks(text)

    if protected is None:
        return MASK
    else:
        spans = _list_first_spans(text)

        if spans:
            return _write_marks(text, _trace_masked_spans(protected.text, spans, len(text)))
        else:
            return _restore_marks(_mask_steps(protected.text), protected)


def list_masked_spans(text: str) -> list[tuple[int, int]]:
    """The parts of text that mask_prose writes as marks, as non-empty (start, end) places in order, one for each mark
    it adds, so _write_marks(text, list_masked_spans(text)) == mask_prose(text). They never overlap but may touch,
    where two marks stand side by side. The second brain reads them to put back the quotes and line breaks a mark
    took with a secret, where it had to guess (plan-knowhow-stage3b-redo, 2026-12-31)."""
    protected = _protect_marks(text)

    if protected is None:
        return [(0, len(text))]
    else:
        return _trace_masked_spans(protected.text, _list_first_spans(text), len(text))


def _write_marks(text: str, spans: list[tuple[int, int]]) -> str:
    """The text with each span, given in order and apart, written as one mark."""
    parts: list[str] = []
    last = 0

    for start, end in spans:
        parts.append(text[last:start])
        parts.append(MASK)
        last = end
    parts.append(text[last:])
    return "".join(parts)


def asks_for_secret(question: str) -> bool:
    """Whether a question asks for a secret, so the answer after it is kept only as a mark: any label that is not
    inside a listed name without a secret, a code or document file's name, or a count of tokens used with no service
    or credential named before it (토큰 사용량, 40만 토큰, but not GitHub 토큰 사용, secrets.json, GITHUB_TOKEN)."""
    return any(not _is_label_without_secret(found) for found in _LABEL_WORD.finditer(question))


def _is_label_without_secret(found: re.Match[str]) -> bool:
    name = _read_name_around(found)

    return (
        name.lower() in _NAMES_WITHOUT_SECRET
        or _DOCUMENT_FILE_NAME.fullmatch(name) is not None
        or _is_usage_token(found)
    )


def _read_name_around(found: re.Match[str]) -> str:
    """The run of name characters the label stands in, at most a name's length on each side."""
    text = found.string
    start = found.start()
    end = found.end()

    while start > max(0, found.start() - _LONGEST_NAME) and text[start - 1] in _NAME_CHARACTERS:
        start -= 1
    while end < min(len(text), found.end() + _LONGEST_NAME) and text[end] in _NAME_CHARACTERS:
        end += 1
    return text[start:end]


def _is_usage_token(found: re.Match[str]) -> bool:
    """A token label standing apart from a name (not mytoken, oauth2token) or right after a count (12k토큰), with no
    value asked after it, no qualifier or service before it, and a count before or a usage word after it."""
    window = found.string[max(0, found.start() - _QUALIFIER_WINDOW) : found.start()]
    after = found.string[found.end() : found.end() + _USAGE_AFTER_WINDOW]
    is_glued_before = window[-1:] != "" and window[-1:] in _NAME_CHARACTERS and _NUMBER_BEFORE.search(window) is None
    is_glued_after = after[:1] != "" and after[:1] in _NAME_CHARACTERS

    return (
        found.group().lower() in _USAGE_TOKEN_LABELS
        and not is_glued_before
        and not is_glued_after
        and _TOKEN_VALUE_AFTER.match(after) is None
        and _TOKEN_QUALIFIER.search(window) is None
        and _SERVICE_BEFORE.search(window) is None
        and (_USAGE_BEFORE.search(window) is not None or _USAGE_AFTER.match(after) is not None)
    )


class _ProtectedText(NamedTuple):
    """A text with its marks in stand-in characters, and the table that moves back the text's own characters of the
    stand-ins' range, which were moved first to a range the text does not use, so no rule reads them as a mark."""

    text: str
    moved_back: dict[int, int]


class _Traced(NamedTuple):
    """A text the steps changed, with the place in the original text of each character it kept, or for each
    character of a mark a step wrote, _INSERTED less the first place the mark hid. Every character thus stands for
    a run of the original text that starts at its place and ends where the next one's starts (length, the original
    text's, for the last), and the runs follow each other with no gap."""

    text: str
    origins: list[int]
    length: int


def _mask_steps(text: str) -> str:
    for pattern, decide in _list_mask_steps():
        text = _replace_text(text, pattern, decide)
    return text


def _trace_masked_spans(text: str, spans: list[tuple[int, int]], length: int) -> list[tuple[int, int]]:
    """Runs the steps keeping each character's original place, then masks every character they left whose place is
    in a first span, joined with the marks next to it, so the output hides at least what the steps and the shared
    rules each hide, and the steps still read a label inside a value a shared rule found (review of the code,
    2026-12-23). mask_prose takes the same steps without the places for a text with no first span."""
    traced = _Traced(text, list(range(length)), length)
    hidden = bytearray(length) + bytes([_WRITTEN_MARK]) * (length + 1)

    for pattern, decide in _list_mask_steps():
        traced = _replace(traced, pattern, decide)
    for start, end in spans:
        hidden[start:end] = bytes([_HIDDEN]) * (end - start)
    return _list_marked_runs(traced, hidden)


def _list_marked_runs(traced: _Traced, hidden: bytearray) -> list[tuple[int, int]]:
    """A first span's characters become one mark, joined with a step's mark right before or after them; two marks
    the steps wrote side by side stay as they were. Each output character's state is read through its original
    place, the bytes of hidden after length standing for the marks a step wrote, whose places are below zero, and
    the runs of one state are found at once. A mark hides from the place its first character stands for to the
    place of the next character that is not joined with it."""
    states = bytes(map(hidden.__getitem__, traced.origins))
    marked: list[tuple[int, int]] = []
    opened: int | None = None
    last = _SHOWN

    for run in _STATE_RUN.finditer(states):
        state = run.group()[0]
        first_place = _read_place(traced.origins[run.start()])

        if state == _SHOWN:
            marked.extend([] if opened is None else [(opened, first_place)])
            opened = None
        elif state == _HIDDEN:
            opened = first_place if opened is None else opened
        else:
            starts = [_read_place(origin) for origin in traced.origins[run.start() : run.end() : len(MASK)]]
            new_marks = starts[1:] if last == _HIDDEN else starts

            marked.extend((start, end) for start, end in zip([opened, *new_marks], new_marks) if start is not None)
            opened = new_marks[-1] if new_marks else opened
        last = state
    marked.extend([] if opened is None else [(opened, traced.length)])
    return marked


def _read_place(origin: int) -> int:
    """The first place in the original text that a traced character stands for."""
    return origin if origin >= 0 else _INSERTED - origin


def _list_first_spans(text: str) -> list[tuple[int, int]]:
    """What the shared rules find, together with the secret shapes the question log masked first, merged, so a token
    both read in part ("ghp_…" and the "_tail" after it, "Basic " and its value) is masked whole. A span over a mark
    an earlier masking left is dropped, except the letters or digits glued to the mark, which no mark explains
    (reviews of the plan, 2026-12-23)."""
    marks = [(found.start(), found.end()) for found in _MARK_PATTERN.finditer(text)]
    shapes = [(found.start(), found.end()) for pattern in _SECRET_PATTERNS for found in pattern.finditer(text)]
    pieces = [
        piece for span in [*list_record_spans(text), *shapes] for piece in _list_unmarked_pieces(text, span, marks)
    ]

    return _merge_places(pieces)


def _list_unmarked_pieces(text: str, span: tuple[int, int], marks: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The span itself when it touches no mark; otherwise the runs of letters and digits in it outside the marks (the
    user name in https://user: then a mark, hunter2 glued to a mark), since a mark explains only itself."""
    inside = [(max(start, span[0]), min(end, span[1])) for start, end in marks if start < span[1] and span[0] < end]
    edges = [span[0], *[edge for place in inside for edge in place], span[1]]
    outside = [(edges[index], edges[index + 1]) for index in range(0, len(edges), 2) if edges[index] < edges[index + 1]]

    if inside:
        return [
            (found.start(), found.end()) for start, end in outside for found in _ALNUM_RUN.finditer(text, start, end)
        ]
    else:
        return [span]


def _merge_places(places: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []

    for start, end in sorted(places):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _protect_marks(text: str) -> _ProtectedText | None:
    """Each mark an earlier masking left, written in stand-in characters one for one, so no label rule reads into it
    and every place in the text stays where it was. The text's own characters of the stand-ins' range move first, one
    for one, to a range of the last two planes it does not use (review of the code, 2026-12-23); None for a text that
    uses every such range, which is no prose."""
    base = _find_free_base(text) if _STAND_IN_PATTERN.search(text) is not None else _STAND_IN_BASE

    if base is None:
        return None
    elif base == _STAND_IN_BASE:
        return _ProtectedText(_MARK_PATTERN.sub(_write_stand_ins, text), {})
    else:
        moved = text.translate({_STAND_IN_BASE + code: base + code for code in range(_ASCII_END)})
        moved_back = {base + code: _STAND_IN_BASE + code for code in range(_ASCII_END)}

        return _ProtectedText(_MARK_PATTERN.sub(_write_stand_ins, moved), moved_back)


def _find_free_base(text: str) -> int | None:
    used = {ord(character) // _ASCII_END for character in _PRIVATE_PLANES_PATTERN.findall(text)}
    free = (block for block in range(_FIRST_PRIVATE_BLOCK, _PRIVATE_BLOCK_END) if block not in used)
    block = next((block for block in free if block * _ASCII_END != _STAND_IN_BASE), None)

    return block * _ASCII_END if block is not None else None


def _write_stand_ins(found: re.Match[str]) -> str:
    return found.group().translate(_STAND_IN_TABLE)


def _restore_marks(text: str, protected: _ProtectedText) -> str:
    restored = text.translate(_MARK_TABLE)

    return restored.translate(protected.moved_back) if protected.moved_back else restored


def _list_mask_steps() -> tuple[tuple[re.Pattern[str], _Decider], ...]:
    """The steps after the first spans and the marks' stand-ins, in order, shared with the test that compares them
    with the installed rule."""
    return (
        (_LABEL_VALUE_PATTERN, _decide_label_value),
        (_VALUE_WORD_PATTERN, _decide_label_value),
        (_PARTICLE_VALUE_PATTERN, _decide_label_value),
        *((pattern, _mask_whole) for pattern in _LONG_SECRET_PATTERNS),
    )


def _replace_text(text: str, pattern: re.Pattern[str], decide: _Decider) -> str:
    if decide is _mask_whole:
        return pattern.sub(MASK, text)
    else:
        return pattern.sub(_LabelRenderer(decide).render, text)


def _replace(traced: _Traced, pattern: re.Pattern[str], decide: _Decider) -> _Traced:
    """One step over the text, keeping the original place of each character it keeps."""
    split = _mask_whole if decide is _mask_whole else _LabelRenderer(decide).split
    parts: list[str] = []
    origins: list[int] = []
    last = 0

    for found in pattern.finditer(traced.text):
        parts.append(traced.text[last : found.start()])
        origins.extend(traced.origins[last : found.start()])
        _add_pieces(traced, split(found), parts, origins)
        last = found.end()
    if last == 0 and not parts:
        return traced
    else:
        parts.append(traced.text[last:])
        origins.extend(traced.origins[last:])
        return _Traced("".join(parts), origins, traced.length)


def _add_pieces(traced: _Traced, pieces: tuple[_Piece, ...], parts: list[str], origins: list[int]) -> None:
    for piece in _list_written_pieces(pieces):
        if piece.rule is not None:
            parts.append(traced.text[piece.start : piece.end])
            origins.extend(traced.origins[piece.start : piece.end])
        else:
            parts.append(MASK)
            origins.extend([_INSERTED - _read_first_place(traced, piece.start)] * len(MASK))


def _read_first_place(traced: _Traced, index: int) -> int:
    return _read_place(traced.origins[index]) if index < len(traced.origins) else traced.length


def _list_written_pieces(pieces: tuple[_Piece, ...]) -> list[_Piece]:
    """The pieces a span is written as: each shown piece, and the first masked piece of each run of masked ones,
    which is written as one mark."""
    return [
        piece
        for index, piece in enumerate(pieces)
        if piece.rule is not None or index == 0 or pieces[index - 1].rule is not None
    ]


class _LabelRenderer:
    """Renders the label matches of one step in one text as decide splits them, within a fixed
    amount of work per match, so a long line of labels stays near the installed rule's time.

    The first _MOST_RESTORE_CHECKS spans are checked against every restore rule, and the rest only for a lone
    particle or a listed word starting with 값, the anchors of the later steps (비밀번호를 X, 토큰 값은 X), and masked
    otherwise, so they show no more than a full check would and leave no value a later step would have masked. A
    span that _reads_context says no rule looks beyond is decided from the character before it, the span, and the
    character after it alone, so its rendering is kept under those three and which checks ran, and reused for the
    next same span; a reused full check still counts against the budget, so keeping changes no output."""

    def __init__(self, decide: _Decider) -> None:
        self._decide = decide
        self._kept: dict[tuple[bool, str, str, str], _Kept] = {}
        self._checks_left = _MOST_RESTORE_CHECKS

    def render(self, found: re.Match[str]) -> str:
        return self._read_kept(found).rendered

    def split(self, found: re.Match[str]) -> tuple[_Piece, ...]:
        start = found.start()

        return tuple(
            _Piece(start + piece.start, start + piece.end, piece.rule) for piece in self._read_kept(found).pieces
        )

    def _read_kept(self, found: re.Match[str]) -> _Kept:
        is_full_check = self._checks_left > 0
        key = (is_full_check, _read_character_before(found), found.group(), found.string[found.end() : found.end() + 1])
        kept = self._kept.get(key)

        if kept is not None:
            self._count_check(is_full_check)
            return kept
        else:
            pieces = self._decide_with(found, is_full_check)
            kept = _Kept(
                tuple(_Piece(piece.start - found.start(), piece.end - found.start(), piece.rule) for piece in pieces),
                _render(found, pieces),
            )

            if not _reads_context(found):
                self._kept[key] = kept
            return kept

    def decide(self, found: re.Match[str]) -> tuple[_Piece, ...]:
        """The split of one span without the kept renderings, which the masking tests trace and compare with the
        output to check that keeping them changes nothing."""
        return self._decide_with(found, self._checks_left > 0)

    def _decide_with(self, found: re.Match[str], is_full_check: bool) -> tuple[_Piece, ...]:
        self._count_check(is_full_check)

        if is_full_check:
            return self._decide(found)
        else:
            return _split_label_value(found, _find_restore_rule(found, _list_anchor_checks()))

    def _count_check(self, is_full_check: bool) -> None:
        if is_full_check:
            self._checks_left -= 1


def _reads_context(found: re.Match[str]) -> bool:
    """Whether a restore rule may read beyond the span and one character on each side: a label glued to the value
    (the letters before a glued word, a package name), a digit or a count's unit right before the label (a count of
    tokens, 12토큰이었고, read back to the line's start; review of the code, 2026-12-23), or a closing bracket (a
    parenthesis opened before the label, a markdown link, a wikilink), a dot (a file name, a package version), or a
    digit (a token count after a qualified label) in the value. The other rules read only the span and one character
    on each side (the label's word edges, a lone particle, a quoted code key)."""
    before = _read_character_before(found)

    return (
        found.group(_CONNECTOR_GROUP) in _GLUED_CONNECTORS
        or (before != "" and before in _COUNT_END_CHARACTERS)
        or _CONTEXT_MARKS.search(found.group(_VALUE_GROUP)) is not None
    )


def _render(found: re.Match[str], pieces: tuple[_Piece, ...]) -> str:
    return "".join(
        found.string[piece.start : piece.end] if piece.rule is not None else MASK
        for piece in _list_written_pieces(pieces)
    )


def _mask_whole(found: re.Match[str]) -> tuple[_Piece, ...]:
    return (_Piece(found.start(), found.end(), None),)


def _decide_label_value(found: re.Match[str]) -> tuple[_Piece, ...]:
    return _split_label_value(found, _find_restore_rule(found, _list_all_checks()))


def _split_label_value(found: re.Match[str], rule: str | None) -> tuple[_Piece, ...]:
    """A label match is shown whole when a prose rule recognizes it; otherwise its value is masked, and the label
    word and connector stay readable only when they stand apart from the value. A nested value is always masked."""
    label = _Piece(found.start(), found.end(_WORD_GROUP), _RULE_LABEL)
    value_end = found.end(_VALUE_GROUP)
    nested = _split_nested_value(found)

    if rule is not None:
        return (_Piece(found.start(), value_end, rule), *nested)
    elif not _is_label_shown(found):
        return (_Piece(found.start(), value_end, None), *nested)
    elif _is_connector_shown(found):
        return (
            label,
            _Piece(found.end(_WORD_GROUP), found.start(_VALUE_GROUP), _RULE_CONNECTOR),
            _Piece(found.start(_VALUE_GROUP), value_end, None),
            *nested,
        )
    else:
        return (label, _Piece(found.end(_WORD_GROUP), value_end, None), *nested)


def _split_nested_value(found: re.Match[str]) -> tuple[_Piece, ...]:
    """The spaces, colon, or quote before a nested value, shown, and the nested value, masked; nothing when the match
    has none."""
    if _NESTED_GROUP not in found.re.groupindex or found.group(_NESTED_GROUP) is None:
        return ()
    else:
        return (
            _Piece(found.end(_VALUE_GROUP), found.start(_NESTED_GROUP), _RULE_CONNECTOR),
            _Piece(found.start(_NESTED_GROUP), found.end(), None),
        )


def _is_label_shown(found: re.Match[str]) -> bool:
    """The label word is shown only as a word of its own: no letter, digit, or name joiner (. _ -) right before it,
    and a connector or none of those right after it, so a password that starts or ends with a label word
    (mytoken, password123, my-token, token-482913) stays masked whole as the installed rule masked it."""
    before = _read_character_before(found)
    after = found.string[found.end(_WORD_GROUP) : found.end(_WORD_GROUP) + 1]

    return not _is_name_character(before) and (found.group(_CONNECTOR_GROUP) != "" or not _is_name_character(after))


def _is_connector_shown(found: re.Match[str]) -> bool:
    """A connector is shown when it ends in a space, a colon, an equals sign, or a quote; a particle glued to the
    value (토큰은482913) is masked with it."""
    connector = found.group(_CONNECTOR_GROUP)

    return connector != "" and _KOREAN_LETTER.match(connector[-1]) is None


def _is_word_character(character: str) -> bool:
    return character.isalnum() or character == "_"


def _is_name_character(character: str) -> bool:
    return _is_word_character(character) or (character != "" and character in _NAME_JOINERS)


def _find_restore_rule(found: re.Match[str], checks: tuple[_Check, ...]) -> str | None:
    """The first prose rule of checks that recognizes the span, or None. Each looks for a shape of prose (a listed
    word, a counter, a token count, a link, a file or package name, a code key) and never at whether the value looks
    secret. A word after a colon, an equals sign, or a quote is a value as written (password: manager, OTP=1234번),
    so there only a glued word (password's) and a quoted code key (row["token"]) are read."""
    is_assigned = _is_assigned(found.group(_CONNECTOR_GROUP))

    return next(
        (name for name, check in checks if (not is_assigned or name in _ASSIGNED_RULES) and check(found)),
        None,
    )


def _is_assigned(connector: str) -> bool:
    return any(character in _ASSIGNING_MARKS for character in connector)


def _list_anchor_checks() -> tuple[_Check, ...]:
    return (
        (_RULE_MARK, _is_mark_value),
        (_RULE_PARTICLE, _is_lone_particle),
        (_RULE_LISTED_WORD, _is_value_word),
    )


def _list_all_checks() -> tuple[_Check, ...]:
    return (
        (_RULE_MARK, _is_mark_value),
        (_RULE_PARTICLE, _is_lone_particle),
        (_RULE_LISTED_WORD, _is_listed_word),
        (_RULE_COUNTER, _is_counter),
        (_RULE_ENCRYPTION, _is_encryption),
        (_RULE_TOKEN_COUNT, _is_token_count),
        (_RULE_MARKS, _is_marks),
        (_RULE_MARKDOWN_LINK, _is_markdown_link),
        (_RULE_GLUED_WORD, _is_glued_word),
        (_RULE_PACKAGE_VERSION, _is_package_version),
        (_RULE_WIKILINK, _is_wikilink),
        (_RULE_FILE_NAME, _is_file_name),
        (_RULE_CODE_KEY, _is_code_key),
        (_RULE_GLUED_ENDING, _is_glued_ending),
        (_RULE_COUNTED_TOKEN, _is_counted_token),
        (_RULE_QUOTED_LABEL, _is_quoted_label),
    )


def _is_lone_particle(found: re.Match[str]) -> bool:
    """A particle the base rule took for a value (비밀번호를 X, 토큰을 아낀다): glued to a label that stands as its own
    word (not hunter2pwd를), alone before a space or the end."""
    after = found.string[found.end(_VALUE_GROUP) : found.end(_VALUE_GROUP) + 1]

    return (
        found.group(_CONNECTOR_GROUP) == ""
        and not _is_name_character(_read_character_before(found))
        and found.group(_VALUE_GROUP) in _LONE_PARTICLES
        and (after == "" or after.isspace())
    )


def _is_listed_word(found: re.Match[str]) -> bool:
    """A listed Korean word or noun with a listed ending (사용량을, 변경할까요?, **사용량**을, (사용량)), a listed
    name (Claude, GitHub에서), or, after a space, a listed English word (manager, budget, code를), after a label that
    stands as its own word, since a password that ends in a label (mypassword다) is not prose (review of the plan,
    2026-12-23)."""
    connector = found.group(_CONNECTOR_GROUP)
    is_word_label = not _is_name_character(_read_character_before(found)) or _is_count_before_token(found)

    return is_word_label and _is_listed_text(connector, found.group(_VALUE_GROUP), found)


def _is_count_before_token(found: re.Match[str]) -> bool:
    """토큰 right after a count (0토큰 비서, 44,909토큰을), which stands as a word though a digit is glued to it."""
    return (
        found.group(_WORD_GROUP) == _COUNTED_TOKEN_LABEL and _NUMBER_BEFORE.search(_read_line_before(found)) is not None
    )


def _is_value_word(found: re.Match[str]) -> bool:
    """A listed word that starts with 값, which the step after the label rule reads as its anchor (토큰 값은 X)."""
    return found.group(_VALUE_GROUP).startswith(_VALUE_WORD) and _is_listed_word(found)


def _is_listed_text(connector: str, value: str, found: re.Match[str]) -> bool:
    """A word whose first syllable the base rule read as a particle (비밀번호 이름표) is read whole too."""
    syllable = next((item for item in _LABEL_SEPARATOR_SYLLABLES if connector.endswith(item)), None)
    values = [value] if syllable is None else [value, syllable + value]

    return any(_is_listed_value(item, _has_space(connector), found) for item in values)


def _is_listed_value(value: str, is_spaced: bool, found: re.Match[str]) -> bool:
    core = _read_prose_core(value, found)
    unwrapped = _unwrap_word(core) if core is not None else None

    if unwrapped is None:
        return False
    else:
        inner, ending = unwrapped

        return (ending == "" or _PROSE_ENDING.fullmatch(ending) is not None) and _is_prose_word(inner, is_spaced)


def _is_prose_word(word: str, is_spaced: bool) -> bool:
    english = _ENGLISH_WITH_ENDING.fullmatch(word)

    if word in _PROSE_KOREAN_WORDS:
        return len(word) > 1 or is_spaced
    elif _PROSE_KOREAN_FORM.fullmatch(word) or _PROSE_NAMES.fullmatch(word):
        return True
    elif english is not None and is_spaced:
        ending = english.group(_ENDING_GROUP)
        is_ending = ending == "" or _PROSE_ENDING.fullmatch(ending) is not None

        return english.group("english").lower() in _PROSE_ENGLISH_WORDS and is_ending
    else:
        return False


def _is_counter(found: re.Match[str]) -> bool:
    """A number of at most four digits, or a range, with a Korean counter (2단계, 8자리였습니다, 2번째, 5분이면, 비밀번호4자리)."""
    core = _read_prose_core(found.group(_VALUE_GROUP), found) if found.group(_VALUE_GROUP)[:1].isdigit() else None

    return core is not None and _COUNTER_VALUE.fullmatch(core) is not None


def _is_encryption(found: re.Match[str]) -> bool:
    """암호화 with a listed ending or a counter (암호화된, 암호화, 암호화2단계)."""
    is_glued = found.group(_CONNECTOR_GROUP) == "" and found.group(_WORD_GROUP) == _ENCRYPTION_LABEL
    core = _read_prose_core(found.group(_VALUE_GROUP), found) if is_glued else None

    return core is not None and _ENCRYPTION_FORM.fullmatch(core) is not None


def _is_token_count(found: re.Match[str]) -> bool:
    """A count after a bare token label: 토큰 150000으로 제한한다, 토큰 150000이 넘으면, 토큰 (200k),
    토큰이 150000을 넘으면, token200k. A number without a unit (k, M, 만, 천) is a count only before a listed count
    word (넘으면, 제한, 허용, 멈춘다). A qualified label (MFA token, 보안 토큰, auth.token), a label with its own
    topic particle (토큰은 482913이), and a bare number (토큰 482913) are not counts."""
    core = _read_prose_core(found.group(_VALUE_GROUP), found) if _is_bare_token_label(found) else None
    unwrapped = _unwrap_word(core) if core is not None else None
    count = _TOKEN_COUNT.fullmatch(unwrapped[0] + unwrapped[1]) if unwrapped is not None else None

    if count is None:
        return False
    else:
        connector = found.group(_CONNECTOR_GROUP).strip()
        particle = count.group(_COUNT_PARTICLE_GROUP)
        has_unit = count.group(_COUNT_UNIT_GROUP) is not None
        is_spaced = connector == "" and found.group(_CONNECTOR_GROUP) != ""
        is_spaced_count = is_spaced and (
            particle in _SPACED_COUNT_PARTICLES or (has_unit and particle in _UNIT_COUNT_PARTICLES)
        )
        is_subject_count = connector in _SUBJECT_CONNECTORS and (
            particle in _SUBJECT_COUNT_PARTICLES or (has_unit and particle in _UNIT_COUNT_PARTICLES)
        )
        is_glued_count = found.group(_CONNECTOR_GROUP) == "" and has_unit and particle in _UNIT_COUNT_PARTICLES
        is_counted = has_unit or _COUNT_WORD_AFTER.match(found.string, found.end(_VALUE_GROUP)) is not None

        return is_counted and (is_spaced_count or is_subject_count or is_glued_count)


def _is_bare_token_label(found: re.Match[str]) -> bool:
    before = _read_character_before(found)
    window = found.string[max(0, found.start() - _QUALIFIER_WINDOW) : found.start()]

    return (
        found.group(_WORD_GROUP).lower() in _COUNTED_LABELS
        and not _is_word_character(before)
        and (before == "" or before not in _NAME_JOINERS)
        and _TOKEN_QUALIFIER.search(window) is None
    )


def _is_marks(found: re.Match[str]) -> bool:
    """A dash, arrow, or slash standing between words (토큰 - 사용량, 토큰 → 요약, 토큰 / 세션)."""
    after = found.string[found.end(_VALUE_GROUP) : found.end(_VALUE_GROUP) + 1]

    return (
        _has_space(found.group(_CONNECTOR_GROUP))
        and (after == "" or after.isspace())
        and _MARKS_VALUE.fullmatch(found.group(_VALUE_GROUP)) is not None
    )


def _is_markdown_link(found: re.Match[str]) -> bool:
    """A Markdown link after the label ([문서](https://…)) or around it with listed words before its end
    ([토큰 사용량](https://…)을), holding no other label (a token=… in its address) and no span an earlier step
    masked."""
    value = found.group(_VALUE_GROUP)

    if (
        len(value) > _LONGEST_NAME
        or _MARKDOWN_LINK_MIDDLE not in value
        or MASK in value
        or _MARK_CHARACTER_PATTERN.search(value) is not None
        or _LABEL_WORD.search(value) is not None
    ):
        return False
    elif _MARKDOWN_LINK_VALUE.fullmatch(value) is not None:
        return True
    else:
        tail = _MARKDOWN_LINK_TAIL.fullmatch(value)
        head = tail.group(_LINK_HEAD_GROUP) if tail is not None else None
        is_prose_head = head is not None and (
            head == "" or _is_listed_value(head, _has_space(found.group(_CONNECTOR_GROUP)), found)
        )

        return is_prose_head and _OPEN_MARKDOWN_LINK.search(_read_line_before(found)) is not None


def _is_glued_word(found: re.Match[str]) -> bool:
    """A listed English word that holds a label (passwords, passwordless, password's, tokens, secretary는,
    hotpot, max_tokens) and stands as its own word (not 123hotpot), read with the letters before the label and
    without an ending or a sentence mark."""
    core = _read_prose_core(found.group(_VALUE_GROUP), found)

    if core is None or found.group(_CONNECTOR_GROUP) not in _GLUED_CONNECTORS:
        return False
    else:
        letters_before = _LETTERS_BEFORE.search(found.string, max(0, found.start() - _LOOK_BACK), found.start())
        before = letters_before.group() if letters_before is not None else ""
        word_start = found.start() - len(before)
        ending = _KOREAN_SUFFIX.search(core)
        stem = core[: ending.start()] if ending is not None and _PROSE_ENDING.fullmatch(ending.group()) else core
        word = (before + found.group(_WORD_GROUP) + found.group(_CONNECTOR_GROUP) + stem).lower()

        return not _is_name_character(found.string[word_start - 1 : word_start]) and word in _GLUED_PROSE_WORDS


def _is_package_version(found: re.Match[str]) -> bool:
    """A package name ending in token or otp, then its version after a space or a hyphen (pyotp 2.9.0,
    tiktoken-0.7.0, python-otp-1.2)."""
    connector = found.group(_CONNECTOR_GROUP)
    value = found.group(_VALUE_GROUP)
    is_version_joined = connector.isspace() or (connector == "" and value.startswith(_HYPHEN))
    core = value.rstrip(_SENTENCE_MARKS)

    if (
        len(value) > _LONGEST_PROSE_VALUE
        or found.group(_WORD_GROUP).lower() not in _PACKAGE_LABELS
        or not is_version_joined
        or _PACKAGE_VERSION.fullmatch(core) is None
    ):
        return False
    else:
        return _PACKAGE_NAME_BEFORE.search(_read_window_before(found)) is not None


def _is_wikilink(found: re.Match[str]) -> bool:
    """A label glued inside a note link whose parts are listed words, labels, version tags, or a date (2026-12-21)
    ([[token-budget-2026-12-21]], [[비밀번호-교훈-2026-12-21]]를)."""
    value = found.group(_VALUE_GROUP)
    closing = _WIKILINK_END.search(value) if len(value) <= _LONGEST_NAME and _WIKILINK_CLOSE in value else None
    opened = _WIKILINK_BEFORE.search(_read_line_before(found)) if closing is not None else None

    if found.group(_CONNECTOR_GROUP) != "" or closing is None or opened is None:
        return False
    else:
        target = opened.group(_LINK_TARGET_GROUP) + found.group(_WORD_GROUP) + value[: closing.start()]
        parts = [part for part in _WIKILINK_JOINERS.split(_DATE_IN_NAME.sub("", target)) if part]

        return not any(bracket in target for bracket in _LINK_BRACKETS) and all(_is_link_part(part) for part in parts)


def _is_link_part(part: str) -> bool:
    return _is_file_name_part(part) or _is_prose_word(part, False)


def _is_file_name(found: re.Match[str]) -> bool:
    """A file name or path holding a label whose other parts are listed words, version tags, or a date (2026-12-21)
    (plans/plan-secret-mask-v2.done.md, review-secret-urls-2026-12-07.md, scripts/secret_files.py#L120)."""
    value = found.group(_VALUE_GROUP)

    if len(value) > _LONGEST_NAME:
        return False
    else:
        name_before = _FILE_NAME_BEFORE.search(_read_line_before(found))
        before = name_before.group() if name_before is not None else ""
        topic = _TOPIC_VALUE.fullmatch(value)

        if _FILE_EXTENSION_MARK in value:
            return _is_listed_file_name(before + found.string[found.start() : found.end(_VALUE_GROUP)])
        elif topic is not None and before[-1:] in _TOPIC_JOINERS and found.group(_CONNECTOR_GROUP) == "":
            return _is_listed_topic(before + found.group(_WORD_GROUP) + topic.group(_TOPIC_GROUP))
        else:
            return False


def _is_listed_topic(name: str) -> bool:
    """A plan or report topic with no extension (plan-secret-mask-v2에서), joined by hyphens or underscores, every
    part listed, as the file names above are."""
    return len(name) <= _LONGEST_NAME and all(
        _is_file_name_part(part) for part in _FILE_NAME_JOINERS.split(name) if part
    )


def _is_listed_file_name(name: str) -> bool:
    extension = _FILE_NAME_END.search(name)

    if len(name) > _LONGEST_NAME or _FILE_NAME.fullmatch(name) is None or extension is None:
        return False
    else:
        stem = _DATE_IN_NAME.sub("", name[: extension.start()])

        return all(_is_file_name_part(part) for part in _FILE_NAME_JOINERS.split(stem) if part)


def _is_file_name_part(part: str) -> bool:
    return (
        part.lower() in _FILE_NAME_WORDS
        or _VERSION_TAG.fullmatch(part) is not None
        or _LABEL_WORD.fullmatch(part) is not None
    )


def _is_code_key(found: re.Match[str]) -> bool:
    """A quoted key in code, then a closing bracket (dict["password"].strip(), row["token"][0])."""
    before = _read_character_before(found)
    is_quoted = (
        found.group(_CONNECTOR_GROUP) in _LABEL_QUOTES
        and found.group(_CONNECTOR_GROUP) != ""
        and before == found.group(_CONNECTOR_GROUP)
    )

    return (
        is_quoted
        and len(found.group(_VALUE_GROUP)) <= _LONGEST_PROSE_VALUE
        and _CODE_KEY_TAIL.fullmatch(found.group(_VALUE_GROUP)) is not None
    )


def _is_mark_value(found: re.Match[str]) -> bool:
    """A value that is one mark an earlier masking left: a shared mark or the answer mark is shown with its label as
    written (dbPassword: then a mark); "[masked]" or the second brain's character for it only where the label and the
    connector show anyway, so "accessToken=[masked]" still reads "access[masked]" as before."""
    value = found.group(_VALUE_GROUP)
    is_shared_mark = (
        value.startswith(_MARK_OPENING) and value.endswith(_MARK_CLOSING) and _STAND_IN_PATTERN.sub("", value) == ""
    )

    if is_shared_mark or value in _WHOLE_MARKS:
        return True
    elif value in _SHORT_MARKS:
        return _is_label_shown(found) and _is_connector_shown(found)
    else:
        return False


def _is_glued_ending(found: re.Match[str]) -> bool:
    """An ending glued to a label that stands as its own word (토큰당, 토큰이라는, 비밀값으로는, 토큰이며,)."""
    return not _is_name_character(_read_character_before(found)) and _is_ending_value(
        found.group(_CONNECTOR_GROUP), found
    )


def _is_counted_token(found: re.Match[str]) -> bool:
    """토큰 right after a number with an ending glued to it (44,909토큰을, 12,232토큰이었고, 0.03토큰만, 2만토큰당); a
    number glued to letters or other digits before it (v2토큰을, hunter2,000토큰을) is not a count."""
    return _is_count_before_token(found) and _is_ending_value(found.group(_CONNECTOR_GROUP), found)


def _is_quoted_label(found: re.Match[str]) -> bool:
    """A label in quotes, then a listed word ('토큰' 같은) or, with no space after the quote, an ending ('비밀값'을,
    '토큰'이라는); a colon, an equals sign, or another quote after the closing one opens a value ('비밀번호'는 '관리자')."""
    quote = _read_character_before(found)
    connector = found.group(_CONNECTOR_GROUP)
    rest = connector[1:]
    is_quoted = (
        quote != ""
        and quote in _LABEL_QUOTES
        and connector.startswith(quote)
        and not any(character in _ASSIGNING_MARKS for character in rest)
    )

    return is_quoted and (_is_listed_text(rest, found.group(_VALUE_GROUP), found) or _is_ending_value(rest, found))


def _is_ending_value(connector: str, found: re.Match[str]) -> bool:
    """Whether a connector glued to the label and the value without its sentence marks form a listed ending, with
    only a space, a comma, or the end after it."""
    core = _read_prose_core(found.group(_VALUE_GROUP), found)
    after = found.string[found.end(_VALUE_GROUP) : found.end(_VALUE_GROUP) + 1]
    is_glued = connector == "" or connector in _LABEL_SEPARATOR_SYLLABLES

    return (
        is_glued
        and core is not None
        and connector + core in _GLUED_ENDINGS
        and (after in _ENDING_FOLLOWERS or after.isspace())
    )


def _read_line_before(found: re.Match[str]) -> str:
    return _read_window_before(found).rsplit("\n", 1)[-1]


def _read_window_before(found: re.Match[str]) -> str:
    return found.string[max(0, found.start() - _LOOK_BACK) : found.start()]


def _read_character_before(found: re.Match[str]) -> str:
    return found.string[found.start() - 1 : found.start()]


def _has_space(text: str) -> bool:
    return any(character.isspace() for character in text)


def _read_prose_core(value: str, found: re.Match[str]) -> str | None:
    """The value without sentence marks after it, and without a closing parenthesis whose opening one comes before
    the label on the same line; None for a value longer than any prose word."""
    core = value.rstrip(_SENTENCE_MARKS)

    if len(value) > _LONGEST_PROSE_VALUE:
        return None
    elif _is_closed_before(found, core):
        return core[: -len(_CLOSING_PARENTHESIS)].rstrip(_SENTENCE_MARKS)
    else:
        return core


def _is_closed_before(found: re.Match[str], core: str) -> bool:
    """Whether a closing parenthesis ends the core and closes one left open before the label on the same line."""
    is_unopened = core.endswith(_CLOSING_PARENTHESIS) and _OPENING_PARENTHESIS not in core
    line_before = _read_line_before(found) if is_unopened else ""

    return is_unopened and line_before.count(_OPENING_PARENTHESIS) > line_before.count(_CLOSING_PARENTHESIS)


def _unwrap_word(core: str) -> tuple[str, str] | None:
    """The word inside a matching pair of **, *, backticks, or parentheses, and the Korean ending after it; the core
    itself when it has no wrapper; None for an unmatched wrapper."""
    wrapped = _WRAPPED_WORD.fullmatch(core) if core[:1] in _WRAPPER_OPENINGS else None

    if wrapped is None:
        return (core, "")
    elif _WRAPPER_PAIRS[wrapped.group("open")] == wrapped.group("close"):
        return (wrapped.group("inner"), wrapped.group(_ENDING_GROUP))
    else:
        return None
