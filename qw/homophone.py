"""Offline Mandarin mnemonics derived from English IPA.

These are short reading aids, not a pronunciation dictionary. Only use them
for words without an explicit, user-edited reading.
"""
from __future__ import annotations

import re
from functools import lru_cache

# Each row has two readings, the second for a closing /n/. Within each
# reading the columns are i, e, a, o, u, schwa, ae/ai and au respectively.
SYLLABLES = {
    "p":  ("皮佩帕波普普派保", "拼喷潘彭蓬喷潘保"),
    "b":  ("比贝巴博布伯拜鲍", "宾本班邦本本班鲍"),
    "t":  ("提泰塔托图特泰陶", "廷坦坦通吞腾坦陶"),
    "d":  ("迪迭达多杜德戴道", "丁登丹东敦登丹道"),
    "k":  ("基凯卡科库克凯考", "金肯坎孔昆肯坎考"),
    "g":  ("吉盖嘎戈古格盖高", "金根甘贡滚根甘高"),
    "f":  ("菲费法佛夫弗法福", "芬芬凡丰丰芬凡福"),
    "v":  ("维维瓦沃伍弗维沃", "温文万翁文文万沃"),
    "s":  ("西塞萨索苏瑟赛扫", "辛森桑松孙森散桑"),
    "z":  ("兹泽扎佐祖泽宰佐", "津曾赞宗尊森赞佐"),
    "θ":  ("西瑟萨索苏瑟赛索", "辛森桑松孙森散索"),
    "ð":  ("迪德达多杜德戴道", "丁登丹东敦登丹道"),
    "ʃ":  ("希谢沙肖舒舍晒肖", "欣申山雄顺申山肖"),
    "ʒ":  ("日热让若如热寨若", "认任让荣润任然若"),
    "tʃ": ("奇切查乔楚彻柴乔", "钦陈昌冲春陈产乔"),
    "dʒ": ("吉杰贾乔朱哲杰乔", "金建詹琼准真詹乔"),
    "m":  ("米梅马莫穆默麦毛", "敏门曼蒙门门曼毛"),
    "n":  ("尼内纳诺努讷奈瑙", "宁嫩南农农嫩南瑙"),
    "l":  ("利勒拉洛鲁勒莱劳", "林兰兰龙伦伦兰劳"),
    "r":  ("里瑞拉罗鲁瑞拉劳", "林任然荣润仁然劳"),
    "j":  ("伊耶亚约尤耶耶姚", "因延扬永云因延姚"),
    "w":  ("威韦瓦沃乌沃外沃", "温温万翁文温万沃"),
    "h":  ("希赫哈霍胡赫海豪", "欣亨汉洪昏亨汉豪"),
    "ŋ":  ("昂昂昂昂昂昂昂昂", "昂昂昂昂昂昂昂昂"),
}

# A glide after a consonant belongs with the next vowel (/pju/ in computer).
# Reading the glide as a new vowel would lose or duplicate a syllable.
YOD = {
    "kj": "丘", "gj": "居", "hj": "休", "nj": "纽", "lj": "流", "mj": "缪",
    "tj": "丘", "dj": "纠", "bj": "比尤", "pj": "皮尤", "vj": "维尤", "fj": "菲尤",
}

# Some clusters need different readings for the whole onset and vowel.
# For instance using one character for /træn/ and /trɛn/ loses the vowel.
CLUSTER_READINGS = {
    "tr": ("特里", "特瑞", "特拉", "特罗", "楚", "特若", "特拉", "特劳"),
    "dr": ("德里", "德瑞", "德拉", "德罗", "朱", "哲", "德拉", "德劳"),
    "kw": ("奎", "奎", "夸", "阔", "库", "阔", "夸", "夸奥"),
    "gw": ("归", "归", "瓜", "郭", "古", "格沃", "瓜", "瓜奥"),
}
CLUSTER_NASALS = {
    "tr": ("特林", "特伦", "特朗", "特隆", "特伦", "特伦", "特兰", "特劳"),
    "dr": ("德林", "德伦", "德朗", "德隆", "德伦", "德伦", "德兰", "德劳"),
    "kw": ("奎恩", "昆", "宽", "孔", "昆", "昆", "宽", "夸奥"),
    "gw": ("归恩", "根", "关", "贡", "滚", "根", "关", "瓜奥"),
}
ALONE = {
    "p": "普", "b": "布", "t": "特", "d": "德", "k": "克", "g": "格",
    "f": "夫", "v": "维", "s": "斯", "z": "兹", "θ": "斯", "ð": "德",
    "ʃ": "什", "ʒ": "日", "tʃ": "奇", "dʒ": "吉", "m": "姆", "n": "恩",
    "ŋ": "昂", "l": "勒", "r": "尔", "j": "伊", "w": "沃", "h": "赫",
}
CODAS = {**ALONE, "l": "尔", "v": "夫"}

