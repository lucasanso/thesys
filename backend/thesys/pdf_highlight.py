from collections import defaultdict

import pymupdf


def pdf_rectangles(path, page_number, expected, first, last):
    with pymupdf.open(path) as pdf:
        return [list(box) for box in span_rectangles(positioned_words(pdf[page_number - 1], expected), first, last)]


def positioned_words(page, expected):
    blocks = [(block[5], block[4].strip()) for block in page.get_text('blocks', sort=True) if block[6] == 0]
    if '\n\n'.join(text for _, text in blocks) != expected:
        return []
    words = defaultdict(list)
    for word in page.get_text('words'):
        words[word[5]].append(word)
    offset = 0
    positioned = []
    for index, text in blocks:
        cursor = 0
        for word in words[index]:
            start = text.find(word[4], cursor)
            if start >= 0:
                cursor = start + len(word[4])
                positioned.append((offset + start, offset + cursor, (index, word[6]), pymupdf.Rect(word[:4])))
        offset += len(text) + 2
    return positioned


def span_rectangles(words, first, last):
    lines = {}
    for start, end, key, box in words:
        if start >= last:
            break
        if end > first:
            lines[key] = (lines[key] | box) if key in lines else box
    return list(lines.values())
