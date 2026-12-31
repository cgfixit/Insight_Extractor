"""Tests for DynamicKeywordStemmer and KeywordPatternRegistry."""

from __future__ import annotations

import re

import pytest

from insight_extractor.config import StemMode
from insight_extractor.constants import THREAD_SEEDS
from insight_extractor.stemmer import (
    ChunkedKeywordPattern,
    DynamicKeywordStemmer,
    KeywordPatternRegistry,
)

# ── DynamicKeywordStemmer tests ──────────────────────────────────────────────


@pytest.mark.parametrize("text", ["", "no matches", "alpha beta alpha"])
def test_chunked_finditer_preserves_span_order_and_tie_priority(text: str) -> None:
    patterns = [
        re.compile(pattern) for pattern in ("alpha beta", "alpha", "(?:alpha)", "(?=alpha)")
    ]
    matches = list(ChunkedKeywordPattern(patterns).finditer(text))

    expected = (
        [
            ((0, 0), "", "(?=alpha)"),
            ((0, 5), "alpha", "alpha"),
            ((0, 5), "alpha", "(?:alpha)"),
            ((0, 10), "alpha beta", "alpha beta"),
            ((11, 11), "", "(?=alpha)"),
            ((11, 16), "alpha", "alpha"),
            ((11, 16), "alpha", "(?:alpha)"),
        ]
        if text == "alpha beta alpha"
        else []
    )
    assert [(match.span(), match.group(), match.re.pattern) for match in matches] == expected


class TestInit:
    """Construction and default attributes."""

    def test_init_defaults(self, stemmer: DynamicKeywordStemmer) -> None:
        assert stemmer.stem_mode is StemMode.STEM
        assert stemmer.case_sensitive is False
        # Default suffixes tuple is non-empty
        assert isinstance(stemmer.custom_suffixes, tuple)
        assert len(stemmer.custom_suffixes) > 0
        # No keywords set yet — compiled_pattern is None
        assert stemmer.compiled_pattern is None

    def test_init_custom(self) -> None:
        s = DynamicKeywordStemmer(
            stem_mode=StemMode.EXACT,
            case_sensitive=True,
            custom_suffixes=("ing", "ed"),
            max_pattern_length=1000,
        )
        assert s.stem_mode is StemMode.EXACT
        assert s.case_sensitive is True
        assert s.custom_suffixes == ("ing", "ed")


class TestGeneratePattern:
    """Pattern generation for each StemMode."""

    def test_generate_pattern_exact(self, stemmer_exact: DynamicKeywordStemmer) -> None:
        pat = stemmer_exact.generate_pattern("ransomware", StemMode.EXACT)
        assert pat == r"\bransomware\b"

    def test_generate_pattern_stem(self, stemmer: DynamicKeywordStemmer) -> None:
        pat = stemmer.generate_pattern("ransomware", StemMode.STEM)
        assert "ransomware" in pat
        # Stem mode includes an optional suffix group
        assert "(?:" in pat or "|" in pat

    def test_generate_pattern_prefix(self, stemmer: DynamicKeywordStemmer) -> None:
        pat = stemmer.generate_pattern("ransomware", StemMode.PREFIX)
        assert pat == r"\bransomware\w*\b"

    def test_generate_pattern_suffix(self, stemmer: DynamicKeywordStemmer) -> None:
        pat = stemmer.generate_pattern("ransomware", StemMode.SUFFIX)
        assert pat == r"\b\w*ransomware\b"

    def test_generate_pattern_fuzzy(self, stemmer: DynamicKeywordStemmer) -> None:
        pat = stemmer.generate_pattern("ransomware", StemMode.FUZZY)
        assert pat == r"\b\w*ransomware\w*\b"

    def test_generate_pattern_regex(self, stemmer: DynamicKeywordStemmer) -> None:
        raw = r"CVE-\d{4}-\d{5,}"
        pat = stemmer.generate_pattern(raw, StemMode.REGEX)
        assert pat == raw


