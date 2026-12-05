"""Daily AI drama SERIES episode (~5 minutes) -> narrated vertical video posted to a Facebook Page. Free tools only.

Gemini writes the next episode (with series memory) -> Gemini TTS (fallback Edge TTS) narrates it in chunks
-> free AI video clips (Hugging Face Spaces) at key moments + Pexels free stock video for the rest
-> ffmpeg adds captions, hook title, progress bar, ducked music -> Facebook video.
"""
import asyncio, base64, json, os, random, re, shutil, subprocess, sys, textwrap, time, urllib.parse, wave
from pathlib import Path
import requests


def env(name, default=""):
    return os.getenv(name) or default  # treats empty strings (unset GitHub vars) as unset


GEMINI_KEY = os.environ["GEMINI_API_KEY"].strip()
PAGE_ID = os.environ["FB_PAGE_ID"].strip()
PAGE_TOKEN = os.environ["FB_PAGE_TOKEN"].strip().strip('"')
PEXELS_KEY = env("PEXELS_API_KEY").strip()
GRAPH = env("GRAPH_VERSION", "v27.0")
TEXT_MODELS = [m for m in [env("GEMINI_MODEL"), "gemini-3.6-flash", "gemini-3.5-flash-lite",
                           "gemini-3.1-flash-lite", "gemini-3.8-flash", "gemini-2.5-flash"] if m]
TTS_MODELS = [m for m in [env("TTS_MODEL"), "gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts",
                          "gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts"] if m]
TTS_VOICE = env("TTS_VOICE", "Aoede")  # try: Kore, Leda, Puck, Charon, Fenrir, Zephyr
LANGUAGE = env("STORY_LANGUAGE", "English")  # or "Taglish"
EDGE_VOICE = env("EDGE_VOICE", "fil-PH-BlessicaNeural" if "tag" in LANGUAGE.lower()
                 else "en-US-AvaMultilingualNeural")
