import asyncio
import os
import subprocess
import sys
import threading
import tkinter as tk
from collections import deque
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from checker import CheckerStats, RobloxUsernameChecker
from generator import (
    PATTERN_PRESETS,
    count_bruteforce,
    count_pattern,
    count_words_and_numbers,
    gen_bruteforce,
    gen_pattern,
    gen_words_and_numbers,
    load_words,
)

APP_DIR = Path(__file__).resolve().parent
OUTPUT_FILE = APP_DIR / "available_usernames.txt"
STATE_FILE = APP_DIR / "checkpoint.json"
DEFAULT_DICT = "/usr/share/dict/words"
MAX_LOG_LINES = 500

# Dark theme palette
BG_ROOT = "#12151c"
BG_CARD = "#1a1f29"
BG_INPUT = "#0f131a"
BORDER = "#2b3344"
FG_TEXT = "#e6edf3"
FG_MUTED = "#8b949e"
ACCENT_GREEN = "#2ea043"
ACCENT_GREEN_HOVER = "#3fb950"
ACCENT_RED = "#da3633"
ACCENT_BLUE = "#388bfd"


class UsernameFinderApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Roblox Rare Username Finder")
        self.root.geometry("940x720")
        self.root.minsize(800, 620)
        self.root.configure(bg=BG_ROOT)

        self.checker: RobloxUsernameChecker | None = None
        self.worker_thread: threading.Thread | None = None
        self.is_running = False
        self.estimated_total = 0

        self._log_lock = threading.Lock()
        self._pending_logs: deque[tuple[str, str]] = deque()
        self._pending_found: deque[str] = deque()

        self._setup_styles()
        self._build_ui()
        self._update_combo_preview()
        self.root.after(100, self._flush_ui)

    def _setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")

        style.configure(".", background=BG_ROOT, foreground=FG_TEXT, font=("Segoe UI", 10))
        style.configure("TFrame", background=BG_ROOT)
        style.configure("Card.TFrame", background=BG_CARD)
        style.configure("TLabel", background=BG_ROOT, foreground=FG_TEXT)
        style.configure("Card.TLabel", background=BG_CARD, foreground=FG_TEXT)
        style.configure("Muted.TLabel", background=BG_CARD, foreground=FG_MUTED, font=("Segoe UI", 9))
        style.configure("Title.TLabel", background=BG_ROOT, foreground=FG_TEXT, font=("Segoe UI", 15, "bold"))
        style.configure("Subtitle.TLabel", background=BG_ROOT, foreground=FG_MUTED, font=("Segoe UI", 9))
        style.configure("StatNum.TLabel", background=BG_CARD, foreground=FG_TEXT, font=("Segoe UI", 14, "bold"))
        style.configure("StatGreen.TLabel", background=BG_CARD, foreground=ACCENT_GREEN_HOVER, font=("Segoe UI", 14, "bold"))

        style.configure(
            "TLabelframe",
            background=BG_CARD,
            foreground=FG_TEXT,
            bordercolor=BORDER,
            lightcolor=BORDER,
            darkcolor=BORDER,
        )
        style.configure("TLabelframe.Label", background=BG_CARD, foreground=FG_MUTED, font=("Segoe UI", 9, "bold"))

        style.configure(
            "TNotebook",
            background=BG_ROOT,
            bordercolor=BORDER,
            tabmargins=[0, 0, 0, 0],
        )
        style.configure(
            "TNotebook.Tab",
            background=BG_CARD,
            foreground=FG_MUTED,
            padding=[14, 7],
            font=("Segoe UI", 9, "bold"),
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", BORDER)],
            foreground=[("selected", FG_TEXT)],
        )

        style.configure(
            "TEntry",
            fieldbackground=BG_INPUT,
            foreground=FG_TEXT,
            insertcolor=FG_TEXT,
            bordercolor=BORDER,
        )
        style.configure(
            "TSpinbox",
            fieldbackground=BG_INPUT,
            foreground=FG_TEXT,
            background=BG_CARD,
            bordercolor=BORDER,
            arrowcolor=FG_TEXT,
        )
        style.map(
            "TSpinbox",
            fieldbackground=[("disabled", "#141923")],
            foreground=[("disabled", "#9aa4b2")],
        )
        style.configure(
            "TCombobox",
            fieldbackground=BG_INPUT,
            foreground=FG_TEXT,
            background=BG_CARD,
            bordercolor=BORDER,
            arrowcolor=FG_TEXT,
        )
        style.map("TCombobox", fieldbackground=[("readonly", BG_INPUT)], foreground=[("readonly", FG_TEXT)])

        style.configure("TCheckbutton", background=BG_CARD, foreground=FG_TEXT)
        style.map("TCheckbutton", background=[("active", BG_CARD)])
        style.configure("TRadiobutton", background=BG_CARD, foreground=FG_TEXT)
        style.map("TRadiobutton", background=[("active", BG_CARD)])

        style.configure(
            "TButton",
            background=BORDER,
            foreground=FG_TEXT,
            bordercolor=BORDER,
            padding=[10, 5],
            font=("Segoe UI", 9, "bold"),
        )
        style.map("TButton", background=[("active", "#3a455b")])

        style.configure(
            "Start.TButton",
            background=ACCENT_GREEN,
            foreground="#ffffff",
            padding=[16, 6],
            font=("Segoe UI", 10, "bold"),
        )
        style.map("Start.TButton", background=[("active", ACCENT_GREEN_HOVER), ("disabled", "#1f3a27")])

        style.configure(
            "Stop.TButton",
            background=ACCENT_RED,
            foreground="#ffffff",
            padding=[14, 6],
            font=("Segoe UI", 10, "bold"),
        )
        style.map("Stop.TButton", background=[("active", "#f85149"), ("disabled", "#3b2326")])

        style.configure(
            "Horizontal.TProgressbar",
            troughcolor=BG_INPUT,
            background=ACCENT_BLUE,
            bordercolor=BORDER,
            lightcolor=ACCENT_BLUE,
            darkcolor=ACCENT_BLUE,
        )

    def _build_ui(self):
        main = ttk.Frame(self.root, padding=14)
        main.pack(fill=tk.BOTH, expand=True)

        # --- Header ---
        header = ttk.Frame(main)
        header.pack(fill=tk.X, pady=(0, 10))

        title_col = ttk.Frame(header)
        title_col.pack(side=tk.LEFT)
        ttk.Label(title_col, text="Roblox Rare Username Finder", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(
            title_col,
            text="Pipelined 2-Stage Scanner  •  Adaptive Rate Control  •  Real-Time Log",
            style="Subtitle.TLabel",
        ).pack(anchor=tk.W)

        self.cooldown_badge = tk.Label(
            header,
            text="COOLDOWN: 0.0s",
            bg=BG_CARD,
            fg=FG_MUTED,
            font=("Segoe UI", 9, "bold"),
            padx=10,
            pady=4,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        self.cooldown_badge.pack(side=tk.RIGHT, anchor=tk.CENTER, padx=(0, 8))

        self.status_badge = tk.Label(
            header,
            text="IDLE",
            bg=BORDER,
            fg=FG_TEXT,
            font=("Segoe UI", 9, "bold"),
            padx=12,
            pady=4,
        )
        self.status_badge.pack(side=tk.RIGHT, anchor=tk.CENTER)

        # --- Mode Notebook ---
        self.notebook = ttk.Notebook(main)
        self.notebook.pack(fill=tk.X, pady=(0, 8))
        self.notebook.bind("<<NotebookTabChanged>>", lambda *_: self._update_combo_preview())

        # Tab 1: Pattern Brute-Force
        tab_pattern = ttk.Frame(self.notebook, style="Card.TFrame", padding=12)
        self.notebook.add(tab_pattern, text="  Pattern Brute-Force  ")

        ttk.Label(tab_pattern, text="Preset:", style="Card.TLabel").grid(row=0, column=0, sticky=tk.W, pady=4)
        self.preset_var = tk.StringVar(value="CVCVC (5-letter pronounceable)")
        preset_box = ttk.Combobox(
            tab_pattern,
            textvariable=self.preset_var,
            values=list(PATTERN_PRESETS.keys()),
            state="readonly",
            width=34,
        )
        preset_box.grid(row=0, column=1, sticky=tk.W, padx=(8, 16), pady=4)
        preset_box.bind("<<ComboboxSelected>>", self._on_preset_selected)

        ttk.Label(tab_pattern, text="Pattern:", style="Card.TLabel").grid(row=1, column=0, sticky=tk.W, pady=4)
        self.pattern_var = tk.StringVar(value="CVCVC")
        self.pattern_var.trace_add("write", lambda *_: self._update_combo_preview())
        ttk.Entry(tab_pattern, textvariable=self.pattern_var, width=22).grid(
            row=1, column=1, sticky=tk.W, padx=(8, 16), pady=4
        )
        ttk.Label(
            tab_pattern,
            text="C = Consonant   V = Vowel   L = Letter   D = Digit   _ = Underscore",
            style="Muted.TLabel",
        ).grid(row=1, column=2, sticky=tk.W, pady=4)

        # Tab 2: Raw Brute-Force
        tab_brute = ttk.Frame(self.notebook, style="Card.TFrame", padding=12)
        self.notebook.add(tab_brute, text="  Raw Brute-Force (3–6 chars)  ")

        ttk.Label(tab_brute, text="Length:", style="Card.TLabel").grid(row=0, column=0, sticky=tk.W, pady=4)
        self.length_var = tk.IntVar(value=4)
        self.length_var.trace_add("write", lambda *_: self._update_combo_preview())
        ttk.Spinbox(tab_brute, from_=3, to=6, textvariable=self.length_var, width=6).grid(
            row=0, column=1, sticky=tk.W, padx=(8, 18), pady=4
        )

        self.use_letters_var = tk.BooleanVar(value=True)
        self.use_digits_var = tk.BooleanVar(value=True)
        self.use_under_var = tk.BooleanVar(value=False)
        for var in (self.use_letters_var, self.use_digits_var, self.use_under_var):
            var.trace_add("write", lambda *_: self._update_combo_preview())

        ttk.Checkbutton(tab_brute, text="Letters (a-z)", variable=self.use_letters_var).grid(
            row=0, column=2, padx=8
        )
        ttk.Checkbutton(tab_brute, text="Digits (0-9)", variable=self.use_digits_var).grid(
            row=0, column=3, padx=8
        )
        ttk.Checkbutton(tab_brute, text="Underscore (_)", variable=self.use_under_var).grid(
            row=0, column=4, padx=8
        )

        # Tab 3: Words + Numbers
        tab_words = ttk.Frame(self.notebook, style="Card.TFrame", padding=12)
        self.notebook.add(tab_words, text="  Words + Numbers  ")

        ttk.Label(tab_words, text="Source:", style="Card.TLabel").grid(row=0, column=0, sticky=tk.W, pady=4)
        self.word_source_var = tk.StringVar(value="cvcv")
        self.word_source_var.trace_add("write", lambda *_: self._update_combo_preview())

        ttk.Radiobutton(
            tab_words, text="4-letter CVCV words", variable=self.word_source_var, value="cvcv"
        ).grid(row=0, column=1, sticky=tk.W, padx=8)
        ttk.Radiobutton(
            tab_words, text="Wordlist file:", variable=self.word_source_var, value="file"
        ).grid(row=0, column=2, sticky=tk.W, padx=8)

        default_path = DEFAULT_DICT if Path(DEFAULT_DICT).exists() else ""
        self.wordlist_path_var = tk.StringVar(value=default_path)
        self.wordlist_path_var.trace_add("write", lambda *_: self._update_combo_preview())
        ttk.Entry(tab_words, textvariable=self.wordlist_path_var, width=28).grid(
            row=0, column=3, sticky=tk.W, padx=6
        )
        ttk.Button(tab_words, text="Browse", command=self._browse_wordlist).grid(row=0, column=4, padx=4)

        ttk.Label(tab_words, text="Max Digits:", style="Card.TLabel").grid(row=1, column=0, sticky=tk.W, pady=4)
        self.max_digits_var = tk.IntVar(value=2)
        self.max_digits_var.trace_add("write", lambda *_: self._update_combo_preview())
        ttk.Spinbox(tab_words, from_=0, to=3, textvariable=self.max_digits_var, width=5).grid(
            row=1, column=1, sticky=tk.W, padx=8
        )

        self.include_plain_var = tk.BooleanVar(value=True)
        self.words_under_var = tk.BooleanVar(value=False)
        for var in (self.include_plain_var, self.words_under_var):
            var.trace_add("write", lambda *_: self._update_combo_preview())
        ttk.Checkbutton(tab_words, text="Include plain word", variable=self.include_plain_var).grid(
            row=1, column=2, sticky=tk.W, padx=8
        )
        ttk.Checkbutton(tab_words, text="Also word_num", variable=self.words_under_var).grid(
            row=1, column=3, sticky=tk.W, padx=8
        )

        # --- Controls Bar ---
        ctrl_card = ttk.Frame(main, style="Card.TFrame", padding=10)
        ctrl_card.pack(fill=tk.X, pady=(0, 8))

        ctrl_top = ttk.Frame(ctrl_card, style="Card.TFrame")
        ctrl_top.pack(fill=tk.X)

        self.combo_label = ttk.Label(ctrl_top, text="Candidates: 0", style="Muted.TLabel")
        self.combo_label.pack(side=tk.LEFT, padx=(4, 14))

        self.auto_pc_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            ctrl_top,
            text="Recommended (This PC)",
            variable=self.auto_pc_var,
            command=self._apply_recommended_settings,
        ).pack(side=tk.LEFT, padx=(0, 12))

        ttk.Label(ctrl_top, text="Workers:", style="Card.TLabel").pack(side=tk.LEFT)
        self.concurrency_var = tk.IntVar(value=12)
        self.workers_spin = ttk.Spinbox(
            ctrl_top, from_=2, to=30, textvariable=self.concurrency_var, width=4
        )
        self.workers_spin.pack(side=tk.LEFT, padx=(4, 10))

        ttk.Label(ctrl_top, text="Batch:", style="Card.TLabel").pack(side=tk.LEFT)
        self.batch_var = tk.IntVar(value=100)
        self.batch_spin = ttk.Spinbox(
            ctrl_top, from_=10, to=100, increment=10, textvariable=self.batch_var, width=4
        )
        self.batch_spin.pack(side=tk.LEFT, padx=(4, 10))

        ttk.Label(ctrl_top, text="Delay:", style="Card.TLabel").pack(side=tk.LEFT)
        self.delay_var = tk.DoubleVar(value=0.02)
        self.delay_spin = ttk.Spinbox(
            ctrl_top, from_=0.0, to=2.0, increment=0.01, textvariable=self.delay_var, width=5
        )
        self.delay_spin.pack(side=tk.LEFT, padx=(4, 10))

        self.resume_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(ctrl_top, text="Resume", variable=self.resume_var).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(ctrl_top, text="Start from:", style="Card.TLabel").pack(side=tk.LEFT)
        self.start_from_var = tk.StringVar(value="")
        ttk.Entry(ctrl_top, textvariable=self.start_from_var, width=11).pack(side=tk.LEFT, padx=(4, 10))

        self.stop_btn = ttk.Button(ctrl_top, text="Stop", style="Stop.TButton", command=self.stop, state=tk.DISABLED)
        self.stop_btn.pack(side=tk.RIGHT, padx=(6, 0))

        self.start_btn = ttk.Button(ctrl_top, text="Start Scan", style="Start.TButton", command=self.start)
        self.start_btn.pack(side=tk.RIGHT)

        self.rec_info_var = tk.StringVar(value="")
        ttk.Label(ctrl_card, textvariable=self.rec_info_var, style="Muted.TLabel").pack(
            anchor=tk.W, padx=4, pady=(6, 0)
        )

        self._apply_recommended_settings()

        # --- KPI Stat Cards + Progress ---
        kpi_row = ttk.Frame(main)
        kpi_row.pack(fill=tk.X, pady=(0, 6))

        self.checked_var = tk.StringVar(value="0")
        self.filtered_var = tk.StringVar(value="0")
        self.found_var = tk.StringVar(value="0")
        self.rate_var = tk.StringVar(value="0.0 /s")
        self.delay_live_var = tk.StringVar(value="0.02s | 0.02s")

        self._make_kpi_card(kpi_row, "CHECKED", self.checked_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self._make_kpi_card(kpi_row, "BATCH-FILTERED", self.filtered_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self._make_kpi_card(kpi_row, "AVAILABLE FOUND", self.found_var, green=True).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self._make_kpi_card(kpi_row, "SPEED", self.rate_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self._make_kpi_card(kpi_row, "ADAPTIVE DELAY (S1 | S2)", self.delay_live_var).pack(side=tk.LEFT, fill=tk.X, expand=True)

        prog_row = ttk.Frame(main)
        prog_row.pack(fill=tk.X, pady=(0, 8))
        self.progress = ttk.Progressbar(prog_row, mode="determinate", maximum=100)
        self.progress.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))
        self.last_var = tk.StringVar(value="Last: -")
        ttk.Label(prog_row, textvariable=self.last_var, style="Subtitle.TLabel", width=22, anchor=tk.E).pack(side=tk.RIGHT)

        # --- Split Panes: Live Scan Log + Available Usernames ---
        panes = ttk.PanedWindow(main, orient=tk.HORIZONTAL)
        panes.pack(fill=tk.BOTH, expand=True)

        # Left pane: Live Checked Log
        log_frame = ttk.LabelFrame(panes, text="LIVE SCAN LOG (EVERY CHECKED USERNAME)", padding=8)
        panes.add(log_frame, weight=3)

        log_wrap = ttk.Frame(log_frame, style="Card.TFrame")
        log_wrap.pack(fill=tk.BOTH, expand=True)

        log_scroll = ttk.Scrollbar(log_wrap, orient=tk.VERTICAL)
        self.scan_log = tk.Text(
            log_wrap,
            yscrollcommand=log_scroll.set,
            font=("Monospace", 9),
            bg=BG_INPUT,
            fg=FG_TEXT,
            insertbackground=FG_TEXT,
            relief=tk.FLAT,
            state=tk.DISABLED,
            wrap=tk.NONE,
        )
        self.scan_log.tag_configure("avail", foreground=ACCENT_GREEN_HOVER)
        self.scan_log.tag_configure("unavail", foreground="#d29922")
        self.scan_log.tag_configure("taken", foreground="#7d8590")
        log_scroll.config(command=self.scan_log.yview)
        self.scan_log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        log_btns = ttk.Frame(log_frame, style="Card.TFrame")
        log_btns.pack(fill=tk.X, pady=(6, 0))
        ttk.Button(log_btns, text="Clear Log", command=self._clear_scan_log).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(log_btns, text="Reset Checkpoint", command=self._reset_checkpoint).pack(side=tk.LEFT)

        # Right pane: Available Usernames
        res_frame = ttk.LabelFrame(panes, text=f"AVAILABLE ({OUTPUT_FILE.name})", padding=8)
        panes.add(res_frame, weight=2)

        list_wrap = ttk.Frame(res_frame, style="Card.TFrame")
        list_wrap.pack(fill=tk.BOTH, expand=True)

        res_scroll = ttk.Scrollbar(list_wrap, orient=tk.VERTICAL)
        self.results_list = tk.Listbox(
            list_wrap,
            yscrollcommand=res_scroll.set,
            font=("Monospace", 10, "bold"),
            bg=BG_INPUT,
            fg=ACCENT_GREEN_HOVER,
            selectbackground=ACCENT_BLUE,
            selectforeground="#ffffff",
            relief=tk.FLAT,
            selectmode=tk.EXTENDED,
        )
        res_scroll.config(command=self.results_list.yview)
        self.results_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        res_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        btn_row = ttk.Frame(res_frame, style="Card.TFrame")
        btn_row.pack(fill=tk.X, pady=(6, 0))
        ttk.Button(btn_row, text="Copy Selected", command=self._copy_selected).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_row, text="Copy All", command=self._copy_all).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_row, text="Open File", command=self._open_output_file).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_row, text="Clear", command=lambda: self.results_list.delete(0, tk.END)).pack(side=tk.LEFT)

    def _apply_recommended_settings(self):
        cores = os.cpu_count() or 4
        if self.auto_pc_var.get():
            rec_workers = min(16, max(8, cores * 2))
            self.concurrency_var.set(rec_workers)
            self.batch_var.set(100)
            self.delay_var.set(0.02)
            self.rec_info_var.set(
                f"Recommended for your PC ({cores} cores): Workers = {rec_workers}  •  Batch = 100  •  Start Delay = 0.02s"
            )
            state = tk.DISABLED
        else:
            self.rec_info_var.set(
                f"Custom settings ({cores} cores detected): adjust Workers, Batch, and Delay above."
            )
            state = tk.NORMAL

        for spin in (self.workers_spin, self.batch_spin, self.delay_spin):
            spin.config(state=state)

    def _make_kpi_card(self, parent, title: str, var: tk.StringVar, green: bool = False) -> tk.Frame:
        card = tk.Frame(
            parent,
            bg=BG_CARD,
            padx=12,
            pady=8,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        ttk.Label(card, text=title, style="Muted.TLabel").pack(anchor=tk.W)
        ttk.Label(card, textvariable=var, style="StatGreen.TLabel" if green else "StatNum.TLabel").pack(anchor=tk.W)
        return card

    def _current_mode(self) -> str:
        idx = self.notebook.index(self.notebook.select())
        return ("pattern", "bruteforce", "words_num")[idx]

    def _on_preset_selected(self, _event=None):
        preset_key = self.preset_var.get()
        if preset_key in PATTERN_PRESETS:
            self.pattern_var.set(PATTERN_PRESETS[preset_key])

    def _browse_wordlist(self):
        path = filedialog.askopenfilename(
            title="Select Wordlist", filetypes=[("Text files", "*.txt"), ("All files", "*.*")]
        )
        if path:
            self.wordlist_path_var.set(path)
            self.word_source_var.set("file")

    def _update_combo_preview(self):
        try:
            mode = self._current_mode()
            if mode == "pattern":
                total = count_pattern(self.pattern_var.get())
            elif mode == "bruteforce":
                total = count_bruteforce(
                    self.length_var.get(),
                    self.use_letters_var.get(),
                    self.use_digits_var.get(),
                    self.use_under_var.get(),
                )
            else:
                if self.word_source_var.get() == "cvcv":
                    word_count = count_pattern("CVCV")
                else:
                    p = Path(self.wordlist_path_var.get())
                    word_count = len(load_words(str(p), 3, 10)) if p.is_file() else 0
                total = count_words_and_numbers(
                    word_count,
                    self.max_digits_var.get(),
                    self.include_plain_var.get(),
                    self.words_under_var.get(),
                )
            self.estimated_total = total
            self.combo_label.config(text=f"Candidates: {total:,}")
        except (tk.TclError, ValueError, OSError):
            self.estimated_total = 0
            self.combo_label.config(text="Candidates: -")

    def _build_generator(self):
        mode = self._current_mode()
        if mode == "pattern":
            pattern = self.pattern_var.get().strip()
            gen = gen_pattern(pattern)
            mode_key = f"pattern:{pattern}"
        elif mode == "bruteforce":
            length = self.length_var.get()
            letters = self.use_letters_var.get()
            digits = self.use_digits_var.get()
            underscore = self.use_under_var.get()
            gen = gen_bruteforce(length, letters=letters, digits=digits, underscore=underscore)
            mode_key = f"brute:{length}:{int(letters)}{int(digits)}{int(underscore)}"
        else:
            src = self.word_source_var.get()
            if src == "cvcv":
                base_words = gen_pattern("CVCV")
                src_key = "cvcv"
            else:
                path = self.wordlist_path_var.get().strip()
                base_words = load_words(path, min_len=3, max_len=10)
                src_key = Path(path).name

            max_digits = self.max_digits_var.get()
            plain = self.include_plain_var.get()
            under = self.words_under_var.get()
            gen = gen_words_and_numbers(
                base_words, max_digits=max_digits, include_plain=plain, include_underscore=under
            )
            mode_key = f"words:{src_key}:{max_digits}:{int(plain)}{int(under)}"

        return gen, mode_key

    def _enqueue_checked(self, username: str, result: str):
        with self._log_lock:
            self._pending_logs.append((username, result))

    def _enqueue_found(self, username: str):
        with self._log_lock:
            self._pending_found.append(username)

    def _flush_ui(self):
        logs_batch = []
        found_batch = []
        with self._log_lock:
            while self._pending_logs and len(logs_batch) < 200:
                logs_batch.append(self._pending_logs.popleft())
            if len(self._pending_logs) > MAX_LOG_LINES:
                while len(self._pending_logs) > MAX_LOG_LINES:
                    self._pending_logs.popleft()
            while self._pending_found:
                found_batch.append(self._pending_found.popleft())

        if logs_batch:
            self.scan_log.config(state=tk.NORMAL)
            for username, result in logs_batch:
                if result == "AVAILABLE":
                    tag = "avail"
                elif result.startswith("UNAVAILABLE"):
                    tag = "unavail"
                else:
                    tag = "taken"
                self.scan_log.insert(tk.END, f"{username:<18} -> {result}\n", tag)

            line_count = int(self.scan_log.index("end-1c").split(".")[0])
            if line_count > MAX_LOG_LINES:
                self.scan_log.delete("1.0", f"{line_count - MAX_LOG_LINES}.0")
            self.scan_log.see(tk.END)
            self.scan_log.config(state=tk.DISABLED)

        for name in found_batch:
            self.results_list.insert(tk.END, name)
            self.results_list.see(tk.END)

        if self.checker and self.is_running:
            self._apply_stats(self.checker.stats)

        self.root.after(100, self._flush_ui)

    def _apply_stats(self, stats: CheckerStats):
        status_upper = stats.status.upper()
        if "RATE LIMIT" in status_upper:
            badge_bg = "#9e6a03"
        elif status_upper == "RUNNING":
            badge_bg = ACCENT_GREEN
        elif status_upper == "COMPLETED":
            badge_bg = ACCENT_BLUE
        else:
            badge_bg = BORDER
        self.status_badge.config(text=status_upper, bg=badge_bg)

        if stats.rate_limit_remaining > 0:
            self.cooldown_badge.config(
                text=f"{stats.rate_limit_stage.upper()} WAIT: {stats.rate_limit_remaining:.1f}s",
                bg="#9e6a03",
                fg="#ffffff",
                highlightbackground="#d29922",
            )
        else:
            self.cooldown_badge.config(
                text="COOLDOWN: 0.0s",
                bg=BG_CARD,
                fg=FG_MUTED,
                highlightbackground=BORDER,
            )

        self.checked_var.set(f"{stats.checked:,}")
        self.filtered_var.set(f"{stats.filtered_taken:,}")
        self.found_var.set(f"{stats.found:,}")
        self.rate_var.set(f"{stats.rate:.1f} /s")
        self.delay_live_var.set(f"{stats.s1_delay:.2f}s | {stats.s2_delay:.2f}s")
        self.last_var.set(f"Last: {stats.last_username or '-'}")

        if self.estimated_total > 0:
            pct = min(100.0, (stats.checked / self.estimated_total) * 100.0)
            self.progress["value"] = pct

    def start(self):
        if self.is_running:
            return

        try:
            gen, mode_key = self._build_generator()
            concurrency = int(self.concurrency_var.get())
            batch_size = int(self.batch_var.get())
            delay = float(self.delay_var.get())
        except (tk.TclError, ValueError, FileNotFoundError) as exc:
            messagebox.showerror("Invalid Settings", str(exc))
            return

        self.is_running = True
        self.progress["value"] = 0
        self.start_btn.config(state=tk.DISABLED)
        self.stop_btn.config(state=tk.NORMAL)

        self.checker = RobloxUsernameChecker(
            output_file=OUTPUT_FILE,
            state_file=STATE_FILE,
            concurrency=concurrency,
            batch_size=batch_size,
            request_delay=delay,
            on_checked=self._enqueue_checked,
            on_found=self._enqueue_found,
            on_progress=lambda st: self.root.after(0, self._apply_stats, st),
            on_log=lambda msg: self.root.after(0, self.status_badge.config, {"text": msg.upper()}),
        )

        resume = self.resume_var.get()
        start_from = self.start_from_var.get().strip() or None
        self.worker_thread = threading.Thread(
            target=self._run_async_loop,
            args=(gen, mode_key, resume, start_from),
            daemon=True,
        )
        self.worker_thread.start()

    def _run_async_loop(self, gen, mode_key: str, resume: bool, start_from: str | None):
        try:
            asyncio.run(self.checker.run(gen, mode_key=mode_key, resume=resume, start_from=start_from))
        except Exception as exc:
            self.root.after(0, messagebox.showerror, "Runtime Error", str(exc))
        finally:
            self.root.after(0, self._on_finished)

    def stop(self):
        if self.checker and self.is_running:
            self.checker.stop()
            self.stop_btn.config(state=tk.DISABLED)

    def _on_finished(self):
        self.is_running = False
        self.start_btn.config(state=tk.NORMAL)
        self.stop_btn.config(state=tk.DISABLED)
        if self.checker:
            self._apply_stats(self.checker.stats)

    def _clear_scan_log(self):
        self.scan_log.config(state=tk.NORMAL)
        self.scan_log.delete("1.0", tk.END)
        self.scan_log.config(state=tk.DISABLED)

    def _reset_checkpoint(self):
        if STATE_FILE.exists():
            STATE_FILE.unlink()
            messagebox.showinfo("Checkpoint Cleared", "Saved checkpoint was reset.")
        else:
            messagebox.showinfo("Checkpoint", "No checkpoint file found.")

    def _open_output_file(self):
        OUTPUT_FILE.touch(exist_ok=True)
        if sys.platform.startswith("linux"):
            subprocess.Popen(["xdg-open", str(OUTPUT_FILE)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(OUTPUT_FILE)])
        else:
            subprocess.Popen(["notepad", str(OUTPUT_FILE)])

    def _copy_selected(self):
        sel = self.results_list.curselection()
        if not sel:
            return
        text = "\n".join(self.results_list.get(i) for i in sel)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)

    def _copy_all(self):
        items = self.results_list.get(0, tk.END)
        if not items:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(items))


if __name__ == "__main__":
    root = tk.Tk()
    UsernameFinderApp(root)
    root.mainloop()
