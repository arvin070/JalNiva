"""Deterministic local text embedding for retrieval (no model download, no network).

Feature hashing of word unigrams and character trigrams into 256 signed buckets with
sublinear term weighting, L2-normalised. It works for English and Tamil script alike
(Unicode word characters). It measures lexical overlap, not meaning: synonyms and
paraphrases are not matched. That limitation is reported with every retrieval.
"""

import hashlib
import math
import re
import unicodedata
from collections import Counter

DIM = 256
NAME = "hash-ngram-256-v1"
WORD = re.compile(r"\w+", re.UNICODE)


def tokens(text: str) -> list[str]:
    t = unicodedata.normalize("NFC", text.lower())
    words = [w for w in WORD.findall(t) if len(w) > 1]
    out = [f"w:{w}" for w in words]
    for w in words:
        p = f"#{w}#"
        out += [f"c:{p[i:i + 3]}" for i in range(len(p) - 2)]
    return out


def embed(text: str) -> list[float]:
    v = [0.0] * DIM
    for tok, n in Counter(tokens(text)).items():
        h = hashlib.blake2b(tok.encode(), digest_size=8).digest()
        idx = int.from_bytes(h[:4], "little") % DIM
        sign = 1.0 if h[4] & 1 else -1.0
        w = (1 + math.log(n)) * (2.0 if tok.startswith("w:") else 1.0)
        v[idx] += sign * w
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / norm for x in v]


def chunks(text: str, size: int) -> list[str]:
    """Paragraph-aware chunks of about `size` characters with a small overlap."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    out, cur = [], ""
    for p in paras:
        while len(p) > size:
            out.append((cur + " " + p[:size]).strip() if cur else p[:size])
            cur, p = "", p[size - 100:]
        if len(cur) + len(p) + 1 > size and cur:
            out.append(cur)
            cur = cur[-100:] + " " + p
        else:
            cur = f"{cur}\n{p}" if cur else p
    if cur:
        out.append(cur)
    return out