class TestCompileKeywords:
    """Compiling keywords into a regex pattern via set_keywords."""

    def test_compile_keywords_empty(self, stemmer: DynamicKeywordStemmer) -> None:
        # No keywords — compiled_pattern is None
        assert stemmer.compiled_pattern is None

    def test_compile_keywords_single(self, stemmer: DynamicKeywordStemmer) -> None:
        stemmer.set_keywords(["ransomware"])
        assert stemmer.compiled_pattern is not None
        assert stemmer.compiled_pattern.search("ransomware")
        assert not stemmer.compiled_pattern.search("cve")

    def test_compile_keywords_multiple(self, stemmer: DynamicKeywordStemmer) -> None:
        kws = ["ransomware", "CVE", "exploit"]
        stemmer.set_keywords(kws)
        assert stemmer.compiled_pattern is not None
        for kw in kws:
            assert stemmer.compiled_pattern.search(kw), f"failed to match {kw}"

    def test_compile_keywords_max_length_keeps_all_keywords(self) -> None:
        """Long keyword lists are chunked instead of truncated."""
        stemmer = DynamicKeywordStemmer(stem_mode=StemMode.EXACT, max_pattern_length=50)
        long_kws = [f"kw_{i:05d}" for i in range(200)]
        stemmer.set_keywords(long_kws)
        assert stemmer.compiled_pattern is not None
        text = " ".join(long_kws)
        matches = {match.match for match in stemmer.find_matches(text)}
        assert matches == set(long_kws)

    @pytest.mark.parametrize(
        "mode",
        [StemMode.EXACT, StemMode.STEM, StemMode.PREFIX, StemMode.SUFFIX, StemMode.FUZZY],
    )
    @pytest.mark.parametrize("case_sensitive", [False, True])
    def test_non_capturing_alternation_keeps_per_keyword_spans(
        self, mode: StemMode, case_sensitive: bool
    ) -> None:
        """Dropping the per-keyword capture groups keeps every match span."""
        stemmer = DynamicKeywordStemmer(stem_mode=mode, case_sensitive=case_sensitive)
        kws = ["ransom", "ransomware", "C++", ".NET", "pass-the-hash", "ESXi", "CVE", "ware"]
        text = (
            "Ransomware ransomwares RANSOMED unransomware C++ .NET pass-the-hash "
            "esxi ESXi CVE-2026-1 hardware software ware wares"
        )
        flags = 0 if case_sensitive else re.IGNORECASE
        reference = re.compile("|".join(f"({stemmer.generate_pattern(kw)})" for kw in kws), flags)

        compiled = stemmer.compile_keywords(kws)

        assert isinstance(compiled, re.Pattern)
        # Capture groups made matching quadratic in the keyword count.
        assert compiled.groups == 0
        assert [m.span() for m in compiled.finditer(text)] == [
            m.span() for m in reference.finditer(text)
        ]

    def test_chunked_patterns_have_no_capture_groups(self) -> None:
        stemmer = DynamicKeywordStemmer(stem_mode=StemMode.EXACT, max_pattern_length=50)
        kws = [f"kw_{i:05d}" for i in range(20)]

        compiled = stemmer.compile_keywords(kws)

        assert isinstance(compiled, ChunkedKeywordPattern)
        assert all(len(chunk.pattern) <= 50 for chunk in compiled.patterns)
        assert all(chunk.groups == 0 for chunk in compiled.patterns)
        assert {m.group(0) for m in compiled.finditer(" ".join(kws))} == set(kws)

    def test_regex_mode_keeps_raw_alternatives_and_backreferences(self) -> None:
        stemmer = DynamicKeywordStemmer(stem_mode=StemMode.REGEX)

        compiled = stemmer.compile_keywords([r"foo|bar", r"CVE-\d{4}"])
        first_backref = stemmer.compile_keywords([r"(\w)\1"])
        later_backref = stemmer.compile_keywords([r"ransom\w*", r"(\w)\1"])

        assert compiled.pattern == r"(?:foo|bar)|(?:CVE-\d{4})"
        assert compiled.search("xbar") is not None
        # A wrapping capture group used to shift \1 onto the wrapper itself.
        assert [m.group(0) for m in first_backref.finditer("book jazz")] == ["oo", "zz"]
        assert [m.group(0) for m in later_backref.finditer("book ransomx")] == ["oo", "ransomx"]