# /n/, /m/ and /ŋ/ must not all become the same Mandarin nasal.
BARE_N = "因恩安昂温恩安奥"
VELAR = {
    "p": "平", "b": "冰", "t": "廷", "d": "丁", "k": "清", "g": "京",
    "f": "芬", "v": "温", "s": "兴", "z": "星", "θ": "星", "ʃ": "兴",
    "tʃ": "青", "dʒ": "京", "m": "明", "n": "宁", "l": "灵", "w": "温",
    "r": "林",
}
BACK_VELAR = {
    "p": "庞", "b": "邦", "t": "唐", "d": "当", "k": "康", "g": "刚",
    "f": "芳", "s": "桑", "ʃ": "商", "tʃ": "昌", "dʒ": "江",
    "m": "芒", "n": "囊", "l": "朗", "r": "朗", "w": "旺", "h": "航",
}
# Keep the glide audible. A plain /e/ and a full /eɪ/ are distinct here.
DIPHTHONGS = {
    "eɪ": {"d": "戴", "h": "嘿", "l": "雷", "g": "给",
           "tr": "特雷", "dr": "德雷"},
    "aɪ": {"f": "法伊", "v": "外", "r": "赖", "j": "雅伊", "dʒ": "宅",
           "tr": "特赖", "dr": "德赖", "kw": "快", "gw": "乖"},
    "oʊ": {"s": "搜", "z": "邹", "l": "楼", "r": "柔", "g": "勾",
           "h": "厚", "k": "寇", "d": "兜", "t": "透", "m": "牟",
           "tr": "特柔", "dr": "德柔"},
    "aʊ": {"f": "发奥", "v": "瓦奥", "s": "扫", "ʃ": "绍", "tʃ": "超"},
    "ɔɪ": {},
}

VOWELS = {
    "i": (0, "伊"), "ɪ": (0, "伊"),
    "e": (1, "诶"), "ɛ": (1, "诶"), "eɪ": (1, "诶"),
    "æ": (6, "艾"), "aɪ": (6, "爱"),
    "ʌ": (2, "阿"), "ɑ": (2, "阿"), "a": (2, "阿"),
    "ɒ": (3, "奥"), "ɔ": (3, "奥"), "o": (3, "奥"),
    "oʊ": (3, "欧"), "ɔɪ": (3, "奥"), "aʊ": (7, "奥"),
    "u": (4, "乌"), "ʊ": (4, "乌"), "ə": (5, "呃"), "ɜ": (5, "厄"),
}

# Normalize common alternate transcriptions before matching whole phonemes.
_IPA = str.maketrans({
    "ɡ": "g", "ʤ": "dʒ", "ʧ": "tʃ", "ɹ": "r", "ɚ": "ər", "ɝ": "ɜr",
    "ɾ": "d", "ɫ": "l", "ɐ": "ə", "ɨ": "ɪ",
    "ː": "", "ˑ": "", ":": "", "͡": "", "͜": "", "(": "", ")": "",
})
_ALIASES = {"ei": "eɪ", "ai": "aɪ", "oi": "ɔɪ", "au": "aʊ", "ou": "oʊ",
            "əu": "oʊ", "əʊ": "oʊ"}
_PHONEMES = re.compile("|".join(sorted(
    set(VOWELS) | set(ALONE) | set(_ALIASES), key=len, reverse=True
)))
_CLUSTERS = set(YOD) | {
    "pl", "pr", "bl", "br", "kl", "kr", "gl", "gr", "fl", "fr", "θr",
    "tr", "dr", "kw", "gw", "tw", "dw", "sw", "st", "sp", "sk", "sl",
    "sm", "sn", "str", "spr", "spl", "skr", "skw", "skl",
}


def _split_cluster(cluster: list[str]) -> int:
    """Return how many consonants belong to the preceding syllable."""
    if not cluster:
        return 0
    if cluster[-1] == "ŋ":
        return len(cluster)  # /ŋ/ cannot start an English syllable
    for size in (3, 2):
        if len(cluster) >= size and "".join(cluster[-size:]) in _CLUSTERS:
            return len(cluster) - size
    return len(cluster) - 1


def _closed(onset: str, vowel: str, bucket: int, nasal: str) -> str:
    """Render a single short vowel with its nasal coda exactly once."""
    if nasal == "n":
        if not onset:
            return BARE_N[bucket]
        return SYLLABLES[onset][1][bucket]
    if nasal == "ŋ":
        if bucket == 0:
            return VELAR.get(onset, ALONE.get(onset, "") + "英")
        if bucket in (2, 6):
            return BACK_VELAR.get(onset, ALONE.get(onset, "") + "昂")
        return SYLLABLES[onset][1][bucket] if onset else "昂"
    # /m/ closes the lips. A reduced prefix often joins the next plosive.
    if onset == "k" and vowel in ("ə", "ʌ", "ɑ"):
        return "康"
    if not onset:
        return {"ə": "", "ɛ": "埃", "e": "埃"}.get(vowel, VOWELS[vowel][1]) + "姆"
    return SYLLABLES[onset][0][bucket] + "姆"


