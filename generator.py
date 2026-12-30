import itertools
import string
from pathlib import Path
from typing import Iterable, Iterator

VOWELS = "aeiou"
CONSONANTS = "".join(c for c in string.ascii_lowercase if c not in VOWELS)

PATTERN_PRESETS = {
    "CVCV (4-letter pronounceable)": "CVCV",
    "CVCVC (5-letter pronounceable)": "CVCVC",
    "CVCCV (5-letter pronounceable)": "CVCCV",
    "L_LL (4-char underscore)": "L_LL",
    "LL_L (4-char underscore)": "LL_L",
    "LLDD (2 letters + 2 digits)": "LLDD",
    "CVCVDD (word + 2 digits)": "CVCVDD",
}


def is_valid_roblox_format(name: str) -> bool:
    """Checks basic Roblox username formatting rules."""
    if not (3 <= len(name) <= 20):
        return False
    if name.startswith("_") or name.endswith("_") or "__" in name:
        return False
    return True


def gen_bruteforce(
    length: int,
    letters: bool = True,
    digits: bool = False,
    underscore: bool = False,
) -> Iterator[str]:
    """Yields all valid-format combinations of the given length."""
    chars = ""
    if letters:
        chars += string.ascii_lowercase
    if digits:
        chars += string.digits
    if underscore:
        chars += "_"

    if not chars:
        raise ValueError("Select at least one character set.")

    for combo in itertools.product(chars, repeat=length):
        name = "".join(combo)
        if is_valid_roblox_format(name):
            yield name


def count_bruteforce(
    length: int,
    letters: bool = True,
    digits: bool = False,
    underscore: bool = False,
) -> int:
    """Estimates total combinations for the given brute-force settings."""
    n = (26 if letters else 0) + (10 if digits else 0) + (1 if underscore else 0)
    return n ** length


def gen_pattern(pattern: str) -> Iterator[str]:
    """
    Yields combinations matching a pattern:
      C = consonant, V = vowel, L = any letter, D = digit, _ = underscore
    """
    mapping = {
        "C": CONSONANTS,
        "V": VOWELS,
        "L": string.ascii_lowercase,
        "D": string.digits,
        "_": "_",
    }
    clean = pattern.strip()
    if not clean:
        raise ValueError("Pattern cannot be empty.")

    pools = []
    for ch in clean:
        if ch in mapping:
            pools.append(mapping[ch])
        elif ch.isalnum() or ch == "_":
            pools.append(ch.lower())
        else:
            raise ValueError(f"Unsupported pattern character: {ch!r}")

    for combo in itertools.product(*pools):
        name = "".join(combo)
        if is_valid_roblox_format(name):
            yield name


def count_pattern(pattern: str) -> int:
    """Calculates total combinations for a pattern."""
    mapping = {
        "C": len(CONSONANTS),
        "V": len(VOWELS),
        "L": 26,
        "D": 10,
        "_": 1,
    }
    total = 1
    for ch in pattern.strip():
        total *= mapping.get(ch, 1)
    return total


def load_words(filepath: str, min_len: int = 3, max_len: int = 10) -> list[str]:
    """Loads unique alphabetic words from a file."""
    path = Path(filepath)
    if not path.exists():
        raise FileNotFoundError(f"Wordlist not found: {filepath}")

    seen = set()
    words = []
    with path.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            word = line.strip().lower()
            if min_len <= len(word) <= max_len and word.isalpha() and word not in seen:
                seen.add(word)
                words.append(word)
    return words


def gen_words_and_numbers(
    base_words: Iterable[str],
    max_digits: int = 2,
    include_plain: bool = True,
    include_underscore: bool = False,
) -> Iterator[str]:
    """
    Combines base words with numeric suffixes (e.g. nova, nova7, nova07, nova_07).
    """
    separators = ["", "_"] if include_underscore else [""]

    for raw in base_words:
        word = raw.strip().lower()
        if not word:
            continue

        if include_plain and is_valid_roblox_format(word):
            yield word

        for sep in separators:
            for d_len in range(1, max_digits + 1):
                for num in range(10 ** d_len):
                    candidate = f"{word}{sep}{num:0{d_len}d}"
                    if is_valid_roblox_format(candidate):
                        yield candidate


def count_words_and_numbers(
    word_count: int,
    max_digits: int = 2,
    include_plain: bool = True,
    include_underscore: bool = False,
) -> int:
    """Estimates total combinations for words + numbers mode."""
    per_word = 1 if include_plain else 0
    seps = 2 if include_underscore else 1
    for d_len in range(1, max_digits + 1):
        per_word += seps * (10 ** d_len)
    return word_count * per_word
