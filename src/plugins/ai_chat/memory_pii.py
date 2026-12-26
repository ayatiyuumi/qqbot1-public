# -*- coding: utf-8 -*-
"""Strip obvious PII from user-memory profile text before save."""

from __future__ import annotations

import re

_PHONE = re.compile(r"(?<!\d)(?:\+?86[-\s]?)?1[3-9]\d{9}(?!\d)")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_IDCARD = re.compile(
    r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
)
_PLACEHOLDER = "[已隐藏]"


def scrub_pii(text: str) -> str:
    if not text:
        return text
    out = _PHONE.sub(_PLACEHOLDER, text)
    out = _EMAIL.sub(_PLACEHOLDER, out)
    out = _IDCARD.sub(_PLACEHOLDER, out)
    return out
