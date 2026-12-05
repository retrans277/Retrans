import os
import re
import uuid
import glob
import urllib.request
from fastapi import FastAPI, HTTPException, Query, BackgroundTasks
from fastapi.responses import FileResponse
import yt_dlp

app = FastAPI(title="ReTrans YouTube Helper")


@app.get("/")
def health():
    return {"status": "ok", "service": "retrans-yt-server"}


def _pick_subtitle_url(info: dict):
    subs = info.get("subtitles") or {}
    auto_subs = info.get("automatic_captions") or {}

    def find_vtt(track_dict):
        for lang_pref in ["en", "en-US", "en-GB"]:
            if lang_pref in track_dict:
                for item in track_dict[lang_pref]:
                    if item.get("ext") == "vtt" and item.get("url"):
                        return item["url"], lang_pref
        for lang, items in track_dict.items():
            for item in items:
                if item.get("ext") == "vtt" and item.get("url"):
                    return item["url"], lang
        return None, None

    url, lang = find_vtt(subs)
    if url:
        return url, lang
    url, lang = find_vtt(auto_subs)
    if url:
        return url, f"{lang} (auto)"
    return None, None


@app.get("/info")
def get_info(url: str = Query(...)):
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "writesubtitles": True,
        "writeautomaticsub": True,
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

    sub_url, sub_lang = _pick_subtitle_url(info)
    if not sub_url:
        raise HTTPException(status_code=404, detail="No subtitles found on this video")

    try:
        req = urllib.request.Request(sub_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            vtt_text = resp.read().decode("utf-8", errors="replace")
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Failed to fetch subtitle: {e}")

    heights = set()
    for f in info.get("formats") or []:
        h = f.get("height")
        vcodec = f.get("vcodec") or "none"
        if h and vcodec != "none":
            heights.add(int(h))

    qualities = sorted(heights, reverse=True)
    if not qualities:
        qualities = [720, 360]

    return {
        "id": info.get("id", ""),
        "title": info.get("title", "youtube_video"),
        "subtitle_lang": sub_lang,
        "subtitle_vtt": vtt_text,
        "qualities": qualities,
    }


def _cleanup_files(pattern: str):
    for p in glob.glob(pattern):
        try:
            os.remove(p)
        except OSError:
            pass


@app.get("/download")
def download_video(
    background_tasks: BackgroundTasks,
    url: str = Query(...),
    height: int = Query(1080),
):
    job_id = uuid.uuid4().hex[:10]
    out_template = f"/tmp/retrans_{job_id}.%(ext)s"
    final_mp4 = f"/tmp/retrans_{job_id}.mp4"

    fmt_selector = (
        f"bestvideo[height<={height}][ext=mp4]+bestaudio[ext=m4a]/"
        f"bestvideo[height<={height}]+bestaudio/"
        f"best[height<={height}]/best"
    )

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "format": fmt_selector,
        "merge_output_format": "mp4",
        "outtmpl": out_template,
        "concurrent_fragment_downloads": 2,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([url])
    except Exception as e:
        _cleanup_files(f"/tmp/retrans_{job_id}*")
        raise HTTPException(status_code=500, detail=str(e))

    target_file = final_mp4
    if not os.path.exists(target_file):
        matches = glob.glob(f"/tmp/retrans_{job_id}.*")
        if not matches:
            raise HTTPException(status_code=500, detail="Output video file not produced")
        target_file = matches[0]

    background_tasks.add_task(_cleanup_files, f"/tmp/retrans_{job_id}*")
    return FileResponse(target_file, media_type="video/mp4", filename="video.mp4")
