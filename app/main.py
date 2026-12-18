from pathlib import Path
from uuid import uuid4
from fractions import Fraction
import json
import shutil
import subprocess
import re
import statistics
import tempfile
import os
import base64

from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

BASE = Path(__file__).resolve().parent.parent
UPLOADS = BASE / "uploads"
PROJECTS = BASE / "projects"
UPLOADS.mkdir(exist_ok=True)
PROJECTS.mkdir(exist_ok=True)
ALLOWED_VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}

app = FastAPI(title="Eraser Marks AI Video Editor", version="0.4.0")
app.mount("/static", StaticFiles(directory=BASE / "app" / "static"), name="static")

@app.get("/")
def home():
    return FileResponse(BASE / "app" / "static" / "index.html")

@app.get("/api/health")
def health():
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    return {
        "status": "ready",
        "ffmpeg_available": bool(ffmpeg),
        "ffprobe_available": bool(ffprobe),
        "ffmpeg_path": ffmpeg,
        "ffprobe_path": ffprobe,
        "message": "Local intake, media inspection and reference cut analysis are available." if ffprobe else "Install FFmpeg (which includes FFprobe) to inspect video files."
    }


def save_video(upload: UploadFile, folder: Path, role: str, index: int) -> dict:
    original_name = Path(upload.filename or f"{role}_{index}.mp4").name
    suffix = Path(original_name).suffix.lower()
    if suffix not in ALLOWED_VIDEO_SUFFIXES:
        raise HTTPException(status_code=400, detail=f"{original_name}: unsupported video format")
    safe_name = f"{role}_{index:02d}{suffix}"
    target = folder / safe_name
    with target.open("wb") as out:
        shutil.copyfileobj(upload.file, out)
    return {"stored_name": safe_name, "original_name": original_name, "path": str(target.relative_to(BASE))}


def load_project(project_id: str) -> tuple[Path, dict]:
    if not re.fullmatch(r"[a-fA-F0-9]{8}", project_id):
        raise HTTPException(status_code=400, detail="Invalid project ID.")
    path = PROJECTS / f"{project_id}.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Project not found.")
    try:
        return path, json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not read project metadata: {exc}")


def parse_rate(value: str | None):
    if not value or value in {"0/0", "N/A"}:
        return None
    try:
        return round(float(Fraction(value)), 3)
    except (ValueError, ZeroDivisionError):
        return None


def normalize_file_info(file_info, role: str, index: int) -> dict:
    """Accept both current multi-upload objects and legacy single-upload path strings."""
    if isinstance(file_info, str):
        path = file_info
        name = Path(path).name or f"{role}_{index}.mp4"
        return {"path": path, "stored_name": name, "original_name": name}
    if isinstance(file_info, dict):
        return file_info
    return {"original_name": f"{role}_{index}", "path": None}


def inspect_video(file_info, role: str = "video", index: int = 1) -> dict:
    file_info = normalize_file_info(file_info, role, index)
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return {"ok": False, "error": "FFprobe not found. Install FFmpeg and add its bin folder to PATH."}

    relative = file_info.get("path")
    if not relative:
        return {"ok": False, "error": "No saved file path in project metadata."}
    target = (BASE / relative).resolve()
    if BASE.resolve() not in target.parents or not target.is_file():
        return {"ok": False, "error": "Saved video file is missing or its path is invalid."}

    command = [
        ffprobe, "-v", "error", "-show_entries",
        "format=duration,size,bit_rate,format_name:stream=index,codec_type,codec_name,width,height,avg_frame_rate,r_frame_rate,sample_rate,channels",
        "-of", "json", str(target)
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=90, check=False)
        if result.returncode != 0:
            return {"ok": False, "error": (result.stderr.strip() or "FFprobe could not read this video.")[:600]}
        data = json.loads(result.stdout or "{}")
        fmt = data.get("format", {})
        streams = data.get("streams", [])
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
        if not video:
            return {"ok": False, "error": "No video stream was found in this file."}
        duration = float(fmt["duration"]) if fmt.get("duration") else None
        return {
            "ok": True,
            "file_name": file_info.get("original_name") or file_info.get("stored_name"),
            "duration_seconds": round(duration, 3) if duration is not None else None,
            "duration_display": f"{int(duration // 60)}:{duration % 60:05.2f}" if duration is not None else "Unknown",
            "width": video.get("width"),
            "height": video.get("height"),
            "resolution": f"{video.get('width', '?')} × {video.get('height', '?')}",
            "fps": parse_rate(video.get("avg_frame_rate") or video.get("r_frame_rate")),
            "video_codec": video.get("codec_name"),
            "audio_present": audio is not None,
            "audio_codec": audio.get("codec_name") if audio else None,
            "audio_channels": audio.get("channels") if audio else None,
            "audio_sample_rate": audio.get("sample_rate") if audio else None,
            "format": fmt.get("format_name"),
            "size_bytes": int(fmt.get("size") or target.stat().st_size),
            "bitrate": int(fmt.get("bit_rate")) if fmt.get("bit_rate", "").isdigit() else None,
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "Video inspection timed out after 90 seconds."}
    except (json.JSONDecodeError, OSError, ValueError) as exc:
        return {"ok": False, "error": f"Inspection failed: {exc}"}


@app.post("/api/projects")
async def create_project(
    presenter_files: list[UploadFile] = File(...),
    animation_files: list[UploadFile] = File(...),
    reference: UploadFile = File(...),
    instruction: str = Form(""),
    script: str = Form("")
):
    presenter_files = [f for f in presenter_files if f.filename]
    animation_files = [f for f in animation_files if f.filename]
    if not presenter_files:
        raise HTTPException(status_code=400, detail="Upload at least one presenter clip.")
    if not animation_files:
        raise HTTPException(status_code=400, detail="Upload at least one animation clip.")
    if not reference.filename:
        raise HTTPException(status_code=400, detail="Upload one reference style video.")

    project_id = str(uuid4())[:8]
    project_dir = UPLOADS / project_id
    project_dir.mkdir(parents=True, exist_ok=True)
    saved_presenter = [save_video(f, project_dir, "presenter", i) for i, f in enumerate(presenter_files, 1)]
    saved_animation = [save_video(f, project_dir, "animation", i) for i, f in enumerate(animation_files, 1)]
    saved_reference = save_video(reference, project_dir, "reference", 1)

    metadata = {
        "project_id": project_id,
        "instruction": instruction,
        "script": script.strip(),
        "files": {"presenter": saved_presenter, "animation": saved_animation, "reference": saved_reference},
        "counts": {"presenter_clips": len(saved_presenter), "animation_clips": len(saved_animation), "reference_videos": 1},
        "status": "uploaded",
        "inspection": None,
        "next_step": "Run media inspection to collect duration, resolution, frame rate, codecs and audio-track information."
    }
    (PROJECTS / f"{project_id}.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return metadata


@app.post("/api/projects/{project_id}/inspect")
def inspect_project(project_id: str):
    metadata_path, metadata = load_project(project_id)
    if not shutil.which("ffprobe"):
        raise HTTPException(status_code=503, detail="FFprobe is not installed or is not on PATH. Install FFmpeg, reopen the app terminal, and try again.")

    files = metadata.get("files", {})
    report = {"presenter": [], "animation": [], "reference": None, "summary": {}}
    for role in ("presenter", "animation"):
        role_files = files.get(role) or []
        if isinstance(role_files, (dict, str)):
            role_files = [role_files]
        if not isinstance(role_files, list):
            role_files = []
        report[role] = [inspect_video(item, role, index) for index, item in enumerate(role_files, 1)]
    reference = files.get("reference")
    if isinstance(reference, list):
        reference = reference[0] if reference else None
    if reference:
        report["reference"] = inspect_video(reference, "reference", 1)

    all_results = report["presenter"] + report["animation"] + ([report["reference"]] if report["reference"] else [])
    good = [item for item in all_results if item and item.get("ok")]
    report["summary"] = {
        "total_files": len(all_results),
        "successfully_inspected": len(good),
        "failed": len(all_results) - len(good),
        "total_duration_seconds": round(sum(item.get("duration_seconds") or 0 for item in good), 3),
        "has_audio": sum(1 for item in good if item.get("audio_present")),
        "without_audio": sum(1 for item in good if not item.get("audio_present")),
    }
    metadata["inspection"] = report
    metadata["status"] = "inspected" if good and len(good) == len(all_results) else "inspection_issues"
    metadata["next_step"] = "Media metadata is ready. Next milestone: reference-style analysis and speech transcription before timeline planning."
    try:
        metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Could not save inspection report: {exc}")
    return {"project_id": project_id, "status": metadata["status"], "inspection": report, "next_step": metadata["next_step"]}



def safe_project_file(file_info, role: str, index: int) -> Path:
    info = normalize_file_info(file_info, role, index)
    relative = info.get("path")
    if not relative:
        raise HTTPException(status_code=400, detail=f"{role} clip {index} has no saved path.")
    target = (BASE / relative).resolve()
    if BASE.resolve() not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail=f"Saved {role} clip {index} is missing or invalid.")
    return target


