"""Daily AI drama -> narrated vertical video (Reel) posted to a Facebook Page. Free tools only.

Pipeline: Gemini writes a spoken-style story -> Gemini TTS (fallback: Edge TTS) narrates it
-> Pollinations draws 6 scenes -> ffmpeg builds a 9:16 video with captions -> Facebook Reel.
"""
import asyncio, base64, json, os, random, re, subprocess, sys, time, urllib.parse, wave
from pathlib import Path
import requests


def env(name, default=""):
    return os.getenv(name) or default  # treats empty strings (unset GitHub vars) as unset


GEMINI_KEY = os.environ["GEMINI_API_KEY"]
PAGE_ID = os.environ["FB_PAGE_ID"]
PAGE_TOKEN = os.environ["FB_PAGE_TOKEN"]
GRAPH = env("GRAPH_VERSION", "v27.0")
# Google renames models often, so the bot tries each one in order until one works.
# Set GEMINI_MODEL / TTS_MODEL as repo variables to force a specific model first.
TEXT_MODELS = [m for m in [env("GEMINI_MODEL"), "gemini-3.6-flash", "gemini-3.5-flash-lite",
                           "gemini-3.1-flash-lite", "gemini-3.8-flash", "gemini-2.5-flash"] if m]
TTS_MODELS = [m for m in [env("TTS_MODEL"), "gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts",
                          "gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts"] if m]
TTS_VOICE = env("TTS_VOICE", "Aoede")  # try: Kore, Leda, Puck, Charon, Fenrir, Zephyr
LANGUAGE = env("STORY_LANGUAGE", "English")  # or "Taglish"
EDGE_VOICE = env("EDGE_VOICE", "fil-PH-BlessicaNeural" if "tag" in LANGUAGE.lower()
                 else "en-US-AvaMultilingualNeural")

HISTORY = Path("history.json")
OUT = Path("out")
OUT.mkdir(exist_ok=True)
W, H, FPS = 1080, 1920, 30
STYLE = "semi-realistic digital painting, moody cinematic lighting, vertical composition, no text, no watermark"
GENRES = [
    "family secret", "workplace betrayal", "wedding disaster", "neighbor feud",
    "inheritance fight", "forbidden romance", "revenge with a twist",
    "mother-in-law vs daughter-in-law", "best friend betrayal", "reunion after 20 years",
]


def gemini_call(models, payload, timeout):
    last = None
    for m in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={GEMINI_KEY}"
        try:
            r = requests.post(url, json=payload, timeout=timeout)
        except requests.RequestException as e:
            print(f"{m}: network error {e}"); last = e; continue
        if r.ok:
            print(f"Using Gemini model: {m}")
            return r.json()
        print(f"{m}: HTTP {r.status_code} {r.text[:200]}")
        last = RuntimeError(f"{m}: HTTP {r.status_code}")
    raise last or RuntimeError("No Gemini model worked")


def load_history():
    return json.loads(HISTORY.read_text()) if HISTORY.exists() else []


# ---------- 1. Story ----------
def generate_story(past_titles):
    genre = random.choice(GENRES)
    prompt = f"""You write viral short dramas that are narrated aloud as 45-60 second vertical videos.
Genre: {genre}. Language: {LANGUAGE}.
Write a COMPLETELY ORIGINAL fictional story using invented first names only (no real people, brands or places).
NARRATION RULES (a voice will speak it, so write for the ear):
- 130-160 words. Open with a shocking one-sentence hook.
- Sound like a real person telling a friend a juicy secret: contractions, short sentences mixed with a few longer ones,
  and an occasional natural phrase such as "honestly", "so", "and then".
- Use commas and "..." for natural pauses. No emojis, hashtags, parentheses, stage directions or digits (write numbers as words).
- Build tension, drop a twist, end on a cliffhanger or a question that makes viewers comment.
- No hate, graphic violence or adult content.
Do NOT reuse these earlier ideas: {past_titles[-30:]}
Return ONLY JSON with keys:
"title" (max 8 words), "narration", "teaser" (one punchy line for the post), "question" (one comment-bait question),
"hashtags" (list of 4), "scenes" (list of exactly 6 one-sentence cinematic image descriptions that follow the story
in order, describing the same characters consistently, with no text in the image)."""
    resp = gemini_call(TEXT_MODELS, {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 1.1, "responseMimeType": "application/json"},
    }, 90)
    data = json.loads(resp["candidates"][0]["content"]["parts"][0]["text"])
    data["narration"] = re.sub(r"\s+", " ", data["narration"]).strip()
    return data


