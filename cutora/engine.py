from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import wave

from .subtitles import write_ass
from .timeline import Interval, Word, keep_ranges, plan, remap


FORMATS = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080), "4:5": (1080, 1350)}
CONTAINERS = {"mov", "mp4", "matroska", "webm", "avi"}
INPUT_OPTIONS = ["-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,avi"]


class EditError(Exception):
    pass


def run(tool, args, *, cwd=None, timeout=900):
    executable = os.environ.get(tool.upper()) or shutil.which(tool)
    if not executable:
        raise EditError(f"Установите {tool} и добавьте его в PATH")
    try:
        result = subprocess.run([executable, *map(str, args)], cwd=cwd,
                                capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise EditError(f"{tool}: {error}") from error
    if result.returncode:
        raise EditError(f"{tool}: {result.stderr.strip()[-2500:]}")
    return result


def probe(path):
    info = json.loads(run("ffprobe", ["-v", "error", *INPUT_OPTIONS,
                                      "-show_format", "-show_streams", "-of", "json", path]).stdout)
    container = info.get("format", {})
    if not CONTAINERS.intersection(container.get("format_name", "").split(",")):
        raise EditError("Поддерживаются MP4, MOV, MKV, WEBM и AVI")
    video = next((stream for stream in info["streams"] if stream["codec_type"] == "video"
                  and not stream.get("disposition", {}).get("attached_pic")), None)
    audio = next((stream for stream in info["streams"] if stream["codec_type"] == "audio"), None)
    if not video or not audio:
        raise EditError("Нужны видео и аудиодорожка")
    duration = float(container.get("duration", 0))
    if not math.isfinite(duration) or duration <= 0:
        raise EditError("Не удалось определить длительность")
    return video, audio, duration


def ffmpeg(source, args, *, cwd=None, stats=False):
    return run("ffmpeg", ["-hide_banner", "-nostdin", "-xerror",
                           "-loglevel", "info" if stats else "error", "-y",
                           *INPUT_OPTIONS, "-i", source, *args], cwd=cwd)


def silence_scan(audio, duration):
    # WAV is generated internally and is explicitly restricted to its demuxer.
    result = run("ffmpeg", ["-hide_banner", "-nostdin", "-protocol_whitelist", "file",
                            "-format_whitelist", "wav", "-i", audio,
                            "-af", "silencedetect=noise=-34dB:d=0.45", "-f", "null", "-"])
    start = None
    silences = []
    for label, value in re.findall(r"silence_(start|end):\s*(-?[\d.]+)", result.stderr):
        if label == "start":
            start = max(0, float(value))
        elif start is not None:
            silences.append(Interval(start, min(duration, float(value))))
            start = None
    if start is not None:
        silences.append(Interval(start, duration))
    return silences


@lru_cache(maxsize=1)
def whisper_model(model_name):
    try:
        from faster_whisper import WhisperModel
    except ImportError as error:
        raise EditError("Установите зависимости из requirements.txt") from error
    return WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=4)