def analyse_reference(file_info: dict) -> dict:
    """Extract measurable editing characteristics; this is not semantic AI vision."""
    info = normalize_file_info(file_info, "reference", 1)
    target = safe_project_file(info, "reference", 1)
    metadata = inspect_video(info, "reference", 1)
    if not metadata.get("ok"):
        raise HTTPException(status_code=422, detail=f"Reference inspection failed: {metadata.get('error')}")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise HTTPException(status_code=503, detail="FFmpeg was not found on PATH.")

    # Detect abrupt visual changes and their timestamps. FFmpeg writes showinfo to stderr.
    command = [ffmpeg, "-hide_banner", "-i", str(target), "-vf", "select='gt(scene,0.25)',showinfo", "-an", "-f", "null", "-"]
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=240, check=False)
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="Reference scene analysis timed out after 4 minutes.")
    cut_times = []
    for match in re.finditer(r"pts_time:([0-9]+(?:\.[0-9]+)?)", proc.stderr or ""):
        value = float(match.group(1))
        if not cut_times or value - cut_times[-1] > 0.12:
            cut_times.append(round(value, 3))
    duration = metadata.get("duration_seconds") or 0.0
    boundaries = [0.0] + [t for t in cut_times if 0 < t < duration] + ([duration] if duration else [])
    shot_lengths = [round(b - a, 3) for a, b in zip(boundaries, boundaries[1:]) if b > a]
    avg_shot = round(statistics.mean(shot_lengths), 2) if shot_lengths else None
    median_shot = round(statistics.median(shot_lengths), 2) if shot_lengths else None
    w, h = metadata.get("width") or 0, metadata.get("height") or 0
    orientation = "portrait" if h > w else "landscape" if w > h else "square"
    return {
        "file_name": metadata.get("file_name"),
        "duration_seconds": duration,
        "resolution": metadata.get("resolution"),
        "fps": metadata.get("fps"),
        "orientation": orientation,
        "aspect_ratio": round(w / h, 4) if h else None,
        "scene_threshold": 0.25,
        "detected_cut_count": len(cut_times),
        "cut_timestamps_seconds": cut_times[:500],
        "estimated_shot_count": len(shot_lengths),
        "average_shot_seconds": avg_shot,
        "median_shot_seconds": median_shot,
        "shortest_shot_seconds": min(shot_lengths) if shot_lengths else None,
        "longest_shot_seconds": max(shot_lengths) if shot_lengths else None,
        "editing_blueprint": {
            "source": "Agnel John egg-tray array explainer reference",
            "composition": "Portrait 9:16 presenter-led teaching; keep the presenter and physical teaching prop readable in presenter shots.",
            "visual_rhythm": "Alternate direct-to-camera explanation with full-screen visual diagrams at concept-demonstration moments; return to presenter to resume the explanation.",
            "graphics": "Use concise, high-contrast labels and diagram callouts that reinforce the exact spoken concept; keep captions readable and avoid clutter.",
            "transitions": "Prefer clean cuts or short dissolves between presenter and explanatory visual; reserve bright flash transitions for occasional emphasis, not every cut.",
            "ending": "Finish with a clear presenter sign-off or concise engagement card.",
            "limitations": "This profile is derived from sampled frames and visual inspection. It is a reusable style guide, not frame-by-frame object or gesture recognition."
        },
        "measurement_note": "Cut timing is estimated from visual scene changes. Caption wording, meaning, zoom intent and storytelling are not yet understood automatically."
    }



def tamil_to_roman(text: str) -> str:
    """Convert Tamil-script Whisper output to readable Roman-script Tanglish."""
    independent_vowels = {
        "அ": "a", "ஆ": "aa", "இ": "i", "ஈ": "ee", "உ": "u", "ஊ": "oo",
        "எ": "e", "ஏ": "ae", "ஐ": "ai", "ஒ": "o", "ஓ": "oh", "ஔ": "au",
    }
    vowel_signs = {
        "ா": "aa", "ி": "i", "ீ": "ee", "ு": "u", "ூ": "oo",
        "ெ": "e", "ே": "ae", "ை": "ai", "ொ": "o", "ோ": "oh", "ௌ": "au",
    }
    consonants = {
        "க": "k", "ங": "ng", "ச": "s", "ஞ": "nj", "ட": "d", "ண": "n",
        "த": "dh", "ந": "n", "ப": "p", "ம": "m", "ய": "y", "ர": "r",
        "ல": "l", "வ": "v", "ழ": "zh", "ள": "l", "ற": "r", "ன": "n",
        "ஜ": "j", "ஷ": "sh", "ஸ": "s", "ஹ": "h",
    }
    output = []
    i = 0
    while i < len(text):
        char = text[i]
        if char in independent_vowels:
            output.append(independent_vowels[char])
        elif char in consonants:
            base = consonants[char]
            if i + 1 < len(text) and text[i + 1] == "்":
                output.append(base)
                i += 1
            elif i + 1 < len(text) and text[i + 1] in vowel_signs:
                output.append(base + vowel_signs[text[i + 1]])
                i += 1
            else:
                output.append(base + "a")
        elif char == "ஃ":
            output.append("h")
        elif char in {"்", "ா", "ி", "ீ", "ு", "ூ", "ெ", "ே", "ை", "ொ", "ோ", "ௌ"}:
            # Vowel signs and pulli are consumed with their preceding consonant.
            pass
        else:
            output.append(char)
        i += 1
    return "".join(output)


def romanize_tamil_transcript(text: str) -> str:
    """Keep English text intact while transliterating Tamil script to Roman letters."""
    romanized = tamil_to_roman(text)
    return re.sub(
        r"(^|[.!?]\\s+)([a-z])",
        lambda match: match.group(1) + match.group(2).upper(),
        romanized
    )



def transcribe_presenter(file_items: list) -> dict:
    """Transcribe presenter clips from normalized audio; supports Tamil-English code-switching."""
    try:
        import av
        from faster_whisper import WhisperModel

        # Compatibility shim for older PyAV releases that do not accept
        # the metadata_errors keyword used by some Faster-Whisper versions.
        if not getattr(av, "_eraser_marks_open_compat", False):
            _original_av_open = av.open

            def _compatible_av_open(*args, **kwargs):
                try:
                    return _original_av_open(*args, **kwargs)
                except TypeError as exc:
                    if "metadata_errors" not in kwargs or "metadata_errors" not in str(exc):
                        raise
                    compatible_kwargs = dict(kwargs)
                    compatible_kwargs.pop("metadata_errors", None)
                    return _original_av_open(*args, **compatible_kwargs)

            av.open = _compatible_av_open
            av._eraser_marks_open_compat = True
    except ImportError:
        return {
            "available": False, "status": "not_installed",
            "message": "Speech transcription is not installed. Install requirements-ai.txt and retry.",
            "segments": [], "clips": []
        }

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return {
            "available": False, "status": "ffmpeg_missing",
            "message": "FFmpeg was not found, so audio could not be extracted for transcription.",
            "segments": [], "clips": []
        }

    # Medium multilingual model is the quality-first default for Tamil-English speech.
    # On memory-constrained machines, set ERASER_WHISPER_MODEL=small before starting the app.
    model_name = os.getenv("ERASER_WHISPER_MODEL", "medium").strip() or "medium"
    try:
        model = WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=4)
    except Exception as exc:
        return {
            "available": False, "status": "model_error",
            "message": f"Could not load Whisper model: {str(exc)[:400]}",
            "segments": [], "clips": []
        }

    prompt = (
        "தமிழ் மற்றும் English கலந்த பேச்சு. Tamil words spoken colloquially; do not translate. "
        "Keep technical words in English exactly: Array, Linked List, Node, Head, Next, Pointer, "
        "Data, Address, Memory, Stack, Queue, Tree, Root Node, Parent Node, Child Node, Edge, "
        "Graph, Binary Search Tree, Data Structure, traversal. Tanglish coding lesson for students."
    )
    all_segments, clip_reports = [], []
    timeline_offset = 0.0

    for index, item in enumerate(file_items, 1):
        target = safe_project_file(item, "presenter", index)
        info = inspect_video(item, "presenter", index)
        duration = info.get("duration_seconds") or 0.0
        report = {
            "clip_index": index,
            "file_name": info.get("file_name"),
            "duration_seconds": duration,
            "status": "pending",
            "segments": 0
        }

        with tempfile.TemporaryDirectory(prefix="eraser-whisper-") as temp_dir:
            wav_path = Path(temp_dir) / "presenter_audio.wav"
            command = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(target), "-vn", "-af", "loudnorm=I=-18:TP=-2:LRA=11",
                "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav_path)
            ]
            try:
                extraction = subprocess.run(
                    command, capture_output=True, text=True, timeout=180
                )
            except subprocess.TimeoutExpired:
                report.update({"status": "audio_extraction_timeout", "error": "Audio extraction exceeded 180 seconds."})
                clip_reports.append(report)
                timeline_offset += duration
                continue

            if extraction.returncode != 0 or not wav_path.exists() or wav_path.stat().st_size == 0:
                error_text = (extraction.stderr or "No audio stream could be extracted.").strip()
                report.update({"status": "no_audio_or_extraction_failed", "error": error_text[-400:]})
                clip_reports.append(report)
                timeline_offset += duration
                continue

            try:
                segments, detected = model.transcribe(
                    str(wav_path),
                    beam_size=5,
                    vad_filter=False,
                    language=None,
                    initial_prompt=prompt,
                    condition_on_previous_text=False,
                    temperature=0.0,
                    compression_ratio_threshold=2.4,
                    log_prob_threshold=-1.0,
                    no_speech_threshold=0.6
                )
                for seg in segments:
                    original_text = (seg.text or "").strip()
                    if not original_text:
                        continue
                    text_value = romanize_tamil_transcript(original_text)
                    row = {
                        "clip_index": index,
                        "clip_name": info.get("file_name"),
                        "start_seconds": round(float(seg.start), 3),
                        "end_seconds": round(float(seg.end), 3),
                        "timeline_start_seconds": round(timeline_offset + float(seg.start), 3),
                        "timeline_end_seconds": round(timeline_offset + float(seg.end), 3),
                        "text": text_value,
                        "original_text": original_text,
                        "avg_logprob": round(float(getattr(seg, "avg_logprob", 0.0) or 0.0), 3),
                        "no_speech_prob": round(float(getattr(seg, "no_speech_prob", 0.0) or 0.0), 3),
                        "compression_ratio": round(float(getattr(seg, "compression_ratio", 0.0) or 0.0), 3)
                    }
                    all_segments.append(row)
                    report["segments"] += 1

                report["language"] = getattr(detected, "language", None)
                report["language_probability"] = round(float(getattr(detected, "language_probability", 0) or 0), 3)
                clip_segments = [s for s in all_segments if s["clip_index"] == index]
                if clip_segments:
                    report["average_log_probability"] = round(statistics.mean(s["avg_logprob"] for s in clip_segments), 3)
                    report["average_no_speech_probability"] = round(statistics.mean(s["no_speech_prob"] for s in clip_segments), 3)
                    report["low_confidence_segments"] = sum(1 for s in clip_segments if s["avg_logprob"] < -1.0 or s["no_speech_prob"] > 0.6 or s["compression_ratio"] > 2.4)
                report["status"] = "transcribed" if report["segments"] else "no_speech_detected"
                if not report["segments"]:
                    report["message"] = "Audio was extracted, but Whisper returned no speech segments."
            except Exception as exc:
                report.update({"status": "transcription_error", "error": str(exc)[:400]})

        clip_reports.append(report)
        timeline_offset += duration

    successful = sum(1 for c in clip_reports if c.get("status") == "transcribed")
    status = "complete" if clip_reports and successful == len(clip_reports) else ("partial" if successful else "no_segments")
    return {
        "available": True,
        "status": status,
        "message": (
            f"Transcribed {successful} of {len(clip_reports)} presenter clips. "
            f"Tamil speech is transliterated into Roman-script Tanglish; English technical terms are kept as spoken."
        ),
        "model": model_name,
        "device": "cpu / int8",
        "clips": clip_reports,
        "segments": all_segments,
        "transcript_text": "\n".join(s["text"] for s in all_segments)
    }


