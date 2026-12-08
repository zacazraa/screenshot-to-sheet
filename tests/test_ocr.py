from slipbot.ocr import footer_ids, verified_footer_id


def test_footer_glyph_agreement_is_scoped_to_the_located_footer():
    first = '14789e93-7c87-11f1-8315-0d8a5bf31e1c'
    second = '14789ee3-7c87-11f1-8315-0d8a5bf31e1c'
    text = f'{first} JUL 10 2026\nOther ticket\n{second} JUL 10 2026'
    anchors = footer_ids(text)
    assert verified_footer_id(first, anchors[0]) == first
    assert verified_footer_id(second, anchors[1]) == second


def test_large_or_unexplained_footer_disagreement_is_not_rewritten():
    reading = '14789e93-7c87-11f1-8315-0d8a5bf31e1c'
    assert verified_footer_id(reading, 'not a footer') == reading
    assert verified_footer_id(reading, reading.replace('14789e93', '14789e90')) == reading
    assert verified_footer_id(reading, reading.replace('14789e93', '147899e3')) == reading
