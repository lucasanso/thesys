"""Identify the dominant language of a short Portuguese or English sample."""
import re
from collections import Counter


MARKERS = {
    "pt": frozenset("aos além com como das dos ela eles entre essa este foram isso mais não nas nos numa onde para pela pelo podem por quais qual quando são seus suas também tem uma você".split()),
    "en": frozenset("about among and are been being both could did does during for from had has have into its may more not of only other our should than that the their there these they this was were what when where which while will with would your".split()),
}


def identify_language(text):
    counts = Counter(re.findall(r"[^\W\d_]+", text[:12000].casefold()))
    scores = {lang: sum(min(counts[word], 8) for word in markers) for lang, markers in MARKERS.items()}
    first, second = sorted(scores, key=scores.get, reverse=True)
    return first if scores[first] >= 2 and scores[first] >= 1.5 * scores[second] else "und"