def transcribe_animation_audio(file_items: list) -> dict:
    """Transcribe animation voice-overs so their spoken content can anchor the visual timeline."""
    try:
        import av
        from faster_whisper import WhisperModel

        if not getattr(av, "_eraser_marks_open_compat", False):
            _original_av_open = av.open

            def _compatible_av_open(*args, **kwargs):
                try:
                    return _original_av_open(*args, **kwargs)
                except TypeError as exc:
                    if "metadata_errors" not in kwargs or "metadata_errors" not in str(exc):
                        raise
                    compatible_kwargs = dict(kwargs)
                    compatible_kwargs.pop("metadata_errors", None)
                    return _original_av_open(*args, **compatible_kwargs)

            av.open = _compatible_av_open
            av._eraser_marks_open_compat = True
    except ImportError:
        return {"available": False, "status": "not_installed", "message": "Faster-Whisper is not installed.", "segments": [], "clips": []}

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return {"available": False, "status": "ffmpeg_missing", "message": "FFmpeg is unavailable.", "segments": [], "clips": []}

    model_name = os.getenv("ERASER_WHISPER_MODEL", "medium").strip() or "medium"
    try:
        model = WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=4)
    except Exception as exc:
        return {"available": False, "status": "model_error", "message": f"Could not load Whisper model for animation audio: {str(exc)[:350]}", "segments": [], "clips": []}

    prompt = (
        "Transcribe the spoken voice-over in this educational coding animation. "
        "Preserve the exact spoken English and Tamil-English Tanglish wording. "
        "Keep technical terms such as node, head, null pointer, next pointer, treasure hunt, data structure."
    )
    all_segments, clip_reports = [], []
    for index, item in enumerate(file_items, 1):
        target = safe_project_file(item, "animation", index)
        info = inspect_video(item, "animation", index)
        duration = info.get("duration_seconds") or 0.0
        report = {"clip_index": index, "file_name": info.get("file_name"), "duration_seconds": duration, "status": "pending", "segments": 0}
        if not info.get("audio_present"):
            report.update({"status": "no_audio", "message": "No audio track was found in this animation."})
            clip_reports.append(report)
            continue
        with tempfile.TemporaryDirectory(prefix="eraser-animation-whisper-") as temp_dir:
            wav_path = Path(temp_dir) / "animation_audio.wav"
            command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(target), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav_path)]
            try:
                extraction = subprocess.run(command, capture_output=True, text=True, timeout=180)
            except subprocess.TimeoutExpired:
                report.update({"status": "audio_extraction_timeout", "error": "Animation audio extraction exceeded 180 seconds."})
                clip_reports.append(report)
                continue
            if extraction.returncode != 0 or not wav_path.exists() or wav_path.stat().st_size == 0:
                report.update({"status": "audio_extraction_failed", "error": (extraction.stderr or "No audio could be extracted.")[-350:]})
                clip_reports.append(report)
                continue
            try:
                segments, detected = model.transcribe(
                    str(wav_path), beam_size=5, vad_filter=False, language=None,
                    initial_prompt=prompt, condition_on_previous_text=False,
                    temperature=0.0, compression_ratio_threshold=2.4,
                    log_prob_threshold=-1.0, no_speech_threshold=0.6
                )
                for seg in segments:
                    original_text = (seg.text or "").strip()
                    if not original_text:
                        continue
                    text_value = romanize_tamil_transcript(original_text)
                    all_segments.append({
                        "clip_index": index, "clip_name": info.get("file_name"),
                        "start_seconds": round(float(seg.start), 3),
                        "end_seconds": round(float(seg.end), 3),
                        "text": text_value, "original_text": original_text,
                        "avg_logprob": round(float(getattr(seg, "avg_logprob", 0.0) or 0.0), 3)
                    })
                    report["segments"] += 1
                report["language"] = getattr(detected, "language", None)
                report["status"] = "transcribed" if report["segments"] else "no_speech_detected"
            except Exception as exc:
                report.update({"status": "transcription_error", "error": str(exc)[:350]})
        clip_reports.append(report)

    successful = sum(1 for row in clip_reports if row.get("status") == "transcribed")
    return {
        "available": True,
        "status": "complete" if successful == len(clip_reports) and clip_reports else ("partial" if successful else "no_segments"),
        "model": model_name, "device": "cpu / int8",
        "clips": clip_reports, "segments": all_segments,
        "transcript_text": "\n".join(row["text"] for row in all_segments),
        "message": f"Transcribed animation voice-over in {successful} of {len(clip_reports)} clips. This transcript is used for timing alignment; animation audio is not mixed into the final Reel."
    }


@app.post("/api/projects/{project_id}/transcription/edits")
def save_transcription_edits(project_id: str, payload: dict):
    """Persist user-reviewed transcript wording without changing source audio or timestamps."""
    metadata_path, metadata = load_project(project_id)
    analysis = metadata.get("analysis") or {}
    transcription = analysis.get("transcription") or {}
    segments = transcription.get("segments") or []
    texts = payload.get("texts")
    if not isinstance(texts, list) or len(texts) != len(segments):
        raise HTTPException(status_code=400, detail="Submit one corrected text value for every transcript segment.")
    for index, (segment, value) in enumerate(zip(segments, texts)):
        if not isinstance(value, str):
            raise HTTPException(status_code=400, detail=f"Transcript segment {index + 1} must be text.")
        value = value.strip()
        if not value:
            raise HTTPException(status_code=400, detail=f"Transcript segment {index + 1} cannot be empty.")
        if len(value) > 1200:
            raise HTTPException(status_code=400, detail=f"Transcript segment {index + 1} is too long.")
        segment["text"] = value
        segment["user_reviewed"] = True
    transcription["transcript_text"] = "\n".join(s.get("text", "") for s in segments)
    transcription["reviewed_segment_count"] = len(segments)
    analysis["transcription"] = transcription
    metadata["analysis"] = analysis
    metadata["next_step"] = "Transcript corrections saved. Review the remaining wording before semantic animation matching."
    metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return {
        "project_id": project_id,
        "saved_segments": len(segments),
        "transcript_text": transcription["transcript_text"],
        "message": "Transcript corrections saved locally."
    }


@app.post("/api/projects/{project_id}/analyse")
def analyse_project(project_id: str):
    metadata_path, metadata = load_project(project_id)
    files = metadata.get("files", {})
    reference = files.get("reference")
    if isinstance(reference, list):
        reference = reference[0] if reference else None
    if not reference:
        raise HTTPException(status_code=400, detail="This project has no reference video.")
    presenter = files.get("presenter") or []
    animation = files.get("animation") or []
    if isinstance(presenter, (dict, str)):
        presenter = [presenter]
    if isinstance(animation, (dict, str)):
        animation = [animation]
    if not isinstance(presenter, list):
        presenter = []
    if not isinstance(animation, list):
        animation = []
    if not presenter:
        raise HTTPException(status_code=400, detail="This project has no presenter clips.")

    style = analyse_reference(reference)
    existing_analysis = metadata.get("analysis") or {}
    existing_transcript = existing_analysis.get("transcription") or {}
    existing_animation_transcript = existing_analysis.get("animation_transcription") or {}
    # Reuse completed transcripts on reference-only re-analysis. Animation audio is
    # transcribed separately so its spoken content can anchor exact visual timing.
    transcript = existing_transcript if existing_transcript.get("segments") else transcribe_presenter(presenter)
    animation_transcript = (
        existing_animation_transcript
        if existing_animation_transcript.get("segments") or existing_animation_transcript.get("status") == "no_segments"
        else transcribe_animation_audio(animation)
    )
    analysis = {
        "reference_style": style,
        "transcription": transcript,
        "animation_transcription": animation_transcript,
        "created_at_note": "Generated locally on this computer.",
        "status": "complete" if transcript.get("available") and transcript.get("status") == "complete" else "reference_analysed_transcription_pending"
    }
    metadata["analysis"] = analysis
    metadata["status"] = "analysed" if analysis["status"] == "complete" else "reference_analysed"
    metadata["next_step"] = "Presenter and animation voice-overs are transcribed. Build a new automatic edit plan to align animation scenes to matching spoken phrases."
    metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return {"project_id": project_id, "status": metadata["status"], "analysis": analysis, "next_step": metadata["next_step"]}