def transcribe(audio, language, model_name):
    model = whisper_model(model_name)
    import numpy as np

    with wave.open(str(audio), "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, 16000):
            raise EditError("Распознаванию требуется моно PCM 16 кГц")
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(np.float32) / 32768
    if language is None:
        _, _, candidates = model.detect_language(audio=samples, vad_filter=True)
        language, _ = max((item for item in candidates if item[0] in ("ru", "en")),
                          key=lambda item: item[1], default=("en", 0))
    segments, info = model.transcribe(samples, language=language, word_timestamps=True,
                                      vad_filter=True, condition_on_previous_text=False,
                                      vad_parameters={"min_silence_duration_ms": 400})
    words = [Word(word.word.strip(), word.start, word.end, word.probability)
             for segment in segments if segment.no_speech_prob < .6 and segment.avg_logprob > -1.2
             for word in segment.words or [] if word.word.strip() and word.end > word.start]
    return info.language, words


def analyze(source, language=None, model_name="base", cut_mode="smart", *, max_seconds=300, progress=print):
    source = Path(source).resolve()
    progress("VALIDATING")
    video, audio, duration = probe(source)
    if duration > max_seconds or video["width"] * video["height"] > 4096 * 2160:
        raise EditError(f"Лимиты исходника: {max_seconds} секунд и 4096×2160 пикселей по площади")
    with tempfile.TemporaryDirectory(prefix="cutora-asr-") as directory:
        wav = Path(directory, "speech.wav")
        progress("PREPROCESSING")
        ffmpeg(source, ["-map", f"0:{audio['index']}", "-vn", "-af",
                        "aresample=16000:async=1:first_pts=0,apad", "-t", duration,
                        "-ac", "1", "-c:a", "pcm_s16le", wav])
        progress("TRANSCRIBING")
        language, words = transcribe(wav, language, model_name)
        progress("ANALYZING")
        cuts = plan(duration, words, silence_scan(wav, duration), cut_mode)
    return {"duration": duration, "language": language,
            "words": [vars(word) for word in words], "cuts": [vars(cut) for cut in cuts]}


def render(source, output, project, *, style="glass", ratio="original", subtitles=True,
           accent=None, font_size=None, watermark=False, enhance_audio=False, progress=print):
    source, output = Path(source).resolve(), Path(output).resolve()
    if source == output:
        raise EditError("Выходной файл должен отличаться от исходника")
    if output.suffix.lower() != ".mp4":
        raise EditError("Укажите выходной файл .mp4")
    video, audio, duration = probe(source)
    if abs(duration - project["duration"]) > .06:
        raise EditError("Монтажный план не совпадает с исходником")
    cuts = [Interval(cut["start"], cut["end"], cut["reason"])
            for cut in project["cuts"] if not cut.get("restored")]
    kept = keep_ranges(duration, cuts)
    if not kept:
        raise EditError("Монтажный план удаляет всё видео")
    words = list(remap([Word(**word) for word in project["words"]], kept))
    width, height = video["width"], video["height"]
    rotation = next((side.get("rotation", 0) for side in video.get("side_data_list", [])), 0)
    sar = video.get("sample_aspect_ratio", "1:1").split(":")
    if len(sar) == 2 and all(part.isdigit() and int(part) for part in sar):
        width = round(width * int(sar[0]) / int(sar[1]))
    if rotation % 180:
        width, height = height, width
    width, height = FORMATS.get(ratio, (max(2, width // 2 * 2), max(2, height // 2 * 2)))
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".cutora-", dir=output.parent) as directory:
        temp = Path(directory)
        graph = [
            f"[0:{video['index']}]fps=30:start_time=0,scale=trunc(iw*sar/2)*2:ih,setsar=1,"
            f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
            f"setsar=1,tpad=stop_mode=clone:stop_duration={duration}[basev]",
            f"[0:{audio['index']}]aresample=48000:async=1:first_pts=0,apad[basea]",
        ]
        if len(kept) > 1:
            graph.extend([
                f"[basev]split={len(kept)}" + "".join(f"[vi{i}]" for i in range(len(kept))),
                f"[basea]asplit={len(kept)}" + "".join(f"[ai{i}]" for i in range(len(kept))),
            ])
        for i, clip in enumerate(kept):
            size = clip.end - clip.start
            vi, ai = (f"vi{i}", f"ai{i}") if len(kept) > 1 else ("basev", "basea")
            graph.extend([
                f"[{vi}]trim=start={clip.start:.9f}:end={clip.end:.9f},setpts=PTS-STARTPTS[v{i}]",
                f"[{ai}]atrim=start={clip.start:.9f}:end={clip.end:.9f},asetpts=PTS-STARTPTS,"
                f"afade=t=in:d=0.008,afade=t=out:st={max(0,size-.008):.9f}:d=0.008[a{i}]",
            ])
        graph.append("".join(f"[v{i}][a{i}]" for i in range(len(kept))) +
                     f"concat=n={len(kept)}:v=1:a=1[edited][joined]")
        audio_filter = "highpass=f=70,afftdn=nf=-32,loudnorm=I=-16:TP=-1.5:LRA=9,aresample=48000"
        graph.append("[joined]" + (audio_filter if enhance_audio else "anull") + "[audio]")
        filters = []
        if subtitles and words:
            write_ass(temp / "captions.ass", words, width, height, style, accent, font_size)
            filters.append("ass=captions.ass")
        if watermark:
            filters.append("drawtext=text=Cutora AI:x=w-tw-26:y=26:fontsize=h/34:fontcolor=white:box=1:boxcolor=black@0.55:boxborderw=8")
        graph.append("[edited]" + (",".join(filters) or "null") + "[video]")
        (temp / "graph.txt").write_text(";\n".join(graph), encoding="ascii")
        rendered = temp / "result.mp4"
        progress("RENDERING")
        ffmpeg(source, ["-filter_complex_threads", "2", "-/filter_complex", "graph.txt",
                        "-map", "[video]", "-map", "[audio]", "-c:v", "libx264", "-threads", "4",
                        "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", rendered], cwd=temp)
        progress("VALIDATING_RESULT")
        result_video, result_audio, actual = probe(rendered)
        expected = sum(clip.end - clip.start for clip in kept)
        if ((result_video["width"], result_video["height"], result_video["codec_name"], result_audio["codec_name"])
                != (width, height, "h264", "aac") or abs(actual - expected) > .12):
            raise EditError("Экспорт не прошёл проверку параметров")
        os.replace(rendered, output)


def cover(source, position):
    _, _, duration = probe(source)
    if not math.isfinite(position) or not 0 <= position <= duration:
        raise ValueError("Таймкод обложки выходит за пределы ролика")
    with tempfile.TemporaryDirectory(prefix="cutora-cover-") as directory:
        thumbnail = Path(directory) / "cover.png"
        ffmpeg(source, ["-ss", f"{min(position, max(0, duration - .10)):.6f}",
                        "-map", "0:v:0", "-frames:v", "1", "-an", "-c:v", "png", thumbnail])
        if not thumbnail.is_file():
            raise EditError("Не удалось извлечь кадр")
        return thumbnail.read_bytes()
