from __future__ import annotations

import re


def is_pure_repost(text: str) -> bool:
    """Return True when a Truth item is only a repost/RT wrapper.

    Truth RSS can include the reposted body after an ``RT`` prefix, so checking
    only for the literal value ``RT:`` lets legacy repost shells into the daily
    topic pool.
    """
    normalized = re.sub(r"\s+", " ", (text or "")).strip().lower()
    if normalized in {"retruth", "repost", "shared post", "rt", "rt:"}:
        return True
    return re.match(r"^rt(?:\s+@[a-z0-9_]+)?\s*:?\s+\S+", normalized) is not None
