"""Lossless, bounded plain-text pages for receipts and batch inspection."""


def text_pages(text: str, limit: int = 3500) -> list[str]:
    if limit < 2:
        raise ValueError("limit must allow a Unicode character")
    pages = []
    current = []
    units = 0
    for character in text:
        width = 2 if ord(character) > 0xFFFF else 1
        if units + width > limit:
            pages.append("".join(current))
            current = []
            units = 0
        current.append(character)
        units += width
    if current or not pages:
        pages.append("".join(current))
    return pages