HF_TOKEN = env("HF_TOKEN").strip()                # free token from huggingface.co/settings/tokens
AI_CLIPS = int(env("AI_CLIPS", "6"))              # scenes generated as real AI video (0 = off)
AI_SPACES = [x for x in [env("AI_SPACE"), "Lightricks/ltx-video-distilled"] if x]
AI_BUDGET_SECONDS = int(env("AI_BUDGET_SECONDS", "900"))
AI_NEGATIVE = "worst quality, blurry, jittery, distorted, deformed face, extra fingers, text, watermark"
EPISODES_PER_SERIES = int(env("EPISODES_PER_SERIES", "8"))
CHUNK_SCENES = 6  # scenes narrated per text-to-speech call
CTA_TEXT = env("CTA_TEXT", "FOLLOW FOR THE NEXT EPISODE")
FONT = env("FONT_PATH", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")

HISTORY = Path("history.json")  # also stores the series memory
OUT = Path("out")
OUT.mkdir(exist_ok=True)
W, H, FPS = 1080, 1920, 30
STYLE = "semi-realistic digital painting, moody cinematic lighting, vertical composition, no text, no watermark"
GENRES = [
    "family secret", "workplace betrayal", "wedding disaster", "neighbor feud",
    "inheritance fight", "forbidden romance", "revenge with a twist",
    "mother-in-law vs daughter-in-law", "best friend betrayal", "reunion after 20 years",
]
FALLBACK_QUERIES = ["rain on window night", "dark empty hallway", "city lights night walking",
                    "woman looking out window", "man alone at night", "storm clouds timelapse"]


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


# ---------- 0. State (series memory) ----------
def load_state():
    if HISTORY.exists():
        d = json.loads(HISTORY.read_text())
        if isinstance(d, list):
            d = {"titles": [h.get("title", "") for h in d], "series": None}
        return d
    return {"titles": [], "series": None}


# ---------- 1. Episode writing ----------
def generate_episode(state):
    series = state.get("series")
    new = (not series) or len(series["episodes"]) >= EPISODES_PER_SERIES
    if new:
        n = 1
        brief = (f"Create a brand-new original serialized drama series (genre: {random.choice(GENRES)}) of "
                 f"{EPISODES_PER_SERIES} episodes. Write EPISODE 1. Invent the series title, a one-sentence premise and "
                 f"3-4 main characters with FIXED visual descriptions (age, hair, clothing). Open with a shocking "
                 f"hook, introduce the main conflict, and end on a cliffhanger. Avoid these earlier series: "
                 f"{state.get('titles', [])[-20:]}")
    else:
        n = len(series["episodes"]) + 1
        recaps = "\n".join(f"EP {e['n']} {e['title']}: {e['recap']}" for e in series["episodes"])
        end = ("This is the SEASON FINALE: pay off every mystery with a shocking but satisfying twist and tease that "
               "a brand-new story is coming." if n >= EPISODES_PER_SERIES else
               "Escalate the conflict with new reveals and end on a bigger cliffhanger.")
        brief = (f'Continue the series "{series["title"]}". Premise: {series["premise"]}\n'
                 f'Characters: {json.dumps(series["characters"])}\nStory so far:\n{recaps}\n'
                 f"Write EPISODE {n} of {EPISODES_PER_SERIES}. Start with a one-sentence 'last time' recap, then pick "
                 f"up exactly where the last cliffhanger ended. {end}")
    prompt = f"""You write viral serialized dramas narrated aloud as 5-minute vertical videos. Language: {LANGUAGE}.
{brief}
Use invented first names only (no real people, brands or places).
NARRATION RULES (a voice will speak it, so write for the ear):
- The episode is exactly 36 scenes. Each scene's narration is 18-24 words (about 8 seconds), so the whole episode is
  about 700-780 words. The first scene must be a shocking hook.
- Sound like a real person telling a friend a juicy secret: contractions, short sentences mixed with longer ones,
  occasional natural phrases such as "honestly", "so", "and then".
- Pacing: new reveal every few scenes, a big twist around scene 28, a cliffhanger in the last scene.
- Commas and "..." for natural pauses. No emojis, hashtags, parentheses, stage directions or digits (write numbers as words).
- No hate, graphic violence or adult content.
Return ONLY JSON with keys:
"series_title", "premise" (one sentence), "characters" (list of {{"name","look"}}),
"episode_title" (max 8 words), "recap" (2 sentences summarising this episode's events and cliffhanger, for memory),
"teaser" (one punchy line for the post), "question" (one comment-bait question), "hashtags" (list of 4),
"scenes" (list of exactly 36 objects {{"narration": "...", "q": "2-4 word stock-video search query describing a concrete
filmable moment or mood, e.g. woman crying window, night rain street, hands holding phone; never names"}}),
"ai_clips" (list of exactly 6 realistic video-generation prompts for key moments in order, each 25-40 words describing
ONE or TWO people with the same age, hair and clothes as the characters list, the setting, one simple movement or
emotion, camera motion, ending with "photorealistic, cinematic lighting, shallow depth of field"; no dialogue, no text),
"image_prompts" (list of exactly 6 one-sentence cinematic illustration descriptions in story order, same characters
described consistently, no text in the image)."""
    last_err = None
    for attempt in range(2):
        resp = gemini_call(TEXT_MODELS, {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 1.0, "responseMimeType": "application/json"},
        }, 180)
        try:
            ep = json.loads(resp["candidates"][0]["content"]["parts"][0]["text"])
            ep["scenes"] = [s for s in ep["scenes"] if s.get("narration") and s.get("q")]
            if len(ep["scenes"]) < 20:
                raise ValueError(f"only {len(ep['scenes'])} scenes")
            for s in ep["scenes"]:
                s["narration"] = re.sub(r"\s+", " ", s["narration"]).strip()
            ep["n"], ep["is_new"] = n, new
            return ep
        except Exception as e:
            last_err = e
            print("Episode JSON problem, retrying:", e)
    raise last_err


# ---------- 2. Human-sounding voice (chunked for long episodes) ----------
def tts_gemini(text, idx):
    directive = ("Read this like a real person telling a juicy secret to a close friend: warm, conversational, "
                 "natural pace, small human pauses, genuine emotional shifts, lower and slower for the tense parts. "
                 "Never robotic, never like a news announcer or audiobook narrator. This is one part of a longer "
                 "story, so start and end naturally:\n\n" + text)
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
    path = OUT / f"voice{idx}.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(pcm)
    return path


def tts_edge(text, idx):
    import edge_tts
    path = OUT / f"voice{idx}.mp3"
    asyncio.run(edge_tts.Communicate(text, EDGE_VOICE, rate="-4%").save(str(path)))
    return path


def synth_chunks(chunk_texts, engine):
    files = []
    for i, t in enumerate(chunk_texts):
        for attempt in range(2):
            try:
                files.append(tts_gemini(t, i) if engine == "gemini" else tts_edge(t, i))
                break
            except Exception as e:
                print(f"{engine} TTS chunk {i} attempt {attempt + 1} failed: {str(e)[:150]}")
                if attempt == 1:
                    raise
                time.sleep(30)
        if engine == "gemini":
            time.sleep(6)  # stay under free-tier rate limits
    return files


