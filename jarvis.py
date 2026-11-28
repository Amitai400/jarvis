# -*- coding: utf-8 -*-
"""
Jarvis - עוזר קולי אישי.
מיקרופון -> Groq Whisper (זיהוי דיבור) -> Groq LLM (המוח) -> קול (Microsoft Edge TTS בעברית) -> רמקולים.
"""
import asyncio
import ctypes
import io
import os
import queue
import re
import sys
import tempfile
import threading
import time
import wave

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
GROQ_URL = "https://api.groq.com/openai/v1"

# ---------------------------------------------------------------- הגדרות


def load_config():
    cfg = {}
    path = os.path.join(BASE_DIR, "config.env")
    try:
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return cfg


def load_prompt():
    try:
        with open(os.path.join(BASE_DIR, "jarvis_prompt.txt"), encoding="utf-8-sig") as f:
            return f.read().strip()
    except FileNotFoundError:
        return "אתה ג'רוויס, עוזר אישי חם ומצחיק שמדבר עברית בקצרה, כמו בשיחת טלפון."


class FriendlyError(Exception):
    """שגיאה עם הודעה בעברית שמוצגת בחלון."""


# ---------------------------------------------------------------- מיקרופון


class Recorder:
    def __init__(self, device=None):
        self.device = device
        self.stream = None
        self.chunks = []
        self.rate = 16000

    def start(self):
        try:
            import sounddevice as sd
        except Exception:
            raise FriendlyError("חסרה חבילת המיקרופון. סגור והפעל שוב את start_jarvis.bat.")
        self.chunks = []

        def cb(indata, frames, t, status):
            self.chunks.append(bytes(indata))

        last_err = None
        rates = [16000]
        try:
            try:
                info = sd.query_devices(self.device, "input")
            except Exception:
                info = None
                self.device = None
                if True:
                    # אין מיקרופון ברירת מחדל: מחפשים כל התקן קלט (למשל מיקרופון של מצלמה)
                    for i, d in enumerate(sd.query_devices()):
                        if d.get("max_input_channels", 0) > 0:
                            self.device = i
                            info = d
                            break
                if info is None:
                    raise RuntimeError("no input device")
            rates.append(int(info["default_samplerate"]))
        except Exception as e:
            raise FriendlyError(
                "לא מצאתי מיקרופון במחשב. חבר מיקרופון או אוזניות, ובדוק ב-Windows: "
                "הגדרות > פרטיות ואבטחה > מיקרופון > אפשר לאפליקציות שולחן עבודה לגשת למיקרופון. "
                "אם יש כמה מיקרופונים, ראה ב-README איך בוחרים."
            )
        for rate in rates:
            try:
                self.stream = sd.RawInputStream(
                    samplerate=rate, channels=1, dtype="int16", device=self.device, callback=cb
                )
                self.stream.start()
                self.rate = rate
                return
            except Exception as e:
                last_err = e
        raise FriendlyError(
            "לא הצלחתי לפתוח את המיקרופון. אולי תוכנה אחרת משתמשת בו, או ש-Windows חוסם גישה. "
            "בדוק הגדרות > פרטיות ואבטחה > מיקרופון. (" + str(last_err)[:80] + ")"
        )

    def stop(self):
        if self.stream is not None:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
        data = b"".join(self.chunks)
        self.chunks = []
        return data, self.rate


def pcm_to_wav(pcm, rate):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def peak_level(pcm):
    import array

    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    return max((abs(x) for x in a), default=0)


# ---------------------------------------------------------------- Groq


def groq_headers(cfg):
    key = cfg.get("GROQ_API_KEY", "")
    if not key or "PASTE" in key:
        raise FriendlyError("חסר מפתח Groq בקובץ config.env.")
    return {"Authorization": "Bearer " + key}


def explain_http(resp):
    if resp.status_code == 401:
        return "המפתח של Groq לא תקין. בדוק את config.env."
    if resp.status_code == 429:
        return "הגעתי למגבלת השימוש החינמית של Groq לרגע. חכה דקה ונסה שוב."
    if resp.status_code >= 500:
        return "יש תקלה זמנית בשרתים של Groq. נסה שוב עוד רגע."
    return "שגיאה מ-Groq (%d). נסה שוב." % resp.status_code


def transcribe(cfg, wav_bytes):
    try:
        r = requests.post(
            GROQ_URL + "/audio/transcriptions",
            headers=groq_headers(cfg),
            files={"file": ("rec.wav", wav_bytes, "audio/wav")},
            data={
                "model": cfg.get("STT_MODEL", "whisper-large-v3"),
                **({"language": cfg["STT_LANGUAGE"]} if cfg.get("STT_LANGUAGE", "auto").strip().lower() not in ("", "auto") else {}),
                "prompt": cfg.get("STT_PROMPT", "שיחה בעברית ובאנגלית עם ג'רוויס. Jarvis."),
                "response_format": "json",
                "temperature": "0",
            },
            timeout=60,
        )
    except requests.exceptions.RequestException:
        raise FriendlyError("אין חיבור לאינטרנט, או ש-Groq לא עונה. בדוק את החיבור.")
    if r.status_code != 200:
        raise FriendlyError(explain_http(r))
    text = (r.json().get("text") or "").strip()
    # וויספר לפעמים ממציא משפטים כשיש שקט
    junk = ["תודה שצפיתם", "תודה על הצפייה", "כתוביות"]
    if len(text) < 2 or any(j in text for j in junk) and len(text) < 40:
        return ""
    return text