@app.get("/api/projects/{project_id}/animation-previews")
def animation_previews(project_id: str):
    """Return representative frames for visual review without modifying source clips."""
    _, metadata = load_project(project_id)
    items = metadata.get("files", {}).get("animation") or []
    if isinstance(items, (dict, str)):
        items = [items]
    if not items:
        raise HTTPException(status_code=400, detail="This project has no animation clips.")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise HTTPException(status_code=503, detail="FFmpeg was not found on PATH.")
    previews = []
    for index, item in enumerate(items, 1):
        target = safe_project_file(item, "animation", index)
        info = inspect_video(item, "animation", index)
        duration = float(info.get("duration_seconds") or 0)
        frames = []
        for fraction in (0.2, 0.5, 0.8):
            timestamp = max(0.0, min(duration, duration * fraction))
            command = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{timestamp:.3f}",
                "-i", str(target), "-frames:v", "1", "-vf", "scale=480:-2",
                "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"
            ]
            try:
                result = subprocess.run(command, capture_output=True, timeout=35, check=False)
            except subprocess.TimeoutExpired:
                continue
            if result.returncode == 0 and result.stdout:
                encoded = base64.b64encode(result.stdout).decode("ascii")
                frames.append({"time_seconds": round(timestamp, 2), "data_url": "data:image/jpeg;base64," + encoded})
        previews.append({
            "clip_index": index,
            "file_name": info.get("file_name") or normalize_file_info(item, "animation", index).get("original_name"),
            "duration_seconds": duration,
            "frames": frames
        })
    return {"project_id": project_id, "clips": previews}


@app.post("/api/projects/{project_id}/animation-review")
def save_animation_review(project_id: str, payload: dict):
    """Save visual descriptions and rank transcript candidates by shared words."""
    metadata_path, metadata = load_project(project_id)
    analysis = metadata.get("analysis") or {}
    segments = (analysis.get("transcription") or {}).get("segments") or []
    items = metadata.get("files", {}).get("animation") or []
    if isinstance(items, (dict, str)):
        items = [items]
    descriptions = payload.get("descriptions")
    if not isinstance(descriptions, list) or len(descriptions) != len(items):
        raise HTTPException(status_code=400, detail="Submit one description for every animation clip.")
    stop_words = {"the", "and", "for", "with", "from", "this", "that", "your", "you", "are", "was", "were", "have", "has", "into", "one", "show", "shows", "video", "clip", "animation"}
    def get_terms(value):
        return {w.lower() for w in re.findall(r"[A-Za-z0-9]+", value or "") if len(w) > 2 and w.lower() not in stop_words}
    reviewed, matches = [], []
    for index, (item, description) in enumerate(zip(items, descriptions), 1):
        if not isinstance(description, str) or len(description.strip()) > 1000:
            raise HTTPException(status_code=400, detail=f"Description {index} must be text up to 1000 characters.")
        info = normalize_file_info(item, "animation", index)
        clip = {"clip_index": index, "file_name": info.get("original_name") or info.get("stored_name") or f"Animation {index}", "description": description.strip()}
        reviewed.append(clip)
        clip_terms = get_terms(clip["description"])
        candidates = []
        for segment_index, segment in enumerate(segments):
            segment_terms = get_terms(segment.get("text", ""))
            overlap = sorted(clip_terms & segment_terms)
            if overlap:
                score = round(100 * len(overlap) / max(1, len(clip_terms | segment_terms)))
                candidates.append({
                    "segment_index": segment_index,
                    "start_seconds": segment.get("start_seconds"),
                    "end_seconds": segment.get("end_seconds"),
                    "text": segment.get("text", ""),
                    "score": score,
                    "matched_terms": overlap
                })
        candidates.sort(key=lambda row: (row["score"], len(row["matched_terms"])), reverse=True)
        matches.append({"clip_index": index, "file_name": clip["file_name"], "candidates": candidates[:5]})
    review = {
        "clips": reviewed,
        "matches": matches,
        "method_note": "Descriptions are written after viewing sampled frames. Suggestions use shared English/Roman-script words only; this is not AI vision or true semantic understanding."
    }
    analysis["animation_review"] = review
    metadata["analysis"] = analysis
    metadata["next_step"] = "Animation descriptions saved. Review the suggested transcript matches before timeline planning."
    metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return {"project_id": project_id, "animation_review": review, "message": "Animation descriptions and draft matches saved locally."}




@app.post("/api/projects/{project_id}/clip-order")
def save_clip_order(project_id: str, payload: dict):
    metadata_path, metadata = load_project(project_id)
    files = metadata.get("files", {})
    def as_list(value):
        if isinstance(value, (dict, str)): return [value]
        return value if isinstance(value, list) else []
    presenter = as_list(files.get("presenter") or [])
    animation = as_list(files.get("animation") or [])
    current = metadata.get("clip_order") or {}
    def validate_order(key, count):
        value = payload.get(key, current.get(key, list(range(1, count + 1))))
        if not isinstance(value, list) or len(value) != count or any(type(x) is not int for x in value) or sorted(value) != list(range(1, count + 1)):
            raise HTTPException(status_code=400, detail=f"{key} must contain every original file index exactly once.")
        return value
    order = {"presenter": validate_order("presenter", len(presenter)), "animation": validate_order("animation", len(animation))}
    metadata["clip_order"] = order
    p_ordered = [normalize_file_info(presenter[i - 1], "presenter", i) for i in order["presenter"]]
    a_ordered = [normalize_file_info(animation[i - 1], "animation", i) for i in order["animation"]]
    pairings = []
    for i in range(max(len(p_ordered), len(a_ordered))):
        p = p_ordered[i] if i < len(p_ordered) else {}
        a = a_ordered[i] if i < len(a_ordered) else {}
        pairings.append({"order": i + 1, "presenter": p.get("original_name") or p.get("stored_name") if p else None, "animation": a.get("original_name") or a.get("stored_name") if a else None, "presenter_original_index": order["presenter"][i] if i < len(p_ordered) else None, "animation_original_index": order["animation"][i] if i < len(a_ordered) else None, "complete": bool(p and a)})
    metadata["script_pairings"] = pairings
    metadata.pop("edit_plan", None)
    metadata["next_step"] = "Custom clip order saved. Review the new pairings, then build the draft timeline."
    metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return {"project_id": project_id, "clip_order": order, "pairings": pairings, "message": "Custom clip order saved. Build a new draft timeline to use it."}


@app.post("/api/projects/{project_id}/script")
def save_project_script(project_id: str, payload: dict):
    """Save source script and deterministic same-index clip pairings."""
    metadata_path, metadata = load_project(project_id)
    script = payload.get("script")
    if not isinstance(script, str):
        raise HTTPException(status_code=400, detail="Script must be plain text.")
    script = script.strip()
    if len(script) > 20000:
        raise HTTPException(status_code=400, detail="Script must be 20,000 characters or fewer.")
    presenter = metadata.get("files", {}).get("presenter") or []
    animation = metadata.get("files", {}).get("animation") or []
    if isinstance(presenter, (dict, str)): presenter = [presenter]
    if isinstance(animation, (dict, str)): animation = [animation]
    order = metadata.get("clip_order") or {}
    p_order = order.get("presenter") or list(range(1, len(presenter) + 1))
    a_order = order.get("animation") or list(range(1, len(animation) + 1))
    pairings = []
    for index in range(max(len(p_order), len(a_order))):
        p = normalize_file_info(presenter[p_order[index] - 1], "presenter", p_order[index]) if index < len(p_order) else {}
        a = normalize_file_info(animation[a_order[index] - 1], "animation", a_order[index]) if index < len(a_order) else {}
        pairings.append({"order": index + 1, "presenter": p.get("original_name") or p.get("stored_name") if p else None, "animation": a.get("original_name") or a.get("stored_name") if a else None, "presenter_original_index": p_order[index] if index < len(p_order) else None, "animation_original_index": a_order[index] if index < len(a_order) else None, "complete": bool(p and a)})
    metadata["script"] = script
    metadata["script_saved"] = True
    metadata["script_pairings"] = pairings
    metadata["next_step"] = "Source script saved. Add [animation N] markers at the spoken phrases where each animation should begin, then build the edit plan."
    metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return {"project_id": project_id, "script_characters": len(script), "pairings": pairings, "message": "Script saved. Add [animation N] markers to control exact animation entry points; marker numbers refer to the confirmed animation order."}


