#!/usr/bin/env python3
"""Continue a closing message that hands the user a step a tool could take.

Sessions kept handing the user steps their tools could reach (renaming a tab,
adding a repository to a GitHub key, installing an app), although the
collaboration rule against it was loaded, and a coordinating session relayed
such a step to the user unchanged. Earlier fixes reached plans and reviews but
not the closing message where the step reaches the user. So a closing message
that asks the user to carry out a step is continued once, relayed requests in
quotes included, unless the same sentence names what makes the step the
user's own: a secret, the tool's own dialog, a rule or guard that forbids the
session, or a device no tool reaches. Signing in is left out of the requests it
looks for, since entering a password is the user's own step. Routes tried and their costs do not pass
on their own, since a single failed route was the recorded failure; the session
judges them in its one follow-up. The hook cannot judge whether a stated reason
holds; it is a second check after the rule, not a gate.
"""

from __future__ import annotations

import re
import sys
from typing import Any

from hook_failure import FailurePolicy, run_hook

FAILURE_POLICY = FailurePolicy.notice("user-step-hook")
_PRE_TOOL_USE = "PreToolUse"
_STOP = "Stop"
_WRAP_UP_TOOL = "mcp__ccd_turn__wrap_up"
_HOOK_OUTPUT_KEY = "hookSpecificOutput"
_HOOK_EVENT_KEY = "hookEventName"
_NOTICE_PREFIX = "[USER STEP]"
_RULE_SUMMARY = "`collaboration-core` \"Tools and permissions\" leaves the user approvals and the steps only they can take (a secret, a tool's own dialog, a step a rule forbids the session), while the session carries out every step a tool on that computer reaches, the user's signed-in browsers and screen control included."
_FOLLOW_UP = "A short follow-up can take the step back as the session's own after any approval it needs, or name what makes it the user's: the rule that forbids it, or each route tried and what stopped it. No approval requirement changes."
_REQUEST_ENDING = r"(?:주세요|주시면|주십시오|주셔야|주시겠어요)"
_ACTION_VERBS = r"(?:눌러|클릭해|입력해|붙여\s?넣어|더해|추가해|바꿔|만들어|지워|설정해|설치해|실행해|옮겨|복사해|등록해|연결해|열어|선택해)"
_IMPERATIVE_STEMS = (
    r"(?:(?:추가|설치|입력|클릭|실행|설정|등록|연결|선택|복사|삭제|변경)하|누르|바꾸|넣으|만드|지우|옮기)"
)
_STEP_ALTERNATIVES = (
    rf"{_ACTION_VERBS}\s?{_REQUEST_ENDING}",
    rf"(?<![가-힣])(?:켜|꺼)\s?{_REQUEST_ENDING}",
    rf"{_IMPERATIVE_STEMS}(?:세요|십시오|셔야)",
    r"(?<![가-힣])여(?:세요|십시오)",
    r"직접\s?(?:[가-힣]{1,6}\s)?(?:하시|하셔|해\s?주|누르시|넣으시|바꾸시|설치하시|만드시|더하시|고치시)",
    r"사용자(?:께서|가)\s[^.!?\n]{0,60}?(?:하셔야|해\s?주셔야)",
    r"\bplease\s+(?:click|press|open|go to|add|enable|install|paste|type|run|select)\b",
    r"\byou(?:'ll| will)?\s+need\s+to\s+(?:click|press|open|add|enable|install|paste|type|run|select)\b",
)
_STEP_PATTERN = re.compile("|".join(_STEP_ALTERNATIVES), re.IGNORECASE)
_ENGLISH_IMPERATIVE = re.compile(
    r"^\s*(?:Open|Click|Press|Go to|Add|Install|Enable|Paste|Select)\s+(?:the|your|a|an|this|that|[A-Z])\S*"
)
_SCREEN_ONLY_PATTERN = re.compile(r"열어|여세요|여십시오|선택", re.IGNORECASE)
_SCREEN_PATTERN = re.compile(r"화면|설정|목록|메뉴|페이지|버튼|창|탭|settings|page|menu", re.IGNORECASE)
_DECISION_PATTERN = re.compile(r"정하|정해|답하|답해|확인하|승인하|허락하|고르|골라|결정하|말씀하|알려|읽어|보시")
_NEGATION_PATTERN = re.compile(
    r"^\s*(?:은|는|이|가|도)?\s*(?:없|않|생기면|있으면)|필요(?:는|가)?\s?없|않으셔도|않아도|안\s?하셔도"
)
_USER_ONLY_ALTERNATIVES = (
    r"비밀\s?값|비밀번호|암호|인증\s?번호|본인\s?확인|(?:열쇠|키|토큰|값)(?:을|를|은|는)?\s?[^.!?\n]{0,40}?넣|(?:열쇠|키|토큰)\s?값",
    r"(?:확인|승인|허락|권한|동의)\s?창|대화\s?상자|묻는\s?창|상자에서|\d\.\s?(?:Yes|No)\b|\d번|\d\s?\((?:허락|거절)\)",
    r"결제|카드|구입|구매|가입|계정을?\s?만들|약관|도메인|주소\s?사기|2단계\s?인증",
    r"안전장치가?\s?막|규칙(?:이|상|으로)\s?(?:막|금지)|금지돼|막아\s?두",
    r"휴대폰|핸드폰|블루투스",
    r"\bpassword|\bpasscode|\bsecret|\bdialog\b|\bguard\b|\bphone\b|\bbluetooth\b",
)
_USER_ONLY_PATTERN = re.compile("|".join(_USER_ONLY_ALTERNATIVES), re.IGNORECASE)
_CODE_PATTERN = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)
_MENTION_PATTERN = re.compile(
    r'(?:"[^"\n]*"|“[^”\n]*”|‘[^’\n]*’|「[^」\n]*」)(?=\s?(?:같은|라는|이라는|라고|이라고|처럼|등))'
)
_SENTENCE_BREAK = re.compile(r"(?<=[.!?。])(?<!\d\.)\s+|\n")


