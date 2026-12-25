import base64
import json
import os
import random
import subprocess
import tempfile
import textwrap
import time
import uuid
from pathlib import Path
from typing import Optional

import requests
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

# --- Configuration ---
RUNWARE_URL = "https://api.runware.ai/v1"
RUNWARE_MODEL = os.environ.get("RUNWARE_MODEL", "bfl:flux@3-image-klein")
TTS_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"
TTS_VOICE = os.environ.get("TTS_VOICE", "en-US-Wavenet-D")
TTS_LANGUAGE = "-".join(TTS_VOICE.split("-")[:2]) if "-" in TTS_VOICE else "en-US"


def get_drive_service():
    creds = Credentials(
        token=None,
        refresh_token=os.environ["GDRIVE_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["GDRIVE_CLIENT_ID"],
        client_secret=os.environ["GDRIVE_CLIENT_SECRET"],
        scopes=["https://www.googleapis.com/auth/drive"],
    )
    return build("drive", "v3", credentials=creds)


def request_with_retry(method: str, url: str, max_retries: int = 3, **kwargs):
    for attempt in range(1, max_retries + 1):
        try:
            resp = requests.request(method, url, **kwargs)
            resp.raise_for_status()
            return resp
        except requests.RequestException as exc:
            if attempt == max_retries:
                raise
            wait_sec = attempt * 4
            print(f"Request failed ({exc}); retrying in {wait_sec}s...")
            time.sleep(wait_sec)


def generate_tts(text: str, out_mp3: Path):
    payload = {
        "input": {"text": text},
        "voice": {"languageCode": TTS_LANGUAGE, "name": TTS_VOICE},
        "audioConfig": {"audioEncoding": "MP3", "speakingRate": 0.94},
    }
    resp = request_with_retry(
        "POST",
        TTS_URL,
        params={"key": os.environ["GOOGLE_TTS_API_KEY"]},
        json=payload,
        timeout=60,
    )
    audio_bytes = base64.b64decode(resp.json()["audioContent"])
    out_mp3.write_bytes(audio_bytes)


def generate_image(prompt: str, out_jpg: Path):
    headers = {
        "Authorization": f"Bearer {os.environ['RUNWARE_API_KEY']}",
        "Content-Type": "application/json",
    }
    payload = [
        {
            "taskType": "imageInference",
            "taskUUID": str(uuid.uuid4()),
            "model": RUNWARE_MODEL,
            "positivePrompt": prompt,
            "width": 1280,
            "height": 768,  # Multiple of 64; scaled/cropped cleanly to 1280x720 in FFmpeg
            "outputFormat": "JPG",
            "deliveryMethod": "sync",
        }
    ]
    resp = request_with_retry(
        "POST",
        RUNWARE_URL,
        headers=headers,
        json=payload,
        timeout=120,
    )
    data = resp.json().get("data", [])
    if not data or "imageURL" not in data[0]:
        raise RuntimeError(f"Unexpected Runware response: {resp.text}")
    img_resp = request_with_retry("GET", data[0]["imageURL"], timeout=60)
    out_jpg.write_bytes(img_resp.content)


def get_audio_duration(audio_path: Path) -> float:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(audio_path),
    ]
    return float(subprocess.check_output(cmd).decode().strip())


def format_srt_time(seconds: float) -> str:
    total_ms = max(0, int(round(seconds * 1000)))
    hrs, rem = divmod(total_ms, 3_600_000)
    mins, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def build_scene_srt(narration: str, duration: float, srt_path: Path):
    """Split narration into balanced caption chunks timed across the audio duration."""
    words = narration.split()
    if not words:
        srt_path.write_text("", encoding="utf-8")
        return

    chunks = []
    current = []
    for w in words:
        current.append(w)
        if len(" ".join(current)) >= 68 or (w.endswith((".", "?", "!", ";")) and len(current) >= 6):
            chunks.append(" ".join(current))
            current = []
    if current:
        chunks.append(" ".join(current))

    total_chars = sum(len(c) for c in chunks)
    cursor = 0.0
    entries = []
    for idx, chunk in enumerate(chunks, start=1):
        share = (len(chunk) / total_chars) * duration if total_chars else duration
        start = cursor
        end = min(duration, cursor + share)
        cursor = end
        wrapped = "\n".join(textwrap.wrap(chunk, width=42))
        entries.append(
            f"{idx}\n{format_srt_time(start)} --> {format_srt_time(end)}\n{wrapped}\n"
        )
    srt_path.write_text("\n".join(entries), encoding="utf-8")


def download_drive_file(service, file_id: str, dest_path: Path):
    with open(dest_path, "wb") as f:
        downloader = MediaIoBaseDownload(f, service.files().get_media(fileId=file_id))
        done = False
        while not done:
            _, done = downloader.next_chunk()


def fetch_optional_music(service, tmp_dir: Path) -> Optional[Path]:
    folder_id = os.environ.get("GDRIVE_MUSIC_FOLDER_ID", "").strip()
    if not folder_id:
        return None
    query = (
        f"'{folder_id}' in parents and trashed = false "
        "and (name contains '.mp3' or name contains '.wav' or name contains '.m4a')"
    )
    results = service.files().list(q=query, pageSize=25, fields="files(id, name)").execute()
    tracks = results.get("files", [])
    if not tracks:
        return None
    chosen = random.choice(tracks)
    out_path = tmp_dir / f"bgm_{chosen['name']}"
    download_drive_file(service, chosen["id"], out_path)
    print(f"Loaded background music track: {chosen['name']}")
    return out_path