def chat(cfg, system_prompt, history):
    messages = [{"role": "system", "content": system_prompt}] + history
    models = [cfg.get("LLM_MODEL", "openai/gpt-oss-120b")]
    fb = cfg.get("LLM_FALLBACK_MODEL")
    if fb and fb not in models:
        models.append(fb)
    last = None
    for model in models:
        body = {
            "model": model,
            "messages": messages,
            "temperature": 0.8,
            "max_completion_tokens": 2000,
        }
        if "gpt-oss" in model:
            body["reasoning_effort"] = "low"
        try:
            r = requests.post(
                GROQ_URL + "/chat/completions",
                headers=groq_headers(cfg),
                json=body,
                timeout=60,
            )
        except requests.exceptions.RequestException:
            raise FriendlyError("אין חיבור לאינטרנט, או ש-Groq לא עונה. בדוק את החיבור.")
        if r.status_code == 200:
            try:
                text = (r.json()["choices"][0]["message"].get("content") or "").strip()
            except Exception:
                text = ""
            if text:
                return text
            last = "תשובה ריקה"
            continue
        last = explain_http(r)
        if r.status_code in (401,):
            break
    raise FriendlyError(last or "משהו השתבש במוח של ג'רוויס.")


# ---------------------------------------------------------------- קול


