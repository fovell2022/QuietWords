"""Regression examples from QuietWords' actual offline phonetics."""
from __future__ import annotations

import unittest
from pathlib import Path

from qw import books
from qw.homophone import gloss


class ReadingTests(unittest.TestCase):
    def test_nasal_codas_are_rendered_once(self):
        for ipa, expected in {
            "/ˌɪnfərˈmeɪʃən/": "因弗尔梅申",
            "/ɪmˈpɔrtənt/": "伊姆波尔腾特",
            "/ˌʌndərˈstænd/": "安德尔斯坦德",
            "/ˈsaɪəns/": "赛恩斯",
            "/ˈsɪstəm/": "西斯特姆",
            "/ˈɪŋɡlɪʃ/": "英格利什",
        }.items():
            self.assertEqual(gloss(ipa), expected, ipa)

    def test_vowels_and_glides_do_not_disappear(self):
        for ipa, expected in {
            "/aɪˈdiə/": "爱迪亚",
            "/vɔɪs/": "沃伊斯",
            "/ˈpaʊər/": "保尔",
            "/məˈrɑʒ/": "默拉日",
            "/heɪst/": "嘿斯特",
            "/hoʊm/": "厚姆",
            "/ˈdɛd/": "迭德",
            "/ˈækjərət/": "艾丘瑞特",
            "/ˈmjuːzɪk/": "缪兹克",
        }.items():
            self.assertEqual(gloss(ipa), expected, ipa)
        self.assertNotEqual(gloss("/hɔ/"), gloss("/hoʊ/"))
        self.assertNotEqual(gloss("/hɛ/"), gloss("/heɪ/"))
        self.assertNotEqual(gloss("/dæd/"), gloss("/dɛd/"))

    def test_cluster_and_stress_boundaries(self):
        self.assertEqual(gloss("/ˈkʌntri/"), "坎特里")
        self.assertEqual(gloss("/lɜrn/"), "勒恩")
        self.assertNotEqual(gloss("/lɛt/"), gloss("/laɪt/"))
        self.assertNotEqual(gloss("/græm/"), gloss("/graɪm/"))
        self.assertEqual(gloss("/ˈnæʃənəl/"), "奈申尔")
        self.assertEqual(gloss("/træn/"), "特兰")
        self.assertEqual(gloss("/trɛn/"), "特伦")
        self.assertEqual(gloss("/strɪŋ/"), "斯特林")
        self.assertEqual(gloss("/drim/"), "德里姆")
        self.assertEqual(gloss("/kəmˈpjutər/"), "康皮尤特尔")
        self.assertEqual(gloss("/ˈlaɪˌbrɛri/"), "莱布瑞里")
        self.assertNotEqual(gloss("/aˈi/"), gloss("/ai/"))

    def test_variant_ipa_notation(self):
        for first, second in [
            ("[ˈbɛtɚ]", "/ˈbɛtər/"),
            ("/wɝld/", "/wɜrld/"),
            ("/ˈɡəʊ/", "/goʊ/"),
            ("/ˈæpl̩/", "/ˈæpəl/"),
            ("/dɪsˈkʌʃn̩/", "/dɪsˈkʌʃən/"),
            ("/t͡ʃeɪnd͡ʒ/", "/ʧeɪnʤ/"),
        ]:
            self.assertEqual(gloss(first), gloss(second), (first, second))

    def test_words_in_phrases_stay_separate(self):
        self.assertEqual(gloss("/saɪd ɪˈfekt/"), "赛德·伊费克特")
        self.assertEqual(gloss("/klaʊd kəmˈpjutɪŋ/"), "克劳德·康皮尤廷")
        self.assertEqual(gloss(" /ˌaɪ   pi ˈoʊ/ "), "爱·皮·欧")
        self.assertEqual(gloss("[] /"), "")

    def test_bundled_readings_have_no_empty_or_duplicated_nasals(self):
        base = Path(__file__).resolve().parents[1] / "data"
        for name in ("starter", *books.BOOKS):
            for term, ipa, _, _ in books.read_rows(base / f"{name}.tsv"):
                hint = gloss(ipa)
                self.assertRegex(hint, r"^[一-鿿]+(?:·[一-鿿]+)*$", (name, term, ipa))
                self.assertNotRegex(hint, "因恩|恩恩|姆姆|英昂|尔尔", (name, term, ipa))
