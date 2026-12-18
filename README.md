# Eraser Marks AI Video Editor — local workspace

A local-first Windows starter for building educational 9:16 Reels from presenter footage, animation clips and one reference edit. Uploaded media and project metadata stay in this folder on your computer.

## Run

1. Install Python 3.11+ and FFmpeg (FFmpeg and FFprobe must be available on PATH).
2. Double-click `run.bat`.
3. Open `http://127.0.0.1:8000`.

The app creates `.venv` and installs the small web-app dependencies on first run.

## Current capabilities

- Create projects with multiple presenter clips, multiple animation clips and one reference video.
- Keep project metadata and uploaded files locally in `projects/` and `uploads/`.
- Inspect all media with FFprobe (duration, resolution, FPS, codecs and audio presence).
- Analyse the reference video's measurable visual cut pattern with FFmpeg scene-change detection (cut timestamps, average/median shot duration, aspect/orientation).
- Optional local speech transcription of presenter clips with Faster-Whisper (CPU / int8).

## Optional speech transcription

Speech transcription is optional because the model package and model weights are comparatively large, and CPU transcription can be slow on an 8 GB laptop.

In the app folder, open Command Prompt and run:

```bat
.venv\Scripts\python.exe -m pip install -r requirements-ai.txt
```

Then click **Analyse reference + transcribe speech** again. The first transcription run downloads the `medium` multilingual Whisper model (quality-first default). On an 8 GB RAM laptop this can be slow and may use substantial memory. If the app becomes unstable or runs out of memory, start it with `set ERASER_WHISPER_MODEL=small` in the same Command Prompt before running `run.bat`. Internet is needed for that first model download; subsequent transcription runs can use the downloaded model offline. Speech recognition can make mistakes, especially with Tamil-English code-switching (Tanglish), so review the transcript.

## Important limitations

This milestone measures visual cut timing and can optionally transcribe speech. It does **not** yet understand the semantic meaning of the visuals, identify exact zoom/caption/transition styles, match animation clips to spoken concepts, generate a complete edit decision list, or render a finished Reel. Those are upcoming milestones. Do not treat scene-cut detection as full AI understanding of the reference.

## Updating without losing projects

When replacing the app with a newer ZIP, preserve the existing `uploads/` and `projects/` folders. Back them up before updating. Do not share this local folder publicly; it contains your source footage.
