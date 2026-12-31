"""Translate dialogue with bounded network waits and a local CPU fallback."""
import json
import re
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from deep_translator.constants import BASE_URLS

MODEL = "jncraton/m2m100_418M-ct2-int8"
REVISION = "7c1b2620a4e58dacecbd8bf89cfd6da7eb9eb7b0"
MODEL_FILES = ["model.bin", "config.json", "shared_vocabulary.json", "sentencepiece.bpe.model"]
HAN = re.compile(r"[\u3400-\u9fff]")
LABEL = re.compile(
    r"[\[（(【<]\s*(?:对白声?|对话声?|说话声|人声|交谈声|声音|dialogue|speaking|speech|inaudible|unintelligible)\s*[\]）)】>]",
    re.I,
)


def clean_speech(text):
    text = LABEL.sub(" ", text).strip()
    if not re.search(r"\w", text) or text.strip(" .。…") in {"对白声", "说话声", "交谈声"}:
        return ""
    return " ".join(text.split())


def local_model_path(report):
    from huggingface_hub import snapshot_download

    options = dict(repo_id=MODEL, revision=REVISION, allow_patterns=MODEL_FILES)
    try:
        path = Path(snapshot_download(**options, local_files_only=True))
        if all((path / name).is_file() for name in MODEL_FILES):
            return path
    except OSError:
        pass
    report("首次下载本地翻译模型，约 496 MB，请稍候…")
    return Path(snapshot_download(**options))


class LocalTranslator:
    def __init__(self, report):
        import ctranslate2
        import sentencepiece

        path = local_model_path(report)
        vocab = json.loads((path / "shared_vocabulary.json").read_text(encoding="utf-8"))
        self.languages = {v[2:-2] for v in vocab if re.fullmatch(r"__[a-z]{2,3}__", v)}
        self.tokenizer = sentencepiece.SentencePieceProcessor(
            model_proto=(path / "sentencepiece.bpe.model").read_bytes()
        )
        self.model = ctranslate2.Translator(str(path), device="cpu", compute_type="int8", intra_threads=4)

    def translate(self, text, language):
        if language not in self.languages:
            raise ValueError("本地翻译模型不支持该语种")
        pieces = self.tokenizer.encode(text, out_type=str)
        results = self.model.translate_batch(
            [[f"__{language}__", *pieces, "</s>"]], target_prefix=[["__zh__"]],
            beam_size=4, no_repeat_ngram_size=4, max_decoding_length=max(32, len(pieces) * 3),
        )
        return self.tokenizer.decode(results[0].hypotheses[0][1:])


def google_translate(session, text, language):
    # Same endpoint as deep-translator, with explicit connection and read limits.
    with session.get(
        BASE_URLS["GOOGLE_TRANSLATE"], params={"sl": language, "tl": "zh-CN", "q": text},
        timeout=(3, 6),
    ) as response:
        response.raise_for_status()
        doc = BeautifulSoup(response.content.decode("utf-8", errors="replace"), "html.parser")
        result = doc.select_one("div.result-container, div.t0")
        return result.get_text(" ", strip=True) if result else ""


def chinese_candidate(text):
    text = clean_speech(text or "")
    if not HAN.search(text):
        return ""
    text = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text)
    marks = {"?": "？", "!": "！", ",": "，"}
    return re.sub(r"(?<=[\u3400-\u9fff])[?!,]", lambda match: marks[match[0]], text)


def vocalization(text):
    # Only map an isolated, explicitly transcribed interjection.
    key = text.casefold().strip(" .!?,…，。！？~～")
    if key in {"uh", "um", "umm", "erm", "hm", "hmm", "mm", "mmm"}:
        return "嗯……"
    if key in {"ah", "aah", "haa", "haah"}:
        return "啊……"
    if key in {"oh", "ooh"}:
        return "哦……"
    if re.fullmatch(r"h?m{2,}", key):
        return "嗯……"
    if re.fullmatch(r"a+h+", key):
        return "啊……"
    return ""


def translate_groups(groups, language, mode, report, get_local=LocalTranslator):
    cache = {}
    counts = {"google": 0, "local": 0, "direct": 0, "original": 0}
    cues = []
    online = mode == "auto"
    local = None
    local_failed = False
    misses = 0
    with requests.Session() as session:
        for index, group in enumerate(groups, 1):
            source = group["text"]
            if source not in cache:
                result = source if language in ("zh", "yue") and HAN.search(source) else vocalization(source)
                provider = "direct"
                if not result and online:
                    for lang in dict.fromkeys((language or "auto", "auto")):
                        try:
                            result = chinese_candidate(google_translate(session, source, lang))
                        except requests.RequestException:
                            online = False
                            report("在线翻译暂不可用，正在切换到本地翻译…")
                            break
                        if result:
                            provider = "google"
                            break
                    misses = 0 if result else misses + 1
                    if misses >= 2:
                        online = False
                if not result and not local_failed:
                    try:
                        if local is None:
                            report("正在加载本地翻译模型…")
                            local = get_local(report)
                        result = chinese_candidate(local.translate(source, language))
                        provider = "local"
                    except Exception as exc:
                        report(f"本地翻译不可用（{type(exc).__name__}），将保留未译原文")
                        local_failed = local is None or isinstance(exc, ValueError)
                if not result:
                    result, provider = source, "original"
                cache[source] = result, provider
            result, provider = cache[source]
            counts[provider] += 1
            cues.append({**group, "text": result})
            report(f"翻译进度 {index}/{len(groups)} · 本地翻译 {counts['local']} 句 · 保留原文 {counts['original']} 句")
    if counts["original"] == len(groups):
        raise RuntimeError("已识别到对白，但未能译成中文。请检查模型下载和网络，确认原声语言后重试。")
    return cues, counts
