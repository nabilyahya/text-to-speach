import asyncio
import os
import tempfile
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
import subprocess
import sys
import json
import inspect
from datetime import datetime
import re

import edge_tts

ALLOWED_PREFIXES = ("tr-", "en-", "ar-")

DEFAULT_VOICES = [
    "tr-TR-AhmetNeural",
    "tr-TR-EmelNeural",
    "en-US-GuyNeural",
    "en-US-JennyNeural",
    "ar-SA-HamedNeural",
    "ar-SA-ZariyahNeural",
]


# -------------------------
# Paths (AppData-safe for EXE)
# -------------------------
def get_app_dir() -> str:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    app_dir = os.path.join(base, "EdgeTTSGUI")
    os.makedirs(app_dir, exist_ok=True)
    return app_dir


APP_DIR = get_app_dir()
PRESETS_FILE = os.path.join(APP_DIR, "tts_presets.json")
SESSION_FILE = os.path.join(APP_DIR, "session.json")
LOG_FILE = os.path.join(APP_DIR, "app.log")


# -------------------------
# Helpers
# -------------------------
def pct_str(v: int) -> str:
    return f"+{v}%" if v >= 0 else f"{v}%"


def hz_str(v: int) -> str:
    return f"+{v}Hz" if v >= 0 else f"{v}Hz"


def norm_to_100(v: int, vmin: int, vmax: int) -> int:
    if vmax == vmin:
        return 0
    x = (v - vmin) / (vmax - vmin)
    x = 0 if x < 0 else (1 if x > 1 else x)
    return int(round(x * 100))


def clamp_int(v: int, vmin: int, vmax: int) -> int:
    return vmin if v < vmin else (vmax if v > vmax else v)


def safe_read_json(path: str, fallback):
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return fallback


def safe_write_json(path: str, data):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def clean_printable_text(input_text: str) -> str:
    s = str(input_text or "")

    s = s.replace("\ufeff", "")
    s = re.sub(r"[\u200B-\u200F\u202A-\u202E]", "", s)
    s = re.sub(r"[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]", "", s)

    s = s.replace("\r\n", "\n").replace("\r", "\n")

    lines = []
    for line in s.split("\n"):
        line = re.sub(r"\s+", " ", line).strip()
        lines.append(line)
    s = "\n".join(lines).strip()

    if s.startswith("'"):
        s = s[1:].strip()

    return s


def ensure_speak_wrapper(text: str) -> str:
    t = (text or "").strip()
    if not t:
        return "<speak></speak>"
    if "<speak" in t.lower():
        return t
    return f"<speak>{t}</speak>"