def audio_duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def make_voice(texts):
    """Returns (path to full narration wav, list of per-scene durations in seconds)."""
    groups = [texts[i:i + CHUNK_SCENES] for i in range(0, len(texts), CHUNK_SCENES)]
    chunk_texts = [" ".join(g) for g in groups]
    try:
        files = synth_chunks(chunk_texts, "gemini")
    except Exception as e:
        print("Gemini TTS failed, using Edge TTS for the whole episode:", e)
        files = synth_chunks(chunk_texts, "edge")
    wavs, scene_durs = [], []
    for i, (f, g) in enumerate(zip(files, groups)):
        w = f"vc{i}.wav"
        run(["ffmpeg", "-y", "-i", str(Path(f).resolve()), "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", w], cwd=OUT)
        d = audio_duration(OUT / w)
        words = [max(len(x.split()), 1) for x in g]
        scene_durs += [d * x / sum(words) for x in words]
        wavs.append(w)
    (OUT / "vlist.txt").write_text("".join(f"file '{w}'\n" for w in wavs))
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "vlist.txt", "-c", "copy", "voice_all.wav"], cwd=OUT)
    return OUT / "voice_all.wav", scene_durs


# ---------- 3. Captions ----------
def srt_time(t):
    h, m, s = int(t // 3600), int(t % 3600 // 60), t % 60
    return f"{h:02}:{m:02}:{int(s):02},{int((s - int(s)) * 1000):03}"


def build_srt(texts, durs):
    def weight(c):  # longer words and punctuation pauses take more time
        return sum(len(w) + (6 if re.search(r"[.!?]$", w) else 3 if re.search(r"[,;:]$", w) else 0) for w in c)

    lines, idx, t0 = [], 1, 0.0
    for text, d in zip(texts, durs):
        words = text.split()
        chunks = [words[i:i + 3] for i in range(0, len(words), 3)]
        tw, t = sum(weight(c) for c in chunks), t0
        for c in chunks:
            step = d * weight(c) / tw
            lines.append(f"{idx}\n{srt_time(t)} --> {srt_time(t + step)}\n{' '.join(c).upper()}\n")
            idx += 1
            t += step
        t0 += d
    (OUT / "subs.srt").write_text("\n".join(lines), encoding="utf-8")


# ---------- 4. Visuals ----------
def run(cmd, cwd=None):
    r = subprocess.run(cmd, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if r.returncode != 0:
        print("ffmpeg error:", r.stderr[-1500:])
        raise RuntimeError("ffmpeg failed")


class AIVideo:
    """Generates short realistic clips on free Hugging Face Spaces (ZeroGPU). Fails soft."""

    def __init__(self):
        self.client = self.endpoint = self.params = None
        self.started = time.time()
        self.fails = 0
        for space in AI_SPACES:
            try:
                from gradio_client import Client
                try:
                    c = Client(space, hf_token=HF_TOKEN or None)
                except TypeError:
                    c = Client(space, token=HF_TOKEN or None)
                eps = c.view_api(return_format="dict", print_info=False).get("named_endpoints", {})
                name = next((n for n in ("/text_to_video", "/generate", "/predict") if n in eps), None) \
                    or next((n for n in eps if "text" in n and "video" in n), None)
                if not name:
                    print(f"{space}: no text-to-video endpoint found ({list(eps)[:6]})"); continue
                self.client, self.endpoint, self.params = c, name, eps[name]["parameters"]
                print(f"AI video ready: {space} {name}")
                return
            except Exception as e:
                print(f"AI space {space} unavailable: {e}")

    @staticmethod
    def _find_video(x):
        if isinstance(x, str) and x.lower().endswith((".mp4", ".webm", ".mov")):
            return x
        if isinstance(x, dict):
            x = list(x.values())
        if isinstance(x, (list, tuple)):
            for i in x:
                r = AIVideo._find_video(i)
                if r:
                    return r
        return None

    def _kwargs(self, prompt, seconds):
        kw = {}
        for p in self.params:
            n = p.get("parameter_name") or p.get("label")
            ln = n.lower()
            if "negative" in ln: v = AI_NEGATIVE
            elif "prompt" in ln: v = prompt
            elif "height" in ln: v = 768
            elif "width" in ln: v = 448
            elif "duration" in ln: v = seconds
            elif "randomize" in ln: v = True
            elif p.get("parameter_has_default"): v = p.get("parameter_default")
            else: v = None
            kw[n] = v
        return kw

    def generate(self, prompt, idx, seconds=5):
        if not self.client or self.fails >= 2 or time.time() - self.started > AI_BUDGET_SECONDS:
            return None
        try:
            job = self.client.submit(api_name=self.endpoint, **self._kwargs(prompt, seconds))
            found = self._find_video(job.result(timeout=300))
            if not found:
                raise RuntimeError("no video in result")
            path = OUT / f"ai{idx}.mp4"
            shutil.copy(found, path)
            self.fails = 0
            print(f"AI clip {idx} done")
            return path
        except Exception as e:
            self.fails += 1
            print(f"AI clip {idx} failed: {str(e)[:200]}")
            return None


def fetch_pexels(query, used, idx):
    """Download one portrait stock video that matches the query. Returns ('video', path) or None."""
    for q in (query, random.choice(FALLBACK_QUERIES)):
        try:
            r = requests.get("https://api.pexels.com/videos/search", headers={"Authorization": PEXELS_KEY},
                             params={"query": q, "orientation": "portrait", "size": "medium", "per_page": 15},
                             timeout=30)
            if not r.ok:
                print("Pexels:", r.status_code, r.text[:150]); continue
            vids = [v for v in r.json().get("videos", []) if v["id"] not in used and v.get("duration", 0) >= 4]
            random.shuffle(vids)
            for v in vids:
                files = [f for f in v["video_files"] if f.get("file_type") == "video/mp4"
                         and f.get("height", 0) > f.get("width", 0) and f.get("width", 0) <= 1100]
                if not files:
                    continue
                best = min(files, key=lambda f: abs(f["height"] - 1600))
                path = OUT / f"stock{idx}.mp4"
                with requests.get(best["link"], stream=True, timeout=120) as d:
                    d.raise_for_status()
                    with open(path, "wb") as fh:
                        for chunk in d.iter_content(1 << 20):
                            fh.write(chunk)
                used.add(v["id"])
                return ("video", path)
        except requests.RequestException as e:
            print("Pexels error:", e)
        time.sleep(0.5)
    return None


def make_card(idx):
    path = OUT / f"scene{idx}.png"
    color = random.choice(["0x1b1b2f", "0x2d142c", "0x16213e", "0x2b2d42"])
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c={color}:s={W}x{H}", "-frames:v", "1", str(path)])
    return path


def fetch_image(prompt, idx):
    path = OUT / f"scene{idx}.jpg"
    url = ("https://image.pollinations.ai/prompt/" + urllib.parse.quote(f"{prompt}, {STYLE}")
           + f"?width=720&height=1280&nologo=true&model=flux&seed={random.randint(1, 10**6)}")
    for _ in range(3):
        try:
            r = requests.get(url, timeout=120)
            if r.ok and r.headers.get("content-type", "").startswith("image"):
                path.write_bytes(r.content)
                return path
            print(f"Pollinations HTTP {r.status_code}")
        except requests.RequestException as e:
            print("Pollinations error:", e)
        time.sleep(16)  # anonymous tier allows about one request per 15 seconds
    print(f"Image {idx} failed, using colour card")
    return make_card(idx)


def build_visuals(queries, durs, image_prompts, ai_prompts=()):
    n = len(queries)
    vis, used = [None] * n, set()
    k = min(AI_CLIPS, len(ai_prompts))
    if k:
        ai = AIVideo()
        for j in range(k):
            pos = round(j * n / k)
            clip = ai.generate(ai_prompts[j], pos, seconds=min(6, int(durs[pos]) + 1))
            if clip:
                vis[pos] = ("ai", clip)
    if PEXELS_KEY:
        for i, q in enumerate(queries):
            if vis[i] is None:
                vis[i] = fetch_pexels(q, used, i)
    else:
        print("No PEXELS_API_KEY set, using AI images only (static and slower).")
    missing = [i for i, v in enumerate(vis) if v is None]
    if missing:
        imgs = []
        for j, p in enumerate(image_prompts[:6]):
            imgs.append(fetch_image(p, j))
            if j < len(image_prompts[:6]) - 1:
                time.sleep(16)
        for i in missing:
            vis[i] = ("image", imgs[min(i * len(imgs) // n, len(imgs) - 1)] if imgs else make_card(i))
    return vis


def make_clip(visual, dur, idx):
    kind, src = visual
    name = f"clip{idx}.mp4"
    enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-pix_fmt", "yuv420p",
           "-r", str(FPS), "-video_track_timescale", "15360", "-an"]
    if kind == "ai":
        vf = (f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H},"
              f"tpad=stop_mode=clone:stop_duration={dur:.2f},eq=contrast=1.05:saturation=1.05,format=yuv420p")
        run(["ffmpeg", "-y", "-i", str(Path(src).resolve()), "-t", f"{dur:.3f}", "-vf", vf, *enc, name], cwd=OUT)
    elif kind == "video":
        vf = (f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
              f"eq=brightness=-0.08:saturation=1.05,format=yuv420p")
        run(["ffmpeg", "-y", "-stream_loop", "-1", "-i", str(Path(src).resolve()), "-t", f"{dur:.3f}",
             "-vf", vf, *enc, name], cwd=OUT)
    else:
        frames = max(int(dur * FPS), 1)
        zoom = f"1+0.12*on/{frames}" if idx % 2 == 0 else f"1.12-0.12*on/{frames}"
        vf = (f"scale=1296:2304:force_original_aspect_ratio=increase,crop=1296:2304,"
              f"zoompan=z='{zoom}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS},"
              f"eq=brightness=-0.05,format=yuv420p")
        run(["ffmpeg", "-y", "-i", str(Path(src).resolve()), "-vf", vf, *enc, name], cwd=OUT)
    return name


# ---------- 5. Final assembly ----------
def make_music(total):
    """Pick the user's own music if present, otherwise synthesize a quiet dark ambient bed."""
    files = list(Path("music").glob("*.mp3"))
    if files:
        return ["-stream_loop", "-1", "-i", str(random.choice(files).resolve())], 0.10
    t = f"{total + 2:.1f}"
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"sine=f=82.41:d={t}", "-f", "lavfi", "-i", f"sine=f=123.47:d={t}",
         "-f", "lavfi", "-i", f"sine=f=164.81:d={t}", "-filter_complex",
         f"[0][1][2]amix=inputs=3,tremolo=f=0.25:d=0.6,lowpass=f=700,afade=t=in:d=2,afade=t=out:st={float(t) - 2}:d=2",
         "bed.wav"], cwd=OUT)
    return ["-i", "bed.wav"], 0.35


def assemble(clips, audio_name, title, total):
    (OUT / "list.txt").write_text("".join(f"file '{c}'\n" for c in clips))
    (OUT / "title.txt").write_text("\n".join(textwrap.wrap(title.upper(), 16)), encoding="utf-8")
    (OUT / "cta.txt").write_text(CTA_TEXT, encoding="utf-8")
    music_in, music_vol = make_music(total)
    tt = f"{total:.2f}"
    fc = [
        f"[0:v]subtitles=subs.srt:force_style='FontName=DejaVu Sans,Bold=1,FontSize=14,Outline=4,Shadow=0,"
        f"Alignment=2,MarginV=60',"
        f"drawtext=fontfile={FONT}:textfile=title.txt:fontsize=84:fontcolor=white:borderw=7:bordercolor=black:"
        f"line_spacing=14:x=(w-text_w)/2:y=h*0.10:enable='lt(t,4)',"
        f"drawtext=fontfile={FONT}:textfile=cta.txt:fontsize=64:fontcolor=0xFFD400:borderw=6:bordercolor=black:"
        f"x=(w-text_w)/2:y=h*0.42:enable='gte(t,{float(tt) - 4:.2f})'[vs]",
        f"[vs][3:v]overlay=x='-w+w*t/{tt}':y={H - 16}[v]",
        "[1:a]asplit=2[v1][v2]",
        f"[2:a]volume={music_vol}[m0]",
        "[m0][v2]sidechaincompress=threshold=0.03:ratio=10:attack=20:release=500[md]",
        "[v1][md]amix=inputs=2:duration=longest:dropout_transition=0,loudnorm=I=-15:TP=-1.5:LRA=11[a]",
    ]
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "list.txt", "-i", audio_name, *music_in,
         "-f", "lavfi", "-i", f"color=c=0xFFD400:s={W}x14:d={tt}:r={FPS}",
         "-filter_complex", ";".join(fc), "-map", "[v]", "-map", "[a]", "-t", tt,
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-maxrate", "4M", "-bufsize", "8M",
         "-pix_fmt", "yuv420p", "-r", str(FPS), "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart",
         "final.mp4"], cwd=OUT)
    return OUT / "final.mp4"


