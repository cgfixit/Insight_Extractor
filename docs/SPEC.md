# SPEC.md — insight_extractor

## Overview
Refactored BERT + regex insight extractor as a modern Python 3.12+ package with Pydantic models, proper sentence tokenization, and comprehensive tests.

## Python Version
Python 3.12+ (`requires-python = ">=3.12"`). CI unit-tests 3.12 and 3.13.

## Install and CLI

Live install contract (not the historical `pyproject.toml` sketch later in this file):

```bash
python -m pip install -r requirements.txt -c constraints.txt
python -m pip install -e .
# optional: python -m pip install -e ".[dev]" -c constraints.txt
```

CLI: `python -m insight_extractor [file.txt]` (also the `insight-extract` console script).
Writes `insights_extracted.md` and `insight_extractor_state.json` in the current working
directory.

State restoration validates a JSON object and prepares its keyword runtime before
applying any changes. Invalid JSON/UTF-8, malformed field types, invalid enums,
nonfinite thresholds, invalid model names, and regex-compilation failures raise
`StateLoadError` without mutating the live extractor. Frequencies are nonnegative
integers; keywords are strings; model names are nonempty strings. A missing state
file returns `False`. Missing keyword collections default to empty, omitted
settings retain current values, and unknown metadata is ignored. Legacy
`child_safety` categories map to `ai_safety`. Successful loads invalidate embeddings
lazily and keep the constructor's model: a different saved model name is ignored with a
warning, because a state file is untrusted input and must not choose what gets loaded. The CLI
returns exit code 1 with a controlled error for invalid state.

## Project Structure
```
Insight_Extractor/
├── pyproject.toml
├── requirements.txt
├── constraints.txt
├── LICENSE
├── README.md
├── src/
│   └── insight_extractor/
│       ├── __init__.py
│       ├── __main__.py
│       ├── models.py        # Pydantic models
│       ├── config.py        # StrEnum definitions
│       ├── constants.py     # THREAD_SEEDS, REGEX_PATTERNS
│       ├── stemmer.py       # DynamicKeywordStemmer, KeywordPatternRegistry
│       ├── tokenizer.py     # SentenceTokenizer using model tokenizer
│       ├── extractor.py     # InsightExtractor (main class)
│       ├── exceptions.py    # Custom exceptions
│       ├── utils.py         # Logging setup, helpers
│       └── py.typed
└── tests/
    ├── __init__.py
    ├── conftest.py
    ├── unit/                # Required CI — model-free
    │   ├── __init__.py
    │   ├── test_cli.py
    │   ├── test_exceptions.py
    │   ├── test_extractor.py
    │   ├── test_extractor_encoding.py
    │   ├── test_lazy_imports.py
    │   ├── test_models.py
    │   ├── test_stemmer.py
    │   ├── test_tokenizer.py
    │   └── test_utils.py
    └── integration/         # Optional CI — not a required gate
        ├── __init__.py
        ├── conftest.py      # Fixtures with fake model/tokenizer attached
        ├── fakes.py         # FakeModel / FakeTokenizer / attach_fakes
        ├── test_extractor.py
        └── test_e2e.py
```

---

## Module: `config.py`

```python
from enum import StrEnum
from typing import final

@final
class StemMode(StrEnum):
    EXACT = "exact"
    STEM = "stem"
    PREFIX = "prefix"
    SUFFIX = "suffix"
    FUZZY = "fuzzy"
    REGEX = "regex"

@final
class KeywordCategory(StrEnum):
    THREAT_INTEL = "threat_intel"
    OSINT = "osint"
    AI_SAFETY = "ai_safety"
    AI_INFRA = "ai_infra"
    INFOSEC = "infosec"
    GENERAL = "general"

@final
class PatternLabel(StrEnum):
    CVE_ID = "CVE_ID"
    IP_ADDRESS = "IP_ADDRESS"
    HASH_SHA256 = "HASH_SHA256"
    HASH_MD5 = "HASH_MD5"
    UUID = "UUID"
    URL = "URL"
    DOMAIN = "DOMAIN"
    EMAIL = "EMAIL"
    BTC_WALLET = "BTC_WALLET"
    RANSOM_AMOUNT = "RANSOM_AMOUNT"
    FILE_EXTENSION = "FILE_EXTENSION"
    DARK_WEB = "DARK_WEB"
    TELEGRAM_HANDLE = "TELEGRAM_HANDLE"
    PORT_NUMBER = "PORT_NUMBER"
    TB_GB_DATA = "TB_GB_DATA"
    YEAR = "YEAR"
    PERCENTAGE = "PERCENTAGE"
    DYNAMIC_KEYWORD = "DYNAMIC_KEYWORD"
```