@app.post("/api/projects/{project_id}/edit-plan")
def edit_plan(project_id: str, payload: dict):
    """Build or save a human-editable script-led timeline; never alters source media."""
    metadata_path, metadata = load_project(project_id)
    analysis = metadata.get("analysis") or {}
    transcription = analysis.get("transcription") or {}
    segments = transcription.get("segments") or []
    if not segments:
        raise HTTPException(status_code=400, detail="Analyse the presenter clips first so the edit plan has timestamped speech.")
    if not (metadata.get("script") or "").strip():
        raise HTTPException(status_code=400, detail="Paste and save the full spoken script before building the edit plan.")
    presenter = metadata.get("files", {}).get("presenter") or []
    animation = metadata.get("files", {}).get("animation") or []
    if isinstance(presenter, (dict, str)): presenter = [presenter]
    if isinstance(animation, (dict, str)): animation = [animation]
    if "items" in payload:
        items = payload.get("items")
        if not isinstance(items, list) or len(items) != len(segments):
            raise HTTPException(status_code=400, detail="Submit one timeline edit for every timestamped speech segment.")
        allowed_visuals = {"presenter", "animation_full", "picture_in_picture", "split"}
        allowed_transitions = {"cut", "dissolve", "zoom"}
        saved = []
        for index, (item, source) in enumerate(zip(items, segments)):
            if not isinstance(item, dict):
                raise HTTPException(status_code=400, detail=f"Timeline row {index + 1} is invalid.")
            visual = item.get("visual_mode", "presenter")
            transition = item.get("transition", "cut")
            callout = str(item.get("callout", "")).strip()
            text_value = str(item.get("speech_text", source.get("text", ""))).strip()
            if visual not in allowed_visuals or transition not in allowed_transitions or len(callout) > 180 or not text_value or len(text_value) > 1200:
                raise HTTPException(status_code=400, detail=f"Timeline row {index + 1} has an invalid visual, transition, callout or caption.")
            saved.append({
                "segment_index": index,
                "clip_index": int(source.get("clip_index", 1)),
                "presenter_file": source.get("clip_name"),
                "source_in": source.get("start_seconds"),
                "source_out": source.get("end_seconds"),
                "timeline_in": source.get("timeline_start_seconds"),
                "timeline_out": source.get("timeline_end_seconds"),
                "speech_text": text_value,
                "animation_file": item.get("animation_file"),
                "visual_mode": visual,
                "callout": callout,
                "transition": transition
            })
        plan = metadata.get("edit_plan") or {}
        plan["items"] = saved
        plan["saved"] = True
        plan["saved_item_count"] = len(saved)
        metadata["edit_plan"] = plan
        metadata["next_step"] = "Editable draft timeline saved. Review visuals and callouts; rendering and gesture-aware tracking are separate next steps."
        metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        return {"project_id": project_id, "saved_items": len(saved), "message": "Timeline edits saved locally. Original videos remain unchanged."}

    order = metadata.get("clip_order") or {}
    p_order = order.get("presenter") or list(range(1, len(presenter) + 1))
    a_order = order.get("animation") or list(range(1, len(animation) + 1))
    p_ordered = [normalize_file_info(presenter[i - 1], "presenter", i) for i in p_order]
    a_ordered = [normalize_file_info(animation[i - 1], "animation", i) for i in a_order]
    pairings = []
    for index in range(max(len(p_ordered), len(a_ordered))):
        p = p_ordered[index] if index < len(p_ordered) else {}
        a = a_ordered[index] if index < len(a_ordered) else {}
        pairings.append({"order": index + 1, "presenter": p.get("original_name") or p.get("stored_name") if p else None, "animation": a.get("original_name") or a.get("stored_name") if a else None, "presenter_original_index": p_order[index] if index < len(p_order) else None, "animation_original_index": a_order[index] if index < len(a_order) else None, "complete": bool(p and a)})
    duration_by_clip = {}
    for row in (metadata.get("inspection") or {}).get("presenter") or []:
        if row.get("ok") and row.get("duration_seconds") is not None:
            duration_by_clip[len(duration_by_clip) + 1] = float(row["duration_seconds"])
    segments_by_clip = {}
    for segment in segments:
        segments_by_clip.setdefault(int(segment.get("clip_index") or 1), []).append(segment)
    items = []
    timeline_offset = 0.0
    for order_index, original_clip_index in enumerate(p_order, 1):
        clip_segments = sorted(segments_by_clip.get(original_clip_index, []), key=lambda s: float(s.get("start_seconds") or 0))
        animation_info = a_ordered[order_index - 1] if order_index <= len(a_ordered) else {}
        presenter_info = p_ordered[order_index - 1]
        for segment in clip_segments:
            source_in = float(segment.get("start_seconds") or 0)
            source_out = float(segment.get("end_seconds") or source_in)
            items.append({"segment_index": len(items), "clip_index": original_clip_index, "presenter_order": order_index, "presenter_file": presenter_info.get("original_name") or segment.get("clip_name"), "source_in": segment.get("start_seconds"), "source_out": segment.get("end_seconds"), "timeline_in": round(timeline_offset + source_in, 3), "timeline_out": round(timeline_offset + source_out, 3), "speech_text": segment.get("text", ""), "animation_file": animation_info.get("original_name") or animation_info.get("stored_name") if animation_info else None, "visual_mode": "presenter", "callout": "", "transition": "cut"})
        timeline_offset += duration_by_clip.get(original_clip_index, 0.0)
    plan = {
        "items": items,
        "pairings": pairings,
        "script": metadata.get("script", ""),
        "saved": False,
        "method_note": "Draft follows your saved presenter and animation order. Source timestamps remain clip-relative and timeline positions are recalculated for the reordered sequence. It does not claim to understand animation meaning or detect gestures."
    }
    metadata["edit_plan"] = plan
    metadata["next_step"] = "Draft timeline created from your custom clip order. Review the visual choices, captions, callouts and transitions."
    metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return {"project_id": project_id, "edit_plan": plan, "message": "Draft timeline created. Review and adjust each row before rendering."}




def _wrap_caption(value: str, width: int = 42) -> str:
    words = (value or "").split()
    lines, line = [], ""
    for word in words:
        candidate = (line + " " + word).strip()
        if len(candidate) > width and line:
            lines.append(line)
            line = word
        else:
            line = candidate
    if line:
        lines.append(line)
    return "\n".join(lines[:3])


def _ass_timestamp(seconds: float) -> str:
    centiseconds = max(0, int(round(seconds * 100)))
    hours, remainder = divmod(centiseconds, 360000)
    minutes, remainder = divmod(remainder, 6000)
    whole_seconds, fraction = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{whole_seconds:02d}.{fraction:02d}"


def _ass_escape(value: str) -> str:
    # Prevent transcript text from being interpreted as ASS override tags.
    return str(value or "").replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\\n", " ")


def _build_styled_ass(value: str, duration: float) -> str:
    """Build short, phrase-timed creator captions with selective yellow emphasis."""
    import textwrap

    raw_words = (value or "").split()
    if not raw_words or duration <= 0:
        raw_words = []
    chunks = []
    current = []
    for word in raw_words:
        current.append(word)
        if len(current) >= 5 or re.search(r"[.!?][\"')\]]?$", word):
            chunks.append(current)
            current = []
    if current:
        chunks.append(current)

    emphasis_terms = {
        "linked", "list", "node", "nodes", "head", "tail", "data", "pointer",
        "array", "stack", "queue", "tree", "root", "parent", "child", "null",
        "edge", "graph", "value", "address", "index", "memory", "search"
    }
    weighted = [max(1, sum(max(1, len(re.sub(r"[^A-Za-z0-9]", "", w))) for w in chunk)) for chunk in chunks]
    total_weight = sum(weighted) or 1
    header = (
        "[Script Info]\\n"
        "ScriptType: v4.00+\\n"
        "PlayResX: 720\\n"
        "PlayResY: 1280\\n"
        "WrapStyle: 2\\n"
        "ScaledBorderAndShadow: yes\\n"
        "YCbCr Matrix: TV.709\\n"
        "[V4+ Styles]\\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding\\n"
        "Style: Default,Arial,54,&H00FFFFFF,&H0000FFFF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,2,52,52,190,1\\n"
        "[Events]\\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\\n"
    )
    events = []
    cursor = 0.08
    available = max(0.2, duration - 0.16)
    for index, chunk in enumerate(chunks):
        chunk_duration = available * weighted[index] / total_weight
        end = min(duration, cursor + chunk_duration)
        clean = [_ass_escape(w) for w in chunk]
        candidates = [
            (i, re.sub(r"[^a-z0-9]", "", w.lower()))
            for i, w in enumerate(chunk)
            if re.sub(r"[^a-z0-9]", "", w.lower()) in emphasis_terms
        ]
        if candidates:
            highlight_index = candidates[0][0]
        else:
            highlight_index = max(range(len(chunk)), key=lambda i: len(re.sub(r"[^A-Za-z0-9]", "", chunk[i])))
        clean[highlight_index] = "{\\\\c&H006BE1FF&}" + clean[highlight_index] + "{\\\\c&H00FFFFFF&}"
        caption = r"\\fad(90,90)" + " ".join(clean)
        events.append(
            f"Dialogue: 0,{_ass_timestamp(cursor)},{_ass_timestamp(end)},Default,,0,0,0,,{caption}"
        )
        cursor = end
    return header + "\\n".join(events) + "\\n"


def _filter_path(path: Path) -> str:
    """Prefer app-root-relative paths to avoid Windows drive-letter parsing in drawtext."""
    resolved = path.resolve()
    try:
        value = resolved.relative_to(BASE.resolve()).as_posix()
    except ValueError:
        value = resolved.as_posix()
    return value.replace(":", r"\\:").replace("'", r"\\'")


def _portrait_video_chain(input_label: str, caption_file: Path, plain_caption_file: Path, use_ass_captions: bool, callout_file: Path | None, font_file: Path | None, duration: float) -> str:
    # Normalize every scene to a continuous 30fps stream of exactly its timeline
    # duration. If a source video ends early (common with mismatched animation
    # lengths), hold its last frame rather than letting the final picture freeze
    # while the narration continues.
    chain = (
        f"[{input_label}:v]split=2[bg{input_label}][fg{input_label}];"
        f"[bg{input_label}]scale=720:1280:force_original_aspect_ratio=increase,"
        f"crop=720:1280,boxblur=22:3[blur{input_label}];"
        f"[fg{input_label}]scale=720:1280:force_original_aspect_ratio=decrease,"
        f"setsar=1[fit{input_label}];"
        f"[blur{input_label}][fit{input_label}]overlay=(W-w)/2:(H-h)/2,"
        f"tpad=stop_mode=clone:stop_duration={duration:.3f},"
        f"trim=duration={duration:.3f},setpts=PTS-STARTPTS,"
        f"fps=30,setsar=1,format=yuv420p"
    )
    font_option = f"fontfile='{_filter_path(font_file)}':" if font_file and font_file.is_file() else ""
    if use_ass_captions:
        caption = f",ass=filename='{_filter_path(caption_file)}'"
    else:
        # Older FFmpeg builds without libass still get clean, bold, box-free captions.
        caption = (
            f",drawtext={font_option}textfile='{_filter_path(plain_caption_file)}':reload=0:"
            "fontcolor=white:fontsize=44:borderw=3:bordercolor=black@0.9:"
            "shadowcolor=black@0.75:shadowx=2:shadowy=3:"
            "line_spacing=8:x=(w-text_w)/2:y=h-text_h-190"
        )
    chain += caption
    if callout_file and callout_file.is_file() and callout_file.read_text(encoding="utf-8").strip():
        chain += (
            f",drawtext={font_option}textfile='{_filter_path(callout_file)}':reload=0:"
            "fontcolor=0xFFE16B:fontsize=31:x=(w-text_w)/2:y=105:"
            "box=1:boxcolor=black@0.56:boxborderw=14"
        )
    return chain + "[v]"




