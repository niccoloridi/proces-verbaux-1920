"""Lossless word/punctuation diffs, including every whitespace character.

Operations run from the older (source) version to the later (target) version.
"""

import re
from difflib import SequenceMatcher

TOKEN = re.compile(r"\s+|\w+|[^\w\s]", re.UNICODE)


def diff(source: str, target: str) -> list[dict]:
    a, b = TOKEN.findall(source), TOKEN.findall(target)
    result = []
    for tag, i, j, k, end in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            result.append({"op": "equal", "text": "".join(b[k:end])})
        else:
            if i != j:
                result.append({"op": "delete", "text": "".join(a[i:j])})
            if k != end:
                result.append({"op": "insert", "text": "".join(b[k:end])})
    return result


def reconstruct(ops: list[dict], *, target: bool = True) -> str:
    keep = {"equal", "insert" if target else "delete"}
    return "".join(op["text"] for op in ops if op["op"] in keep)
