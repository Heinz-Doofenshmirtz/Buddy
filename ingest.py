#!/usr/bin/env python3
"""Ingest: turn a link into a searchable note in <notes folder>/saved.

    uv run python ingest.py https://example.com/some-article

Each kind of link has its own extractor, and every extractor returns the same
thing: a title and plain text. That one shape is what makes a new source cheap
to add: write one function and list it in `extract`.

    article    the readable text of a web page
    youtube    the video's captions, or its speech transcribed here if it has none
    instagram  a reel's caption plus its speech, transcribed here
    tiktok     the same as a reel
    x          the text of a post
    pdf        the text of the document

Transcription runs on this machine (yt-dlp downloads the audio, Whisper turns
it into text), so nothing is sent anywhere and it costs nothing per video.
"""
import datetime as dt
import html
import io
import json
import pathlib
import re
import sys
import tempfile
import urllib.parse
import urllib.request

import record
import settings

MAX_CHARS = 60_000             # keep one saved note to a readable size
MAX_BYTES = 30 * 1024 * 1024   # never download more than this from a link
MAX_MEDIA_BYTES = 400 * 1024 * 1024   # largest audio or video file to fetch for transcription
MAX_SECONDS = 3 * 60 * 60             # longest video to transcribe
MAX_IMAGES = 20                       # most images to read from one post
JUNK = re.compile(r"enable javascript|javascript (is )?required|something went wrong|access denied|"
                  r"are you a (human|robot)|verify you are human|page not found|sign in to continue|log in to continue", re.I)
AGENT = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"}


def get(url, timeout=30):
    with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=timeout) as r:
        body = r.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError("that link is larger than 30 MB; not saved")
        return body, r.headers.get("Content-Type", "")


def get_json(url):
    return json.loads(get(url)[0])


def kind_of(url):
    host = urllib.parse.urlparse(url).netloc.lower().removeprefix("www.")
    if host in ("youtube.com", "m.youtube.com", "youtu.be"):
        return "youtube"
    if host in ("x.com", "twitter.com", "mobile.twitter.com"):
        return "x"
    if host.endswith("instagram.com"):
        return "instagram"
    if host.endswith("tiktok.com"):
        return "tiktok"
    if urllib.parse.urlparse(url).path.lower().endswith(".pdf"):
        return "pdf"
    return "article"


# ---------- speech to text ----------

def decode_audio(path):
    """Any audio or video file -> the mono 16 kHz samples Whisper expects, using ffmpeg."""
    import shutil
    import subprocess
    import numpy
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ValueError("ffmpeg is needed to transcribe speech (macOS: brew install ffmpeg)")
    out = subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", "-i", str(path),
                          "-f", "f32le", "-ac", "1", "-ar", "16000", "-"], capture_output=True)
    if out.returncode != 0 or not out.stdout:
        raise ValueError("could not read the audio")
    return numpy.frombuffer(out.stdout, dtype=numpy.float32)


def speech(path, config):
    """The words spoken in an audio or video file, as text ('' if there are none)."""
    from faster_whisper import WhisperModel
    model = WhisperModel(config["whisper_model"], device="auto", compute_type="int8")
    segments, _ = model.transcribe(decode_audio(path), vad_filter=True)   # vad_filter skips music and silence
    return " ".join(segment.text.strip() for segment in segments).strip()


def transcribe(url):
    """Download a video's audio and turn its speech into text. Returns (info, text),
    where info is what the site says about the video (title, uploader, caption)."""
    import yt_dlp
    config = settings.load()
    with tempfile.TemporaryDirectory() as tmp:
        options = {
            "format": "bestaudio/best", "outtmpl": f"{tmp}/media.%(ext)s", "noplaylist": True,
            "quiet": True, "no_warnings": True, "max_filesize": MAX_MEDIA_BYTES,
            "match_filter": yt_dlp.utils.match_filter_func(f"duration <=? {MAX_SECONDS}"),
        }
        if config.get("cookies_from_browser"):
            options["cookiesfrombrowser"] = (config["cookies_from_browser"],)
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(url, download=True) or {}
        except yt_dlp.utils.DownloadError as e:
            reason = str(e).replace("ERROR: ", "")[:160]
            raise ValueError(f"could not download the video ({reason})") from None
        files = [p for p in pathlib.Path(tmp).iterdir() if p.is_file()]
        if not files:
            raise ValueError("the video was not downloaded (too long, too large, or it needs a login)")
        text = speech(files[0], config)
    return info, text