def main() -> int:
    return run_hook(_make_output, FAILURE_POLICY)


def _make_output(hook_input: dict[str, Any]) -> dict[str, Any] | None:
    event = hook_input.get("hook_event_name")

    if event == _PRE_TOOL_USE and hook_input.get("tool_name") == _WRAP_UP_TOOL:
        return _make_wrap_up_notice(hook_input.get("tool_input") or {})
    elif event == _STOP and not hook_input.get("stop_hook_active"):
        return _make_closing_decision(_to_text(hook_input.get("last_assistant_message")))
    else:
        return None


def _make_wrap_up_notice(tool_input: dict[str, Any]) -> dict[str, Any] | None:
    labels = [_to_text(action.get("label")) for action in tool_input.get("actions") or [] if not action.get("action")]
    fields = "\n".join([_to_text(tool_input.get("recap")), _to_text(tool_input.get("ask")), *labels])
    step = _find_user_step(fields)

    if step:
        notice = f'{_NOTICE_PREFIX} The next-step box seems to hand the user a step ("{step}"). {_RULE_SUMMARY}'

        return {_HOOK_OUTPUT_KEY: {_HOOK_EVENT_KEY: _PRE_TOOL_USE, "additionalContext": notice}}
    else:
        return None


def _make_closing_decision(message: str) -> dict[str, Any] | None:
    step = _find_user_step(message)

    if step:
        reason = f'{_NOTICE_PREFIX} The closing message seems to hand the user a step ("{step}"). {_RULE_SUMMARY} {_FOLLOW_UP}'

        return {"decision": "block", "reason": reason}
    else:
        return None


def _find_user_step(text: str) -> str:
    plain = _MENTION_PATTERN.sub(" ", _CODE_PATTERN.sub(" ", text))
    steps = (_search_sentence(sentence) for sentence in _SENTENCE_BREAK.split(plain))

    return next((step for step in steps if step), "")


def _search_sentence(sentence: str) -> str:
    if _USER_ONLY_PATTERN.search(sentence):
        return ""
    else:
        imperative = _ENGLISH_IMPERATIVE.match(sentence)
        steps = (match.group(0) for match in _STEP_PATTERN.finditer(sentence) if _is_user_step(match, sentence))

        return imperative.group(0).strip() if imperative else next(steps, "")


def _is_user_step(match: re.Match[str], sentence: str) -> bool:
    found = match.group(0)
    is_screen_step = not _SCREEN_ONLY_PATTERN.search(found) or bool(_SCREEN_PATTERN.search(sentence))

    return (
        is_screen_step and not _DECISION_PATTERN.search(found) and not _NEGATION_PATTERN.search(sentence[match.end() :])
    )


def _to_text(value: object) -> str:
    return "" if value is None else str(value)


if __name__ == "__main__":
    sys.exit(main())
