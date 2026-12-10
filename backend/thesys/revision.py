"""Compare extracted thesis text while retaining original page and character locations."""
import re
import unicodedata
from collections import defaultdict, deque
from difflib import SequenceMatcher
from itertools import islice

MAX_CHARACTERS = 150_000
MAX_PARAGRAPHS = 600
MAX_INLINE_TOKENS = 480
PARAGRAPH = re.compile(r"\n[^\S\n]*\n(?:[^\S\n]*\n)*")
TOKEN = re.compile(r"\s+|\w+|[^\w\s]", re.UNICODE)
WORD = re.compile(r"\w+", re.UNICODE)


def canonical(text):
    return " ".join(unicodedata.normalize("NFC", text).split())


def paragraphs(pages):
    if sum(len(page["text"]) for page in pages) > MAX_CHARACTERS:
        raise ValueError("Reduza o intervalo para até 150 mil caracteres em cada versão.")
    output = []
    for page in pages:
        text = page["text"]
        if page["review"]:
            raise ValueError(f"A página {page['number']} está marcada para revisão da extração. Ajuste o intervalo ou cole o texto conferido.")
        start = 0
        for match in PARAGRAPH.finditer(text):
            append_paragraph(output, page["number"], text, start, match.start())
            start = match.end()
        append_paragraph(output, page["number"], text, start, len(text))
        if len(output) > MAX_PARAGRAPHS:
            raise ValueError("Selecione até 600 parágrafos de cada versão.")
    return output


def append_paragraph(output, number, text, start, end):
    original = text[start:end]
    if not original.strip():
        return
    left = start + len(original) - len(original.lstrip())
    right = start + len(original.rstrip())
    output.append({"page": number, "start": left, "end": right, "text": text[left:right]})


def related(first, second):
    left, right = (set(WORD.findall(source.casefold())) for source in (first, second))
    return bool(left & right) and len(left & right) / len(left | right) >= 0.45


def inline_diff(first, second):
    left, right = TOKEN.findall(first), TOKEN.findall(second)
    if max(len(left), len(right)) > MAX_INLINE_TOKENS:
        return None
    rows = []
    for operation, a, b, c, d in SequenceMatcher(None, left, right, autojunk=False).get_opcodes():
        if operation in {"equal", "delete", "replace"}:
            rows.append({"type": "equal" if operation == "equal" else "removed", "text": "".join(left[a:b])})
        if operation in {"insert", "replace"}:
            rows.append({"type": "added", "text": "".join(right[c:d])})
    return rows


def compare(left_pages, right_pages):
    before, after = paragraphs(left_pages), paragraphs(right_pages)
    if not before or not after:
        raise ValueError("Selecione texto extraído nas duas versões.")
    left = [canonical(item["text"]) for item in before]
    right = [canonical(item["text"]) for item in after]
    operations = SequenceMatcher(None, left, right, autojunk=False).get_opcodes()
    inserted = defaultdict(deque)
    unchanged = 0
    for operation, a, b, c, d in operations:
        if operation == "equal":
            unchanged += b - a
        else:
            for index in range(c, d):
                inserted[right[index]].append(index)

    moved = {}
    used = set()
    for operation, a, b, _, _ in operations:
        if operation == "equal":
            continue
        for index in range(a, b):
            matches = inserted[left[index]]
            if matches:
                moved[index] = matches.popleft()
                used.add(moved[index])

    changes = []
    for operation, a, b, c, d in operations:
        if operation == "equal":
            continue
        unmatched = deque(index for index in range(c, d) if index not in used)
        for index in range(a, b):
            old = before[index]
            if index in moved:
                changes.append({"kind": "moved", "before": old, "after": after[moved[index]]})
            else:
                match = next((target for target in islice(unmatched, 4) if related(old["text"], after[target]["text"])), None)
                if match is None:
                    changes.append({"kind": "removed", "before": old, "after": None})
                    continue
                while unmatched[0] != match:
                    changes.append({"kind": "added", "before": None, "after": after[unmatched.popleft()]})
                new = after[unmatched.popleft()]
                changes.append({"kind": "modified", "before": old, "after": new,
                                "diff": inline_diff(old["text"], new["text"])})
        changes.extend({"kind": "added", "before": None, "after": after[index]} for index in unmatched)

    totals = dict.fromkeys(("modified", "added", "removed", "moved"), 0)
    for change in changes:
        totals[change["kind"]] += 1
    return {"counts": {"unchanged": unchanged, **totals}, "changes": changes}
