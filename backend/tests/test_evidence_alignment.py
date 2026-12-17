from thesys.evidence import aligned_evidence, locate_quote

HYPHEN = ("it speed \nExercise could not improve the gait speed according to the meta- \nanalysis results, which showed "
          "that exercise had no effect on gait \nspeed when RCTs and non-randomised interventional studies were analysed "
          "together [Cohen's d = 1.30 95%CI (−0.74,3.34), p = 0.21] (Appendix M.5).")
LINE_NUMBERS = ("tors\n\n619\nAgents like MCC950, OLT1177, CY-09, and natural compounds (e.g., oridonin,\n\n620\n"
                "licochalcone B) inhibit NLRP3 inflammasome activation, reducing IL-1β/IL-18\n\n621\nrelease and pyroptosis. These")


def test_hyphenated_line_break_and_numbers():
    quote = ("Exercise could not improve the gait speed according to the meta-analysis results, which showed that exercise "
             "had no effect on gait speed when RCTs and non-randomised interventional studies were analysed together "
             "[Cohen's d = 1.30 95%CI (−0.74,3.34), p = 0.21] (Appendix M.5).")
    span = locate_quote(HYPHEN, quote)
    assert span and HYPHEN[span[0]:span[1]].startswith("Exercise could not") and "p = 0.21" in HYPHEN[span[0]:span[1]]


def test_preprint_line_numbers_between_words():
    quote = ("Agents like MCC950, OLT1177, CY-09, and natural compounds (e.g., oridonin, licochalcone B) inhibit NLRP3 "
             "inflammasome activation, reducing IL-1β/IL-18 release and pyroptosis.")
    span = locate_quote(LINE_NUMBERS, quote)
    assert span and LINE_NUMBERS[span[0]:span[1]].endswith("pyroptosis")


def test_changed_number_is_rejected():
    quote = ("Exercise could not improve the gait speed according to the meta-analysis results, which showed that exercise "
             "had no effect on gait speed [Cohen's d = 1.80 95%CI (−0.74,3.34), p = 0.21]")
    assert aligned_evidence(HYPHEN, quote) is None


def test_invented_sentence_is_rejected():
    quote = "Exercise strongly improved gait speed and reduced falls in every randomised trial analysed in this review."
    assert locate_quote(HYPHEN, quote) is None


def test_inverted_claim_with_other_words_is_rejected():
    quote = "Agents like MCC950 and OLT1177 stimulate NLRP3 inflammasome activation, increasing IL-1β release and pyroptosis."
    assert aligned_evidence(LINE_NUMBERS, quote) is None


COLUMNS = ("of\n\n19,30,32,33\n\nstudies using several other criteria\n. This can be explained\n\n11,15,28,29\n\nprobable sarcopenia "
           "is higher than that reported in Brazil\n.\n\nby the natural process of body aging that involves increased\n\nThere are "
           "few studies analyzing the differences in the occurrence\n\nprotein degradation, changes in body composition, "
           "increased fat\n\nof probable sarcopenia between areas of residence (urban v rural).\n\ninfiltration into muscle "
           "tissue, increased inflammatory cytokines,\n\nHowever, rural prevalence of sarcopenia in older adults has great\n\n"
           "decreased body homeostasis, and decreased circulating hormones,\n\n30-32\n\nwhich contributes to the risk.")


def test_two_interleaved_columns_with_trailing_reference_marker():
    quote = ("by the natural process of body aging that involves increased protein degradation, changes in body composition, "
             "increased fat infiltration into muscle tissue, increased inflammatory cytokines, decreased body homeostasis, "
             "and decreased circulating hormones, 30-32")
    span = aligned_evidence(COLUMNS, quote)
    assert span and COLUMNS[span[0]:span[1]].startswith("by the natural process")


def test_interleaved_columns_still_reject_inverted_claim():
    quote = ("by the natural process of body aging that involves decreased protein degradation, changes in body composition, "
             "reduced fat infiltration into muscle tissue, reduced inflammatory cytokines, increased body homeostasis")
    assert aligned_evidence(COLUMNS, quote) is None
