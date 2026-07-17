from polymarket_dashboard.competition_names import COMPETITION_NAMES_ZH, competition_display_name

CURRENT_SOCCER_CODES = {
    "afwq", "arg", "argpn", "aswq", "atc", "auc", "aus", "aut", "bl2",
    "blr1", "bol1", "bra", "bra2", "bra3", "brcm", "brco", "bul", "bun",
    "ccc", "cde", "cdr", "chi", "chi1", "chi2", "chl2", "col", "col1",
    "col2", "conl", "copa", "copaam", "cwc", "cze1", "den", "dfb", "ecu1",
    "efa", "efl", "egy1", "el1", "el2", "elc", "enl", "epl", "ere", "es2",
    "est1", "euc", "ewq", "fif", "fifaw", "fifwc", "fin1", "fl1", "fpd",
    "fr2", "fro1", "geo1", "grc", "gtm", "hr1", "hun", "icwq", "ire",
    "irl1", "isl1", "isp", "isr", "itc", "itsb", "j1100", "j2100", "kaz1",
    "kor", "kor2", "lal", "lcs", "lec", "lib", "ltu1", "lva1", "mar1",
    "mex", "mls", "nawq", "ncag", "nlc", "nor", "nor2", "nwsl", "owq",
    "per1", "por", "ptc", "rou1", "rus", "sawq", "scoc", "scop", "sea",
    "skc", "slo", "spl", "srb", "ssc", "sud", "svk1", "swe", "swe2",
    "trsk", "tur", "ucl", "uel", "ueq", "ukr1", "unl", "uru1", "uwcl",
    "uzb1", "ven1", "weuc", "wwcquefa",
}


def test_current_official_soccer_catalog_has_chinese_names():
    assert set(COMPETITION_NAMES_ZH) >= CURRENT_SOCCER_CODES


def test_competition_name_is_bilingual_and_unknown_codes_are_explicit():
    assert competition_display_name("fifwc", "11433", "FIFA World Cup") == (
        "世界杯（FIFA World Cup）"
    )
    assert competition_display_name("epl", "10188", "Premier League 2025") == (
        "英格兰超级联赛（Premier League 2025）"
    )
    assert competition_display_name("ucl", "10204", "UEFA Champions League 2025") == (
        "欧洲冠军联赛（UEFA Champions League 2025）"
    )
    assert competition_display_name("new", "999", "Future League") == (
        "待补充中文名（Future League）"
    )