def clean_for_speech(text):
    text = re.sub(r"[*_#`>~|]+", "", text)
    text = re.sub(r"https?://\S+", "", text)
    # הסרת אימוג'ים
    text = re.sub("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def voice_for(cfg, lang):
    if lang == "en":
        return (cfg.get("TTS_VOICE_EN") or "en-GB-RyanNeural", cfg.get("TTS_RATE_EN") or "+0%",
                cfg.get("TTS_PITCH_EN") or "-8Hz")
    return (cfg.get("TTS_VOICE") or "he-IL-AvriNeural", cfg.get("TTS_RATE") or "+30%",
            cfg.get("TTS_PITCH") or "-15Hz")


def synth_to_file(cfg, text, path, lang="he"):
    import edge_tts

    voice, rate, pitch = voice_for(cfg, lang)

    async def run():
        comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
        await comm.save(path)

    try:
        asyncio.run(run())
    except Exception as e:
        raise FriendlyError("לא הצלחתי ליצור קול. בדוק חיבור לאינטרנט. (" + str(e)[:60] + ")")
    if not os.path.exists(path) or os.path.getsize(path) < 500:
        raise FriendlyError("הקול חזר ריק. נסה שוב.")


class Player:
    """ניגון mp3. ב-Windows דרך winmm (בלי חבילות נוספות)."""

    def __init__(self):
        self.stop_flag = False
        self.alias = "jarvisaudio"

    def _mci(self, cmd):
        buf = ctypes.create_unicode_buffer(255)
        err = ctypes.windll.winmm.mciSendStringW(cmd, buf, 254, 0)
        return err, buf.value

    def play(self, path):
        self.stop_flag = False
        if sys.platform == "win32":
            self._mci("close " + self.alias)
            err, _ = self._mci('open "%s" type mpegvideo alias %s' % (path, self.alias))
            if err:
                raise FriendlyError("Windows לא הצליח לנגן את הקול (קוד %d)." % err)
            self._mci("play " + self.alias)
            time.sleep(0.15)
            while not self.stop_flag:
                err, mode = self._mci("status %s mode" % self.alias)
                if err or mode != "playing":
                    break
                time.sleep(0.1)
            self._mci("stop " + self.alias)
            self._mci("close " + self.alias)
        else:  # רק לבדיקות במחשבים אחרים
            os.system('ffplay -nodisp -autoexit -loglevel quiet "%s"' % path)

    def stop(self):
        self.stop_flag = True


# ---------------------------------------------------------------- מוח משותף


EN_RULES = (
    "LANGUAGE OVERRIDE: reply ONLY in English from now on, even if he speaks Hebrew. "
    "You are Jarvis in the style of the Iron Man films: calm, dignified, dry British wit, loyal and warm underneath. "
    "Address him as 'sir' now and then, not in every sentence. Keep the personal knowledge about him. "
    "This is a spoken conversation: two to four short sentences, no lists, no asterisks, no emojis, no special symbols. "
    "If he asks you to speak Hebrew, tell him to say 'דבר עברית'."
)

_HE_CMD = re.compile(r"(דבר|תדבר|דברי|נדבר|תעבור|עבור|תחזור|חזור)\s*(ב|ל|אל\s)?\s*עברית|(speak|talk|switch to|go back to|back to)\s*(in\s*)?hebrew", re.I)
_EN_CMD = re.compile(r"(דבר|תדבר|דברי|נדבר|תעבור|עבור|תחזור|חזור)\s*(ב|ל|אל\s)?\s*אנגלית|(speak|talk|switch to|go back to|back to)\s*(in\s*)?english", re.I)


def detect_lang_command(text):
    t = (text or "").strip()
    if not t or len(t) > 60:
        return None
    if _HE_CMD.search(t):
        return "he"
    if _EN_CMD.search(t):
        return "en"
    return None


def set_config_value(key, value, path=None):
    path = path or os.path.join(BASE_DIR, "config.env")
    try:
        with open(path, encoding="utf-8-sig") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        lines = []
    out, done = [], False
    for ln in lines:
        if ln.split("=", 1)[0].strip().upper() == key.upper() and "=" in ln:
            if not done:
                out.append(key + "=" + value)
                done = True
        else:
            out.append(ln)
    if not done:
        out.append(key + "=" + value)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")


class Brain:
    def __init__(self):
        self.cfg = load_config()
        self.prompt = load_prompt()
        self.history = []
        self.turns = int(self.cfg.get("MEMORY_TURNS", "10") or 10)
        self.tmpdir = tempfile.mkdtemp(prefix="jarvis_")
        self.player = Player()
        self.lang = "he" if (self.cfg.get("REPLY_LANG", "en").strip().lower() == "he") else "en"

    def system_prompt(self):
        if self.lang == "en":
            return self.prompt + "\n\n" + EN_RULES
        return self.prompt

    def set_lang(self, lang):
        self.lang = lang
        self.cfg["REPLY_LANG"] = lang
        try:
            set_config_value("REPLY_LANG", lang)
        except OSError:
            pass

    def ask(self, user_text):
        cmd = detect_lang_command(user_text)
        if cmd:
            self.set_lang(cmd)
            return ("Of course, sir. English it is." if cmd == "en" else "בטח אחי, עוברים לעברית.")
        self.history.append({"role": "user", "content": user_text})
        self.history = self.history[-self.turns * 2 :]
        try:
            reply = chat(self.cfg, self.system_prompt(), self.history)
        except FriendlyError:
            self.history.pop()
            raise
        self.history.append({"role": "assistant", "content": reply})
        self.history = self.history[-self.turns * 2 :]
        return reply

    def speak(self, text):
        spoken = clean_for_speech(text)
        if not spoken:
            return
        path = os.path.join(self.tmpdir, "reply%d.mp3" % int(time.time() * 1000))
        synth_to_file(self.cfg, spoken, path, self.lang)
        try:
            self.player.play(path)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass


# ---------------------------------------------------------------- חלון


# ---------------------------------------------------------------- מפתח (הגדרה חד-פעמית)

KEY_RE = re.compile(r"^gsk_[A-Za-z0-9]{30,}$")


def clean_key(text):
    t = (text or "").strip().strip('"').strip("'").strip()
    t = re.sub(r"\s+", "", t)
    if t.upper().startswith("GROQ_API_KEY="):
        t = t.split("=", 1)[1]
    return t


def save_key(key, path=None):
    path = path or os.path.join(BASE_DIR, "config.env")
    try:
        with open(path, encoding="utf-8-sig") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        lines = []
    out, done = [], False
    for ln in lines:
        if ln.strip().upper().startswith("GROQ_API_KEY"):
            if not done:
                out.append("GROQ_API_KEY=" + key)
                done = True
        else:
            out.append(ln)
    if not done:
        out.insert(0, "GROQ_API_KEY=" + key)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")


def check_key(key):
    """Returns (ok, hebrew_message_if_not_ok)."""
    if not KEY_RE.match(key):
        return False, "זה לא נראה כמו מפתח של Groq. המפתח מתחיל ב-gsk_ והוא ארוך. נסה להעתיק שוב."
    try:
        r = requests.get(GROQ_URL + "/models", headers={"Authorization": "Bearer " + key}, timeout=12)
    except Exception:
        return False, "אין חיבור לאינטרנט. בדוק ונסה שוב."
    if r.status_code in (401, 403):
        return False, "Groq לא קיבל את המפתח הזה. אולי הוא הועתק חלקית. נסה להעתיק שוב."
    return True, ""


def key_setup_window():
    """Hebrew one-time window: paste the key once. Returns True when a good key was saved."""
    import tkinter as tk

    result = {"ok": False}
    root = tk.Tk()
    root.title("ג'רוויס - הגדרה חד-פעמית")
    root.geometry("760x460+120+80")
    root.configure(bg="#02060d")
    tk.Label(root, text="ברוך הבא! עוד צעד אחד קטן", font=("Segoe UI", 22, "bold"), fg="#4dd8ff",
             bg="#02060d").pack(pady=(24, 8))
    tk.Label(root, text="ג'רוויס צריך מפתח אחד כדי לעבוד.\nהדבק אותו כאן (הוא מתחיל ב-gsk_)\n"
             "הכי קל: לחץ \"העתקה\" בלינק של המפתח, והוא ייכנס לבד.\nאו לחץ על הכפתור \"הדבק מהלוח\".",
             font=("Segoe UI", 14), fg="#d6e8f2", bg="#02060d", justify="center").pack(pady=8)
    entry = tk.Entry(root, font=("Consolas", 15), width=46, justify="left", bg="#07131f", fg="#9be8ff",
                     insertbackground="#9be8ff", relief="flat")
    entry.pack(pady=14, ipady=8)
    msg = tk.Label(root, text="", font=("Segoe UI", 13), fg="#ff9a9a", bg="#02060d", wraplength=680)
    msg.pack(pady=4)

    def submit(event=None):
        key = clean_key(entry.get())
        msg.configure(text="בודק...", fg="#9be8ff")
        root.update_idletasks()
        ok, err = check_key(key)
        if not ok:
            msg.configure(text=err, fg="#ff9a9a")
            entry.focus_set()
            return
        try:
            save_key(key)
        except OSError as e:
            msg.configure(text="לא הצלחתי לשמור את הקובץ (" + str(e)[:60] + ")", fg="#ff9a9a")
            return
        result["ok"] = True
        root.destroy()

    def clip_text():
        try:
            return root.clipboard_get()
        except Exception:
            return ""

    def paste_clip(event=None):
        t = clean_key(clip_text())
        if t:
            entry.delete(0, "end")
            entry.insert(0, t)
        return "break"

    state = {"tried": ""}

    def watch_clip():
        try:
            t = clean_key(clip_text())
            if KEY_RE.match(t) and t != state["tried"]:
                state["tried"] = t
                paste_clip()
                submit()
        except Exception:
            pass
        try:
            root.after(600, watch_clip)
        except Exception:
            pass

    def ctrl_keys(event):
        if event.keycode == 86:  # Ctrl+V on any keyboard layout (also Hebrew)
            return paste_clip()
        return None

    menu = tk.Menu(root, tearoff=0)
    menu.add_command(label="הדבק", command=paste_clip)
    entry.bind("<Button-3>", lambda e: menu.tk_popup(e.x_root, e.y_root))
    entry.bind("<Control-Key>", ctrl_keys)
    tk.Button(root, text="הדבק מהלוח", font=("Segoe UI", 13), bg="#16324a", fg="white",
              activebackground="#0f2538", relief="flat", command=paste_clip).pack(pady=2, ipadx=14, ipady=3)
    btn = tk.Button(root, text="שמור והמשך", font=("Segoe UI", 15, "bold"), bg="#2b6cff", fg="white",
                    activebackground="#1f50c0", relief="flat", command=submit)
    btn.pack(pady=10, ipadx=20, ipady=6)
    entry.bind("<Return>", submit)
    entry.focus_set()
    root.after(600, watch_clip)
    root.mainloop()
    return result["ok"]


def ensure_key():
    cfg = load_config()
    if KEY_RE.match(clean_key(cfg.get("GROQ_API_KEY", ""))):
        return True
    return key_setup_window()


# ---------------------------------------------------------------- מחיאות כף


class ClapDetector:
    """Gets the loudest sample of every 20ms block. Returns 2 (double) or 3 (triple) when a clap group ends, else 0."""

    def __init__(self, sensitivity=1.0, now=0.0):
        self.sens = max(0.3, min(3.0, sensitivity))
        self.floor = 300.0
        self.pending = None  # [onset_time, onset_peak, [(t, peak), ...]]
        self.claps = []
        self.cool = now + 1.0

    def feed(self, peak, now):
        thresh = max(3000.0 / self.sens, self.floor * 6.0)
        if self.pending is not None:
            onset, opeak, seen = self.pending
            seen.append((now, peak))
            if now - onset >= 0.16:
                tail = [p for (t, p) in seen if onset + 0.08 <= t <= onset + 0.16]
                self.pending = None
                self.cool = onset + 0.2
                if tail and max(tail) < 0.45 * opeak:
                    self.claps.append(onset)
        elif now >= self.cool and peak > thresh:
            self.pending = [now, peak, []]
        elif peak < thresh:
            self.floor += (peak - self.floor) * 0.02
        # a group ends when 0.7s pass with no new clap; then we report how many claps it had
        if self.claps and self.pending is None and now - self.claps[-1] > 0.7:
            n = len(self.claps)
            self.claps = []
            if n >= 2:
                self.cool = now + 1.0
                return min(n, 3)
        elif len(self.claps) >= 2 and self.claps[-1] - self.claps[-2] > 0.7:
            self.claps = self.claps[-1:]
        return 0


class ClapListener:
    def __init__(self, device, on_double, sensitivity=1.0):
        self.device = device
        self.on_double = on_double
        self.sens = sensitivity
        self.stream = None
        self.det = None

    @property
    def running(self):
        return self.stream is not None

    def start(self):
        if self.stream is not None:
            return True
        try:
            import array
            import sounddevice as sd
        except Exception:
            return False
        rates = [16000]
        try:
            rates.append(int(sd.query_devices(self.device, "input")["default_samplerate"]))
        except Exception:
            pass
        for rate in rates:
            det = ClapDetector(self.sens, time.time())

            def cb(indata, frames, t, status, det=det):
                try:
                    a = array.array("h")
                    a.frombytes(bytes(indata))
                    n = det.feed(max((abs(x) for x in a), default=0), time.time())
                    if n:
                        self.on_double(n)
                except Exception:
                    pass

            try:
                st = sd.RawInputStream(samplerate=rate, channels=1, dtype="int16", device=self.device,
                                       blocksize=int(rate * 0.02), callback=cb)
                st.start()
                self.stream = st
                self.det = det
                return True
            except Exception:
                continue
        return False

    def stop(self):
        st, self.stream = self.stream, None
        if st is not None:
            try:
                st.stop()
                st.close()
            except Exception:
                pass


def get_version():
    try:
        with open(os.path.join(BASE_DIR, "VERSION"), encoding="utf-8-sig") as f:
            return f.read().strip() or "?"
    except Exception:
        return "?"


def run_gui():
    import math
    import random
    import tkinter as tk

    if not ensure_key():
        return
    brain = Brain()
    cfg = brain.cfg
    mic_dev = cfg.get("MIC_DEVICE", "").strip()
    if mic_dev:
        mic_dev = int(mic_dev) if mic_dev.isdigit() else mic_dev
    else:
        mic_dev = None
    rec = Recorder(mic_dev)
    q = queue.Queue()
    clap_on = cfg.get("CLAP_ENABLED", "1").strip() not in ("0", "no", "false", "off")
    try:
        sens = float(cfg.get("CLAP_SENSITIVITY", "1.0") or 1.0)
    except ValueError:
        sens = 1.0
    st = {"mode": "idle", "recording": False, "busy": False, "level": 0.0, "sm": 0.0,
          "status": "", "line": "", "fs": True, "asleep": cfg.get("START_ASLEEP", "0").strip() == "1",
          "pulses": [], "clap_ok": None}
    version = get_version()

    STATUS_READY = "מוכן. לחץ על העיגול או מחא כף פעמיים"
    STATUS_SLEEP = "במצב שינה. מחא כף פעמיים או לחץ על העיגול כדי להעיר"
    st["status"] = STATUS_SLEEP if st["asleep"] else STATUS_READY

    BG = "#02060d"
    COLORS = {
        "idle": ("#1fb6e8", "#0b3b52", "#7fe6ff"),
        "listening": ("#4dd8ff", "#12607f", "#ffffff"),
        "thinking": ("#ffb23d", "#5a3a0c", "#ffe2a8"),
        "speaking": ("#33e6c2", "#0d5a4c", "#d6fff4"),
        "sleep": ("#2c5368", "#0a1b26", "#4f7d92"),
    }

    root = tk.Tk()
    root.title("Jarvis - ג'רוויס")
    root.configure(bg=BG)
    root.geometry("900x700+60+40")
    try:
        root.attributes("-fullscreen", True)
    except Exception:
        pass

    canvas = tk.Canvas(root, bg=BG, highlightthickness=0, cursor="hand2")
    canvas.pack(fill="both", expand=True)
    entry = tk.Entry(root, font=("Segoe UI", 12), justify="right", bg="#07131f", fg="#9be8ff",
                     insertbackground="#9be8ff", relief="flat", highlightthickness=1,
                     highlightbackground="#0b3b52", highlightcolor="#1fb6e8")
    entry.pack(fill="x", padx=120, pady=(0, 14), ipady=5)

    NB = 72
    NT = 120
    glow = [canvas.create_oval(0, 0, 1, 1, outline="", fill=BG) for _ in range(7)]
    ticks = [canvas.create_line(0, 0, 1, 1, width=1, fill="#0b3b52") for _ in range(NT)]
    outer = [canvas.create_arc(0, 0, 1, 1, style="arc", width=2, outline="#0b3b52", start=0, extent=40)
             for _ in range(4)]
    pulses = [canvas.create_oval(0, 0, 1, 1, outline=BG, width=3) for _ in range(3)]
    bars = [canvas.create_line(0, 0, 1, 1, width=3, fill="#1fb6e8", capstyle="round") for _ in range(NB)]
    rings = []
    for i in range(3):
        rings.append([canvas.create_arc(0, 0, 1, 1, style="arc", width=4 - i, outline="#1fb6e8",
                                        start=0, extent=60) for _ in range(3)])
    ring_full = canvas.create_oval(0, 0, 1, 1, outline="#0b3b52", width=2)
    core = canvas.create_oval(0, 0, 1, 1, outline="#7fe6ff", width=3, fill="#06202e")
    spokes = [canvas.create_line(0, 0, 1, 1, width=3, fill="#7fe6ff") for _ in range(3)]
    title = canvas.create_text(0, 0, text="J.A.R.V.I.S", fill="#1fb6e8", font=("Segoe UI", 20, "bold"))
    status_t = canvas.create_text(0, 0, text="", fill="#9be8ff", font=("Segoe UI", 16))
    line_t = canvas.create_text(0, 0, text="", fill="#d6e8f2", font=("Segoe UI", 13), justify="center")
    close_t = canvas.create_text(0, 0, text="✕", fill="#2a5a73", font=("Consolas", 16, "bold"))
    clock_t = canvas.create_text(0, 0, text="", fill="#2f7fa0", font=("Consolas", 22, "bold"), anchor="nw")
    sys_t = canvas.create_text(0, 0, text="", fill="#1d5870", font=("Consolas", 10), anchor="nw", justify="left")
    hint_t = canvas.create_text(0, 0, text="רווח = דבר / עצור   |   Esc = חלון   |   ✕ = סגור",
                                fill="#1c4358", font=("Segoe UI", 9))

    def mix(c1, c2, t):
        a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
        b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
        return "#%02x%02x%02x" % tuple(int(a[k] + (b[k] - a[k]) * t) for k in range(3))

    geo = {"cx": 0, "cy": 0, "R": 100, "w": 0, "h": 0, "tick_for": None}
    t0 = time.time()
    bar_h = [0.0] * NB

    def chime(up):
        def run():
            try:
                import winsound
                for f in ((660, 880) if up else (880, 520)):
                    winsound.Beep(f, 110)
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    def add_pulse():
        st["pulses"].append(time.time() - t0)
        st["pulses"] = st["pulses"][-3:]

    def frame():
        now = time.time() - t0
        w = canvas.winfo_width()
        h = canvas.winfo_height()
        if w < 50 or h < 50:
            root.after(100, frame)
            return
        cx, cy = w / 2, h * 0.45
        R = min(w, h * 0.9) * 0.27
        geo.update(cx=cx, cy=cy, R=R, w=w, h=h)
        mode = "sleep" if st["asleep"] else st["mode"]
        main, dark, light = COLORS[mode]

        if mode == "listening":
            target = min(1.0, st["level"] * 6.0)
        elif mode == "speaking":
            target = max(0.0, 0.45 + 0.25 * math.sin(now * 9) + 0.15 * math.sin(now * 23 + 1)
                         + random.random() * 0.15)
        elif mode == "thinking":
            target = 0.25 + 0.15 * math.sin(now * 5)
        elif mode == "sleep":
            target = 0.02 + 0.02 * math.sin(now * 0.9)
        else:
            target = 0.08 + 0.05 * math.sin(now * 1.6)
        st["sm"] += (target - st["sm"]) * 0.35
        lv = st["sm"]
        speed = {"idle": 25, "listening": 45, "thinking": 190, "speaking": 80, "sleep": 6}[mode]

        for i, g in enumerate(glow):
            k = len(glow) - i
            r = R * (0.9 + k * 0.07 + lv * 0.10)
            canvas.coords(g, cx - r, cy - r, cx + r, cy + r)
            canvas.itemconfigure(g, fill=mix(BG, dark, (1 - k / len(glow)) * (0.25 + lv * 0.5)))

        # tick ring (static, rebuilt only when the size changes)
        if geo["tick_for"] != (int(cx), int(cy), int(R)):
            geo["tick_for"] = (int(cx), int(cy), int(R))
            for i, tk_id in enumerate(ticks):
                a = 2 * math.pi * i / NT
                r1 = R * 1.62
                r2 = r1 + (R * 0.07 if i % 5 == 0 else R * 0.035)
                canvas.coords(tk_id, cx + math.cos(a) * r1, cy + math.sin(a) * r1,
                              cx + math.cos(a) * r2, cy + math.sin(a) * r2)
        for tk_id in ticks:
            canvas.itemconfigure(tk_id, fill=dark)
        ro = R * 1.5
        for i, arc in enumerate(outer):
            canvas.coords(arc, cx - ro, cy - ro, cx + ro, cy + ro)
            canvas.itemconfigure(arc, start=(-now * speed * 0.35 + i * 90) % 360, outline=dark)

        # pulse rings (wake / speak)
        alive = []
        for p0 in st["pulses"]:
            if now - p0 < 1.0:
                alive.append(p0)
        st["pulses"] = alive
        for i, pid in enumerate(pulses):
            if i < len(alive):
                f = (now - alive[i]) / 1.0
                r = R * (1.0 + f * 0.9)
                canvas.coords(pid, cx - r, cy - r, cx + r, cy + r)
                canvas.itemconfigure(pid, outline=mix(main, BG, f))
            else:
                canvas.coords(pid, 0, 0, 0, 0)

        inner = R * 1.02
        for i in range(NB):
            a = 2 * math.pi * i / NB + now * 0.15
            tgt = 0.05 + lv * (0.55 + 0.45 * math.sin(i * 1.7 + now * 6) ** 2) * random.uniform(0.6, 1.0)
            if mode == "thinking":
                tgt = 0.05 + 0.2 * (0.5 + 0.5 * math.sin(a * 3 - now * 8)) ** 2
            bar_h[i] += (tgt - bar_h[i]) * 0.4
            L = R * (0.04 + bar_h[i] * 0.45)
            canvas.coords(bars[i], cx + math.cos(a) * inner, cy + math.sin(a) * inner,
                          cx + math.cos(a) * (inner + L), cy + math.sin(a) * (inner + L))
            canvas.itemconfigure(bars[i], fill=mix(dark, main, min(1.0, 0.35 + bar_h[i] * 1.5)))

        radii = (R * 0.97, R * 0.82, R * 0.67)
        dirs = (1, -1.4, 2.0)
        for i, grp in enumerate(rings):
            r = radii[i] * (1 + lv * 0.02)
            for j, arc in enumerate(grp):
                canvas.coords(arc, cx - r, cy - r, cx + r, cy + r)
                canvas.itemconfigure(arc, start=(now * speed * dirs[i] + j * 120) % 360,
                                     extent=70 - i * 12 + lv * 25, outline=mix(dark, main, 0.7 + 0.3 * lv))
        rf = R * 0.56
        canvas.coords(ring_full, cx - rf, cy - rf, cx + rf, cy + rf)
        canvas.itemconfigure(ring_full, outline=dark)

        cr = R * (0.30 + lv * 0.10 + 0.012 * math.sin(now * (1.0 if mode == "sleep" else 3)))
        canvas.coords(core, cx - cr, cy - cr, cx + cr, cy + cr)
        canvas.itemconfigure(core, outline=light, fill=mix(BG, dark, 0.5 + lv * 0.5))
        for i, s in enumerate(spokes):
            a = now * speed * 0.03 + i * 2 * math.pi / 3
            canvas.coords(s, cx + math.cos(a) * cr * 0.25, cy + math.sin(a) * cr * 0.25,
                          cx + math.cos(a) * cr * 0.85, cy + math.sin(a) * cr * 0.85)
            canvas.itemconfigure(s, fill=light)

        canvas.coords(title, cx, cy - R * 1.95)
        canvas.itemconfigure(title, fill=main)
        canvas.coords(status_t, cx, cy + R * 1.85)
        canvas.itemconfigure(status_t, text=st["status"], fill=light)
        canvas.coords(line_t, cx, cy + R * 1.85 + 44)
        canvas.itemconfigure(line_t, text=st["line"], width=min(w - 80, 900))
        canvas.coords(close_t, w - 28, 24)
        canvas.coords(hint_t, w / 2, h - 10)
        # corner telemetry
        canvas.coords(clock_t, 26, 18)
        canvas.itemconfigure(clock_t, text=time.strftime("%H:%M:%S"), fill=dark if mode == "sleep" else "#2f7fa0")
        canvas.coords(sys_t, 28, 56)
        clap_txt = "ON" if st["clap_ok"] else ("OFF" if clap_on else "DISABLED")
        canvas.itemconfigure(sys_t, text="SYS: %s\nMIC: %s\nCLAP: %s\nLANG: %s\nVER: %s" % (
            "STANDBY" if st["asleep"] else mode.upper(),
            "REC" if st["recording"] else "READY", clap_txt, brain.lang.upper(), version))
        root.after(40, frame)

    def level_tick():
        if st["recording"] and rec.chunks:
            try:
                st["level"] = peak_level(rec.chunks[-1]) / 32768.0
            except Exception:
                pass
        else:
            st["level"] = 0.0
        root.after(60, level_tick)

    def set_mode(m, text):
        st["mode"] = m
        st["status"] = text

    def wake(by_clap=False):
        if not st["asleep"]:
            return
        st["asleep"] = False
        st["status"] = STATUS_READY
        st["line"] = "אני כאן."
        add_pulse()
        chime(True)

    def sleep_now():
        st["asleep"] = True
        st["status"] = STATUS_SLEEP
        st["line"] = ""
        chime(False)

    def worker_text(text):
        try:
            q.put(("mode", ("thinking", "ג'רוויס חושב...")))
            reply = brain.ask(text)
            q.put(("line", reply))
            q.put(("mode", ("speaking", "ג'רוויס מדבר...")))
            q.put(("pulse", ""))
            brain.speak(reply)
        except FriendlyError as e:
            q.put(("err", str(e)))
        except Exception as e:
            q.put(("err", "משהו השתבש (" + str(e)[:80] + "). נסה שוב."))
        finally:
            q.put(("done", ""))

    def worker_audio(pcm, rate):
        try:
            if len(pcm) < rate * 2 * 0.4 or peak_level(pcm) < 300:
                q.put(("err", "לא שמעתי כלום. בדוק שהמיקרופון נכון ודבר קצת יותר חזק."))
                q.put(("done", ""))
                return
            q.put(("mode", ("thinking", "מבין מה אמרת...")))
            text = transcribe(brain.cfg, pcm_to_wav(pcm, rate))
            if not text:
                q.put(("err", "לא הבנתי, תנסה שוב?"))
                q.put(("done", ""))
                return
            q.put(("line", "אתה: " + text))
        except FriendlyError as e:
            q.put(("err", str(e)))
            q.put(("done", ""))
            return
        except Exception as e:
            q.put(("err", "משהו השתבש (" + str(e)[:80] + "). נסה שוב."))
            q.put(("done", ""))
            return
        worker_text(text)

    listener = ClapListener(mic_dev, lambda n=2: q.put(("clap", n)), sens) if clap_on else None

    def sync_listener():
        if listener is None:
            return
        want = not st["recording"] and not st["busy"] and st["mode"] == "idle"
        if want and not listener.running:
            st["clap_ok"] = listener.start()
        elif not want and listener.running:
            listener.stop()
            st["clap_ok"] = False

    def on_talk(event=None):
        if st["asleep"]:
            wake()
            return
        if st["mode"] == "speaking":
            brain.player.stop()
            return
        if st["busy"] and not st["recording"]:
            return
        if not st["recording"]:
            if listener is not None:
                listener.stop()
            try:
                brain.player.stop()
                rec.start()
            except FriendlyError as e:
                st["line"] = str(e)
                return
            st["recording"] = True
            set_mode("listening", "מקשיב... לחץ שוב כשסיימת")
        else:
            pcm, rate = rec.stop()
            st["recording"] = False
            st["busy"] = True
            set_mode("thinking", "רגע...")
            threading.Thread(target=worker_audio, args=(pcm, rate), daemon=True).start()

    def on_enter(event=None):
        text = entry.get().strip()
        if not text or st["busy"] or st["recording"] or st["asleep"]:
            return
        entry.delete(0, "end")
        st["line"] = "אתה: " + text
        st["busy"] = True
        set_mode("thinking", "רגע...")
        threading.Thread(target=worker_text, args=(text,), daemon=True).start()

    def quit_app():
        try:
            if listener is not None:
                listener.stop()
            brain.player.stop()
        except Exception:
            pass
        root.destroy()

    def on_click(event):
        if event.x > geo["w"] - 60 and event.y < 50:
            quit_app()
            return
        d = math.hypot(event.x - geo["cx"], event.y - geo["cy"])
        if d <= geo["R"] * 1.4:
            on_talk()

    def toggle_fs(event=None):
        st["fs"] = not st["fs"]
        root.attributes("-fullscreen", st["fs"])

    def on_space(event):
        if root.focus_get() is entry:
            return
        on_talk()
        return "break"

    def poll():
        try:
            while True:
                kind, val = q.get_nowait()
                if kind == "mode":
                    set_mode(*val)
                elif kind == "line":
                    st["line"] = val
                elif kind == "pulse":
                    add_pulse()
                elif kind == "clap":
                    if st["asleep"]:
                        if val >= 3:  # triple clap wakes him
                            wake(True)
                    elif val == 2 and st["mode"] == "idle" and not st["busy"] and not st["recording"]:
                        sleep_now()  # double clap puts him to sleep
                elif kind == "err":
                    st["line"] = val
                    st["mode"] = "idle"
                elif kind == "done":
                    st["busy"] = False
                    set_mode("idle", STATUS_SLEEP if st["asleep"] else STATUS_READY)
        except queue.Empty:
            pass
        sync_listener()
        root.after(100, poll)

    canvas.bind("<Button-1>", on_click)
    root.bind("<space>", on_space)
    root.bind("<Escape>", toggle_fs)
    root.bind("<F11>", toggle_fs)
    entry.bind("<Return>", on_enter)
    root.protocol("WM_DELETE_WINDOW", quit_app)
    st["line"] = "" if st["asleep"] else "היי אחי, אני כאן. לחץ על העיגול, או מחא כף פעמיים כדי לשים אותי לישון."
    poll()
    level_tick()
    frame()
    root.mainloop()


# ---------------------------------------------------------------- כלי עזר


def list_mics():
    """Console output is ASCII only (Hebrew shows as boxes in cmd). Details go to mics.txt (UTF-8)."""
    import sounddevice as sd
    import array
    import math

    lines = []
    devs = list(enumerate(sd.query_devices()))
    try:
        apis = sd.query_hostapis()
    except Exception:
        apis = []
    ins = [(i, d) for i, d in devs if d.get("max_input_channels", 0) > 0]
    print("Found %d input devices. Testing each one for 4 seconds." % len(ins))
    print("SPEAK LOUDLY AND CONTINUOUSLY NOW (count 1,2,3...)")
    peaks = {}
    streams = {}

    def make_cb(i):
        def cb(indata, frames, t, status):
            a = array.array("h")
            a.frombytes(bytes(indata))
            m = max((abs(x) for x in a), default=0)
            if m > peaks.get(i, 0):
                peaks[i] = m
        return cb

    errs = {}
    for i, d in ins:
        peaks[i] = 0
        opened = False
        for rate in (16000, int(d.get("default_samplerate") or 44100)):
            try:
                st = sd.RawInputStream(samplerate=rate, channels=1, dtype="int16", device=i, callback=make_cb(i))
                st.start()
                streams[i] = st
                opened = True
                break
            except Exception as e:
                errs[i] = str(e)[:100]
        if not opened:
            peaks[i] = -1
    time.sleep(4)
    for st in streams.values():
        try:
            st.stop()
            st.close()
        except Exception:
            pass

    lines.append("Jarvis microphone test")
    lines.append("")
    best = None
    for i, d in ins:
        api = ""
        try:
            api = apis[d["hostapi"]]["name"]
        except Exception:
            pass
        pk = peaks.get(i, 0)
        status = "COULD NOT OPEN: " + errs.get(i, "") if pk < 0 else "volume heard: %d" % pk
        lines.append("%d: %s  [%s]  %s" % (i, d["name"], api, status))
        if pk > 0 and (best is None or pk > best[1]):
            best = (i, pk, d["name"])
    try:
        default_in = sd.default.device[0]
    except Exception:
        default_in = None
    lines.append("")
    lines.append("Windows default input device number: %s" % default_in)
    if best is not None and best[1] >= 300:
        lines.append("BEST MICROPHONE: %d (%s), volume %d" % (best[0], best[2], best[1]))
        cfgp = os.path.join(BASE_DIR, "config.env")
        try:
            with open(cfgp, encoding="utf-8-sig") as f:
                old = f.read().splitlines()
        except FileNotFoundError:
            old = []
        out = [l for l in old if not l.strip().upper().startswith("MIC_DEVICE")]
        out.append("MIC_DEVICE=%d" % best[0])
        with open(cfgp, "w", encoding="utf-8") as f:
            f.write("\n".join(out) + "\n")
        lines.append("Saved MIC_DEVICE=%d into config.env. Now start Jarvis again." % best[0])
        print()
        print("DONE. Best microphone: number %d. Saved it. Start Jarvis again." % best[0])
    else:
        lines.append("NO MICROPHONE HEARD ANYTHING. Check Windows Settings > Privacy > Microphone,")
        lines.append("allow desktop apps, and make sure the mic is not muted.")
        print()
        print("DONE, but no microphone heard anything. Open mics.txt and send it to Kenny.")
    path = os.path.join(BASE_DIR, "mics.txt")
    with open(path, "w", encoding="utf-8-sig") as f:
        f.write("\n".join(lines) + "\n")
    print("Details saved in mics.txt (next to this file). Open it with Notepad.")


def selftest():
    b = Brain()
    print("LLM:", b.ask("תגיד שלום בקצרה"))
    p = os.path.join(b.tmpdir, "t.mp3")
    synth_to_file(b.cfg, "שלום אחי, אני ג'רוויס", p)
    print("TTS bytes:", os.path.getsize(p))


if __name__ == "__main__":
    if "--list-mics" in sys.argv:
        list_mics()
        input("\nPress Enter to close")
    elif "--selftest" in sys.argv:
        selftest()
    else:
        run_gui()
