"""OCR text values: words in order (`normalizers.words_in_order_spans`), and its time on
noisy text (the reviewer's probes 2-5).

The earlier regular expression (`word gap word gap ...` with a bounded lazy gap)
backtracked exponentially on text full of one-letter tokens: a value of four one-letter
words took seconds, six more than a minute. The linear scan answers the same question
in milliseconds.
"""

import random
import time
from collections.abc import Callable

import pytest

from digital_mailroom.extraction import normalizers
from digital_mailroom.extraction.grounding import ground_fields

# Generous: the scan takes milliseconds; the old pattern took seconds to minutes.
TIME_LIMIT_SECONDS = 1.0


def spans(value: str, text: str) -> tuple[tuple[int, int], ...]:
    return normalizers.words_in_order_spans(
        normalizers.ocr_words(value), normalizers.normal(text, folded=True)
    )


def found(value: str, text: str) -> list[str]:
    norm = normalizers.normal(text, folded=True)
    return [norm[start:end] for start, end in spans(value, text)]


# ------------------------------------------------------------------------ matching


def test_words_in_order_with_noise_between() -> None:
    text = "1 Ubezpieczenie sprzetu elektronicznego - polisa usl. 1 2 060,00 zw\nroczna"
    value = "Ubezpieczenie sprzętu elektronicznego \u2013 polisa roczna"
    assert found(value, text) == [normalizers.normal(text, folded=True)[2:]]


def test_words_must_be_whole_and_in_order() -> None:
    assert found("sala konferencyjna", "konferencyjna sala") == []
    assert found("sala", "salami") == []
    assert found("sala konferencyjna", "sala, konferencyjna") == ["sala, konferencyjna"]


def test_a_gap_is_at_most_ocr_word_gap_characters() -> None:
    near = "sala " + "x" * (normalizers.OCR_WORD_GAP - 2) + " duza"
    far = "sala " + "x" * (normalizers.OCR_WORD_GAP - 1) + " duza"
    assert found("sala duza", near) == [near]
    assert found("sala duza", far) == []


def test_a_short_word_must_follow_directly() -> None:
    # `z` would be found by chance in any noise: only punctuation may precede it.
    assert found("kurs z egzaminem", "kurs - z egzaminem") == ["kurs - z egzaminem"]
    assert found("kurs z egzaminem", "kurs bhp z egzaminem") == []
    # ... while the word after it may still be some way off.
    assert found("kurs z egzaminem", "kurs z | 2 | egzaminem") == ["kurs z | 2 | egzaminem"]


def test_the_shortest_span_ending_at_a_word_is_taken() -> None:
    assert found("sala duza", "sala sala duza") == ["sala duza"]


def test_spans_do_not_overlap_and_run_left_to_right() -> None:
    text = "sala duza\nsala duza"
    assert spans("sala duza", text) == ((0, 9), (10, 19))


def test_a_value_without_words_is_not_found() -> None:
    assert spans("- / -", "- / -") == ()


# -------------------------------------------------------------------- time (probes)


def timed[T](function: Callable[[], T]) -> tuple[float, T]:
    start = time.perf_counter()
    result = function()
    return time.perf_counter() - start, result


@pytest.mark.parametrize("count", [4, 6, 8, 10, 12, 30])
def test_probe2_one_letter_words_with_a_miss_at_the_end(count: int) -> None:
    value = " ".join(["a"] * count + ["zzz"])
    text = " ".join(["a"] * 200)
    seconds, result = timed(lambda: spans(value, text))
    assert result == ()
    assert seconds < TIME_LIMIT_SECONDS


def test_probe2_a_realistic_repetitive_line() -> None:
    value = "Szkolenie z zakresu BHP i ppoz w dniu 12 i 13 z egzaminem o kod X"
    text = "Szkolenie z zakresu BHP i ppoz w dniu 12 i 13 z egzaminem o kod Y\n" * 30
    seconds, result = timed(lambda: spans(value, text))
    assert result == ()
    assert seconds < TIME_LIMIT_SECONDS


PROBE3_LINE = (
    "usluga szkolenia z zakresu bhp i ppoz w dniu 12 i 13 z egzaminem o kod x w sali nr 2 i 3"
)
PROBE3_WORDS = PROBE3_LINE.split(" ")


@pytest.mark.parametrize("count", [4, 8, 12, 16, len(PROBE3_WORDS)])
def test_probe3_a_prefix_of_a_line_with_a_missing_last_word(count: int) -> None:
    value = " ".join(PROBE3_WORDS[:count]) + " qqq"
    text = (" ".join(PROBE3_WORDS[:count]) + " y\n") * 10
    seconds, result = timed(lambda: spans(value, text))
    assert result == ()
    assert seconds < TIME_LIMIT_SECONDS


def noise() -> str:
    """Probes 4 and 5: the tokens Tesseract makes of table rules and stains."""
    rng = random.Random(1)
    tokens = ["i", "1", "|", "l", "a", "z", "w", "o", "—", "2", "3", "e"]
    return " ".join(rng.choice(tokens) for _ in range(400))


@pytest.mark.parametrize(
    ("head", "value", "grounded"),
    [
        ("Pakiet szkolen 1 z 2", "Pakiet szkolen 1 z 2", True),
        ("Pakiet szkolen 1 z 2", "Pakiet szkolen 1 z 2 i a w o e qqq", False),
        ("Pakiet szkolen 1 z 2", " ".join("i1laz wo23e" * 3) + " qqq", False),
        ("Kurs i szkolenie a w o e", "Kurs i szkolenie a w o e z 1 2 3 qqq", False),
        ("x", " ".join(["i", "1", "l", "a", "z", "w", "o", "2", "3", "e"] * 3), False),
    ],
)
def test_probes_4_and_5_grounding_a_line_name_in_noisy_ocr_text(
    head: str, value: str, grounded: bool
) -> None:
    text = head + "\n" + noise() + "\nRazem 100,00"
    seconds, result = timed(lambda: ground_fields({"lines": [{"name": value}]}, text, ocr=True))
    assert result["lines[0].name"].grounded is grounded
    assert seconds < TIME_LIMIT_SECONDS
