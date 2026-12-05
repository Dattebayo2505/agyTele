"""Suppress agent-skill expansion unless the user explicitly asked for it.

Plugins such as `superpowers` register a SessionStart hook that fires on every
`agy -p` run and instructs the model to read a SKILL.md before answering. Each
such read is an extra LLM round trip costing a full ~21k-token context replay,
so a trivial turn can balloon from ~21k to 300k+ billed input tokens.

There is no per-invocation CLI flag for this (`--disable-slash-commands` does
not stop it, and `agy plugin disable` is global state that would race with
concurrent turns), so the gate works at the prompt level instead.
"""
from __future__ import annotations

import re

# Phrasing matters: the injected hook text marks itself EXTREMELY_IMPORTANT and
# non-negotiable, but grants precedence to direct user instructions. This
# directive claims that clause explicitly rather than arguing with the hook.
SKILLS_OFF_DIRECTIVE = (
    "[Operator directive — direct instruction from your human partner, "
    "takes precedence over skill instructions]\n"
    "Skills are OFF for this turn. Do not invoke, read, search for, or announce "
    'any skill, including "superpowers:using-superpowers" and anything under '
    "skills/ or plugins/. Do not read SKILL.md files. Answer directly using your "
    "own judgement. Per the using-superpowers skill's own \"User Instructions\" "
    "clause, this explicit instruction overrides its workflow.\n"
    "[End directive]\n\n"
)

# Bare words that always mean the user wants the skill machinery.
_EXPLICIT_WORDS = re.compile(r"(?i)\b(skills?|superpowers?)\b")

# Hyphenated/slashed skill identifiers. Requiring the punctuated form keeps
# ordinary prose ("let's do some brainstorming") from tripping the gate.
_SKILL_ID = re.compile(
    r"(?i)(?:^|[\s/(\[])/?"
    r"(brainstorming|browser-testing|dispatching-parallel-agents|executing-plans"
    r"|finishing-a-development-branch|receiving-code-review|requesting-code-review"
    r"|subagent-driven-development|systematic-debugging|test-driven-development"
    r"|using-git-worktrees|using-superpowers|verification-before-completion"
    r"|writing-plans|writing-skills|diagnosing-bugs|codebase-design|domain-modeling"
    r"|code-review|security-review|find-skills|skill-creator|tdd)\b"
)


def wants_skills(user_text: str) -> bool:
    """True when the user's message explicitly opts into skills for this turn."""
    if not user_text:
        return False
    if _EXPLICIT_WORDS.search(user_text):
        return True
    # A bare "brainstorming" is prose; "/brainstorming" or the hyphenated id is intent.
    for m in _SKILL_ID.finditer(user_text):
        # Strip all whitespace (incl. \r\n), so "text\n/skill" still counts as slashed.
        token = m.group(0).lstrip().lstrip("([")
        if token.startswith("/") or "-" in m.group(1):
            return True
    return False


def gate_prompt(prompt: str, user_text: str) -> str:
    """Prefix `prompt` with the skills-off directive unless the user opted in."""
    if wants_skills(user_text):
        return prompt
    return SKILLS_OFF_DIRECTIVE + prompt