# ---------- 2. Human-sounding voice ----------
def tts_gemini(text):
    directive = ("Read this like a real person telling a juicy secret to a close friend: warm, conversational, "
                 "natural pace, small human pauses, genuine emotional shifts. Never robotic, never like a news "
                 "announcer or audiobook narrator:\n\n" + text)
    resp = gemini_call(TTS_MODELS, {
        "contents": [{"parts": [{"text": directive}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": TTS_VOICE}}},
        },
    }, 240)
    part = resp["candidates"][0]["content"]["parts"][0]["inlineData"]
    pcm = base64.b64decode(part["data"])
    m = re.search(r"rate=(\d+)", part.get("mimeType", ""))
    rate = int(m.group(1)) if m else 24000
    path = OUT / "voice.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(pcm)
    return path


def tts_edge(text):
    import edge_tts
    path = OUT / "voice.mp3"
    asyncio.run(edge_tts.Communicate(text, EDGE_VOICE, rate="-4%").save(str(path)))
    return path


def make_voice(text):
    try:
        return tts_gemini(text)
    except Exception as e:
        print("Gemini TTS failed, trying Edge TTS:", e)
        return tts_edge(text)


def audio_duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


# ---------- 3. Captions ----------
def srt_time(t):
    h, m, s = int(t // 3600), int(t % 3600 // 60), t % 60
    return f"{h:02}:{m:02}:{int(s):02},{int((s - int(s)) * 1000):03}"


def build_srt(text, total):
    words = text.split()
    chunks = [words[i:i + 4] for i in range(0, len(words), 4)]

    def weight(c):  # longer words and punctuation pauses take more time
        return sum(len(w) + (6 if re.search(r"[.!?]$", w) else 3 if re.search(r"[,;:]$", w) else 0) for w in c)

    speech_end = max(total - 0.4, 1)
    total_w = sum(weight(c) for c in chunks)
    t, lines = 0.0, []
    for i, c in enumerate(chunks, 1):
        d = speech_end * weight(c) / total_w
        lines.append(f"{i}\n{srt_time(t)} --> {srt_time(t + d)}\n{' '.join(c)}\n")
        t += d
    (OUT / "subs.srt").write_text("\n".join(lines), encoding="utf-8")


# ---------- 4. Images & video ----------
def run(cmd, cwd=None):
    subprocess.run(cmd, check=True, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def make_card(idx):
    path = OUT / f"scene{idx}.png"
    color = random.choice(["0x1b1b2f", "0x2d142c", "0x16213e", "0x2b2d42"])
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c={color}:s={W}x{H}", "-frames:v", "1", str(path)])
    return path


def fetch_image(prompt, idx):
    path = OUT / f"scene{idx}.jpg"
    url = ("https://image.pollinations.ai/prompt/" + urllib.parse.quote(f"{prompt}, {STYLE}")
           + f"?width=720&height=1280&nologo=true&seed={random.randint(1, 10**6)}")
    for _ in range(3):
        try:
            r = requests.get(url, timeout=120)
            if r.ok and r.headers.get("content-type", "").startswith("image"):
                path.write_bytes(r.content)
                return path
        except requests.RequestException:
            pass
        time.sleep(8)
    print(f"Image {idx} failed, using colour card")
    return make_card(idx)


def make_clip(img, dur, idx):
    frames = max(int(dur * FPS), 1)
    zoom = f"1+0.12*on/{frames}" if idx % 2 == 0 else f"1.12-0.12*on/{frames}"
    vf = (f"scale=1296:2304:force_original_aspect_ratio=increase,crop=1296:2304,"
          f"zoompan=z='{zoom}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS},format=yuv420p")
    name = f"clip{idx}.mp4"
    run(["ffmpeg", "-y", "-i", str(Path(img).resolve()), "-vf", vf, "-c:v", "libx264",
         "-preset", "veryfast", name], cwd=OUT)
    return name


def assemble(clips, audio_name):
    (OUT / "list.txt").write_text("".join(f"file '{c}'\n" for c in clips))
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "list.txt", "-c", "copy", "video_raw.mp4"], cwd=OUT)

    music_files = list(Path("music").glob("*.mp3"))  # optional royalty-free background music
    music = random.choice(music_files).resolve() if music_files else None
    inputs = ["-i", "video_raw.mp4", "-i", audio_name]
    fc = ["[0:v]subtitles=subs.srt:force_style='FontName=DejaVu Sans,Bold=1,FontSize=12,Outline=3,Shadow=0,"
          "Alignment=2,MarginV=45'[v]"]
    if music:
        inputs += ["-stream_loop", "-1", "-i", str(music)]
        fc.append("[2:a]volume=0.07[m]")
        fc.append("[1:a][m]amix=inputs=2:duration=first:dropout_transition=0,loudnorm=I=-16:TP=-1.5:LRA=11[a]")
    else:
        fc.append("[1:a]loudnorm=I=-16:TP=-1.5:LRA=11[a]")
    run(["ffmpeg", "-y", *inputs, "-filter_complex", ";".join(fc), "-map", "[v]", "-map", "[a]",
         "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
         "-shortest", "final.mp4"], cwd=OUT)
    return OUT / "final.mp4"


# ---------- 5. Facebook ----------
def post_reel(video, description):
    base = f"https://graph.facebook.com/{GRAPH}/{PAGE_ID}/video_reels"
    r = requests.post(base, data={"upload_phase": "start", "access_token": PAGE_TOKEN}, timeout=60)
    r.raise_for_status()
    video_id, upload_url = r.json()["video_id"], r.json()["upload_url"]
    size = os.path.getsize(video)
    with open(video, "rb") as f:
        up = requests.post(upload_url, headers={"Authorization": f"OAuth {PAGE_TOKEN}", "offset": "0",
                                                "file_size": str(size)}, data=f, timeout=600)
    up.raise_for_status()
    fin = requests.post(base, data={"access_token": PAGE_TOKEN, "video_id": video_id, "upload_phase": "finish",
                                    "video_state": "PUBLISHED", "description": description}, timeout=120)
    fin.raise_for_status()
    return fin.json()


def post_video(video, description):
    with open(video, "rb") as f:
        r = requests.post(f"https://graph-video.facebook.com/{GRAPH}/{PAGE_ID}/videos",
                          data={"description": description, "access_token": PAGE_TOKEN},
                          files={"source": ("drama.mp4", f, "video/mp4")}, timeout=600)
    r.raise_for_status()
    return r.json()


def post_photo_or_text(message, image_path):
    base = f"https://graph.facebook.com/{GRAPH}/{PAGE_ID}"
    if image_path:
        with open(image_path, "rb") as f:
            r = requests.post(f"{base}/photos", data={"message": message, "access_token": PAGE_TOKEN},
                              files={"source": f}, timeout=120)
    else:
        r = requests.post(f"{base}/feed", data={"message": message, "access_token": PAGE_TOKEN}, timeout=60)
    r.raise_for_status()
    return r.json()


def main():
    history = load_history()
    data = generate_story([h["title"] for h in history])
    tags = " ".join("#" + t.lstrip("#").replace(" ", "") for t in data["hashtags"])
    caption = (f"🎭 {data['title'].upper()}\n\n{data['teaser']}\n\n{data['question']}\n\n"
               f"🎙️ Fictional story • AI-assisted voice & visuals\n\n{tags}")

    try:
        audio = make_voice(data["narration"])
        total = audio_duration(audio) + 0.6
        scenes = data["scenes"][:6]
        build_srt(data["narration"], total)
        imgs = []
        for i, p in enumerate(scenes):
            imgs.append(fetch_image(p, i))
            time.sleep(3)
        clips = [make_clip(img, total / len(imgs), i) for i, img in enumerate(imgs)]
        video = assemble(clips, audio.name)
        try:
            result = post_reel(video, caption)
        except Exception as e:
            print("Reel upload failed, trying normal video post:", e)
            result = post_video(video, caption)
    except Exception as e:
        print("Video pipeline failed, posting text instead:", e)
        result = post_photo_or_text(f"{caption}\n\n{data['narration']}", None)

    print("Posted:", result)
    history.append({"title": data["title"]})
    HISTORY.write_text(json.dumps(history[-200:], indent=2))


if __name__ == "__main__":
    main()
