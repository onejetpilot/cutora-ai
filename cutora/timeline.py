from dataclasses import dataclass, replace
import math
import re


@dataclass(frozen=True)
class Word:
    text: str
    start: float
    end: float
    probability: float = 1.0


@dataclass(frozen=True)
class Interval:
    start: float
    end: float
    reason: str = ""


def plan(duration, words, silences, mode):
    if mode == "none" or not words:
        return []
    threshold = 1.0 if mode == "smart" else 1.8
    cuts = []
    for silence in silences:
        cursor = silence.start
        for word in words:
            left, right = word.start - .09, word.end + .09
            if right <= cursor:
                continue
            if left >= silence.end:
                break
            if left - cursor >= threshold:
                cuts.append(Interval(cursor + .14, left - .14, "pause"))
            cursor = max(cursor, right)
        if silence.end - cursor >= threshold:
            cuts.append(Interval(cursor + .14, silence.end - .14, "pause"))
    if mode == "smart":
        for index, word in enumerate(words):
            token = word.text.strip().lower()
            previous = words[index - 1] if index else None
            filler = re.fullmatch(r"(?:э{2,}|м{2,}|а{3,}|um+|uh+)[,.!?…]*", token)
            restart = (
                previous and re.fullmatch(r"[^\W\d_]{3,}[-–]", token)
                and previous.end + .06 <= word.start and index + 1 < len(words)
                and words[index + 1].text.strip().lower().startswith(token[:-1])
            )
            if word.probability < .80 or not (filler or restart):
                continue
            following = words[index + 1] if index + 1 < len(words) else None
            if (previous and previous.end + .04 > word.start
                    or following and word.end + .04 > following.start
                    or word.end - word.start < .12):
                continue
            cuts.append(Interval(word.start, word.end, "filler" if filler else "restart"))
    # Quantize to the same grid used by the video and audio filters, inward.
    cuts = sorted(cuts, key=lambda cut: cut.start)
    accepted = []
    for cut in cuts:
        start = math.ceil(max(cut.start, .12) * 30) / 30
        end = math.floor(min(cut.end, duration - .12) * 30) / 30
        if end - start >= .09 and (not accepted or start - accepted[-1].end >= .1):
            accepted.append(Interval(start, end, cut.reason))
    # Avoid collapsing clips containing only fillers.
    return accepted if any(remap(words, keep_ranges(duration, accepted))) else []


def keep_ranges(duration, cuts):
    cursor = 0.0
    kept = []
    for cut in cuts:
        if not cursor <= cut.start < cut.end <= duration:
            raise ValueError("Некорректный монтажный интервал")
        if cut.start > cursor:
            kept.append(Interval(cursor, cut.start))
        cursor = cut.end
    if cursor < duration:
        kept.append(Interval(cursor, duration))
    return kept


def remap(words, kept):
    offset = 0.0
    for clip in kept:
        for word in words:
            start, end = max(word.start, clip.start), min(word.end, clip.end)
            # Drop deliberately removed words whose remaining slivers are frame rounding.
            if end - start >= min(.045, (word.end - word.start) * .55) and end > start:
                yield replace(word, start=start - clip.start + offset, end=end - clip.start + offset)
        offset += clip.end - clip.start