def _timed_alignment_tokens(segments: list) -> list:
    """Return normalized content words with approximate word-center timestamps."""
    stop = {"the", "and", "for", "with", "from", "this", "that", "you", "your", "are", "was", "were", "have", "has", "into", "then", "than", "but", "can", "will", "just", "like", "what", "when", "where", "how"}
    result = []
    for segment in segments:
        words = [w.lower() for w in re.findall(r"[a-z0-9]+", str(segment.get("text") or "")) if len(w) > 2 and w.lower() not in stop]
        if not words:
            continue
        start = float(segment.get("start_seconds") or 0)
        end = float(segment.get("end_seconds") or start)
        span = max(0.0, end - start)
        for index, word in enumerate(words):
            result.append((word, start + span * ((index + 0.5) / len(words))))
    return result


def _align_animation_audio(presenter_segments: list, animation_segments: list) -> dict:
    """Align two independently transcribed voice-overs using matching word sequences."""
    from difflib import SequenceMatcher
    presenter_tokens = _timed_alignment_tokens(presenter_segments)
    animation_tokens = _timed_alignment_tokens(animation_segments)
    if len(presenter_tokens) < 3 or len(animation_tokens) < 3:
        return {"aligned": False, "reason": "Not enough clear spoken words in both tracks."}

    matcher = SequenceMatcher(
        None, [row[0] for row in animation_tokens],
        [row[0] for row in presenter_tokens], autojunk=False
    )
    offsets = []
    matched = 0
    for block in matcher.get_matching_blocks():
        if block.size < 2:
            continue
        matched += block.size
        for step in range(block.size):
            a_time = animation_tokens[block.a + step][1]
            p_time = presenter_tokens[block.b + step][1]
            offsets.append((p_time - a_time, block.size))
    if not offsets:
        return {"aligned": False, "reason": "The animation voice-over did not share a reliable phrase with the presenter narration."}

    # Weight repeated word matches from longer common phrases, then use a robust
    # median so one repeated technical term cannot shift the whole animation.
    expanded = []
    for offset, weight in offsets:
        expanded.extend([offset] * min(weight, 8))
    offset = statistics.median(expanded)
    deviations = [abs(value - offset) for value, _ in offsets]
    spread = statistics.median(deviations) if deviations else 99
    confidence = min(1.0, matched / max(4, min(len(presenter_tokens), len(animation_tokens))))
    if matched < 3 or spread > 2.25 or confidence < 0.12:
        return {
            "aligned": False, "reason": "Word overlap was too weak or inconsistent for a safe automatic sync.",
            "matched_words": matched, "confidence": round(confidence, 3), "offset_spread_seconds": round(spread, 3)
        }
    return {
        "aligned": True, "presenter_start_seconds": round(offset, 3),
        "matched_words": matched, "confidence": round(confidence, 3),
        "offset_spread_seconds": round(spread, 3),
        "reason": "Animation voice-over phrases were matched to the presenter narration."
    }