---

## Module: `models.py`

`ExtractResult.regex_entities` contains static matches; `dynamic_keyword_matches`
contains only `DYNAMIC_KEYWORD` matches. Static matching is case-insensitive in both
`InsightExtractor.extract_regex_entities()` and `KeywordPatternRegistry.extract_all()`
and preserves matched spelling. The registry retains its combined static + dynamic
result contract; `KeywordPatternRegistry.extract_dynamic()` returns the dynamic part alone
and is what `extract_dynamic_entities()` calls, so static patterns run once per
`extract()`. Disabling dynamic regex leaves static extraction available.

`KeywordStats.top_keywords` reports `keyword_freq`: 1 when a keyword joins the bank, plus
one per match of that keyword (stemmed forms included) in every `extract()` call, carried
across runs by the state file.

All models use Pydantic `BaseModel` v2 with `from __future__ import annotations`.

```python
from pydantic import BaseModel, Field, field_validator
from datetime import datetime

class MatchInfo(BaseModel):
    match: str
    keyword: str
    start: int
    end: int
    stemmed: bool

class KeywordStats(BaseModel):
    total_keywords: int
    total_categories: int
    category_counts: dict[str, int]
    top_keywords: list[tuple[str, int]]
    stem_mode: str
    case_sensitive: bool
    custom_suffixes: tuple[str, ...]
    last_updated: str | None = None

class SemanticHit(BaseModel):
    keyword: str
    score: float
    context: str

class SentenceScore(BaseModel):
    sentence: str
    score: float

class ExtractResult(BaseModel):
    timestamp: str
    input_hash: str
    word_count: int
    regex_entities: dict[str, list[str]]
    dynamic_keyword_matches: dict[str, list[str]]
    semantic_keywords: list[SemanticHit]
    key_sentences: list[SentenceScore]
    newly_expanded_keywords: list[str]
    total_tracked_keywords: int
    keyword_stats: KeywordStats

    @field_validator("timestamp")
    @classmethod
    def validate_timestamp(cls, v: str) -> str:
        datetime.fromisoformat(v.replace("Z", "+00:00"))
        return v
```

---

## Module: `exceptions.py`

```python
class InsightExtractorError(Exception):
    """Base exception for the insight_extractor package."""

    def __init__(self, message: str, *, details: dict[str, object] | None = None) -> None:
        super().__init__(message)
        self.details: dict[str, object] = details if details is not None else {}

class ConfigLoadError(InsightExtractorError, ValueError):
    """Raised when configuration file loading fails."""

class ModelLoadError(InsightExtractorError, RuntimeError):
    """Raised when the BERT model fails to load."""

class StateLoadError(InsightExtractorError):
    """Raised when state file loading fails."""

class PatternCompileError(InsightExtractorError):
    """Raised when regex pattern compilation fails."""
```

---

## Module: `constants.py`

Move `THREAD_SEEDS` and `REGEX_PATTERNS` here. Use type aliases from models.

```python
type RegexPatternDict = dict[str, str]
type KeywordList = list[str]

THREAD_SEEDS: KeywordList = [...same as original...]

REGEX_PATTERNS: RegexPatternDict = {
    PatternLabel.CVE_ID: r"CVE-\d{4}-\d{4,7}",
    ...
}
```

---

## Module: `tokenizer.py`

