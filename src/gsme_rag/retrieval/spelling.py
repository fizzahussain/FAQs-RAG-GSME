"""Auditable query-only typo assistance; evidence and technical values stay exact."""

import re

# Demonstrated/common customer-word misspellings. Unknown tokens, acronyms,
# URLs, code, numbers, flavor names and negation are never guessed.
CORRECTIONS = {
    "foudned":"founded", "founed":"founded", "foundded":"founded",
    "semicondutor":"semiconductor", "semicondcutor":"semiconductor", "semiconducter":"semiconductor",
    "manufaturing":"manufacturing", "manufactring":"manufacturing", "manufacturign":"manufacturing",
    "technolgy":"technology", "technlogy":"technology", "technolgies":"technologies",
    "fabelss":"fabless", "fablss":"fabless", "fablesss":"fabless",
    "differnce":"difference", "differece":"difference", "betwen":"between",
    "postponned":"postponed", "postponeing":"postponing", "commmercial":"commercial",
    "suppport":"support", "proccess":"process", "packging":"packaging",
    "assemb ly":"assembly", "tapout":"tapeout", "tapeot":"tapeout",
    "tapeuot":"tapeout", "scheduel":"schedule", "schedual":"schedule",
    "scedule":"schedule", "scheduels":"schedules", "scedules":"schedules",
    "deadine":"deadline", "deadines":"deadlines", "prelimnary":"preliminary",
    "tape out":"tapeout", "tape outs":"tapeouts", "tape-out":"tapeout", "tape-outs":"tapeouts",
}
PATTERN = re.compile(r"\b(?:"+"|".join(re.escape(k) for k in sorted(CORRECTIONS,key=len,reverse=True))+r")\b", re.I)
PROTECTED = re.compile(r'''https?://\S+|`[^`]*`|"[^"]*"|'[^']*'|\b[A-Za-z]*[0-9][A-Za-z0-9.+-]*\b|\bflavo[u]?r\b.*''', re.I)

# A small, project-specific vocabulary catches previously unseen single-key
# typos without calling an LLM or altering source evidence. Exact technical
# identifiers and plausible ordinary words are not treated as misspellings.
DOMAIN_WORDS = frozenset({"schedule", "schedules", "tapeout", "tapeouts", "deadline",
    "deadlines", "technology", "semiconductor", "manufacturing", "postponed",
    "fabless", "commercial", "preliminary", "packaging", "assembly"})
ORDINARY_WORDS = frozenset({"scheduled", "scheduler", "scheduling", "share", "shard",
    "founder", "founded", "manufacture", "manufactured", "technologies",
    "assembled", "commercials"})
WORD = re.compile(r"\b[A-Za-z]{5,}\b")


def _one_typo(left, right):
    if left == right or abs(len(left)-len(right)) > 1:
        return False
    if len(left) == len(right):
        different = [i for i, (a, b) in enumerate(zip(left, right)) if a != b]
        return (len(different) == 1 or len(different) == 2 and
                different[1] == different[0]+1 and
                left[different[0]] == right[different[1]] and
                left[different[1]] == right[different[0]])
    short, long = (left, right) if len(left) < len(right) else (right, left)
    index = 0
    while index < len(short) and short[index] == long[index]:
        index += 1
    return short[index:] == long[index+1:]


def correct_query(question):
    protected = [m.span() for m in PROTECTED.finditer(question)]
    changes = []
    def replace(match):
        if any(start <= match.start() < end for start,end in protected) or match.group().isupper():
            return match.group()
        before = match.group()
        after = CORRECTIONS[before.casefold()]
        changes.append({"from":before,"to":after})
        return after
    corrected = PATTERN.sub(replace,question)
    # Re-evaluate protected spans after explicit replacements because offsets
    # can move. A unique one-edit match is required; ambiguous terms stay raw.
    protected = [m.span() for m in PROTECTED.finditer(corrected)]
    def bounded(match):
        if any(start <= match.start() < end for start,end in protected) or match.group().isupper():
            return match.group()
        original = match.group()
        token = original.casefold()
        if token in DOMAIN_WORDS or token in ORDINARY_WORDS:
            return original
        candidates = [word for word in DOMAIN_WORDS if _one_typo(token, word)]
        if len(candidates) != 1:
            return original
        target = candidates[0]
        changes.append({"from":original, "to":target})
        return target
    corrected = WORD.sub(bounded,corrected)
    return corrected, changes