class TestCompileTypedPatterns:
    """Category-scoped pattern compilation."""

    def test_compile_typed_patterns(self, stemmer: DynamicKeywordStemmer) -> None:
        kws = ["ransomware", "CVE", "exploit"]
        typed = stemmer.compile_typed_patterns(kws)
        # Method returns a dict of {category_name: compiled_pattern}
        assert isinstance(typed, dict)
        for _cat, pat in typed.items():
            assert isinstance(pat, re.Pattern)
        # Category keys are from {"technical_terms", "proper_nouns", "general_terms"}
        assert all(k in {"technical_terms", "proper_nouns", "general_terms"} for k in typed)


class TestAddRemoveKeyword:
    """Dynamic keyword list mutation."""

    def test_add_keyword(self, stemmer: DynamicKeywordStemmer) -> None:
        stemmer.set_keywords(["ransomware"])
        stemmer.add_keyword("phishing")
        assert stemmer.compiled_pattern is not None
        assert stemmer.compiled_pattern.search("phishing")
        assert stemmer.compiled_pattern.search("ransomware")

    def test_remove_keyword(self, stemmer: DynamicKeywordStemmer) -> None:
        stemmer.set_keywords(["ransomware", "phishing"])
        stemmer.remove_keyword("ransomware")
        assert stemmer.compiled_pattern is not None
        assert not stemmer.compiled_pattern.search("ransomware")
        assert stemmer.compiled_pattern.search("phishing")

    def test_cache_invalidation_on_add(self, stemmer: DynamicKeywordStemmer) -> None:
        """Adding a keyword should invalidate and rebuild the compiled pattern."""
        stemmer.set_keywords(["old"])
        old_pat = stemmer.compiled_pattern
        stemmer.add_keyword("new")
        # Cache was invalidated — accessing compiled_pattern rebuilds it
        assert stemmer.compiled_pattern is not old_pat


class TestLongestKeywordWins:
    """A keyword listed after its own prefix still matches."""

    def test_phrase_beats_its_first_word(self, stemmer: DynamicKeywordStemmer) -> None:
        stemmer.set_keywords(["trade", "trade deadline", "music"])
        matches = stemmer.find_matches("Before the trade deadline, music and trades.")
        assert [(m.match, m.keyword) for m in matches] == [
            ("trade deadline", "trade deadline"),
            ("music", "music"),
            ("trades", "trade"),
        ]

    def test_every_default_seed_matches_itself(self) -> None:
        stemmer = DynamicKeywordStemmer()
        stemmer.set_keywords(THREAD_SEEDS)
        dead = [
            kw
            for kw in THREAD_SEEDS
            if (2, 2 + len(kw)) not in {(m.start, m.end) for m in stemmer.find_matches(f"x {kw} x")}
        ]
        assert dead == []


class TestFindMatches:
    """Match extraction from text — returns list[MatchInfo] Pydantic objects."""

    def test_find_matches_exact(self, stemmer_exact: DynamicKeywordStemmer) -> None:
        stemmer_exact.set_keywords(["ransomware"])
        matches = stemmer_exact.find_matches("The ransomware attack.")
        assert len(matches) >= 1
        m = matches[0]
        assert m.keyword == "ransomware"
        assert m.match == "ransomware"
        assert isinstance(m.start, int)
        assert isinstance(m.end, int)
        assert m.start < m.end

    def test_find_matches_stemmed(self, stemmer: DynamicKeywordStemmer) -> None:
        # STEM mode: keyword "ransomware" + suffix "s" should match "ransomwares"
        stemmer.set_keywords(["ransomware"])
        matches = stemmer.find_matches("The ransomwares attacked again.")
        assert len(matches) >= 1
        assert any(m.stemmed for m in matches)

    def test_find_matches_no_keywords(self, stemmer: DynamicKeywordStemmer) -> None:
        matches = stemmer.find_matches("some text")
        assert matches == []


