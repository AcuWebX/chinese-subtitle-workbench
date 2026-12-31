"""Whisper first pass and selective recovery of speech in uncovered intervals."""
import re

import numpy as np
from faster_whisper.vad import get_speech_timestamps

from .translation import clean_speech

RATE = 16000
MODEL = "deepdml/faster-whisper-large-v3-turbo-ct2"


def words_from_segments(segments, duration, offset=0.0, retry=False):
    words = []
    for segment in segments:
        if retry and (segment.avg_logprob < -1.05 or segment.no_speech_prob > 0.72
                      or segment.compression_ratio > 2.4):
            continue
        text = clean_speech(segment.text)
        if not text:
            continue
        tokens = [w for w in (segment.words or []) if w.word.strip()]
        # If alignment lost part of the sentence, retain the complete segment.
        joined = "".join(w.word for w in tokens)
        if (not tokens or re.sub(r"\s", "", joined) != re.sub(r"\s", "", text)
                or any(w.start is None or w.end is None for w in tokens)):
            entries = [(segment.start, segment.end, " " + text)]
        else:
            entries = [(w.start, w.end, w.word) for w in tokens]
        for start, end, token in entries:
            start = max(0.0, float(start))
            end = min(duration, max(float(end), start + 0.04))
            if start < end:
                words.append((offset + start, offset + end, token))
    return words


def groups_from_words(words, duration):
    groups = []
    current = []

    def emit():
        # Whisper tokens carry spaces for Latin words, and none for CJK.
        text = clean_speech("".join(w[2] for w in current))
        if text:
            groups.append(dict(start=current[0][0], end=current[-1][1], text=text))
        current.clear()

    for word in sorted(words, key=lambda w: w[0]):
        if current:
            gap = word[0] - current[-1][1]
            elapsed = word[1] - current[0][0]
            if (gap >= 0.7 or elapsed > 5.5
                    or (gap >= 0.25 and re.search(r"[.!?…。！？]$", current[-1][2]))):
                emit()
        current.append(word)
        if word[1] - current[0][0] >= 1.2 and re.search(r"[.!?…。！？]$", word[2]):
            emit()
    if current:
        emit()
    for i, group in enumerate(groups):
        limit = groups[i + 1]["start"] if i + 1 < len(groups) else duration
        group["end"] = min(limit, max(group["end"], group["start"] + 0.8))
    return [g for g in groups if g["end"] - g["start"] >= 0.02]


def gaps(words, duration):
    cursor = 0.0
    for start, end, _ in [*sorted(words), (duration, duration, "")]:
        if start - cursor >= 1.1:
            yield cursor, start
        cursor = max(cursor, end)


def speech_windows(audio, words):
    # Only retry gaps with a speech signal. Avoid feeding empty sections or
    # minutes of background noise into an unconstrained second recognition pass.
    for start, end in gaps(words, len(audio) / RATE):
        yield from gap_windows(audio, start, end)


def gap_windows(audio, start, end):
    # Bound peak normalization and VAD memory on long gaps.
    while start < end:
        stop = min(start + 60, end)
        clip = audio[round(start * RATE):round(stop * RATE)]
        if len(clip) < RATE // 5:
            return
        peak = float(np.max(np.abs(clip)))
        if peak < 0.0002:
            start = stop
            continue
        boosted = clip * min(100.0, 0.9 / peak)
        speech = get_speech_timestamps(
            boosted, threshold=0.32, min_speech_duration_ms=120,
            min_silence_duration_ms=350, speech_pad_ms=400,
        )
        for region in speech:
            left, right = region["start"], region["end"]
            yield start + left / RATE, boosted[left:right]
        start = stop


def recognize(model, audio, language, enhanced, report):
    duration = len(audio) / RATE
    report("正在识别对白和说话时间…")
    segments, info = model.transcribe(
        audio, language=language, language_detection_segments=3, language_detection_threshold=0.8,
        beam_size=5, temperature=(0.0, 0.2), condition_on_previous_text=False,
        vad_filter=True, vad_parameters=dict(threshold=0.38, min_silence_duration_ms=180,
                                             min_speech_duration_ms=80, speech_pad_ms=450),
        no_speech_threshold=0.6, log_prob_threshold=-1.0, word_timestamps=True,
    )
    words = words_from_segments(segments, duration)
    detected = language or info.language
    recovered = 0
    if enhanced or not words:
        report("正在检查漏掉的轻声对白…")
        retry_language = language or (detected if words else None)
        for i, (offset, clip) in enumerate(speech_windows(audio, words), 1):
            report(f"补听第 {i} 处疑似漏句 · {offset:.1f} 秒")
            second, details = model.transcribe(
                clip, language=retry_language, vad_filter=False, beam_size=5, temperature=0,
                no_speech_threshold=0.6, condition_on_previous_text=False, word_timestamps=True,
            )
            extra = words_from_segments(second, len(clip) / RATE, offset, retry=True)
            if extra:
                if not words:
                    detected = retry_language = details.language
                words.extend(extra)
                recovered += 1
    groups = groups_from_words(words, duration)
    if not groups:
        raise RuntimeError("未识别到有效对白。请检查音轨，或指定原声语言后重试。")
    report(f"原声 {detected} · 识别 {len(groups)} 条字幕 · 补听找回 {recovered} 处")
    return groups, detected, recovered