# ---------- extractors: each returns (title, text) ----------

def from_article(url):
    import trafilatura
    raw, content_type = get(url)
    if "pdf" in content_type:
        return from_pdf(url, raw)
    page = raw.decode("utf-8", errors="replace")
    text = trafilatura.extract(page, url=url, include_comments=False) or ""
    meta = trafilatura.extract_metadata(page)
    title = (meta.title if meta and meta.title else "") or url
    if not text.strip():
        raise ValueError("no readable text found on that page")
    return title, text


def from_youtube(url):
    from youtube_transcript_api import YouTubeTranscriptApi
    parsed = urllib.parse.urlparse(url)
    video = parsed.path.strip("/").split("/")[-1] if "youtu.be" in parsed.netloc or "/shorts/" in parsed.path \
        else urllib.parse.parse_qs(parsed.query).get("v", [""])[0]
    if not video:
        raise ValueError("could not find the video id in that link")
    try:   # captions first: instant, and usually better than transcribing
        info = get_json("https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(url, safe=""))
        transcript = YouTubeTranscriptApi().fetch(video)
        text = " ".join(snippet.text.replace("\n", " ") for snippet in transcript)
        return f"{info.get('title', video)} ({info.get('author_name', 'YouTube')})", text
    except Exception:   # no captions, or captions blocked: listen to it instead
        info, text = transcribe(url)
        if not text:
            raise ValueError("that video has no captions and no speech I could transcribe")
        return f"{info.get('title', video)} ({info.get('uploader') or info.get('channel') or 'YouTube'})", text


def from_x(url):
    info = get_json("https://publish.twitter.com/oembed?omit_script=1&dnt=1&url=" + urllib.parse.quote(url, safe=""))
    body = re.sub(r"<br\s*/?>", "\n", info["html"])
    text = html.unescape(re.sub(r"<[^>]+>", "", body)).strip()
    return f"Post by {info.get('author_name', 'unknown')}", text


def from_pdf(url, raw=None):
    import pypdf
    raw = raw or get(url, timeout=60)[0]
    reader = pypdf.PdfReader(io.BytesIO(raw))
    text = "\n\n".join((page.extract_text() or "") for page in reader.pages)
    first_line = next((l.strip() for l in text.splitlines() if len(l.strip()) > 8), "")
    title = (reader.metadata.title if reader.metadata and reader.metadata.title else "") or first_line[:90] or url.rsplit("/", 1)[-1]
    if not text.strip():
        raise ValueError("that PDF has no extractable text (it may be scanned images)")
    return title, text


def read_images(info):
    """The text printed inside a post's images, read on this machine with tesseract."""
    import shutil
    import subprocess
    tesseract = shutil.which("tesseract")
    if not tesseract:
        return None
    pages = []
    for entry in (info.get("entries") or [info])[:MAX_IMAGES]:
        link = entry.get("thumbnail") or next((t.get("url") for t in reversed(entry.get("thumbnails") or [])), None)
        if not link:
            continue
        try:
            with tempfile.NamedTemporaryFile(suffix=".jpg") as image:
                image.write(get(link)[0])
                image.flush()
                out = subprocess.run([tesseract, image.name, "-"], capture_output=True, text=True, timeout=60)
        except Exception:
            continue
        words = " ".join(out.stdout.split())
        if len(words) > 20:
            pages.append(words)
    return pages


def describe(url):
    """What the site says about a post (uploader, caption, images) without downloading it."""
    import yt_dlp
    options = {"quiet": True, "no_warnings": True, "ignore_no_formats_error": True}
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            return ydl.extract_info(url, download=False) or {}
    except yt_dlp.utils.DownloadError as e:
        raise ValueError(f"could not read that post ({str(e).replace('ERROR: ', '')[:160]})") from None


def from_instagram(url):
    try:
        info, speech = transcribe(url)
    except ValueError as e:
        if "No video formats" not in str(e):
            raise
        # a photo post or carousel: there is nothing to listen to, so keep the caption
        info = describe(url)
        caption = (info.get("description") or "").strip()
        who = info.get("uploader") or info.get("channel") or "unknown"
        pages = read_images(info)
        if pages is None:
            text = f"Caption: {caption}\n\n(This is an image post. Install tesseract to have the text inside the images read.)"
        elif not pages:
            text = f"Caption: {caption}\n\n(This is an image post. No text was found inside the images.)"
        else:
            slides = "\n\n".join(f"Image {n}: {words}" for n, words in enumerate(pages, 1))
            text = f"Caption: {caption}\n\nText read from the images (by machine, so expect small errors):\n\n{slides}"
        return f"Post by {who}: {' '.join(caption.split()[:10])}", text
    caption = (info.get("description") or "").strip()
    who = info.get("uploader") or info.get("channel") or info.get("uploader_id") or "unknown"
    if not caption and not speech:
        raise ValueError("that reel has no caption and no speech I could transcribe")
    first_words = " ".join((caption or speech).split()[:10])
    text = f"Caption: {caption or '(none)'}\n\nSpoken in the video: {speech or '(no speech detected; it may be music only)'}"
    return f"Reel by {who}: {first_words}", text


extract = {"article": from_article, "youtube": from_youtube, "x": from_x, "pdf": from_pdf, "instagram": from_instagram,
           "tiktok": from_instagram}   # same route: caption plus transcribed speech


# ---------- save ----------

def same_link(url):
    """A link without tracking parameters or a trailing slash, for spotting repeats."""
    parts = urllib.parse.urlparse(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query) if not k.startswith("utm_") and k not in ("igsh", "si")]
    return f"{parts.netloc.lower().removeprefix('www.')}{parts.path.rstrip('/')}?{urllib.parse.urlencode(query)}"