class TestCaseSensitivity:
    """Case-(in)sensitive matching."""

    def test_case_sensitive(self) -> None:
        s = DynamicKeywordStemmer(case_sensitive=True)
        s.set_keywords(["Ransomware"])
        assert len(s.find_matches("Ransomware is bad.")) >= 1
        assert len(s.find_matches("ransomware is bad.")) == 0

    def test_case_insensitive(self, stemmer: DynamicKeywordStemmer) -> None:
        stemmer.set_keywords(["ransomware"])
        assert len(stemmer.find_matches("RANSOMWARE is bad.")) >= 1


class TestSpecialCharacters:
    """Special regex characters in keywords are escaped."""

    def test_special_characters_escaped(self, stemmer: DynamicKeywordStemmer) -> None:
        # Verify keywords with regex-special chars compile without PatternCompileError.
        # \b word boundaries around non-word-char-terminated tokens (C++, [test])
        # mean they won't match in typical text — the point is they DON'T throw.
        kws = ["C++", "[test]", "a.b", "x*y"]
        stemmer.set_keywords(kws)
        assert stemmer.compiled_pattern is not None
        # The escaped chars must appear literally in the pattern string
        assert r"C\+\+" in stemmer.compiled_pattern.pattern
        assert r"\[test\]" in stemmer.compiled_pattern.pattern
        # Calling search on arbitrary text must not raise
        _ = stemmer.compiled_pattern.search("using C++ and [test] cases")


class TestMultiWordWhitespace:
    """Multi-word keywords match across any whitespace run, not just one space."""

    SEPARATED = ["data\nbreach", "data  breach", "data\tbreach", "data \r\n breach"]

    @pytest.mark.parametrize("mode", [StemMode.EXACT, StemMode.STEM, StemMode.PREFIX])
    @pytest.mark.parametrize("text", SEPARATED)
    def test_matches_whitespace_runs(self, mode: StemMode, text: str) -> None:
        stemmer = DynamicKeywordStemmer(stem_mode=mode)
        stemmer.set_keywords(["data breach"])
        matches = stemmer.find_matches(f"A {text} occurred.")
        assert len(matches) == 1
        assert matches[0].match == text
        assert matches[0].keyword == "data breach"
        assert matches[0].stemmed is False

    @pytest.mark.parametrize("mode", [StemMode.EXACT, StemMode.STEM, StemMode.PREFIX])
    def test_still_requires_a_separator(self, mode: StemMode) -> None:
        stemmer = DynamicKeywordStemmer(stem_mode=mode)
        stemmer.set_keywords(["data breach"])
        assert stemmer.find_matches("a databreach occurred") == []

    def test_whitespace_run_in_keyword_becomes_one_class(
        self, stemmer_exact: DynamicKeywordStemmer
    ) -> None:
        pat = stemmer_exact.generate_pattern("data \t breach", StemMode.EXACT)
        assert pat == r"\bdata\s+breach\b"

    def test_escaped_backslash_before_space_stays_literal(
        self, stemmer_exact: DynamicKeywordStemmer
    ) -> None:
        pat = stemmer_exact.generate_pattern("a\\ b", StemMode.EXACT)
        assert re.search(pat, "x a\\\nb y")
        assert not re.search(pat, "x a\nb y")

    def test_regex_mode_passes_spaces_through(self, stemmer: DynamicKeywordStemmer) -> None:
        assert stemmer.generate_pattern("data breach", StemMode.REGEX) == "data breach"

    def test_stem_suffix_after_wrapped_phrase(self, stemmer: DynamicKeywordStemmer) -> None:
        stemmer.set_keywords(["data breach"])
        matches = stemmer.find_matches("two data\nbreaches")
        assert [(m.match, m.keyword, m.stemmed) for m in matches] == [
            ("data\nbreaches", "data breach", True)
        ]

    @pytest.mark.parametrize("text", SEPARATED)
    def test_resolve_source_keyword_normalizes_whitespace(
        self, stemmer: DynamicKeywordStemmer, text: str
    ) -> None:
        stemmer.set_keywords(["Data Breach"])
        assert stemmer._resolve_source_keyword(text) == "Data Breach"

    def test_resolve_source_keyword_with_spaced_keyword(
        self, stemmer: DynamicKeywordStemmer
    ) -> None:
        stemmer.set_keywords(["data  breach"])
        assert stemmer._resolve_source_keyword("data\nbreach") == "data  breach"

    def test_chunking_keeps_every_multi_word_keyword(self) -> None:
        stemmer = DynamicKeywordStemmer(stem_mode=StemMode.EXACT, max_pattern_length=50)
        kws = [f"kw {i:05d} term" for i in range(100)]
        stemmer.set_keywords(kws)
        assert isinstance(stemmer.compiled_pattern, ChunkedKeywordPattern)
        text = "\n".join(kw.replace(" ", "\t", 1) for kw in kws)
        assert {m.keyword for m in stemmer.find_matches(text)} == set(kws)

    def test_extract_dynamic_skips_static_patterns(self) -> None:
        registry = KeywordPatternRegistry(
            static_patterns={"CVE_ID": r"CVE-\d{4}-\d+"}, stemmer=DynamicKeywordStemmer()
        )
        registry.regenerate_dynamic_patterns(["ransomware"])
        text = "Ransomware abused CVE-2026-1234; ransomware again."

        assert registry.extract_dynamic(text) == {"DYNAMIC_KEYWORD": ["Ransomware", "ransomware"]}
        assert registry.extract_all(text) == {
            "CVE_ID": ["CVE-2026-1234"],
            "DYNAMIC_KEYWORD": ["Ransomware", "ransomware"],
        }
        assert KeywordPatternRegistry(stemmer=DynamicKeywordStemmer()).extract_dynamic(text) == {}

    def test_extract_all_reports_wrapped_match_once_with_single_spaces(
        self, registry_with_stemmer: KeywordPatternRegistry
    ) -> None:
        registry_with_stemmer.regenerate_dynamic_patterns(["data breach"])
        results = registry_with_stemmer.extract_all("data\nbreach, data  breach, data breach")
        assert results == {"DYNAMIC_KEYWORD": ["data breach"]}


