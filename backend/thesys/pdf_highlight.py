from collections import defaultdict

import pymupdf


def pdf_rectangles(path, page_number, expected, first, last):
    with pymupdf.open(path) as pdf:
        page = pdf[page_number - 1]
        words = defaultdict(list)
        for word in page.get_text('words'):
            words[word[5]].append(word)
        blocks = [(block[5], block[4].strip()) for block in page.get_text('blocks', sort=True) if block[6] == 0]
        if '\n\n'.join(text for _, text in blocks) != expected:
            return []
        offset = 0
        lines = {}
        for index, text in blocks:
            if offset < last and offset + len(text) > first:
                cursor = 0
                for word in words[index]:
                    start = text.find(word[4], cursor)
                    if start < 0:
                        continue
                    cursor = start + len(word[4])
                    if offset + start >= last or offset + cursor <= first:
                        continue
                    box = pymupdf.Rect(word[:4])
                    key = (index, word[6])
                    lines[key] = (lines[key] | box) if key in lines else box
            offset += len(text) + 2
        return [list(box) for box in lines.values()]