def render_scene(
    img_path: Path,
    audio_path: Path,
    narration: str,
    verse_label: str,
    out_mp4: Path,
    scene_index: int,
):
    audio_dur = get_audio_duration(audio_path)
    duration = audio_dur + 0.65  # Gentle breathing pause after each verse beat
    frames = max(1, int(round(duration * 25)))

    srt_path = out_mp4.with_suffix(".srt")
    build_scene_srt(narration, audio_dur, srt_path)

    safe_label = verse_label.replace(":", r"\:").replace("'", "")
    # Alternate subtle zoom-in and zoom-out so consecutive cuts feel organic
    if scene_index % 2 == 1:
        zoom_expr = "min(zoom+0.0005,1.12)"
    else:
        zoom_expr = "if(eq(on,1),1.12,max(zoom-0.0005,1.0))"

    srt_escaped = str(srt_path).replace("\\", "/").replace(":", r"\:")
    subtitle_style = (
        "FontName=DejaVu Sans,FontSize=18,PrimaryColour=&H00FFFFFF,"
        "OutlineColour=&H00000000,BackColour=&H64000000,BorderStyle=3,"
        "Outline=1,Shadow=0,MarginV=26,Alignment=2"
    )

    vf = (
        f"scale=1920:1080:force_original_aspect_ratio=increase,"
        f"crop=1920:1080,"
        f"zoompan=z='{zoom_expr}':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1280x720:fps=25,"
        f"subtitles='{srt_escaped}':force_style='{subtitle_style}',"
        f"drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf:"
        f"text='{safe_label}':fontcolor=white@0.88:fontsize=24:x=34:y=28:"
        f"box=1:boxcolor=black@0.48:boxborderw=10"
    )

    cmd = [
        "ffmpeg", "-y",
        "-loop", "1", "-i", str(img_path),
        "-i", str(audio_path),
        "-vf", vf,
        "-af", f"apad=whole_dur={duration:.2f}",
        "-t", f"{duration:.2f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True)


def mix_background_music(video_in: Path, music_path: Path, video_out: Path):
    total_dur = get_audio_duration(video_in)
    fade_out_start = max(0.0, total_dur - 3.0)
    filter_complex = (
        f"[1:a]atrim=0:{total_dur:.2f},asetpts=PTS-STARTPTS,"
        f"afade=t=in:st=0:d=2.0,afade=t=out:st={fade_out_start:.2f}:d=3.0,"
        f"volume=0.12[bgm];"
        f"[0:a][bgm]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]"
    )
    cmd = [
        "ffmpeg", "-y",
        "-i", str(video_in),
        "-stream_loop", "-1", "-i", str(music_path),
        "-filter_complex", filter_complex,
        "-map", "0:v", "-map", "[aout]",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart",
        str(video_out),
    ]
    subprocess.run(cmd, check=True)


def process_chapter(service, file_meta: dict):
    queue_id = file_meta["id"]
    filename = file_meta["name"]
    stem = Path(filename).stem
    print(f"=== Processing {filename} ===")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        json_path = tmp_dir / filename
        download_drive_file(service, queue_id, json_path)

        data = json.loads(json_path.read_text(encoding="utf-8"))
        style_prefix = data.get("style_prefix", "")
        scene_clips = []

        for idx, scene in enumerate(data["scenes"], start=1):
            print(f"  Scene {idx}/{len(data['scenes'])}: {scene.get('verse_ref', '')}")
            img_file = tmp_dir / f"scene_{idx:03d}.jpg"
            aud_file = tmp_dir / f"scene_{idx:03d}.mp3"
            clip_file = tmp_dir / f"scene_{idx:03d}.mp4"

            full_prompt = f"{style_prefix} {scene['image_prompt']}".strip()
            generate_image(full_prompt, img_file)
            generate_tts(scene["narration"], aud_file)
            render_scene(
                img_file,
                aud_file,
                scene["narration"],
                scene.get("verse_ref", ""),
                clip_file,
                idx,
            )
            scene_clips.append(clip_file)

        concat_list = tmp_dir / "concat.txt"
        concat_list.write_text(
            "\n".join(f"file '{c.resolve()}'" for c in scene_clips),
            encoding="utf-8",
        )
        raw_mp4 = tmp_dir / f"{stem}_raw.mp4"
        final_mp4 = tmp_dir / f"{stem}.mp4"

        subprocess.run(
            [
                "ffmpeg", "-y",
                "-f", "concat", "-safe", "0", "-i", str(concat_list),
                "-c", "copy", "-movflags", "+faststart",
                str(raw_mp4),
            ],
            check=True,
        )

        music_path = fetch_optional_music(service, tmp_dir)
        if music_path:
            mix_background_music(raw_mp4, music_path, final_mp4)
        else:
            raw_mp4.rename(final_mp4)

        media = MediaFileUpload(str(final_mp4), mimetype="video/mp4", resumable=True)
        service.files().create(
            body={
                "name": final_mp4.name,
                "parents": [os.environ["GDRIVE_OUTPUT_FOLDER_ID"]],
            },
            media_body=media,
            fields="id",
        ).execute()

        service.files().update(
            fileId=queue_id,
            body={"name": f"{stem}.done.json"},
        ).execute()
        print(f"=== Uploaded {final_mp4.name} successfully ===")


def main():
    service = get_drive_service()
    max_chapters = int(os.environ.get("MAX_CHAPTERS", "1"))
    query = (
        f"'{os.environ['GDRIVE_QUEUE_FOLDER_ID']}' in parents "
        "and trashed = false "
        "and name contains '.json' "
        "and not name contains '.done.json'"
    )
    results = service.files().list(
        q=query,
        orderBy="name asc",
        pageSize=max_chapters,
        fields="files(id, name)",
    ).execute()

    files = results.get("files", [])
    if not files:
        print("No queued chapter JSON files found in Drive queue folder.")
        return

    for file_meta in files:
        process_chapter(service, file_meta)


if __name__ == "__main__":
    main()