# ---------- 6. Facebook ----------
def fb_raise(r):
    if not r.ok:
        print("Facebook said:", r.text[:600])
        r.raise_for_status()


def check_facebook():
    """Fail fast (before the slow video build) if the Page ID or token is wrong."""
    r = requests.get(f"https://graph.facebook.com/{GRAPH}/{PAGE_ID}",
                     params={"fields": "name", "access_token": PAGE_TOKEN}, timeout=30)
    if not r.ok:
        print("FACEBOOK CHECK FAILED. Facebook said:", r.text[:600])
        print("Fix FB_PAGE_ID / FB_PAGE_TOKEN in GitHub secrets (see the guide), then run again.")
        sys.exit(1)
    print("Facebook Page OK:", r.json().get("name"))


def post_reel(video, description):
    base = f"https://graph.facebook.com/{GRAPH}/{PAGE_ID}/video_reels"
    r = requests.post(base, data={"upload_phase": "start", "access_token": PAGE_TOKEN}, timeout=60)
    fb_raise(r)
    video_id, upload_url = r.json()["video_id"], r.json()["upload_url"]
    size = os.path.getsize(video)
    with open(video, "rb") as f:
        up = requests.post(upload_url, headers={"Authorization": f"OAuth {PAGE_TOKEN}", "offset": "0",
                                                "file_size": str(size)}, data=f, timeout=600)
    fb_raise(up)
    fin = requests.post(base, data={"access_token": PAGE_TOKEN, "video_id": video_id, "upload_phase": "finish",
                                    "video_state": "PUBLISHED", "description": description}, timeout=120)
    fb_raise(fin)
    return fin.json()