@app.post("/api/projects/{project_id}/auto-edit")
def create_automatic_edit(project_id: str):
    """Build the edit timeline from explicit [animation N] markers in the saved script."""
    metadata_path, metadata = load_project(project_id)
    analysis = metadata.get("analysis") or {}
    presenter_transcript = analysis.get("transcription") or {}
    presenter_segments = presenter_transcript.get("segments") or []
    script = str(metadata.get("script") or "").strip()
    if not presenter_segments:
        raise HTTPException(status_code=400, detail="Analyse the presenter clips first so the editor has timestamped speech.")
    if not script:
        raise HTTPException(status_code=400, detail="Save your script with [animation 1] or [Animation Video 1] markers where each animation should begin.")

    presenter = metadata.get("files", {}).get("presenter") or []
    animation = metadata.get("files", {}).get("animation") or []
    if isinstance(presenter, (dict, str)):
        presenter = [presenter]
    if isinstance(animation, (dict, str)):
        animation = [animation]
    order = metadata.get("clip_order") or {}
    p_order = order.get("presenter") or list(range(1, len(presenter) + 1))
    a_order = order.get("animation") or list(range(1, len(animation) + 1))
    inspection = metadata.get("inspection") or {}
    presenter_rows = inspection.get("presenter") or []
    animation_rows = inspection.get("animation") or []
    p_duration = {i: float(row.get("duration_seconds") or 0) for i, row in enumerate(presenter_rows, 1) if row.get("ok")}
    a_duration = {i: float(row.get("duration_seconds") or 0) for i, row in enumerate(animation_rows, 1) if row.get("ok")}
    # Prefer the explicit number in filenames such as "Animation Video 2.mp4".
    # If filenames are not numbered, fall back to the user's confirmed clip order.
    animation_index_by_label = {}
    for original_index, animation_item in enumerate(animation, 1):
        animation_info_for_label = normalize_file_info(animation_item, "animation", original_index)
        animation_label = animation_info_for_label.get("original_name") or animation_info_for_label.get("stored_name") or ""
        label_match = re.search(r"\banimation(?:\s+video)?\s*[_-]?\s*(\d+)\b", animation_label, re.IGNORECASE)
        if label_match:
            animation_index_by_label[int(label_match.group(1))] = original_index

    def words(value):
        # Lowercase before tokenizing so capitalized script words such as
        # "First", "Node", "Head", "Linked" and "List" are not truncated.
        return re.findall(r"[a-z0-9]+", str(value or "").lower())

    # Accept both [animation 2] and [Animation Video 2] marker styles.
    marker_pattern = re.compile(r"\[\s*animation(?:\s+video)?\s*(\d+)\s*\]", re.IGNORECASE)
    marker_matches = list(marker_pattern.finditer(script))
    if not marker_matches:
        raise HTTPException(status_code=400, detail="No animation markers found. Add markers such as [animation 1] or [Animation Video 1] in the script.")

    # Remove marker tags while retaining a stable word index into the spoken script.
    clean_script = marker_pattern.sub(" ", script)
    script_tokens = words(clean_script)
    marker_specs = []
    for match in marker_matches:
        animation_number = int(match.group(1))
        before = marker_pattern.sub(" ", script[:match.start()])
        before_tokens = words(before)
        # Markers written after a sentence anchor that sentence's beginning.
        # A marker on its own line / before any spoken words anchors the next sentence.
        previous_text = before.rstrip()
        line_prefix = script[script.rfind("\n", 0, match.start()) + 1:match.start()].strip()
        previous_sentence = re.split(r"(?<=[.!?])\s+|\n+", previous_text)[-1].strip() if previous_text else ""
        if line_prefix and previous_sentence and words(previous_sentence):
            anchor_text = previous_sentence
            anchor_index = max(0, len(before_tokens) - len(words(anchor_text)))
        else:
            following = marker_pattern.sub(" ", script[match.end():]).lstrip()
            next_sentence = re.split(r"(?<=[.!?])\s+|\n+", following)[0].strip()
            anchor_text = next_sentence
            anchor_index = len(before_tokens)
        marker_specs.append({
            "animation_number": animation_number,
            "anchor_text": anchor_text,
            "script_token_index": anchor_index,
            "sentence_end_token_index": anchor_index + len(words(anchor_text))
        })

    # Flatten presenter words in the confirmed clip order and preserve their local timestamps.
    transcript_tokens = []
    segments_by_clip = {}
    for segment in presenter_segments:
        clip_index = int(segment.get("clip_index") or 1)
        segments_by_clip.setdefault(clip_index, []).append(segment)
    for clip_index in p_order:
        for segment in sorted(segments_by_clip.get(clip_index, []), key=lambda row: float(row.get("start_seconds") or 0)):
            text_words = words(segment.get("text"))
            start = float(segment.get("start_seconds") or 0)
            end = float(segment.get("end_seconds") or start)
            span = max(0.0, end - start)
            for wi, word in enumerate(text_words):
                transcript_tokens.append({
                    "word": word, "clip_index": clip_index,
                    "time": start + span * ((wi + 0.5) / max(1, len(text_words)))
                })

    # Align the complete written script to the spoken transcript. Marker positions
    # then inherit the timestamp of the exact spoken phrase, not a guessed segment.
    from difflib import SequenceMatcher
    matcher = SequenceMatcher(
        None, script_tokens, [row["word"] for row in transcript_tokens],
        autojunk=False
    )
    script_to_transcript = {}
    matched_count = 0
    for block in matcher.get_matching_blocks():
        matched_count += block.size
        for step in range(block.size):
            script_to_transcript[block.a + step] = block.b + step

    def fuzzy_anchor_alignment(anchor_text):
        """Match a script phrase against Tanglish transcript spellings."""
        anchor_words = [word for word in words(anchor_text) if len(word) >= 3]
        if len(anchor_words) < 2 or not transcript_tokens:
            return None
        best = None
        for start_index in range(len(transcript_tokens)):
            cursor = start_index
            matched = []
            scores = []
            for anchor_word in anchor_words:
                best_index = None
                best_score = 0.0
                for candidate_index in range(cursor, min(len(transcript_tokens), cursor + 5)):
                    candidate_word = transcript_tokens[candidate_index]["word"]
                    direct = SequenceMatcher(None, anchor_word, candidate_word).ratio()
                    consonants_a = re.sub(r"[aeiou]", "", anchor_word)
                    consonants_b = re.sub(r"[aeiou]", "", candidate_word)
                    phonetic = SequenceMatcher(None, consonants_a, consonants_b).ratio()
                    score = max(direct, phonetic)
                    if score > best_score:
                        best_score = score
                        best_index = candidate_index
                if best_index is not None and best_score >= 0.58:
                    matched.append((anchor_word, best_index, best_score))
                    scores.append(best_score)
                    cursor = best_index + 1
            coverage = len(matched) / max(1, len(anchor_words))
            average = sum(scores) / len(scores) if scores else 0.0
            score = average * coverage
            if best is None or score > best[0]:
                best = (score, start_index, matched, coverage)
        if best and len(best[2]) >= 2 and best[0] >= 0.58:
            return best
        return None

    marker_events = []
    marker_reports = []
    for spec in marker_specs:
        number = spec["animation_number"]
        if number < 1 or number > len(a_order):
            marker_reports.append({
                "animation_number": number, "anchor_text": spec["anchor_text"],
                "status": "invalid_animation_number",
                "message": f"Animation {number} is not present in the confirmed animation order."
            })
            continue
        anchor = spec["script_token_index"]
        sentence_end = spec.get("sentence_end_token_index", anchor)
        # First search the complete sentence associated with this marker. The old
        # fixed 12-word window missed valid markers in longer Tanglish sentences.
        candidates = [
            (idx, script_to_transcript[idx])
            for idx in range(anchor, min(len(script_tokens), sentence_end))
            if idx in script_to_transcript
        ]
        alignment_method = "sentence_match"
        if len(candidates) < 2:
            # If exact matching is weak, compare the complete marker phrase with
            # transcript words using spelling + consonant-pattern similarity.
            # This handles common Tanglish variations such as Head/heddu and
            # solluvom/solvohm without guessing from a global percentage.
            fuzzy_match = fuzzy_anchor_alignment(spec["anchor_text"])
            if fuzzy_match:
                _, _, fuzzy_words, _ = fuzzy_match
                candidates = [(anchor, fuzzy_words[0][1])]
                alignment_method = "phonetic_sentence_match"
            else:
                # A single shared word (for example "list") is not a reliable
                # anchor: it can match an earlier intro instead of the marked
                # hook. Preserve sequence order only as a last resort.
                expected_position = round(
                    (anchor / max(1, len(script_tokens))) * max(0, len(transcript_tokens) - 1)
                )
                local_candidates = [
                    (idx, script_to_transcript[idx])
                    for idx in range(max(0, anchor - 18), min(len(script_tokens), max(sentence_end, anchor + 1) + 18))
                    if idx in script_to_transcript
                ]
                if len(candidates) == 1 and local_candidates:
                    candidates = local_candidates
                    alignment_method = "sequence_order_match"
                elif not candidates:
                    alignment_method = "sequence_position_fallback"
        if candidates:
            script_idx, transcript_idx = min(
                candidates,
                key=lambda pair: (
                    abs(pair[1] - expected_position) if alignment_method in {"sequence_order_match", "sequence_position_fallback"} else 0,
                    abs(pair[0] - anchor),
                    pair[0] < anchor
                )
            )
        else:
            # No lexical overlap at all: use the script's relative sequence position
            # as a last-resort anchor, rather than silently dropping the animation.
            if not transcript_tokens:
                marker_reports.append({
                    "animation_number": number, "anchor_text": spec["anchor_text"],
                    "status": "phrase_not_found",
                    "message": "No presenter transcript tokens are available for alignment."
                })
                continue
            transcript_idx = min(
                len(transcript_tokens) - 1,
                max(0, round((anchor / max(1, len(script_tokens))) * (len(transcript_tokens) - 1)))
            )
            script_idx = anchor
            alignment_method = "sequence_position_fallback"
        timing = transcript_tokens[transcript_idx]
        original_animation_index = animation_index_by_label.get(number)
        if original_animation_index is None:
            if number > len(a_order):
                marker_reports.append({
                    "animation_number": number, "anchor_text": spec["anchor_text"],
                    "status": "invalid_animation_number",
                    "message": f"Animation {number} is not present by filename or in the confirmed animation order."
                })
                continue
            original_animation_index = a_order[number - 1]
        animation_info = normalize_file_info(animation[original_animation_index - 1], "animation", original_animation_index)
        animation_name = animation_info.get("original_name") or animation_info.get("stored_name")
        duration = a_duration.get(original_animation_index, 0.0)
        event = {
            "animation_number": number,
            "animation_original_index": original_animation_index,
            "animation_file": animation_name,
            "clip_index": timing["clip_index"],
            "start_seconds": round(timing["time"], 3),
            "duration_seconds": duration,
            "anchor_text": spec["anchor_text"],
            "matched_script_word": script_tokens[script_idx],
            "matched_transcript_word": timing["word"],
            "alignment_method": alignment_method
        }
        marker_events.append(event)
        marker_reports.append({**event, "status": "matched"})

    # Events are clip-local. An animation ends at its natural duration, the next
    # marker in that presenter clip, or the end of the presenter clip.
    for clip_index in p_order:
        clip_events = sorted(
            [event for event in marker_events if event["clip_index"] == clip_index],
            key=lambda event: event["start_seconds"]
        )
        for i, event in enumerate(clip_events):
            clip_end = p_duration.get(clip_index, float("inf"))
            next_start = clip_events[i + 1]["start_seconds"] if i + 1 < len(clip_events) else clip_end
            event["end_seconds"] = round(min(
                event["start_seconds"] + event["duration_seconds"],
                next_start, clip_end
            ), 3)

    # A marker in one presenter clip must not leak into the next clip.
    items = []
    for clip_order_index, clip_index in enumerate(p_order, 1):
        clip_segments = sorted(segments_by_clip.get(clip_index, []), key=lambda row: float(row.get("start_seconds") or 0))
        presenter_info = normalize_file_info(presenter[clip_index - 1], "presenter", clip_index)
        clip_events = [event for event in marker_events if event["clip_index"] == clip_index and event.get("end_seconds", 0) > event["start_seconds"]]
        for segment in clip_segments:
            source_in = float(segment.get("start_seconds") or 0)
            source_out = float(segment.get("end_seconds") or source_in)
            if source_out - source_in < 0.12:
                continue
            boundaries = {source_in, source_out}
            for event in clip_events:
                if source_in < event["start_seconds"] < source_out:
                    boundaries.add(event["start_seconds"])
                if source_in < event["end_seconds"] < source_out:
                    boundaries.add(event["end_seconds"])
            points = sorted(boundaries)
            for piece_start, piece_end in zip(points, points[1:]):
                if piece_end - piece_start < 0.10:
                    continue
                midpoint = (piece_start + piece_end) / 2
                active = next((event for event in clip_events if event["start_seconds"] <= midpoint < event["end_seconds"]), None)
                use_animation = bool(active)
                items.append({
                    "segment_index": len(items),
                    "clip_index": clip_index,
                    "presenter_order": clip_order_index,
                    "presenter_file": presenter_info.get("original_name") or segment.get("clip_name"),
                    "source_in": round(piece_start, 3),
                    "source_out": round(piece_end, 3),
                    "speech_text": str(segment.get("text") or "").strip(),
                    "animation_file": active["animation_file"] if active else None,
                    "animation_original_index": active["animation_original_index"] if active else None,
                    "animation_seek_seconds": round(max(0.0, piece_start - active["start_seconds"]), 3) if active else 0.0,
                    "visual_mode": "animation_full" if use_animation else "presenter",
                    "callout": "",
                    "transition": "dissolve",
                    "decision_reason": (
                        f"Explicit [animation {active['animation_number']}] script marker; anchored to: {active['anchor_text']}"
                        if active else "Presenter footage retained until the next explicit animation marker or animation end."
                    )
                })

    blueprint = ((analysis.get("reference_style") or {}).get("editing_blueprint") or {})
    plan = {
        "items": items, "saved": True, "automatic": True,
        "created_by": "script-marker anchored editor",
        "reference_blueprint": blueprint,
        "animation_alignment": marker_reports,
        "script_marker_count": len(marker_specs),
        "matched_marker_count": sum(1 for row in marker_reports if row.get("status") == "matched"),
        "decision_count": len(items),
        "animation_scene_count": sum(1 for row in items if row["visual_mode"] == "animation_full"),
        "presenter_scene_count": sum(1 for row in items if row["visual_mode"] == "presenter"),
        "method_note": "Explicit [animation N] markers in the saved script control which animation appears and when. Script words are lowercased before tokenization, and weak exact matches are checked with transliteration-aware phrase matching before using sequence-position fallback. The animation starts at the matched spoken phrase, plays once from its beginning, and returns to presenter footage when the animation ends or the next marker begins. Animation audio is used for diagnostics only; Jesica's narration remains the soundtrack."
    }
    metadata["edit_plan"] = plan
    metadata.pop("rendered_file", None)
    metadata["render_status"] = "plan_ready"
    metadata["next_step"] = "Script-marker edit plan ready. Check the marker alignment report, then render the Reel."
    metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return {"project_id": project_id, "edit_plan": plan, "message": f"Built a script-marker timeline: {plan['matched_marker_count']} of {len(marker_specs)} animation markers matched to narration."}