class TestCompileKeywordsIncremental:
    """compile_keywords_incremental is kept as an alias of the full compile."""

    def test_first_call_matches_full_compile(self, stemmer: DynamicKeywordStemmer) -> None:
        kws = ["ransomware", "CVE", "exploit"]
        incremental = stemmer.compile_keywords_incremental(kws)
        for kw in kws:
            assert incremental.search(kw), f"failed to match {kw}"

    def test_grown_bank_matches_like_a_fresh_compile(self) -> None:
        text = "The ransomwares gang struck."
        grown = KeywordPatternRegistry(stemmer=DynamicKeywordStemmer())
        grown.regenerate_dynamic_patterns(["ransomware"])
        grown.regenerate_dynamic_patterns(["ransomware", "ransomwares gang"])
        fresh = KeywordPatternRegistry(stemmer=DynamicKeywordStemmer())
        fresh.regenerate_dynamic_patterns(["ransomware", "ransomwares gang"])

        assert grown.extract_all(text) == fresh.extract_all(text)
        assert grown.extract_all(text) == {"DYNAMIC_KEYWORD": ["ransomwares gang"]}
        assert isinstance(grown._compiled_dynamic, re.Pattern)

    def test_removal_falls_back_to_full_rebuild(self, stemmer: DynamicKeywordStemmer) -> None:
        stemmer.compile_keywords_incremental(["ransomware", "phishing"])
        pattern = stemmer.compile_keywords_incremental(["phishing"])
        assert pattern.search("phishing")
        assert not pattern.search("ransomware")

    def test_reordering_falls_back_to_full_rebuild(self, stemmer: DynamicKeywordStemmer) -> None:
        stemmer.compile_keywords_incremental(["ransomware", "phishing"])
        pattern = stemmer.compile_keywords_incremental(["phishing", "ransomware"])
        assert pattern.search("ransomware")
        assert pattern.search("phishing")

    def test_incremental_growth_across_chunk_boundary(self) -> None:
        """Appending keywords past max_pattern_length still matches everything."""
        stemmer = DynamicKeywordStemmer(stem_mode=StemMode.EXACT, max_pattern_length=50)
        first = [f"kw_{i:05d}" for i in range(100)]
        stemmer.compile_keywords_incremental(first)

        grown = [*first, *(f"kw_{i:05d}" for i in range(100, 200))]
        pattern = stemmer.compile_keywords_incremental(grown)

        text = " ".join(grown)
        matches = {
            match.group(0)
            for match in (pattern.finditer(text) if hasattr(pattern, "finditer") else [])
        }
        assert matches == set(grown)

    def test_empty_keywords_never_matches(self, stemmer: DynamicKeywordStemmer) -> None:
        stemmer.compile_keywords_incremental(["ransomware"])
        pattern = stemmer.compile_keywords_incremental([])
        assert not pattern.search("ransomware")


