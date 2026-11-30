class JapanesePhonemeMoraG2P:
    """Convert Japanese phone tokens to mora groups."""

    _VOWEL_MAP = {"a": "a", "i": "i", "u": "u", "e": "e", "o": "o", "I": "i", "U": "u"}
    _JOIN_MAP = {
        ("sh", "a"): "sha", ("sh", "i"): "shi", ("sh", "u"): "shu", ("sh", "e"): "she", ("sh", "o"): "sho",
        ("ch", "a"): "cha", ("ch", "i"): "chi", ("ch", "u"): "chu", ("ch", "e"): "che", ("ch", "o"): "cho",
        ("j", "a"): "ja", ("j", "i"): "ji", ("j", "u"): "ju", ("j", "e"): "je", ("j", "o"): "jo",
        ("ts", "u"): "tsu",
        ("k", "i"): "ki", ("g", "i"): "gi",
        ("s", "i"): "shi", ("z", "i"): "ji",
        ("n", "i"): "ni", ("h", "i"): "hi",
        ("b", "i"): "bi", ("p", "i"): "pi",
        ("m", "i"): "mi", ("r", "i"): "ri",
        ("f", "u"): "fu",
        ("ky", "i"): "ki", ("gy", "i"): "gi",
        ("ny", "i"): "ni", ("hy", "i"): "hi",
        ("my", "i"): "mi", ("ry", "i"): "ri",
        ("by", "i"): "bi", ("py", "i"): "pi",
        ("ty", "i"): "chi", ("ty", "u"): "chu", ("ty", "o"): "cho",
        ("dy", "i"): "ji", ("dy", "u"): "ju", ("dy", "o"): "jo",
    }
    _CONSONANTS = {
        "b", "by", "ch", "d", "dy", "f", "fy", "g", "gw", "gy", "h", "hy", "j", "k", "kw", "ky",
        "m", "my", "n", "ny", "p", "py", "r", "ry", "s", "sh", "t", "ts", "ty", "v", "w", "y", "z"
    }
    _MORA_ONSETS = sorted(_CONSONANTS, key=len, reverse=True)
    _IGNORE = {"AP", "EP"}

    @classmethod
    def _parse_groups(cls, input_text):
        tokens = [t.strip() for t in input_text.strip().split(" ") if t.strip()]
        groups = []
        i = 0
        while i < len(tokens):
            t = tokens[i]
            if t == "SP":
                i += 1
                continue
            if t in cls._IGNORE:
                i += 1
                continue
            if t == "N":
                groups.append(("n", ["N"]))
                i += 1
                continue
            if t == "cl":
                groups.append(("cl", ["cl"]))
                i += 1
                continue
            mora_token = t.lower()
            mora_phones = cls._split_mora_token(mora_token)
            if mora_phones:
                groups.append((mora_token, mora_phones))
                i += 1
                continue
            if t in cls._VOWEL_MAP:
                # Canonicalize phone symbol as well (e.g. I/U -> i/u),
                # otherwise it may miss vocab entries after language prefixing.
                v = cls._VOWEL_MAP[t]
                groups.append((v, [v]))
                i += 1
                continue
            if i + 1 < len(tokens) and t in cls._CONSONANTS and tokens[i + 1] in cls._VOWEL_MAP:
                v_raw = tokens[i + 1]
                v = cls._VOWEL_MAP[v_raw]
                groups.append((cls._JOIN_MAP.get((t, v), f"{t}{v}"), [t, v]))
                i += 2
                continue
            groups.append((t.lower(), [t]))
            i += 1
        return groups

    @classmethod
    def _split_mora_token(cls, token):
        vowels = set("aiueo")
        if token in cls._VOWEL_MAP:
            return [cls._VOWEL_MAP[token]]
        if token == "n":
            return ["N"]
        if token == "hu":
            return ["h", "u"]
        if token == "fy":
            return ["f", "y"]
        if token.startswith("fy") and len(token) > 2 and all(ch in vowels for ch in token[2:]):
            return ["f", "y", *token[2:]]

        for onset in cls._MORA_ONSETS:
            if token == onset:
                return [onset]
            if token.startswith(onset):
                rest = token[len(onset):]
                if rest and all(ch in vowels for ch in rest):
                    return [onset, *rest]

        # Fallback for rare mora spellings whose palatal onset is not in the
        # alignment vocabulary, e.g. fyu -> f y u.
        if len(token) >= 2 and token[-1] in vowels:
            onset = token[:-1]
            vowel = token[-1]
            if onset.endswith("y") and onset[:-1] in cls._CONSONANTS:
                return [onset[:-1], "y", vowel]
            if len(onset) == 1 and onset in cls._CONSONANTS:
                return [onset, vowel]
        return None
