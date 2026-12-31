"""One private scratch directory per job. Publish only validated outputs."""
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .recognition import MODEL, RATE, recognize
from .translation import translate_groups


def find_tool(name):
    found = shutil.which(name)
    if found:
        return found
    # WinGet may install FFmpeg after the current shell's PATH was created.
    # Search its package directory so a fresh deployment works immediately.
    roots = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages",
        Path(os.environ.get("ProgramFiles", "")) / "WinGet" / "Packages",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "WinGet" / "Packages",
        Path("C:/ffmpeg"),
    ]
    for root in roots:
        if not root.is_dir():
            continue
        try:
            matches = list(root.rglob(f"{name}.exe"))
        except OSError:
            continue
        for candidate in matches:
            if candidate.is_file() and "ffmpeg" in str(candidate).lower():
                return str(candidate)
    return name


def command(args, stage, cwd=None):
    try:
        completed = subprocess.run(args, cwd=cwd, capture_output=True, check=True)
    except FileNotFoundError as exc:
        raise RuntimeError("缺少 FFmpeg 或 FFprobe，请重新运行 DEPLOY.cmd。") from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode("utf-8", errors="replace").lower()
        if "no space" in detail:
            raise RuntimeError(f"{stage}失败，磁盘空间不足。") from exc
        if "permission denied" in detail:
            raise RuntimeError(f"{stage}失败，请检查保存权限。") from exc
        if "no such filter" in detail:
            raise RuntimeError("FFmpeg 缺少 ASS 字幕滤镜，请安装完整版。") from exc
        raise RuntimeError(f"{stage}失败，请检查视频格式和音轨（FFmpeg {exc.returncode}）。") from exc
    return completed.stdout


def dimensions(source):
    result = command([
        find_tool("ffprobe"), "-v", "error", "-show_entries", "stream=codec_type,width,height",
        "-of", "json", source,
    ], "读取视频")
    streams = json.loads(result)["streams"]
    if not any(s["codec_type"] == "audio" for s in streams):
        raise RuntimeError("视频里没有音轨，请先确认原片有声音。")
    for stream in streams:
        if stream["codec_type"] == "video" and stream.get("width") and stream.get("height"):
            return stream["width"], stream["height"]
    raise RuntimeError("没有可用的视频画面。")


def srt_time(value):
    milliseconds = round(value * 1000)
    hours, milliseconds = divmod(milliseconds, 3_600_000)
    minutes, milliseconds = divmod(milliseconds, 60_000)
    seconds, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02}:{minutes:02}:{seconds:02},{milliseconds:03}"


def ass_time(value):
    centiseconds = round(value * 100)
    hours, centiseconds = divmod(centiseconds, 360_000)
    minutes, centiseconds = divmod(centiseconds, 6_000)
    seconds, centiseconds = divmod(centiseconds, 100)
    return f"{hours}:{minutes:02}:{seconds:02}.{centiseconds:02}"


def wrap(text):
    if len(text) <= 18 or not re.search(r"[\u3400-\u9fff]", text):
        return text
    middle = len(text) // 2
    breaks = [i + 1 for i, c in enumerate(text) if c in "，。？！、；" and abs(i - middle) <= 5]
    point = min(breaks, key=lambda i: abs(i - middle)) if breaks else middle
    return text[:point] + "\n" + text[point:]


def write_subtitles(cues, output_srt, output_ass, width, height):
    font_size = round(height * 0.039)
    margin_v = round(height * 0.155)
    outline = round(height * 0.0028, 1)
    srt, ass = [], [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}", "WrapStyle: 0", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding",
        f"Style: Chinese,Microsoft YaHei,{font_size},&H00FFFFFF,&H000000FF,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,{outline},0.8,2,52,52,{margin_v},1", "",
        "[Events]", "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
    ]
    for number, cue in enumerate(cues, start=1):
        srt.extend([str(number), f"{srt_time(cue['start'])} --> {srt_time(cue['end'])}", cue["text"], ""])
        ass_text = wrap(cue["text"]).replace("{", "｛").replace("}", "｝").replace("\\", "＼").replace("\n", r"\N")
        ass.append(f"Dialogue: 0,{ass_time(cue['start'])},{ass_time(cue['end'])},Chinese,,0,0,0,,{ass_text}")
    output_srt.write_text("\n".join(srt), encoding="utf-8-sig")
    output_ass.write_text("\n".join(ass), encoding="utf-8")


def available_path(desired):
    for i in range(10000):
        path = desired if i == 0 else desired.with_stem(f"{desired.stem} ({i})")
        if not path.exists() and not path.with_suffix(".srt").exists():
            return path
    raise RuntimeError("同名成品过多，请选择其他保存文件夹。")


def load_model(report):
    from faster_whisper import WhisperModel

    options = dict(device="cpu", compute_type="int8", cpu_threads=min(8, os.cpu_count() or 4))
    report("正在加载语音模型…")
    try:
        return WhisperModel(MODEL, local_files_only=True, **options)
    except (OSError, RuntimeError):
        report("首次下载语音模型，约 1.6 GB，请稍候…")
    try:
        return WhisperModel(MODEL, **options)
    except Exception as exc:
        raise RuntimeError("无法加载语音模型，请检查网络、模型目录权限和可用内存。") from exc


def process_video(source, desired, *, language=None, enhanced=True, mode="auto", report=print):
    import numpy as np

    source, desired = Path(source).resolve(), Path(desired).resolve()
    report("正在检查视频和音轨…")
    width, height = dimensions(source)
    desired.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = [find_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-i", source]
    # Keep staging on the destination volume so publishing never requires
    # moving a multi-GB file across drives.
    with tempfile.TemporaryDirectory(prefix=".subtitle-", dir=desired.parent) as temp:
        job = Path(temp)
        audio = job / "audio.pcm"
        report("正在提取音频…")
        command([*ffmpeg, "-map", "0:a:0", "-ac", "1", "-ar", str(RATE),
                 "-f", "f32le", audio], "提取音频")
        if not audio.stat().st_size:
            raise RuntimeError("音轨为空，请检查原片。")
        model = load_model(report)
        samples = np.memmap(audio, dtype="<f4", mode="r")
        try:
            groups, lang, recovered = recognize(model, samples, language, enhanced, report)
        finally:
            del samples, model
        cues, counts = translate_groups(groups, lang, mode, report)
        report("正在生成字幕并合成视频…")
        srt, ass = job / "subtitles.srt", job / "subtitles.ass"
        write_subtitles(cues, srt, ass, width, height)
        video = job / ("video" + desired.suffix)
        command([*ffmpeg, "-map", "0:v:0", "-map", "0:a:0", "-vf", "ass=subtitles.ass",
                 "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-pix_fmt", "yuv420p",
                 "-c:a", "copy", video], "合成视频", cwd=job)
        dimensions(video)
        destination = available_path(desired)
        video.rename(destination)
        try:
            srt.rename(destination.with_suffix(".srt"))
        except OSError:
            destination.rename(video)
            raise
    return dict(output=str(destination), subtitle=str(destination.with_suffix(".srt")),
                language=lang, recovered=recovered, total=len(cues), **counts)
