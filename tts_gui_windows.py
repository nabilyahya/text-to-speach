import asyncio
import os
import tempfile
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
import subprocess
import sys
import json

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

PRESETS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tts_presets.json")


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


class TTSApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Edge TTS - Windows GUI")
        self.geometry("920x720")
        self.minsize(860, 620)

        self.preview_path = None
        self.preview_fmt = None

        self.is_busy = False
        self.voices_loaded = False

        # Presets: name -> dict(rate, volume, pitch)
        self.presets = {}
        self.preset_buttons = {}  # name -> (btn, del_btn)

        self._apply_style()
        self._build_ui()
        self._load_presets_from_disk()
        self._render_presets_ui()

        self._set_status("Loading voices (TR/EN/AR only)...")
        threading.Thread(target=self._load_voices_worker, daemon=True).start()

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

        style.configure("Rate.Horizontal.TProgressbar", troughcolor="#E9E9E9", background="#2E7D32")
        style.configure("Vol.Horizontal.TProgressbar", troughcolor="#E9E9E9", background="#1565C0")
        style.configure("Pitch.Horizontal.TProgressbar", troughcolor="#E9E9E9", background="#6A1B9A")

        style.configure("Preset.TButton", padding=(10, 6))
        style.configure("Danger.TButton", padding=(8, 6))

        style.configure("TCombobox", padding=6)

    # -------------------------
    # UI
    # -------------------------
    def _build_ui(self):
        self.grid_rowconfigure(1, weight=1)  # text expands
        self.grid_columnconfigure(0, weight=1)

        # ===== Top Card =====
        top_card = ttk.Labelframe(self, text="Controls", style="Card.TLabelframe")
        top_card.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 8))
        top_card.grid_columnconfigure(1, weight=1)

        # Row 0: Voice + Reload + Format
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

        # Separator
        ttk.Separator(top_card).grid(row=1, column=0, columnspan=5, sticky="ew", pady=(8, 12))

        # Presets row (buttons + save)
        presets_row = ttk.Frame(top_card)
        presets_row.grid(row=2, column=0, columnspan=5, sticky="ew")
        presets_row.grid_columnconfigure(0, weight=1)

        self.presets_wrap = ttk.Frame(presets_row)
        self.presets_wrap.grid(row=0, column=0, sticky="ew")

        right_actions = ttk.Frame(presets_row)
        right_actions.grid(row=0, column=1, sticky="e", padx=(10, 0))

        self.btn_save_preset = ttk.Button(
            right_actions, text="Save Preset", command=self.on_save_preset, style="Primary.TButton"
        )
        self.btn_save_preset.grid(row=0, column=0, sticky="e")

        # Slider area
        sliders = ttk.Frame(top_card)
        sliders.grid(row=3, column=0, columnspan=5, sticky="ew", pady=(10, 0))
        sliders.grid_columnconfigure(1, weight=1)

        # Rate
        self._build_slider_row(
            parent=sliders,
            row=0,
            label="Rate",
            value_fmt=pct_str,
            vmin=-50,
            vmax=50,
            initial=0,
            bar_style="Rate.Horizontal.TProgressbar",
            out_vars_prefix="rate",
        )

        # Volume
        self._build_slider_row(
            parent=sliders,
            row=1,
            label="Volume",
            value_fmt=pct_str,
            vmin=-50,
            vmax=50,
            initial=0,
            bar_style="Vol.Horizontal.TProgressbar",
            out_vars_prefix="volume",
        )

        # Pitch
        self._build_slider_row(
            parent=sliders,
            row=2,
            label="Pitch",
            value_fmt=hz_str,
            vmin=-30,
            vmax=30,
            initial=0,
            bar_style="Pitch.Horizontal.TProgressbar",
            out_vars_prefix="pitch",
        )

        # ===== Text Card =====
        text_card = ttk.Labelframe(self, text="Text", style="Card.TLabelframe")
        text_card.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 8))
        text_card.grid_rowconfigure(0, weight=1)
        text_card.grid_columnconfigure(0, weight=1)

        self.text = tk.Text(text_card, wrap="word", font=("Segoe UI", 11), undo=True)
        self.text.grid(row=0, column=0, sticky="nsew")

        text_scroll = ttk.Scrollbar(text_card, command=self.text.yview)
        text_scroll.grid(row=0, column=1, sticky="ns")
        self.text.configure(yscrollcommand=text_scroll.set)

        self.text.insert("1.0", "اكتب النص هنا...")

        # ===== Bottom bar =====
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

        self._refresh_meter_bars()

    def _build_slider_row(self, parent, row, label, value_fmt, vmin, vmax, initial, bar_style, out_vars_prefix):
        setattr(self, f"{out_vars_prefix}_var", tk.IntVar(value=initial))

        ttk.Label(parent, text=label, style="TopRow.TLabel").grid(row=row * 2, column=0, sticky="w", pady=(0, 2))

        scale = ttk.Scale(parent, from_=vmin, to=vmax, orient="horizontal")
        scale.set(initial)
        scale.grid(row=row * 2, column=1, sticky="ew", padx=(10, 10), pady=(0, 2))
        setattr(self, f"{out_vars_prefix}_scale", scale)

        vlabel = ttk.Label(parent, text=value_fmt(initial), style="Value.TLabel", width=8)
        vlabel.grid(row=row * 2, column=2, sticky="e", pady=(0, 2))
        setattr(self, f"{out_vars_prefix}_label", vlabel)

        pbar = ttk.Progressbar(parent, orient="horizontal", mode="determinate", maximum=100, style=bar_style)
        pbar.grid(row=row * 2 + 1, column=1, sticky="ew", padx=(10, 10), pady=(0, 10))
        setattr(self, f"{out_vars_prefix}_bar", pbar)

        ptxt = ttk.Label(parent, text="50/100", style="Meter.TLabel", width=8)
        ptxt.grid(row=row * 2 + 1, column=2, sticky="e", pady=(0, 10))
        setattr(self, f"{out_vars_prefix}_bar_label", ptxt)

        def on_change(_):
            v = int(float(scale.get()))
            getattr(self, f"{out_vars_prefix}_var").set(v)
            vlabel.config(text=value_fmt(v))
            self._refresh_meter_bars()

        scale.configure(command=on_change)
        self._refresh_meter_bars()

    # -------------------------
    # Presets
    # -------------------------
    def _load_presets_from_disk(self):
        try:
            if os.path.exists(PRESETS_FILE):
                with open(PRESETS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    # Validate structure
                    cleaned = {}
                    for name, v in data.items():
                        if not isinstance(name, str) or not name.strip():
                            continue
                        if not isinstance(v, dict):
                            continue
                        r = int(v.get("rate", 0))
                        vol = int(v.get("volume", 0))
                        p = int(v.get("pitch", 0))
                        cleaned[name.strip()] = {
                            "rate": clamp_int(r, -50, 50),
                            "volume": clamp_int(vol, -50, 50),
                            "pitch": clamp_int(p, -30, 30),
                        }
                    self.presets = cleaned
        except Exception:
            # ignore corrupted file
            self.presets = {}

    def _save_presets_to_disk(self):
        try:
            with open(PRESETS_FILE, "w", encoding="utf-8") as f:
                json.dump(self.presets, f, ensure_ascii=False, indent=2)
        except Exception as e:
            messagebox.showerror("Save presets failed", f"Error:\n{e}")

    def _render_presets_ui(self):
        # clear existing buttons
        for child in self.presets_wrap.winfo_children():
            child.destroy()
        self.preset_buttons.clear()

        if not self.presets:
            hint = ttk.Label(self.presets_wrap, text="No presets yet. Click “Save Preset” to add.", foreground="#666")
            hint.pack(side="left")
            return

        # make a simple wrap-like layout by using multiple rows if too many
        # We'll just pack left; it will flow horizontally, not wrap, but it's okay.
        # If you want true wrap, we can implement canvas.
        for name in sorted(self.presets.keys(), key=lambda s: s.lower()):
            chip = ttk.Frame(self.presets_wrap)
            chip.pack(side="left", padx=(0, 8), pady=(0, 6))

            btn = ttk.Button(
                chip,
                text=name,
                style="Preset.TButton",
                command=lambda n=name: self.apply_preset(n),
            )
            btn.pack(side="left")

            del_btn = ttk.Button(
                chip,
                text="✕",
                style="Danger.TButton",
                width=3,
                command=lambda n=name: self.delete_preset(n),
            )
            del_btn.pack(side="left", padx=(6, 0))

            self.preset_buttons[name] = (btn, del_btn)

    def on_save_preset(self):
        name = simpledialog.askstring("Save Preset", "Preset name:")
        if not name:
            return
        name = name.strip()
        if not name:
            return

        # overwrite confirm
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

    def apply_preset(self, name: str):
        p = self.presets.get(name)
        if not p:
            return

        # set scales (this will trigger update via callbacks? ttk.Scale command fires on user drag,
        # so we must manually update vars/labels too)
        self.rate_scale.set(p["rate"])
        self.volume_scale.set(p["volume"])
        self.pitch_scale.set(p["pitch"])

        # sync vars + labels
        self.rate_var.set(int(p["rate"]))
        self.volume_var.set(int(p["volume"]))
        self.pitch_var.set(int(p["pitch"]))

        self.rate_label.config(text=pct_str(self.rate_var.get()))
        self.volume_label.config(text=pct_str(self.volume_var.get()))
        self.pitch_label.config(text=hz_str(self.pitch_var.get()))

        self._refresh_meter_bars()
        self._set_status(f"Applied preset: {name}")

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

    # -------------------------
    # meters
    # -------------------------
    def _refresh_meter_bars(self):
        if hasattr(self, "rate_var"):
            rv = self.rate_var.get()
            r100 = norm_to_100(rv, -50, 50)
            self.rate_bar["value"] = r100
            self.rate_bar_label.config(text=f"{r100}/100")

        if hasattr(self, "volume_var"):
            vv = self.volume_var.get()
            v100 = norm_to_100(vv, -50, 50)
            self.volume_bar["value"] = v100
            self.volume_bar_label.config(text=f"{v100}/100")

        if hasattr(self, "pitch_var"):
            pv = self.pitch_var.get()
            p100 = norm_to_100(pv, -30, 30)
            self.pitch_bar["value"] = p100
            self.pitch_bar_label.config(text=f"{p100}/100")

    # -------------------------
    # busy/status
    # -------------------------
    def _set_busy(self, busy: bool):
        self.is_busy = busy
        if busy:
            self.progress.start(10)
            for b in (
                self.btn_generate,
                self.btn_play,
                self.btn_open,
                self.btn_save,
                self.btn_reload,
                self.btn_save_preset,
            ):
                b.config(state="disabled")
        else:
            self.progress.stop()
            self.btn_generate.config(state="normal")
            self.btn_reload.config(state="normal")
            self.btn_save_preset.config(state="normal")

            has_preview = self.preview_path and os.path.exists(self.preview_path)
            self.btn_play.config(state="normal" if has_preview else "disabled")
            self.btn_open.config(state="normal" if has_preview else "disabled")
            self.btn_save.config(state="normal" if has_preview else "disabled")

    def _set_status(self, msg: str):
        self.status_var.set(msg)
        self.update_idletasks()

    # -------------------------
    # voices
    # -------------------------
    def reload_voices(self):
        if self.is_busy:
            return
        self._set_status("Reloading voices (TR/EN/AR only)...")
        threading.Thread(target=self._load_voices_worker, daemon=True).start()

    def _load_voices_worker(self):
        try:
            result = subprocess.run(
                [sys.executable, "-m", "edge_tts", "--list-voices"],
                capture_output=True,
                text=True,
                check=True,
            )

            voices = []
            for line in result.stdout.splitlines():
                s = line.strip()
                if not s:
                    continue
                short = s.split()[0].strip()
                if short.endswith("Neural") and short.startswith(ALLOWED_PREFIXES):
                    voices.append(short)

            names = sorted(set(voices))
            tr = [n for n in names if n.startswith("tr-")]
            en = [n for n in names if n.startswith("en-")]
            ar = [n for n in names if n.startswith("ar-")]
            final = tr + en + ar
            if not final:
                final = DEFAULT_VOICES

            self.after(0, lambda: self._apply_voice_list(final))
        except Exception as e:
            self.after(0, lambda: self._apply_voice_list(DEFAULT_VOICES))
            self.after(0, lambda: self._set_status(f"Voice load fallback (error: {e})"))

    def _apply_voice_list(self, voice_list):
        self.voice_combo.config(values=voice_list)
        cur = self.voice_var.get()
        if cur not in voice_list:
            self.voice_var.set(voice_list[0] if voice_list else DEFAULT_VOICES[0])
        self.voices_loaded = True
        self._set_status(f"Ready (voices: {len(voice_list)})")

    # -------------------------
    # generate / play / save
    # -------------------------
    def on_generate(self):
        if self.is_busy:
            return

        text = self.text.get("1.0", "end").strip()
        if not text:
            messagebox.showwarning("Missing text", "Please enter some text first.")
            return

        voice = self.voice_var.get().strip()
        fmt = self.format_var.get().strip().lower()
        rate = pct_str(self.rate_var.get())
        volume = pct_str(self.volume_var.get())
        pitch = hz_str(self.pitch_var.get())

        self._set_busy(True)
        self._set_status("Converting...")

        threading.Thread(
            target=self._generate_worker,
            args=(text, voice, rate, volume, pitch, fmt),
            daemon=True,
        ).start()

    def _generate_worker(self, text, voice, rate, volume, pitch, fmt):
        try:
            suffix = ".mp3" if fmt == "mp3" else ".wav"
            fd, out_path = tempfile.mkstemp(prefix="edge_tts_preview_", suffix=suffix)
            os.close(fd)

            async def do_tts():
                communicate = edge_tts.Communicate(
                    text=text,
                    voice=voice,
                    rate=rate,
                    volume=volume,
                    pitch=pitch,
                )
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

    def _on_generate_error(self, err):
        self._set_busy(False)
        self._set_status("Failed")
        messagebox.showerror("Conversion failed", f"Error:\n{err}")

    def on_open_preview(self):
        if not self.preview_path or not os.path.exists(self.preview_path):
            messagebox.showwarning("No preview", "Please convert text first.")
            return
        try:
            os.startfile(self.preview_path)
        except Exception as e:
            messagebox.showerror("Open failed", f"Error:\n{e}")

    def on_play(self):
        if not self.preview_path or not os.path.exists(self.preview_path):
            messagebox.showwarning("No preview", "Please convert text first.")
            return
        try:
            os.startfile(self.preview_path)
            self._set_status("Playing in default player...")
        except Exception as e:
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
        except Exception as e:
            messagebox.showerror("Save failed", f"Error:\n{e}")


if __name__ == "__main__":
    app = TTSApp()
    app.mainloop()