@pytest.mark.parametrize(
    ("mode", "bank", "text", "expected"),
    [
        (StemMode.PREFIX, ["war", "malware"], "malwarebytes", "malware"),
        (StemMode.PREFIX, ["us", "use"], "used", "use"),
        (StemMode.SUFFIX, ["multi-factor authentication", "actor"], "factor", "actor"),
        (StemMode.REGEX, [r"lock\w+"], "lockbit", r"lock\w+"),
        (StemMode.REGEX, [r"(c2|beacon)(s)?", r"apt\d+"], "APT29", r"apt\d+"),
        (StemMode.REGEX, [r"lock(?=bit)", r"lock\w+"], "lockbit", r"lock(?=bit)"),
    ],
)
def test_match_is_credited_to_the_keyword_whose_pattern_matched(
    mode: StemMode, bank: list[str], text: str, expected: str
) -> None:
    stemmer = DynamicKeywordStemmer(stem_mode=mode)
    stemmer.set_keywords(bank)
    assert [m.keyword for m in stemmer.find_matches(text)] == [expected]


def test_case_sensitive_match_is_credited_to_its_own_spelling() -> None:
    stemmer = DynamicKeywordStemmer(case_sensitive=True)
    stemmer.set_keywords(["IT", "it"])
    assert [m.keyword for m in stemmer.find_matches("it IT")] == ["it", "IT"]


@pytest.mark.parametrize("bank", [[r"(?P<g>lock)\d", r"(?P=g)bit"], [r"(lock)\d", r"\1bit"]])
def test_keyword_referencing_another_keywords_group_does_not_raise(bank: list[str]) -> None:
    stemmer = DynamicKeywordStemmer(stem_mode=StemMode.REGEX)
    stemmer.set_keywords(bank)
    assert stemmer.find_matches("lock1 lockbit")[0].keyword == bank[0]


class TestResolveSourceKeywordLookup:
    """The lazily-built exact-match lookup preserves first-match priority."""

    def test_exact_match_prefers_first_occurrence(self, stemmer: DynamicKeywordStemmer) -> None:
        stemmer.set_keywords(["Ransomware", "ransomware"])
        assert stemmer._resolve_source_keyword("ransomware") == "Ransomware"

    def test_lookup_invalidated_on_keyword_change(self, stemmer: DynamicKeywordStemmer) -> None:
        stemmer.set_keywords(["ransomware"])
        assert stemmer._resolve_source_keyword("ransomware") == "ransomware"
        stemmer.set_keywords(["phishing"])
        assert stemmer._resolve_source_keyword("ransomware") is None
        assert stemmer._resolve_source_keyword("phishing") == "phishing"

    def test_plural_is_credited_to_its_root(self, stemmer: DynamicKeywordStemmer) -> None:
        stemmer.set_keywords(["Ransomware"])
        assert stemmer._resolve_source_keyword("ransomwares") == "Ransomware"

    def test_stem_match_credits_its_own_root(self, stemmer: DynamicKeywordStemmer) -> None:
        stemmer.set_keywords(["war", "award", "game", "video game", "box"])
        matches = stemmer.find_matches("Two awards, video games and boxes.")
        assert [(m.match, m.keyword) for m in matches] == [
            ("awards", "award"),
            ("video games", "video game"),
            ("boxes", "box"),
        ]

    def test_every_default_seed_resolves_its_plural_to_itself(self) -> None:
        stemmer = DynamicKeywordStemmer()
        stemmer.set_keywords(THREAD_SEEDS)
        wrong = {
            kw: stemmer._resolve_source_keyword(f"{kw}s")
            for kw in THREAD_SEEDS
            if stemmer._resolve_source_keyword(f"{kw}s") not in (kw, f"{kw}s")
        }
        assert wrong == {}