def post_video(video, description, title=""):
    with open(video, "rb") as f:
        r = requests.post(f"https://graph-video.facebook.com/{GRAPH}/{PAGE_ID}/videos",
                          data={"description": description, "title": title, "access_token": PAGE_TOKEN},
                          files={"source": ("episode.mp4", f, "video/mp4")}, timeout=1800)
    fb_raise(r)
    return r.json()


def post_text(message):
    r = requests.post(f"https://graph.facebook.com/{GRAPH}/{PAGE_ID}/feed",
                      data={"message": message, "access_token": PAGE_TOKEN}, timeout=60)
    fb_raise(r)
    return r.json()


def main():
    check_facebook()
    state = load_state()
    ep = generate_episode(state)
    n, title = ep["n"], ep["episode_title"]
    scenes = ep["scenes"]
    texts = [s["narration"] for s in scenes]
    tags = " ".join("#" + t.lstrip("#").replace(" ", "") for t in ep["hashtags"])
    series_title = ep["series_title"] if ep["is_new"] else state["series"]["title"]
    caption = (f"🎭 EP {n}: {title.upper()}\n📺 {series_title}\n\n{ep['teaser']}\n\n{ep['question']}\n\n"
               f"🎙️ Fictional series • AI-assisted voice & visuals\n\n{tags}")

    try:
        audio, durs = make_voice(texts)
        build_srt(texts, durs)
        durs[-1] += 1.2  # short tail for the call-to-action
        total = sum(durs)
        visuals = build_visuals([s["q"] for s in scenes], durs, ep.get("image_prompts") or [title],
                                ep.get("ai_clips") or [])
        clips = [make_clip(v, d, i) for i, (v, d) in enumerate(zip(visuals, durs))]
        video = assemble(clips, audio.name, f"EP {n}: {title}", total)
        print(f"Video ready: {total / 60:.1f} min, {len(clips)} scenes, {os.path.getsize(video) / 1e6:.0f} MB")
        if total <= 90:
            try:
                result = post_reel(video, caption)
            except Exception as e:
                print("Reel upload failed, trying normal video post:", e)
                result = post_video(video, caption, f"EP {n}: {title}")
        else:
            result = post_video(video, caption, f"EP {n}: {title}")
    except Exception as e:
        print("Video pipeline failed, posting text instead:", e)
        result = post_text(f"{caption}\n\n" + " ".join(texts))

    print("Posted:", result)
    if ep["is_new"]:
        state["series"] = {"title": ep["series_title"], "premise": ep["premise"],
                           "characters": ep["characters"], "episodes": []}
    state["series"]["episodes"].append({"n": n, "title": title, "recap": ep["recap"]})
    state["titles"] = (state.get("titles", []) + [series_title if ep["is_new"] else title])[-100:]
    HISTORY.write_text(json.dumps(state, indent=2))


if __name__ == "__main__":
    main()