def already_saved(url, folder):
    for path in sorted(folder.glob("*.md")):
        head = path.read_text(errors="replace")[:600]
        source = re.search(r"^Source: (\S+)", head, re.M)
        if source and same_link(source.group(1)) == same_link(url):
            title = re.search(r"^# (.+)$", head, re.M)
            return {"title": title.group(1) if title else path.stem, "type": kind_of(url), "chars": 0,
                    "path": str(path), "already": True}
    return None


def slug(title):
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:50] or "link"


def junk(kind, title, text):
    """Why a fetched page is not worth keeping, or None. Catches error and login pages saved as if they were content."""
    if kind != "article":
        return None
    if len(text) < 200:
        return "the page has almost no text (it may need a login or JavaScript)"
    if JUNK.search(title) or (len(text) < 1500 and JUNK.search(text)):
        return "the site returned an error or sign-in page, not the content"
    return None


def save(url, sent=None):
    """Save a link as a note. `sent` (YYYY-MM-DD) records when the link was first sent, if that is not today."""
    kind = kind_of(url)
    folder = settings.load()["record"] / "saved"
    folder.mkdir(parents=True, exist_ok=True)
    existing = already_saved(url, folder)
    if existing:
        return existing
    title, text = extract[kind](url)
    title, text = " ".join(title.split()), text.strip()[:MAX_CHARS]
    reason = junk(kind, title, text)
    if reason:
        raise ValueError(reason)
    now = dt.datetime.now()
    sent = sent or f"{now:%Y-%m-%d}"
    path, n = folder / f"{now:%Y-%m-%d}-{slug(title)}.md", 2
    while path.exists():   # two saves with one title on one day: keep both
        path, n = folder / f"{now:%Y-%m-%d}-{slug(title)}-{n}.md", n + 1
    entry = record.next_id(now)
    path.write_text(
        f"# {title}\nDate: {now:%Y-%m-%d %H:%M}\nFolder: saved\nSent: {sent}\nSource: {url}\nType: {kind}\n\n"
        f"## What this is\n- I sent this link to my buddy to keep. [{entry}]\n\n"
        f"## Content\nCopied from the source; written by its author, not by me.\n\n{text}\n"
    )
    record.log(entry, "file", f"saved/{path.name}", f"Saved {kind}: {title}", url, now)
    return {"title": title, "type": kind, "chars": len(text), "path": str(path)}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print(json.dumps(save(sys.argv[1]), indent=2))