```python
if TYPE_CHECKING:
    from transformers import PreTrainedTokenizerBase

class SentenceTokenizer:
    """Sentence tokenization using the model's HuggingFace tokenizer."""

    def __init__(self, model_name: str = "sentence-transformers/all-MiniLM-L6-v2") -> None:
        self.model_name = model_name
        self._tokenizer: PreTrainedTokenizerBase | None = None

    @property
    def tokenizer(self) -> PreTrainedTokenizerBase:
        if self._tokenizer is None:
            from transformers import AutoTokenizer  # lazy: keeps import torch-free

            loaded = AutoTokenizer.from_pretrained(self.model_name)
            if loaded is None:
                raise ModelLoadError(f"No tokenizer found for model '{self.model_name}'")
            self._tokenizer = loaded
        return self._tokenizer

    def tokenize_sentences(self, text: str, max_tokens: int = 512) -> list[str]:
        """
        Split text with utils.split_sentences, then chunk any sentence over
        max_tokens with chunk_text(overlap=min(50, max_tokens - 1)).
        """

    def count_tokens(self, text: str) -> int:
        """Return token count for text."""
        return len(self.tokenizer.encode(text, add_special_tokens=False))

    def chunk_text(self, text: str, max_tokens: int = 512, overlap: int = 50) -> list[str]:
        """
        Split text into chunks of max_tokens with optional overlap.
        Uses the model's tokenizer for accurate token counting.
        Invalid budgets/overlap raise ValueError before tokenization.
        """
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
            raise ValueError("max_tokens must be a positive integer")
        if (
            isinstance(overlap, bool)
            or not isinstance(overlap, int)
            or not 0 <= overlap < max_tokens
        ):
            raise ValueError("overlap must be an integer in [0, max_tokens)")
        offsets = None
        tokens: list[int] = []
        if getattr(self.tokenizer, "is_fast", False):
            encoding = self.tokenizer(text, add_special_tokens=False, return_offsets_mapping=True)
            offsets = encoding["offset_mapping"]
            token_count = len(offsets)
        else:
            tokens = self.tokenizer.encode(text, add_special_tokens=False)
            token_count = len(tokens)
        if token_count <= max_tokens:
            return [text]
        chunks: list[str] = []
        start = 0
        while start < token_count:
            end = min(start + max_tokens, token_count)
            if offsets is not None:
                chunks.append(text[offsets[start][0] : offsets[end - 1][1]])
            else:
                decoded = self.tokenizer.decode(tokens[start:end], skip_special_tokens=True)
                chunks.append(decoded if isinstance(decoded, str) else " ".join(decoded))
            if end == token_count:
                break
            start = end - overlap
        return chunks
```

Chunk text is the verbatim source span of each token window, taken from the fast
tokenizer's `offset_mapping`. Windows are not snapped to word boundaries: the token
windows, overlap, and termination are the same as the decode-based implementation;
only the emitted text changes. Decoding an uncased WordPiece window lowercases it,
re-spaces punctuation (`https : / / www`), drops `[UNK]` characters, and can start
with `##` pieces, and those chunks surface as `SemanticHit.context`. Slow tokenizers
have no offsets and keep the decode path.

The live `tokenize_sentences` implementation validates a positive integer budget,
including for empty input, and uses `overlap=min(50, max_tokens - 1)` when chunking
oversized sentences. Zero-overlap windows preserve the entire token sequence;
chunking stops as soon as a window reaches the final token.
Sentence units come from `utils.split_sentences`, which `extract_key_sentences`
also uses: wrapped prose joins until terminal punctuation, while blank lines, list
items, quotes, headings, and Markdown/box-drawing table rows bound units, so a table
row is never merged with its neighbours or split at a `?` inside a cell.

---

## Module: `stemmer.py`

Same as the current enhanced file's `DynamicKeywordStemmer` and `KeywordPatternRegistry` classes, but:
- Use Pydantic models where appropriate
- Import from `config.py`, `exceptions.py`, `constants.py`
- Type aliases: `MatchResultList = list[MatchInfo]` (Pydantic)
- `compile_keywords` orders alternatives longest first (caller order in `REGEX` mode), so a
  keyword listed after its own prefix still matches (`trade deadline` vs `trade`)
- `compile_keywords_incremental` is an alias of `compile_keywords`; the bank is always
  compiled in one go, so a grown bank matches exactly like a freshly loaded one
- `find_matches` credits a match to the first keyword, in compile order, whose own pattern
  produces it. When matching ignores case outside `REGEX` mode, two lookups run first: the
  exact keyword, then (`STEM` mode only) the match minus one configured suffix, shortest first
- `KeywordPatternRegistry.extract_dynamic(text)` runs only the dynamic keyword pattern

---

## Module: `extractor.py`