class TestRepr:
    """String representations."""

    def test_repr_str(self, stemmer: DynamicKeywordStemmer) -> None:
        assert repr(stemmer) != ""
        assert str(stemmer) != ""
        assert "DynamicKeywordStemmer" in repr(stemmer)


# ── KeywordPatternRegistry tests ─────────────────────────────────────────────


class TestRegistry:
    """Tests for KeywordPatternRegistry."""

    def test_registry_init_defaults(self, registry: KeywordPatternRegistry) -> None:
        assert registry.all_patterns is not None

    def test_registry_with_stemmer(self, registry_with_stemmer: KeywordPatternRegistry) -> None:
        assert registry_with_stemmer.all_patterns is not None

    def test_extract_all_returns_dict(self, registry_with_stemmer: KeywordPatternRegistry) -> None:
        text = "The ransomware used a CVE exploit."
        results = registry_with_stemmer.extract_all(text)
        assert isinstance(results, dict)

    def test_extract_all_caches_static_pattern_compilation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        registry = KeywordPatternRegistry(static_patterns={"CVE_ID": r"CVE-\d{4}-\d{4,7}"})
        original_compile = re.compile
        compile_calls = 0

        def counting_compile(pattern: str, flags: int = 0) -> re.Pattern[str]:
            nonlocal compile_calls
            compile_calls += 1
            return original_compile(pattern, flags)

        monkeypatch.setattr("insight_extractor.stemmer.re.compile", counting_compile)

        first = registry.extract_all("CVE-2026-1234")
        second = registry.extract_all("CVE-2026-5678")

        assert first == {"CVE_ID": ["CVE-2026-1234"]}
        assert second == {"CVE_ID": ["CVE-2026-5678"]}
        assert compile_calls == 1

    def test_extract_all_dynamic_keyword_matches(
        self,
        registry_with_stemmer: KeywordPatternRegistry,
        sample_keywords: list[str],
    ) -> None:
        # regenerate_dynamic_patterns must be called before dynamic matches work
        registry_with_stemmer.regenerate_dynamic_patterns(sample_keywords)
        text = "The ransomware used a CVE exploit."
        results = registry_with_stemmer.extract_all(text)
        all_matches = [m for matches in results.values() for m in matches]
        assert isinstance(all_matches, list)
        assert any(isinstance(m, str) for m in all_matches)
        assert any("ransomware" in m.lower() or "exploit" in m.lower() for m in all_matches)

    def test_regenerate_dynamic_patterns(
        self, registry: KeywordPatternRegistry, sample_keywords: list[str]
    ) -> None:
        registry.regenerate_dynamic_patterns(sample_keywords)
        results = registry.extract_all("ransomware and CVE")
        assert isinstance(results, dict)

    def test_regenerate_dynamic_patterns_incremental_growth(
        self, registry_with_stemmer: KeywordPatternRegistry, sample_keywords: list[str]
    ) -> None:
        """Growing the keyword bank across repeated calls still matches old and new."""
        registry_with_stemmer.regenerate_dynamic_patterns(sample_keywords)
        grown = [*sample_keywords, "zero-day", "botnet"]
        registry_with_stemmer.regenerate_dynamic_patterns(grown)

        results = registry_with_stemmer.extract_all("ransomware, botnet, and a zero-day exploit")
        all_matches = {m.lower() for matches in results.values() for m in matches}
        assert "ransomware" in all_matches
        assert "botnet" in all_matches
        assert "zero-day" in all_matches