@app.post("/api/projects/{project_id}/render")
def render_project_reel(project_id: str):
    """Render a portrait Reel from the saved automatic edit plan without touching source files."""
    metadata_path, metadata = load_project(project_id)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise HTTPException(status_code=503, detail="FFmpeg was not found on PATH.")
    plan = metadata.get("edit_plan") or {}
    items = plan.get("items") or []
    if not items:
        raise HTTPException(status_code=400, detail="Create the automatic edit plan before rendering.")
    presenter_files = metadata.get("files", {}).get("presenter") or []
    animation_files = metadata.get("files", {}).get("animation") or []
    if isinstance(presenter_files, (dict, str)): presenter_files = [presenter_files]
    if isinstance(animation_files, (dict, str)): animation_files = [animation_files]
    presenter_by_name = {}
    for index, item in enumerate(presenter_files, 1):
        info = normalize_file_info(item, "presenter", index)
        presenter_by_name[info.get("original_name") or info.get("stored_name")] = (item, index)
    animation_by_name = {}
    for index, item in enumerate(animation_files, 1):
        info = normalize_file_info(item, "animation", index)
        animation_by_name[info.get("original_name") or info.get("stored_name")] = (item, index)
    inspection = metadata.get("inspection") or {}
    presenter_inspection = inspection.get("presenter") or []
    audio_by_index = {i: bool(row.get("audio_present")) for i, row in enumerate(presenter_inspection, 1)}
    render_root = BASE / "renders" / project_id
    render_root.mkdir(parents=True, exist_ok=True)
    system_font = Path("C:/Windows/Fonts/arial.ttf")
    temp_root = Path(tempfile.mkdtemp(prefix="render_", dir=str(render_root)))
    # Keep drawtext font paths relative; Windows drive-letter colons are fragile
    # inside FFmpeg filter expressions.
    font_file = temp_root / "arial.ttf"
    if system_font.is_file():
        shutil.copy2(system_font, font_file)
    else:
        font_file = None
    rendered_segments = []
    rendered_modes = []
    durations = []
    filter_check = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=30, check=False)
    use_ass_captions = bool(re.search(r"\\bass\\s", (filter_check.stdout or "") + (filter_check.stderr or "")))
    try:
        for number, item in enumerate(items, 1):
            name = item.get("presenter_file")
            if name not in presenter_by_name:
                raise HTTPException(status_code=400, detail=f"Presenter source for scene {number} is missing.")
            presenter_item, presenter_index = presenter_by_name[name]
            presenter_path = safe_project_file(presenter_item, "presenter", presenter_index)
            source_in = max(0.0, float(item.get("source_in") or 0))
            source_out = float(item.get("source_out") or source_in)
            duration = source_out - source_in
            if duration < 0.12:
                continue
            animation_name = item.get("animation_file")
            use_animation = item.get("visual_mode") == "animation_full" and animation_name in animation_by_name
            animation_path = None
            if use_animation:
                animation_item, animation_index = animation_by_name[animation_name]
                animation_path = safe_project_file(animation_item, "animation", animation_index)
            caption_file = temp_root / f"caption_{number:04d}.ass"
            plain_caption_file = temp_root / f"caption_{number:04d}.txt"
            speech_text = str(item.get("speech_text") or "")
            caption_file.write_text(_build_styled_ass(speech_text, duration), encoding="utf-8-sig")
            plain_caption_file.write_text(_wrap_caption(speech_text), encoding="utf-8")
            callout_text = str(item.get("callout") or "").strip()
            callout_file = temp_root / f"callout_{number:04d}.txt"
            callout_file.write_text(callout_text, encoding="utf-8")
            command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{source_in:.3f}", "-i", str(presenter_path)]
            if use_animation and animation_path:
                animation_seek = max(0.0, float(item.get("animation_seek_seconds") or 0))
                command += ["-ss", f"{animation_seek:.3f}", "-i", str(animation_path)]
                video_label = "1"
            else:
                video_label = "0"
            has_audio = audio_by_index.get(presenter_index)
            if not has_audio:
                audio_input = 2 if use_animation else 1
                command += ["-f", "lavfi", "-t", f"{duration:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
            else:
                audio_input = 0
            video_chain = _portrait_video_chain(video_label, caption_file, plain_caption_file, use_ass_captions, callout_file, font_file, duration)
            # Pad audio too, then trim, so every segment has matching A/V length.
            audio_chain = f"[{audio_input}:a]aresample=48000,apad=pad_dur={duration:.3f},atrim=duration={duration:.3f},asetpts=PTS-STARTPTS[a]"
            filter_graph = video_chain + ";" + audio_chain
            segment_path = temp_root / f"segment_{number:04d}.mp4"
            command += [
                "-filter_complex", filter_graph, "-map", "[v]", "-map", "[a]",
                "-t", f"{duration:.3f}", "-c:v", "libx264", "-preset", "veryfast",
                "-crf", "22", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                "-ar", "48000", "-ac", "2", "-movflags", "+faststart", str(segment_path)
            ]
            result = subprocess.run(command, capture_output=True, text=True, timeout=600, check=False, cwd=str(BASE))
            if result.returncode != 0 or not segment_path.exists():
                diagnostic = (result.stderr or "FFmpeg failed without returning stderr").strip()
                # Preserve the complete FFmpeg diagnostic; the short tail often hides
                # the actual drawtext option or file that caused the filter failure.
                raise HTTPException(
                    status_code=500,
                    detail=(
                        f"Could not render scene {number}. FFmpeg exit code: {result.returncode}.\n"
                        f"Diagnostic:\n{diagnostic[-6000:]}\n"
                        f"Filter graph:\n{filter_graph}"
                    )
                )
            # Validate every encoded scene before adding it to the final Reel.
            # A segment with a short video stream would otherwise make the final
            # assembly freeze while its narration continues.
            ffprobe = shutil.which("ffprobe")
            if not ffprobe:
                raise HTTPException(status_code=503, detail="FFprobe is required to validate rendered scenes.")
            segment_probe = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "stream=codec_type,duration:format=duration",
                 "-of", "json", str(segment_path)],
                capture_output=True, text=True, timeout=90, check=False
            )
            if segment_probe.returncode != 0:
                raise HTTPException(status_code=500, detail=f"Could not validate rendered scene {number}: {(segment_probe.stderr or 'FFprobe failed')[-1200:]}")
            segment_data = json.loads(segment_probe.stdout or "{}")
            segment_streams = segment_data.get("streams", [])
            segment_video = next((row for row in segment_streams if row.get("codec_type") == "video"), {})
            segment_audio = next((row for row in segment_streams if row.get("codec_type") == "audio"), {})
            segment_video_duration = float(segment_video.get("duration") or 0)
            segment_audio_duration = float(segment_audio.get("duration") or 0)
            if segment_video_duration < duration - 0.15:
                raise HTTPException(
                    status_code=500,
                    detail=(
                        f"Scene {number} is incomplete: expected {duration:.2f}s of video, "
                        f"but FFmpeg produced {segment_video_duration:.2f}s "
                        f"(audio {segment_audio_duration:.2f}s). "
                        "The final Reel was not assembled."
                    )
                )
            rendered_segments.append(segment_path)
            rendered_modes.append("animation_full" if use_animation else "presenter")
            durations.append(duration)
        if not rendered_segments:
            raise HTTPException(status_code=400, detail="No usable speech segments were found in the edit plan.")
        final_path = render_root / f"eraser_marks_{project_id}.mp4"
        if len(rendered_segments) == 1:
            shutil.copy2(rendered_segments[0], final_path)
        else:
            # Join the already-normalized MP4 scene files with the concat demuxer.
            # This avoids the multi-input concat filter's fragile A/V duration
            # negotiation on long timelines with many short scenes.
            concat_list = temp_root / "segments.txt"
            concat_lines = []
            for segment_path in rendered_segments:
                escaped_path = segment_path.resolve().as_posix().replace("'", "'\\''")
                concat_lines.append(f"file '{escaped_path}'")
            concat_list.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
            # Every scene was already encoded with identical video/audio settings
            # (H.264, 720x1280, 30fps, yuv420p + AAC, 48kHz stereo). Stream-copy
            # concatenation preserves each scene's timestamps and avoids a second
            # CFR/timestamp conversion that can collapse the video timeline while
            # leaving the narration timeline intact.
            command = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "concat", "-safe", "0", "-i", str(concat_list),
                "-map", "0:v:0", "-map", "0:a:0",
                "-c", "copy", "-movflags", "+faststart", str(final_path)
            ]
            result = subprocess.run(command, capture_output=True, text=True, timeout=1800, check=False)
            if result.returncode != 0 or not final_path.exists():
                raise HTTPException(
                    status_code=500,
                    detail=f"Final MP4 concatenation failed: {(result.stderr or 'FFmpeg failed')[-4000:]}"
                )
        # Verify the actual stream lengths before reporting a successful render.
        ffprobe = shutil.which("ffprobe")
        if ffprobe:
            probe = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "stream=codec_type,duration,nb_frames:format=duration",
                 "-of", "json", str(final_path)],
                capture_output=True, text=True, timeout=90, check=False
            )
            if probe.returncode == 0:
                probe_data = json.loads(probe.stdout or "{}")
                stream_rows = probe_data.get("streams", [])
                video_row = next((row for row in stream_rows if row.get("codec_type") == "video"), {})
                audio_row = next((row for row in stream_rows if row.get("codec_type") == "audio"), {})
                video_duration = float(video_row.get("duration") or 0)
                audio_duration = float(audio_row.get("duration") or 0)
                if video_duration < max(1.0, audio_duration - 1.0):
                    raise HTTPException(
                        status_code=500,
                        detail=f"Render validation failed: video is only {video_duration:.2f}s but narration is {audio_duration:.2f}s. The editor will not mark this incomplete file as successful."
                    )
            else:
                video_duration = None
                audio_duration = None
        else:
            video_duration = None
            audio_duration = None
        metadata["rendered_file"] = str(final_path.relative_to(BASE))
        metadata["render_status"] = "complete"
        metadata["render_summary"] = {
            "scenes_rendered": len(rendered_segments),
            "duration_seconds_before_transitions": round(sum(durations), 2),
            "video_stream_seconds": round(video_duration, 3) if video_duration is not None else None,
            "audio_stream_seconds": round(audio_duration, 3) if audio_duration is not None else None,
            "resolution": "720x1280",
            "frame_rate": 30,
            "transitions": "clean scene cuts; smooth transitions will be reintroduced after full-length video validation",
            "captions": "Roman-script transcript captions"
        }
        metadata["next_step"] = "Reel rendered. Preview or download the MP4 below."
        metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        return {"project_id": project_id, "status": "complete", "render_summary": metadata["render_summary"], "video_url": f"/api/projects/{project_id}/rendered"}
    except subprocess.TimeoutExpired:
        metadata["render_status"] = "failed"
        metadata["next_step"] = "Rendering timed out. Reduce the number or length of transcript segments and retry."
        metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        raise HTTPException(status_code=504, detail="Rendering timed out. Your source clips were not changed.")
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)


@app.get("/api/projects/{project_id}/rendered")
def get_rendered_reel(project_id: str):
    _, metadata = load_project(project_id)
    relative = metadata.get("rendered_file")
    if not relative:
        raise HTTPException(status_code=404, detail="No rendered Reel is available for this project yet.")
    target = (BASE / relative).resolve()
    if BASE.resolve() not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail="The rendered Reel file is missing.")
    return FileResponse(target, media_type="video/mp4", filename=target.name)



@app.get("/api/projects")
def list_projects():
    items = []
    for path in sorted(PROJECTS.glob("*.json"), reverse=True):
        try:
            items.append(json.loads(path.read_text(encoding="utf-8")))
        except Exception:
            continue
    return items