def now_stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def escape_xml(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def auto_ssml_from_plain(text: str, short_ms=220, long_ms=380) -> str:
    t = clean_printable_text(text)
    if not t:
        return "<speak></speak>"

    t = escape_xml(t)
    t = t.replace("\n", f' <break time="{long_ms}ms"/> ')
    t = re.sub(r'([\.!\?؟])', r'\1 <break time="' + str(long_ms) + r'ms"/>', t)
    t = re.sub(r'([,،;؛:])', r'\1 <break time="' + str(short_ms) + r'ms"/>', t)
    t = re.sub(r"\s{2,}", " ", t).strip()

    return f"<speak>{t}</speak>"


# -------------------------
# App
# -------------------------
class TTSApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Edge TTS - Windows GUI")
        self.geometry("980x760")
        self.minsize(900, 640)

        self.preview_path = None
        self.preview_fmt = None
        self.is_busy = False
        self.voices_loaded = False

        self.all_voices = list(DEFAULT_VOICES)

        self.presets = {}
        self.preset_buttons = {}

        self.session = safe_read_json(SESSION_FILE, {})
        self.favorites = set(self.session.get("favorites", []) or [])
        self.custom_ssml = self.session.get("custom_ssml", "") or ""

        self._apply_style()
        self._build_ui()

        self._load_presets_from_disk()
        self._ensure_default_presets()
        self._render_presets_ui()

        self._restore_session_ui()

        self._set_status("Loading voices (TR/EN/AR only)...")
        threading.Thread(target=self._load_voices_worker, daemon=True).start()

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.log(f"App started. Data dir: {APP_DIR}")

    # -------------------------
    # Logging
    # -------------------------
    def log(self, msg: str):
        line = f"[{now_stamp()}] {msg}"
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

        try:
            if hasattr(self, "log_text") and self.log_text.winfo_exists():
                self.log_text.configure(state="normal")
                self.log_text.insert("end", line + "\n")
                self.log_text.see("end")
                self.log_text.configure(state="disabled")
        except Exception:
            pass

    # -------------------------
    # Style
    # -------------------------
    def _apply_style(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:
            pass

        self.option_add("*Font", ("Segoe UI", 10))

        style.configure("Card.TLabelframe", padding=(12, 10))
        style.configure("Card.TLabelframe.Label", font=("Segoe UI", 10, "bold"))

        style.configure("TopRow.TLabel", font=("Segoe UI", 10, "bold"))
        style.configure("Value.TLabel", font=("Segoe UI", 10))
        style.configure("Meter.TLabel", font=("Segoe UI", 9))

        style.configure("Primary.TButton", padding=(14, 8))
        style.configure("Secondary.TButton", padding=(14, 8))
        style.configure("Preset.TButton", padding=(10, 6))
        style.configure("Danger.TButton", padding=(8, 6))

        style.configure("Rate.Horizontal.TProgressbar", troughcolor="#E9E9E9", background="#2E7D32")
        style.configure("Vol.Horizontal.TProgressbar", troughcolor="#E9E9E9", background="#1565C0")
        style.configure("Pitch.Horizontal.TProgressbar", troughcolor="#E9E9E9", background="#6A1B9A")

        style.configure("TCombobox", padding=6)

    # -------------------------
    # UI
    # -------------------------
    def _build_ui(self):
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        top_card = ttk.Labelframe(self, text="Controls", style="Card.TLabelframe")
        top_card.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 8))
        top_card.grid_columnconfigure(1, weight=1)

        ttk.Label(top_card, text="Voice", style="TopRow.TLabel").grid(row=0, column=0, sticky="w")
        self.voice_var = tk.StringVar(value=DEFAULT_VOICES[0])
        self.voice_combo = ttk.Combobox(
            top_card, textvariable=self.voice_var, values=DEFAULT_VOICES, width=44, state="readonly"
        )
        self.voice_combo.grid(row=0, column=1, sticky="ew", padx=(10, 10), pady=(0, 6))

        self.btn_reload = ttk.Button(top_card, text="Reload", command=self.reload_voices, style="Secondary.TButton")
        self.btn_reload.grid(row=0, column=2, sticky="e", padx=(0, 10), pady=(0, 6))

        ttk.Label(top_card, text="Format", style="TopRow.TLabel").grid(row=0, column=3, sticky="e")
        self.format_var = tk.StringVar(value="mp3")
        self.format_combo = ttk.Combobox(
            top_card, textvariable=self.format_var, values=["mp3", "wav"], width=8, state="readonly"
        )
        self.format_combo.grid(row=0, column=4, sticky="e", pady=(0, 6))

        ttk.Label(top_card, text="Search", style="TopRow.TLabel").grid(row=1, column=0, sticky="w", pady=(0, 6))
        self.voice_search_var = tk.StringVar(value="")
        self.voice_search_entry = ttk.Entry(top_card, textvariable=self.voice_search_var)
        self.voice_search_entry.grid(row=1, column=1, sticky="ew", padx=(10, 10), pady=(0, 6))
        self.voice_search_entry.bind("<KeyRelease>", lambda _e: self._apply_voice_filter())

        fav_actions = ttk.Frame(top_card)
        fav_actions.grid(row=1, column=2, columnspan=3, sticky="e", pady=(0, 6))

        self.fav_only_var = tk.BooleanVar(value=bool(self.session.get("fav_only", False)))
        self.chk_fav_only = ttk.Checkbutton(
            fav_actions, text="Favorites only", variable=self.fav_only_var, command=self._apply_voice_filter
        )
        self.chk_fav_only.grid(row=0, column=0, padx=(0, 10))

        self.btn_toggle_fav = ttk.Button(
            fav_actions, text="★ Toggle Favorite", command=self.toggle_current_voice_favorite, style="Secondary.TButton"
        )
        self.btn_toggle_fav.grid(row=0, column=1)

        ttk.Separator(top_card).grid(row=2, column=0, columnspan=5, sticky="ew", pady=(8, 12))

        presets_row = ttk.Frame(top_card)
        presets_row.grid(row=3, column=0, columnspan=5, sticky="ew")
        presets_row.grid_columnconfigure(0, weight=1)

        self.presets_wrap = ttk.Frame(presets_row)
        self.presets_wrap.grid(row=0, column=0, sticky="ew")

        right_actions = ttk.Frame(presets_row)
        right_actions.grid(row=0, column=1, sticky="e", padx=(10, 0))

        self.btn_save_preset = ttk.Button(
            right_actions, text="Save Preset", command=self.on_save_preset, style="Primary.TButton"
        )
        self.btn_save_preset.grid(row=0, column=0, padx=(0, 8))

        self.btn_reset = ttk.Button(right_actions, text="Reset", command=self.on_reset_sliders, style="Secondary.TButton")
        self.btn_reset.grid(row=0, column=1)

        util_row = ttk.Frame(top_card)
        util_row.grid(row=4, column=0, columnspan=5, sticky="ew", pady=(10, 0))
        util_row.grid_columnconfigure(0, weight=1)

        self.ssml_var = tk.BooleanVar(value=bool(self.session.get("ssml_mode", False)))
        self.chk_ssml = ttk.Checkbutton(util_row, text="SSML mode", variable=self.ssml_var, command=self._on_ssml_toggle)
        self.chk_ssml.grid(row=0, column=0, sticky="w", padx=(0, 10))

        self.auto_ssml_var = tk.BooleanVar(value=bool(self.session.get("auto_ssml", True)))
        self.chk_auto_ssml = ttk.Checkbutton(
            util_row, text="Auto SSML", variable=self.auto_ssml_var, command=self._on_auto_ssml_toggle
        )
        self.chk_auto_ssml.grid(row=0, column=1, sticky="w", padx=(0, 10))

        self.btn_edit_ssml = ttk.Button(util_row, text="Edit SSML...", command=self.on_edit_ssml, style="Secondary.TButton")
        self.btn_edit_ssml.grid(row=0, column=2, sticky="e", padx=(0, 10))

        self.btn_normalize = ttk.Button(util_row, text="Normalize Text", command=self.on_normalize_text, style="Secondary.TButton")
        self.btn_normalize.grid(row=0, column=3, sticky="e")

        sliders = ttk.Frame(top_card)
        sliders.grid(row=5, column=0, columnspan=5, sticky="ew", pady=(10, 0))
        sliders.grid_columnconfigure(1, weight=1)

        self._build_slider_row(sliders, 0, "Rate", pct_str, -50, 50, 0, "Rate.Horizontal.TProgressbar", "rate")
        self._build_slider_row(sliders, 1, "Volume", pct_str, -50, 50, 0, "Vol.Horizontal.TProgressbar", "volume")
        self._build_slider_row(sliders, 2, "Pitch", hz_str, -30, 30, 0, "Pitch.Horizontal.TProgressbar", "pitch")

        self._refresh_meter_bars()

        mid_card = ttk.Labelframe(self, text="Text & Logs", style="Card.TLabelframe")
        mid_card.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 8))
        mid_card.grid_rowconfigure(0, weight=1)
        mid_card.grid_columnconfigure(0, weight=1)

        inner = ttk.Frame(mid_card)
        inner.grid(row=0, column=0, sticky="nsew")
        inner.grid_rowconfigure(0, weight=3)
        inner.grid_rowconfigure(1, weight=1)
        inner.grid_columnconfigure(0, weight=1)

        text_frame = ttk.Frame(inner)
        text_frame.grid(row=0, column=0, sticky="nsew")
        text_frame.grid_rowconfigure(0, weight=1)
        text_frame.grid_columnconfigure(0, weight=1)

        self.text = tk.Text(text_frame, wrap="word", font=("Segoe UI", 11), undo=True)
        self.text.grid(row=0, column=0, sticky="nsew")

        text_scroll = ttk.Scrollbar(text_frame, command=self.text.yview)
        text_scroll.grid(row=0, column=1, sticky="ns")
        self.text.configure(yscrollcommand=text_scroll.set)

        logs_frame = ttk.Labelframe(inner, text="Logs", style="Card.TLabelframe")
        logs_frame.grid(row=1, column=0, sticky="nsew", pady=(10, 0))
        logs_frame.grid_rowconfigure(0, weight=1)
        logs_frame.grid_columnconfigure(0, weight=1)

        self.log_text = tk.Text(logs_frame, height=7, wrap="none", font=("Consolas", 9), state="disabled")
        self.log_text.grid(row=0, column=0, sticky="nsew")

        log_scroll_y = ttk.Scrollbar(logs_frame, command=self.log_text.yview)
        log_scroll_y.grid(row=0, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=log_scroll_y.set)

        bottom = ttk.Frame(self, padding=(12, 10))
        bottom.grid(row=2, column=0, sticky="ew")
        bottom.grid_columnconfigure(4, weight=1)

        self.btn_generate = ttk.Button(bottom, text="Convert (Preview)", command=self.on_generate, style="Primary.TButton")
        self.btn_play = ttk.Button(bottom, text="Play Preview", command=self.on_play, state="disabled", style="Secondary.TButton")
        self.btn_open = ttk.Button(bottom, text="Open File", command=self.on_open_preview, state="disabled", style="Secondary.TButton")
        self.btn_save = ttk.Button(bottom, text="Save As...", command=self.on_save, state="disabled", style="Secondary.TButton")

        self.progress = ttk.Progressbar(bottom, mode="indeterminate")
        self.status_var = tk.StringVar(value="Ready")
        self.status_label = ttk.Label(bottom, textvariable=self.status_var)

        self.btn_generate.grid(row=0, column=0, padx=(0, 8), sticky="w")
        self.btn_play.grid(row=0, column=1, padx=(0, 8), sticky="w")
        self.btn_open.grid(row=0, column=2, padx=(0, 8), sticky="w")
        self.btn_save.grid(row=0, column=3, padx=(0, 14), sticky="w")
        self.progress.grid(row=0, column=4, sticky="ew", padx=(0, 12))
        self.status_label.grid(row=0, column=5, sticky="e")

        if not self.session.get("text"):
            self.text.insert("1.0", "اكتب النص هنا...")

    def _build_slider_row(self, parent, row, label, value_fmt, vmin, vmax, initial, bar_style, out_vars_prefix):
        setattr(self, f"{out_vars_prefix}_var", tk.IntVar(value=initial))

        ttk.Label(parent, text=label, style="TopRow.TLabel").grid(row=row * 2, column=0, sticky="w", pady=(0, 2))

        scale = ttk.Scale(parent, from_=vmin, to=vmax, orient="horizontal")
        scale.set(initial)
        scale.grid(row=row * 2, column=1, sticky="ew", padx=(10, 10), pady=(0, 2))
        setattr(self, f"{out_vars_prefix}_scale", scale)

        vlabel = ttk.Label(parent, text=value_fmt(initial), style="Value.TLabel", width=10)
        vlabel.grid(row=row * 2, column=2, sticky="e", pady=(0, 2))
        setattr(self, f"{out_vars_prefix}_label", vlabel)

        pbar = ttk.Progressbar(parent, orient="horizontal", mode="determinate", maximum=100, style=bar_style)
        pbar.grid(row=row * 2 + 1, column=1, sticky="ew", padx=(10, 10), pady=(0, 10))
        setattr(self, f"{out_vars_prefix}_bar", pbar)

        ptxt = ttk.Label(parent, text="0/100", style="Meter.TLabel", width=10)
        ptxt.grid(row=row * 2 + 1, column=2, sticky="e", pady=(0, 10))
        setattr(self, f"{out_vars_prefix}_bar_label", ptxt)

        def on_change(_):
            v = int(float(scale.get()))
            getattr(self, f"{out_vars_prefix}_var").set(v)
            vlabel.config(text=value_fmt(v))
            self._refresh_meter_bars()

        scale.configure(command=on_change)

    def _refresh_meter_bars(self):
        if hasattr(self, "rate_var") and hasattr(self, "rate_bar") and hasattr(self, "rate_bar_label"):
            rv = int(self.rate_var.get())
            r100 = norm_to_100(rv, -50, 50)
            self.rate_bar["value"] = r100
            self.rate_bar_label.config(text=f"{r100}/100")

        if hasattr(self, "volume_var") and hasattr(self, "volume_bar") and hasattr(self, "volume_bar_label"):
            vv = int(self.volume_var.get())
            v100 = norm_to_100(vv, -50, 50)
            self.volume_bar["value"] = v100
            self.volume_bar_label.config(text=f"{v100}/100")

        if hasattr(self, "pitch_var") and hasattr(self, "pitch_bar") and hasattr(self, "pitch_bar_label"):
            pv = int(self.pitch_var.get())
            p100 = norm_to_100(pv, -30, 30)
            self.pitch_bar["value"] = p100
            self.pitch_bar_label.config(text=f"{p100}/100")

    def _set_busy(self, busy: bool):
        self.is_busy = busy
        buttons = (
            self.btn_generate,
            self.btn_play,
            self.btn_open,
            self.btn_save,
            self.btn_reload,
            self.btn_save_preset,
            self.btn_reset,
            self.btn_normalize,
            self.btn_toggle_fav,
            self.btn_edit_ssml,
        )
        if busy:
            self.progress.start(10)
            for b in buttons:
                b.config(state="disabled")
        else:
            self.progress.stop()
            for b in (
                self.btn_generate,
                self.btn_reload,
                self.btn_save_preset,
                self.btn_reset,
                self.btn_normalize,
                self.btn_toggle_fav,
                self.btn_edit_ssml,
            ):
                b.config(state="normal")

            has_preview = self.preview_path and os.path.exists(self.preview_path)
            self.btn_play.config(state="normal" if has_preview else "disabled")
            self.btn_open.config(state="normal" if has_preview else "disabled")
            self.btn_save.config(state="normal" if has_preview else "disabled")

    def _set_status(self, msg: str):
        self.status_var.set(msg)
        self.update_idletasks()

    def _restore_session_ui(self):
        try:
            geo = self.session.get("geometry")
            if isinstance(geo, str) and "x" in geo:
                self.geometry(geo)

            r = clamp_int(int(self.session.get("rate", 0)), -50, 50)
            v = clamp_int(int(self.session.get("volume", 0)), -50, 50)
            p = clamp_int(int(self.session.get("pitch", 0)), -30, 30)

            self.rate_scale.set(r)
            self.rate_var.set(r)
            self.rate_label.config(text=pct_str(r))

            self.volume_scale.set(v)
            self.volume_var.set(v)
            self.volume_label.config(text=pct_str(v))

            self.pitch_scale.set(p)
            self.pitch_var.set(p)
            self.pitch_label.config(text=hz_str(p))

            fmt = self.session.get("format", "mp3")
            if fmt in ("mp3", "wav"):
                self.format_var.set(fmt)

            voice = self.session.get("voice")
            if isinstance(voice, str) and voice.strip():
                self.voice_var.set(voice.strip())

            q = self.session.get("voice_search", "")
            if isinstance(q, str):
                self.voice_search_var.set(q)

            self.ssml_var.set(bool(self.session.get("ssml_mode", False)))
            self.auto_ssml_var.set(bool(self.session.get("auto_ssml", True)))
            self.fav_only_var.set(bool(self.session.get("fav_only", False)))

            t = self.session.get("text", "")
            if isinstance(t, str) and t.strip():
                self.text.delete("1.0", "end")
                self.text.insert("1.0", t)

            self._apply_voice_filter()
            self._refresh_meter_bars()
            self.log("Session restored.")
        except Exception as e:
            self.log(f"Session restore failed: {e}")

    def _save_session(self):
        try:
            data = {
                "geometry": self.geometry(),
                "voice": self.voice_var.get().strip(),
                "format": self.format_var.get().strip(),
                "rate": int(self.rate_var.get()),
                "volume": int(self.volume_var.get()),
                "pitch": int(self.pitch_var.get()),
                "ssml_mode": bool(self.ssml_var.get()),
                "auto_ssml": bool(self.auto_ssml_var.get()),
                "custom_ssml": self.custom_ssml,
                "voice_search": self.voice_search_var.get(),
                "fav_only": bool(self.fav_only_var.get()),
                "favorites": sorted(list(self.favorites)),
                "text": self.text.get("1.0", "end").rstrip(),
            }
            ok = safe_write_json(SESSION_FILE, data)
            self.log("Session saved." if ok else "Session save failed (write error).")
        except Exception as e:
            self.log(f"Session save failed: {e}")

    def on_close(self):
        self._save_session()
        self.destroy()

    # Presets
    def _load_presets_from_disk(self):
        data = safe_read_json(PRESETS_FILE, {})
        cleaned = {}
        if isinstance(data, dict):
            for name, v in data.items():
                if not isinstance(name, str) or not name.strip():
                    continue
                if not isinstance(v, dict):
                    continue
                r = clamp_int(int(v.get("rate", 0)), -50, 50)
                vol = clamp_int(int(v.get("volume", 0)), -50, 50)
                p = clamp_int(int(v.get("pitch", 0)), -30, 30)
                cleaned[name.strip()] = {"rate": r, "volume": vol, "pitch": p}
        self.presets = cleaned

    def _save_presets_to_disk(self):
        ok = safe_write_json(PRESETS_FILE, self.presets)
        if not ok:
            messagebox.showerror("Save presets failed", "Failed to save presets file.")
        else:
            self.log("Presets saved.")

    def _ensure_default_presets(self):
        if self.presets:
            return
        self.presets = {
            "Normal": {"rate": 0, "volume": 0, "pitch": 0},
            "Deep": {"rate": -10, "volume": +5, "pitch": -10},
            "Energetic": {"rate": +15, "volume": +10, "pitch": +6},
            "Narration": {"rate": -5, "volume": 0, "pitch": -3},
        }
        self._save_presets_to_disk()
        self.log("Default presets created.")

    def _render_presets_ui(self):
        for child in self.presets_wrap.winfo_children():
            child.destroy()

        if not self.presets:
            ttk.Label(self.presets_wrap, text="No presets yet. Click “Save Preset” to add.", foreground="#666").pack(side="left")
            return

        for name in sorted(self.presets.keys(), key=lambda s: s.lower()):
            chip = ttk.Frame(self.presets_wrap)
            chip.pack(side="left", padx=(0, 8), pady=(0, 6))

            ttk.Button(chip, text=name, style="Preset.TButton", command=lambda n=name: self.apply_preset(n)).pack(side="left")
            ttk.Button(chip, text="✕", style="Danger.TButton", width=3, command=lambda n=name: self.delete_preset(n)).pack(side="left", padx=(6, 0))

    def on_save_preset(self):
        name = simpledialog.askstring("Save Preset", "Preset name:")
        if not name:
            return
        name = name.strip()
        if not name:
            return
        if name in self.presets:
            ok = messagebox.askyesno("Overwrite?", f"Preset '{name}' already exists. Overwrite?")
            if not ok:
                return

        self.presets[name] = {
            "rate": int(self.rate_var.get()),
            "volume": int(self.volume_var.get()),
            "pitch": int(self.pitch_var.get()),
        }
        self._save_presets_to_disk()
        self._render_presets_ui()
        self._set_status(f"Preset saved: {name}")
        self.log(f"Preset saved: {name}")

    def apply_preset(self, name: str):
        p = self.presets.get(name)
        if not p:
            return
        r = clamp_int(int(p["rate"]), -50, 50)
        v = clamp_int(int(p["volume"]), -50, 50)
        pi = clamp_int(int(p["pitch"]), -30, 30)

        self.rate_scale.set(r); self.rate_var.set(r); self.rate_label.config(text=pct_str(r))
        self.volume_scale.set(v); self.volume_var.set(v); self.volume_label.config(text=pct_str(v))
        self.pitch_scale.set(pi); self.pitch_var.set(pi); self.pitch_label.config(text=hz_str(pi))

        self._refresh_meter_bars()
        self._set_status(f"Applied preset: {name}")
        self.log(f"Applied preset: {name} -> rate={r}, volume={v}, pitch={pi}")

    def delete_preset(self, name: str):
        if name not in self.presets:
            return
        ok = messagebox.askyesno("Delete preset?", f"Delete preset '{name}'?")
        if not ok:
            return
        self.presets.pop(name, None)
        self._save_presets_to_disk()
        self._render_presets_ui()
        self._set_status(f"Deleted preset: {name}")
        self.log(f"Deleted preset: {name}")

    def on_reset_sliders(self):
        self.rate_scale.set(0); self.rate_var.set(0); self.rate_label.config(text=pct_str(0))
        self.volume_scale.set(0); self.volume_var.set(0); self.volume_label.config(text=pct_str(0))
        self.pitch_scale.set(0); self.pitch_var.set(0); self.pitch_label.config(text=hz_str(0))
        self._refresh_meter_bars()
        self._set_status("Reset: rate/volume/pitch = 0")
        self.log("Reset sliders.")

    def _on_ssml_toggle(self):
        self._set_status("SSML mode ON" if self.ssml_var.get() else "SSML mode OFF")
        self.log(f"SSML mode set to: {bool(self.ssml_var.get())}")

    def _on_auto_ssml_toggle(self):
        self._set_status("Auto SSML ON" if self.auto_ssml_var.get() else "Auto SSML OFF")
        self.log(f"Auto SSML set to: {bool(self.auto_ssml_var.get())}")

    def on_edit_ssml(self):
        plain = self.text.get("1.0", "end").rstrip()
        generated = auto_ssml_from_plain(plain)
        initial = self.custom_ssml.strip() or generated

        win = tk.Toplevel(self)
        win.title("Edit SSML")
        win.geometry("760x520")
        win.minsize(640, 420)

        win.grid_rowconfigure(0, weight=1)
        win.grid_columnconfigure(0, weight=1)

        top = ttk.Frame(win, padding=10)
        top.grid(row=0, column=0, sticky="nsew")
        top.grid_rowconfigure(1, weight=1)
        top.grid_columnconfigure(0, weight=1)

        ttk.Label(top, text="Edit SSML here. (Must include <speak> ... </speak>)").grid(row=0, column=0, sticky="w")

        ssml_box = tk.Text(top, wrap="word", font=("Consolas", 10))
        ssml_box.grid(row=1, column=0, sticky="nsew", pady=(8, 8))
        ssml_box.insert("1.0", initial)

        sc = ttk.Scrollbar(top, command=ssml_box.yview)
        sc.grid(row=1, column=1, sticky="ns", pady=(8, 8))
        ssml_box.configure(yscrollcommand=sc.set)

        btns = ttk.Frame(top)
        btns.grid(row=2, column=0, sticky="ew")

        def use_generated():
            ssml_box.delete("1.0", "end")
            ssml_box.insert("1.0", generated)

        def clear_custom():
            self.custom_ssml = ""
            self._set_status("Custom SSML cleared (will use Auto SSML).")
            self.log("Custom SSML cleared.")
            win.destroy()

        def save_and_close():
            val = ssml_box.get("1.0", "end").strip()
            if "<speak" not in val.lower():
                ok = messagebox.askyesno("Missing <speak>", "SSML does not include <speak>. Wrap automatically?")
                if ok:
                    val = ensure_speak_wrapper(val)
                else:
                    return
            self.custom_ssml = val
            self._set_status("Custom SSML saved.")
            self.log("Custom SSML saved (edited).")
            win.destroy()

        ttk.Button(btns, text="Use Auto Generated", command=use_generated, style="Secondary.TButton").pack(side="left")
        ttk.Button(btns, text="Clear Custom", command=clear_custom, style="Secondary.TButton").pack(side="left", padx=(10, 0))
        ttk.Button(btns, text="Save", command=save_and_close, style="Primary.TButton").pack(side="right")

    def toggle_current_voice_favorite(self):
        v = self.voice_var.get().strip()
        if not v:
            return
        if v in self.favorites:
            self.favorites.remove(v)
            self._set_status(f"Removed from favorites: {v}")
            self.log(f"Favorite removed: {v}")
        else:
            self.favorites.add(v)
            self._set_status(f"Added to favorites: {v}")
            self.log(f"Favorite added: {v}")
        self._apply_voice_filter()

    def _apply_voice_filter(self):
        q = (self.voice_search_var.get() or "").strip().lower()
        fav_only = bool(self.fav_only_var.get())

        base = self.all_voices[:] if self.all_voices else DEFAULT_VOICES[:]
        if fav_only:
            base = [x for x in base if x in self.favorites]
        if q:
            base = [x for x in base if q in x.lower()]

        if not base:
            base = DEFAULT_VOICES[:]

        current = self.voice_var.get().strip()
        self.voice_combo.config(values=base)
        if current not in base:
            self.voice_var.set(base[0])

    def on_normalize_text(self):
        raw = self.text.get("1.0", "end").rstrip()
        cleaned = clean_printable_text(raw)
        self.text.delete("1.0", "end")
        self.text.insert("1.0", cleaned)
        self._set_status("Text normalized.")
        self.log("Text normalized.")

    def reload_voices(self):
        if self.is_busy:
            return
        self._set_status("Reloading voices (TR/EN/AR only)...")
        self.log("Reload voices requested.")
        threading.Thread(target=self._load_voices_worker, daemon=True).start()

    # ✅ FIXED: no subprocess (EXE-safe)
    def _load_voices_worker(self):
        try:
            async def fetch():
                vm = await edge_tts.VoicesManager.create()
                out = []
                for v in vm.voices:
                    short = (v.get("ShortName") or "").strip()
                    if short.endswith("Neural") and short.startswith(ALLOWED_PREFIXES):
                        out.append(short)
                return out

            voices = asyncio.run(fetch())

            names = sorted(set(voices))
            tr = [n for n in names if n.startswith("tr-")]
            en = [n for n in names if n.startswith("en-")]
            ar = [n for n in names if n.startswith("ar-")]
            final = tr + en + ar
            if not final:
                final = DEFAULT_VOICES[:]

            self.after(0, lambda: self._apply_voice_list(final))
        except Exception as e:
            self.after(0, lambda: self._apply_voice_list(DEFAULT_VOICES[:]))
            self.after(0, lambda: self._set_status(f"Voice load fallback (error: {e})"))
            self.after(0, lambda: self.log(f"Voice load failed, fallback. Error: {e}"))

    def _apply_voice_list(self, voice_list):
        self.all_voices = voice_list[:]
        self.voice_combo.config(values=self.all_voices)

        cur = self.voice_var.get().strip()
        if not (cur and cur in self.all_voices):
            self.voice_var.set(self.all_voices[0] if self.all_voices else DEFAULT_VOICES[0])

        self.voices_loaded = True
        self._apply_voice_filter()
        self._set_status(f"Ready (voices: {len(self.all_voices)})")
        self.log(f"Voices loaded: {len(self.all_voices)}")

    def on_generate(self):
        if self.is_busy:
            return

        raw = self.text.get("1.0", "end").strip()
        if not raw:
            messagebox.showwarning("Missing text", "Please enter some text first.")
            return

        voice = self.voice_var.get().strip()
        fmt = self.format_var.get().strip().lower()
        rate = pct_str(int(self.rate_var.get()))
        volume = pct_str(int(self.volume_var.get()))
        pitch = hz_str(int(self.pitch_var.get()))

        ssml_mode = bool(self.ssml_var.get())
        auto_ssml = bool(self.auto_ssml_var.get())

        if not ssml_mode:
            text_for_tts = clean_printable_text(raw)
            using_ssml = False
        else:
            using_ssml = True
            if (self.custom_ssml or "").strip():
                text_for_tts = ensure_speak_wrapper(self.custom_ssml.strip())
            else:
                if auto_ssml:
                    text_for_tts = auto_ssml_from_plain(raw)
                else:
                    text_for_tts = ensure_speak_wrapper(raw)

        self._set_busy(True)
        self._set_status("Converting...")
        self.log(
            f"Convert start: voice={voice}, fmt={fmt}, rate={rate}, volume={volume}, pitch={pitch}, "
            f"ssml_mode={ssml_mode}, using_ssml={using_ssml}, auto_ssml={auto_ssml}, custom_ssml={'yes' if (self.custom_ssml or '').strip() else 'no'}"
        )

        threading.Thread(
            target=self._generate_worker,
            args=(text_for_tts, voice, rate, volume, pitch, fmt, using_ssml),
            daemon=True,
        ).start()

    def _generate_worker(self, text, voice, rate, volume, pitch, fmt, using_ssml: bool):
        try:
            suffix = ".mp3" if fmt == "mp3" else ".wav"
            fd, out_path = tempfile.mkstemp(prefix="edge_tts_preview_", suffix=suffix)
            os.close(fd)

            async def do_tts():
                kwargs = dict(voice=voice, rate=rate, volume=volume, pitch=pitch)

                params = {}
                try:
                    params = inspect.signature(edge_tts.Communicate).parameters
                except Exception:
                    params = {}

                if using_ssml:
                    if "ssml" in params:
                        communicate = edge_tts.Communicate(ssml=text, **kwargs)
                    else:
                        communicate = edge_tts.Communicate(text=text, **kwargs)
                else:
                    communicate = edge_tts.Communicate(text=text, **kwargs)

                await communicate.save(out_path)

            asyncio.run(do_tts())

            old = self.preview_path
            self.preview_path = out_path
            self.preview_fmt = fmt

            if old and old != out_path:
                try:
                    os.remove(old)
                except Exception:
                    pass

            self.after(0, self._on_generate_success)
        except Exception as e:
            self.after(0, lambda: self._on_generate_error(str(e)))

    def _on_generate_success(self):
        self._set_busy(False)
        self._set_status(f"Preview ready ({(self.preview_fmt or '').upper()}). Play/Open/Save are ready.")
        self.log("Convert success: preview ready.")

    def _on_generate_error(self, err):
        self._set_busy(False)
        self._set_status("Failed")
        self.log(f"Convert failed: {err}")
        messagebox.showerror("Conversion failed", f"Error:\n{err}")

    def on_open_preview(self):
        if not self.preview_path or not os.path.exists(self.preview_path):
            messagebox.showwarning("No preview", "Please convert text first.")
            return
        try:
            os.startfile(self.preview_path)
            self.log(f"Open preview: {self.preview_path}")
        except Exception as e:
            self.log(f"Open failed: {e}")
            messagebox.showerror("Open failed", f"Error:\n{e}")

    def on_play(self):
        if not self.preview_path or not os.path.exists(self.preview_path):
            messagebox.showwarning("No preview", "Please convert text first.")
            return
        try:
            os.startfile(self.preview_path)
            self._set_status("Playing in default player...")
            self.log("Play preview (default player).")
        except Exception as e:
            self.log(f"Play failed: {e}")
            messagebox.showerror("Play failed", f"Error:\n{e}")

    def on_save(self):
        if not self.preview_path or not os.path.exists(self.preview_path):
            messagebox.showwarning("No preview", "Please convert text first.")
            return

        fmt = (self.preview_fmt or self.format_var.get()).strip().lower()
        ext = ".mp3" if fmt == "mp3" else ".wav"

        file_path = filedialog.asksaveasfilename(
            defaultextension=ext,
            filetypes=[("Audio", f"*{ext}"), ("All files", "*.*")],
            title="Save audio as",
        )
        if not file_path:
            return

        try:
            with open(self.preview_path, "rb") as src, open(file_path, "wb") as dst:
                dst.write(src.read())
            self._set_status(f"Saved: {file_path}")
            self.log(f"Saved file: {file_path}")
        except Exception as e:
            self.log(f"Save failed: {e}")
            messagebox.showerror("Save failed", f"Error:\n{e}")


if __name__ == "__main__":
    app = TTSApp()
    app.mainloop()