The main `InsightExtractor` class. Key changes:

```python
class InsightExtractor:
    def __init__(
        self,
        model_name: str = "sentence-transformers/all-MiniLM-L6-v2",
        config_path: str | Path | None = None,
        seed_keywords: list[str] | None = None,
        top_k: int = 10,
        similarity_threshold: float = 0.38,
        dynamic_expansion_top_n: int = 15,
        *,
        stem_mode: StemMode = StemMode.STEM,
        enable_dynamic_regex: bool = True,
        custom_stem_suffixes: tuple[str, ...] | None = None,
        output_dir: str | Path = ".",
    ) -> None:
        ...

    def extract(self, text: str, *, update_keywords: bool = True) -> ExtractResult:
        ...  # returns Pydantic ExtractResult

    def update_thread_keywords(self, new_text: str, *, auto_expand: bool = True) -> list[str]:
        """
        Rank new_text's terms by TF-IDF, keep the top dynamic_expansion_top_n, drop
        candidates redundant with the bank, then add each candidate whose best cosine
        similarity to any bank keyword is >= similarity_threshold. If none qualifies,
        add the single top-ranked unseen candidate, unless a bank keyword or phrase is
        itself among the candidates (in-domain text adds nothing).

        The gate measures relatedness to the bank, not term quality: with the default
        multi-domain seeds, generic words clear 0.38 more easily than new domain terms.
        This is accepted behaviour (issue #53; measurements in the README).
        """
        ...

    def save_results_to_markdown(self, result: ExtractResult, filename: str = "insights_extracted.md") -> Path:
        """Write extraction results to a Markdown file in the output directory."""
        ...
```

A config file's values are validated before any is applied: `seed_keywords` must be a list
of strings, `similarity_threshold` a finite number, `stem_mode` a `StemMode` value.
Otherwise the constructor logs a warning and keeps its own arguments.

The `save_results_to_markdown` method formats results as follows (live format since
PR #15; every interpolated value passes through `_markdown_text`, which HTML-escapes it,
joins it onto one line, and backslash-escapes Markdown punctuation, so `CVE_ID` is written
`CVE\_ID`):
```markdown
# Insight Extraction Results

**Generated:** {timestamp}

**Input Hash:** {input_hash}

**Word Count:** {word_count}

**Total Tracked Keywords:** {total_tracked_keywords}

---

## Regex Entities

### CVE\_ID

- match1
- match2

## Dynamic Keyword Matches

### DYNAMIC\_KEYWORD

- match1

## Semantic Keywords

| Keyword | Score | Context |
|---------|-------|---------|
| {keyword} | {score:.4f} | {context} |

## Key Sentences

| Score | Sentence |
|-------|----------|
| {score:.4f} | {sentence} |

## Newly Expanded Keywords

{comma-separated keywords, or *No new keywords expanded.*}

## Keyword Statistics

- **Total Keywords:** {total_keywords}
- **Categories:** {category_counts as JSON}
- **Top Keywords:** {top_keywords}
- **Stem Mode:** {stem_mode}
- **Case Sensitive:** {case_sensitive}
```

The four metadata lines are separate paragraphs so Markdown viewers do not join them
into one line. Empty sections render as `*No regex entities found.*`, `*No dynamic keyword matches
found.*`, or a single `| — | — |` table row.

---

## Module: `utils.py`

```python
import logging
from datetime import datetime

def setup_logging(level: int = logging.INFO) -> logging.Logger:
    ...

def truncate_text(text: str, max_length: int = 120, suffix: str = "...") -> str:
    ...

def sanitize_filename(name: str) -> str:
    ...

def split_sentences(text: str) -> list[str]:
    ...  # the single Markdown-aware sentence splitter (see tokenizer.py above)

def format_timestamp(dt: datetime | None = None) -> str:
    ...  # ISO 8601 UTC with a trailing "Z"

def compute_text_hash(text: str, length: int = 16) -> str:
    ...  # truncated SHA-256 hex digest
```

---

## Module: `__main__.py`

```python
from insight_extractor.extractor import InsightExtractor
from insight_extractor.utils import setup_logging
from pathlib import Path
import sys

setup_logging()
extractor = InsightExtractor()
# ... same CLI logic as original, but call save_results_to_markdown() at end
```

---