def _syllable(onset: list[str], vowel: str, coda: list[str],
              previous: str, final: bool) -> str:
    bucket, bare = VOWELS[vowel]
    pair = "".join(onset[-2:])
    lead = onset[-1] if onset else ""
    prefix = "".join(ALONE[c] for c in onset[:-1])
    if pair in YOD and vowel in ("u", "ʊ", "ə"):
        prefix = "".join(ALONE[c] for c in onset[:-2])
        piece = YOD[pair]
    elif pair in CLUSTER_READINGS:
        prefix = "".join(ALONE[c] for c in onset[:-2])
        if coda and coda[0] in ("n", "ŋ") and vowel not in DIPHTHONGS:
            piece = CLUSTER_NASALS[pair][bucket]
            coda = coda[1:]
        else:
            piece = DIPHTHONGS.get(vowel, {}).get(pair, CLUSTER_READINGS[pair][bucket])
    elif coda and coda[0] in ("n", "m", "ŋ") and vowel not in DIPHTHONGS:
        piece = _closed(lead, vowel, bucket, coda[0])
        coda = coda[1:]
    elif not lead:
        piece = bare
        if previous == "ɔɪ" and vowel in ("i", "ɪ"):
            piece = ""
        elif previous and vowel == "ə":
            # power /paʊər/ and idea /aɪdiə/ have different weak endings.
            if coda and coda[0] in ("l", "r"):
                piece = ""
            elif final and not coda and previous in ("ɪ", "ʊ", "e"):
                piece = "尔"
            elif previous == "i" and not coda:
                piece = "亚"
            else:
                piece = "呃"
    elif lead == "d" and vowel == "ə" and coda[:1] == ["d"]:
        # Reduced -ed in extended, provided etc.
        piece = "迪"
    elif lead == "z" and vowel in ("i", "ɪ") and coda[:1] == ["z"]:
        piece = "西"
    elif vowel == "ɜ" and coda[:2] == ["r", "n"]:
        # In learn /lɜrn/ or turn /tɜrn/, the rhotic vowel and final
        # nasal form one beat. Avoid a separate full vowel for each.
        piece = SYLLABLES[lead][0][bucket] + "恩"
        coda = coda[2:]
    else:
        piece = DIPHTHONGS.get(vowel, {}).get(lead, SYLLABLES[lead][0][bucket])
    if vowel == "ɔɪ":
        piece += "伊"
    # An American r followed by dark l is one rhotic ending (world).
    if coda[:2] == ["r", "l"]:
        coda = coda[1:]
    if coda[:2] == ["θ", "s"]:
        coda = coda[1:]
    return prefix + piece + "".join(CODAS[c] for c in coda)


def _segment(text: str) -> str:
    tokens = [_ALIASES.get(t, t) for t in _PHONEMES.findall(text)]
    nuclei = [i for i, t in enumerate(tokens) if t in VOWELS]
    if not nuclei:
        return "".join(CODAS[c] for c in tokens)
    parts = []
    start = 0
    previous = ""
    for k, i in enumerate(nuclei):
        final = k + 1 == len(nuclei)
        end = len(tokens) if final else nuclei[k + 1]
        tail = tokens[i + 1:end]
        if (not final and tokens[i] == "ə" and tail == ["n"]
                and tokens[end:end + 2] == ["ə", "l"]
                and tokens[start:i] in (["ʃ"], ["ʒ"])):
            # Keep the same reduced -tion / -sion syllable in -tional.
            count = 1
        elif not final and tail == ["r"] and tokens[end:end + 2] == ["ɪ", "ŋ"]:
            count = 1  # hearing, engineering: preserve the rhotic stem
        else:
            count = len(tail) if final else _split_cluster(tail)
        parts.append(_syllable(tokens[start:i], tokens[i], tail[:count], previous, final))
        previous = tokens[i]
        start = i + 1 + count
    return "".join(parts)


@lru_cache(maxsize=2048)
def gloss(phonetic: str) -> str:
    """Generate a compact hint, preserving word and marked syllable boundaries."""
    text = (phonetic or "").strip().lower()
    text = text.translate(_IPA)
    text = re.sub(r"([nlm])̩", r"ə\1", text)
    text = re.sub(r"ʃn(?=əl|z?[/\s\]]|z?$)", "ʃən", text)
    parts = []
    for word in re.split(r"[\s\[\]/,;，；]+", text):
        # Never let a consonant cross the onset of an explicitly stressed
        # syllable, or let a vowel glide swallow a following stressed vowel.
        hint = "".join(_segment(segment) for segment in re.split(r"[ˈˌ.]", word) if segment)
        if hint:
            parts.append(hint)
    return "·".join(parts)
