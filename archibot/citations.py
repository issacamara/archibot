"""One citation builder shared by /api/ask and saved entries (BR-002)."""

from archibot.index import Passage


def page_label(p: Passage) -> str:
    return (
        p.page_start if p.page_start == p.page_end else f"{p.page_start}-{p.page_end}"
    )


def citable(p: Passage) -> bool:
    """Passages without a printed page label are never cited."""
    return bool(p.page_start.strip())


def build_citations(passages: list[Passage]) -> list[dict]:
    """Group by (chapter, section, page label) in the given order; skip uncitable."""
    groups: dict[tuple[str, str, str], list[str]] = {}
    for p in passages:
        if citable(p):
            groups.setdefault((p.chapter, p.section, page_label(p)), []).append(p.id)
    return [
        {"chapter": c, "section": s, "page": pg, "chunk_ids": ids}
        for (c, s, pg), ids in groups.items()
    ]
