# Bible Chapter AI Video Pipeline (Mobile-First + GitHub Actions)

Automated cloud video renderer that converts chapter JSON storyboards generated in the Gemini mobile app into 720p/1080p narrated Ken Burns MP4 videos with burned-in subtitles, verse badges, and optional Lyria 3 background music—uploaded straight to your 5 TB Google Drive.

## Folder Structure
- `render_chapter.py` — Downloads queued JSON from Drive, generates Runware stills + Google Cloud TTS voiceover, burns subtitles & verse badges via FFmpeg, mixes optional background music, and uploads MP4 back to Drive.
- `.github/workflows/render.yml` — GitHub Actions workflow you trigger from the GitHub mobile app (or daily cron).
- `requirements.txt` — Python dependencies.
- `sample_queue/ruth_01.json` — Ready-to-run pilot chapter (Ruth 1, World English Bible public-domain text).
- `storyboard_prompt.txt` — Reusable prompt for generating new chapter JSONs in the Gemini app.

## Required Google Drive Folders
Create a folder named `BibleVideos` in Google Drive with 3 subfolders:
1. `queue` — Drop `.json` chapter storyboards here (start by uploading `sample_queue/ruth_01.json`).
2. `rendered` — Finished `.mp4` videos appear here automatically.
3. `music` *(optional)* — Drop royalty-free/Lyria 3 `.mp3` tracks here to mix softly behind narration.

Copy the folder ID from the end of each folder's URL (`https://drive.google.com/drive/folders/<FOLDER_ID>`).

## Required GitHub Repository Secrets
Go to **Repo → Settings → Secrets and variables → Actions → New repository secret** and add:
1. `RUNWARE_API_KEY` — From Runware dashboard.
2. `GOOGLE_TTS_API_KEY` — Google Cloud API key restricted to Cloud Text-to-Speech API.
3. `GDRIVE_CLIENT_ID` — Google Cloud OAuth 2.0 Client ID (Web application).
4. `GDRIVE_CLIENT_SECRET` — Google Cloud OAuth 2.0 Client Secret.
5. `GDRIVE_REFRESH_TOKEN` — Generated via `https://developers.google.com/oauthplayground` using scope `https://www.googleapis.com/auth/drive`.
6. `GDRIVE_QUEUE_FOLDER_ID` — Folder ID of `BibleVideos/queue`.
7. `GDRIVE_OUTPUT_FOLDER_ID` — Folder ID of `BibleVideos/rendered`.
8. `GDRIVE_MUSIC_FOLDER_ID` *(optional)* — Folder ID of `BibleVideos/music`.

## Mobile Upload Tip for `.github/workflows/render.yml`
Android and iOS file pickers often hide folders starting with a dot (`.github`).
Upload `README.md`, `requirements.txt`, and `render_chapter.py` normally, then tap **Add file → Create new file** in GitHub mobile browser, type `.github/workflows/render.yml` as the filename (GitHub creates the nested folders automatically), and paste the contents of `render.yml`.