## Module: `__init__.py`

```python
from __future__ import annotations

__version__ = "2.0.0"
__all__ = [
    "InsightExtractor",
    "DynamicKeywordStemmer",
    "KeywordPatternRegistry",
    "SentenceTokenizer",
    "StemMode",
    "KeywordCategory",
    "PatternLabel",
    "ExtractResult",
    "MatchInfo",
    "KeywordStats",
    "SemanticHit",
    "SentenceScore",
    "THREAD_SEEDS",
    "REGEX_PATTERNS",
    "InsightExtractorError",
    "ConfigLoadError",
    "ModelLoadError",
    "StateLoadError",
    "PatternCompileError",
    "__version__",
]
```

The four heavy classes resolve through a module `__getattr__` lazy-import map, so
`import insight_extractor` does not import torch (`tests/unit/test_lazy_imports.py`).

---

## pyproject.toml

The live pin set is `requirements.txt` + `constraints.txt` + the `[project]` table in
the repo-root `pyproject.toml` (`accelerate>=1.15.0`, `transformers>=5.10.0,<6.0.0`).
The block below is a historical design sketch and is **not** the current pin set.

```toml
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "insight-extractor"
version = "2.0.0"
description = "BERT + regex insight extractor with dynamic keyword stemmer"
readme = "README.md"
requires-python = ">=3.12"
license = {text = "MIT"}
authors = [{name = "Author", email = "author@example.com"}]
classifiers = [
    "Development Status :: 4 - Beta",
    "Intended Audience :: Developers",
    "Programming Language :: Python :: 3",
    "Programming Language :: Python :: 3.12",
    "Programming Language :: Python :: 3.13",
]
dependencies = [
    "sentence-transformers>=3.0.0",
    "scikit-learn>=1.5.0",
    "pyyaml>=6.0",
    "pydantic>=2.0",
    "transformers>=4.40.0",
    "numpy>=1.26.0",
]

[project.optional-dependencies]
dev = [
    "pytest>=8.0",
    "pytest-cov>=5.0",
    "ruff>=0.6.0",
    "mypy>=1.11",
]

[project.scripts]
insight-extract = "insight_extractor.__main__:main"

[tool.ruff]
line-length = 100
target-version = "py312"

[tool.mypy]
python_version = "3.12"
strict = true

[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["src"]
addopts = "-v --tb=short"
```

---

## Test Requirements

Required CI (every push/PR): `ruff check`, `ruff format --check`, `mypy` (strict),
`pytest tests/unit/` on Python 3.12 and 3.13, plus a CLI smoke job that uses fake BERT
boundaries. `tests/unit/` must not download models.

Optional integration CI (`pytest tests/integration/`) runs only on `workflow_dispatch`
or a qualifying **push** commit message containing `[run-integration]`. A PR commit
message alone does not enable it. The suite covers full extractor orchestration
against the live public API with injected fake model/tokenizer boundaries and does
not download BERT weights. Required CI passing still does not imply a live-model run.

### conftest.py
- Fixtures for `InsightExtractor`, `DynamicKeywordStemmer`, `SentenceTokenizer`
- Fixtures for sample texts, tmp directories

### test_stemmer.py
- Test all StemMode pattern generation
- Test longest-keyword-first matching and stemmed-match attribution
- Test compile_keywords with edge cases (empty, single, many)
- Test find_matches with positions
- Test add/remove keyword cache invalidation

### test_models.py
- Test all Pydantic model instantiation
- Test validation errors (bad timestamp, negative score, etc.)
- Test serialization/deserialization round-trip

### test_tokenizer.py
- Test sentence tokenization
- Test token counting
- Test text chunking with various sizes
- Test chunking with overlap

### test_extractor.py (unit — inject fake `_model` / `_tokenizer`)
- Test extract() returns ExtractResult
- Test regex entity extraction
- Test semantic keyword matching
- Test key sentence scoring
- Test keyword expansion
- Test state save/load round-trip
- Test markdown output generation

### test_extractor.py / test_e2e.py (integration — optional, not a required gate)
- Full-pipeline orchestration against live `ExtractResult` / constructor APIs
- Inject fake `_model` / `_tokenizer` (no network, no weight download)
- Does not certify real BERT inference; keep true weight checks separate if needed
