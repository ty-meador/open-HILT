"""``Redactions.mask`` checked on generated text against the rule it implements (#181).

The rule is stated on the text as it was given. Secrets are taken longest first, and
equal lengths in the order they were registered. Each claims every stretch of that
text which spells it and which no earlier secret has claimed. One marker replaces
each claimed stretch, and every other character is returned as it was.

The defect was a mask that searched what it had written: the marker one secret had
just become was text to the next, and ``RED`` cut into it. The model here marks
positions in the given text and never builds a masked text to search, so it cannot
repeat that mistake. The secrets are drawn from the marker's own letters so that a
mask which does repeat it is caught.
"""

import re

from hypothesis import example, given, settings
from hypothesis import strategies as st

from hilt.redaction import REDACTED, Redactions

type _Case = tuple[tuple[str, ...], str]

_PROPERTY = settings(max_examples=400, database=None, deadline=None)

# Every stretch of the marker: one bracket, ``RED``, ``ACT``, ``ED>``, the marker whole.
_MARKER_STRETCHES = st.sampled_from(
    sorted(
        {
            REDACTED[start:end]
            for start in range(len(REDACTED))
            for end in range(start + 1, len(REDACTED) + 1)
        }
    )
)
# The marker's letters, one filler, and three characters a regular expression reads
# as syntax. An alphabet this small makes secrets overlap, nest, and spell the marker
# far more often than real text would.
_WORDS = st.text(alphabet="<>REDACTx.|\\", min_size=1, max_size=4)
_MARKER_CARRIERS = st.tuples(_WORDS, _WORDS).map(REDACTED.join)


@st.composite
def _cases(draw: st.DrawFn) -> _Case:
    """Draw secrets in registration order and a text built from them and the marker."""
    secret = _MARKER_STRETCHES | _WORDS | _MARKER_CARRIERS | st.just(REDACTED)
    secrets = draw(st.lists(secret, min_size=1, max_size=4))
    # A secret made from the end of one already drawn and a new tail overlaps it, and
    # the seam is a text that spells both across the same characters. Cut at the first
    # character, the new secret contains the old one instead.
    seams: list[str] = []
    for _ in range(draw(st.integers(min_value=0, max_value=2))):
        whole = draw(st.sampled_from(secrets))
        cut = draw(st.integers(min_value=0, max_value=len(whole) - 1))
        tail = draw(_WORDS)
        secrets.append(whole[cut:] + tail)
        seams.append(whole + tail)
    spelled = st.sampled_from(secrets + seams)
    parts = draw(st.lists(spelled | _MARKER_STRETCHES | _WORDS, min_size=1, max_size=8))
    return tuple(secrets), "".join(parts)


def _without_brackets(case: _Case) -> _Case:
    secrets, text = case
    return secrets, text.replace("<", "").replace(">", "")


def _registry(secrets: tuple[str, ...]) -> Redactions:
    redactions = Redactions()
    for secret in secrets:
        redactions.register(secret)
    return redactions


def _kept(secrets: tuple[str, ...], text: str) -> list[str]:
    """The stretches of ``text`` the rule leaves on the record, in order.

    One more than the stretches it claims: an empty string stands between two claims
    that touch, and before or after a claim at either end.
    """
    claimed = [False] * len(text)
    starts: set[int] = set()
    for secret in sorted(dict.fromkeys(secrets), key=len, reverse=True):
        start = text.find(secret)
        while start != -1:
            end = start + len(secret)
            if not any(claimed[start:end]):
                claimed[start:end] = [True] * len(secret)
                starts.add(start)
            start = text.find(secret, start + 1)
    kept = [""]
    for position, character in enumerate(text):
        if position in starts:
            kept.append("")
        if not claimed[position]:
            kept[-1] += character
    return kept


def _survivors(secrets: tuple[str, ...], kept: list[str]) -> list[tuple[str, str]]:
    """Each registered secret that a stretch left on the record still spells."""
    return [(secret, stretch) for secret in secrets for stretch in kept if secret in stretch]


class TestMaskProperties:
    @_PROPERTY
    @given(case=_cases())
    @example(case=(("hunter2", "RED"), "pw=hunter2"))
    @example(case=(("hunter2", "ACT"), "pw=hunter2"))
    @example(case=(("hunter2", "ED>x"), "pw=hunter2x"))
    @example(case=(("abc", "bcd"), "abcd"))
    @example(case=(("bcd", "abc"), "abcd"))
    @example(case=(("xab", "abcd"), "xabcd"))
    @example(case=((f"hilt-{REDACTED}-credential", "RED"), f"s hilt-{REDACTED}-credential e"))
    @example(case=(("RED",), ""))
    def test_mask_is_the_rule_applied_to_the_text_as_given(self, case: _Case) -> None:
        secrets, text = case
        kept = _kept(secrets, text)

        masked = _registry(secrets).mask(text)

        # Text outside the claimed stretches is identical to the input, and each
        # claimed stretch is one whole marker. A marker cut into by a later
        # replacement, or a character of the input lost beside one, is a mismatch.
        assert masked == REDACTED.join(kept)
        # No registered secret survives outside a marker the pass wrote: nothing the
        # rule leaves on the record spells one.
        assert not _survivors(secrets, kept)

    @_PROPERTY
    @given(case=_cases().map(_without_brackets))
    @example(case=(("hunter2", "RED"), "pw=hunter2"))
    @example(case=(("hunter2", "<"), "pw=hunter2"))
    def test_every_bracket_the_mask_writes_belongs_to_a_whole_marker(self, case: _Case) -> None:
        # The same properties read off the output alone, with no model to trust. The
        # text has no bracket of its own, so every bracket in the output was written
        # by the mask, and splitting on the marker recovers exactly what was kept.
        secrets, text = case

        masked = _registry(secrets).mask(text)

        assert re.fullmatch(rf"(?:[^<>]|{re.escape(REDACTED)})*", masked), masked
        kept = masked.split(REDACTED)
        assert not _survivors(secrets, kept)
        # What was kept is the input's own text, in the input's order.
        cursor = 0
        for stretch in kept:
            found = text.find(stretch, cursor)
            assert found != -1, (stretch, text)
            cursor = found + len(stretch)
