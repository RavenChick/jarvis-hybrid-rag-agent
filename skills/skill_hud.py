import os
import datetime
import math
import queue
import threading
import tkinter as tk
from tkinter import scrolledtext
from pathlib import Path

# Очереди для безопасного обмена данными между главным потоком звука и потоком GUI
_gui_queue = queue.Queue()
_cmd_callback = None
_action_callbacks = {}
_hud_thread = None
_is_visible = False

BG_MAIN = "#080c14"
BG_PANEL = "#0d1522"
BG_INPUT = "#131f33"
CYAN = "#00e5ff"
CYAN_DIM = "#006070"
TEXT_COLOR = "#e2f1ff"
USER_COLOR = "#5ce1e6"
JARVIS_COLOR = "#00e5ff"
SYS_COLOR = "#6c809a"

STATE_COLORS = {
    "IDLE": ("#00e5ff", "#004d61", "ONLINE // ОЖИДАНИЕ"),
    "LISTEN": ("#00ff88", "#005c32", "MIC ACTIVE // СЛУШАЮ"),
    "THINK": ("#ffaa00", "#664400", "PROCESSING // АНАЛИЗ"),
    "SPEAK": ("#33bbff", "#005580", "VOICE OUT // РЕЧЬ"),
    "MUTED": ("#ff4d6d", "#5c1020", "MIC MUTED // ТОЛЬКО F9"),
}


class JarvisHUD:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("J.A.R.V.I.S. HUD")
        self.root.configure(bg=BG_MAIN)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.94)
        self.root.overrideredirect(True)  # Убираем стандартную рамку Windows

        # Размещаем в правом нижнем углу основного экрана
        w, h = 520, 560
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = sw - w - 30
        y = sh - h - 70
        self.root.geometry(f"{w}x{h}+{x}+{y}")

        self.state = "IDLE"
        self.mic_muted = False
        self.root.bind("<Escape>", lambda e: self.hide_window())
        self.phase = 0.0
        self.chat_log_lines = []
        self._drag_x = 0
        self._drag_y = 0

        self._build_ui()
        self._build_mute_badge(sw, sh)
        self.root.withdraw()  # При старте скрыто, открывается по F10
        self._animate_reactor()
        self._poll_queue()

    def _build_ui(self):
        # Внешняя тонкая неоновая рамка
        self.border_frame = tk.Frame(self.root, bg=CYAN_DIM, bd=1)
        self.border_frame.pack(fill=tk.BOTH, expand=True, padx=1, pady=1)

        self.main_frame = tk.Frame(self.border_frame, bg=BG_MAIN)
        self.main_frame.pack(fill=tk.BOTH, expand=True)

        # --- ШАПКА ОКНА (Перетаскиваемая) ---
        header = tk.Frame(self.main_frame, bg=BG_PANEL, height=34)
        header.pack(fill=tk.X)
        header.bind("<ButtonPress-1>", self._start_move)
        header.bind("<B1-Motion>", self._on_move)

        title_lbl = tk.Label(
            header, text="❖ J.A.R.V.I.S. // MARK III HUD",
            bg=BG_PANEL, fg=CYAN, font=("Consolas", 10, "bold")
        )
        title_lbl.pack(side=tk.LEFT, padx=10, pady=6)
        title_lbl.bind("<ButtonPress-1>", self._start_move)
        title_lbl.bind("<B1-Motion>", self._on_move)

        close_btn = tk.Button(
            header, text="✕", bg=BG_PANEL, fg=SYS_COLOR,
            activebackground="#ff3355", activeforeground="white",
            bd=0, font=("Consolas", 10, "bold"), cursor="hand2",
            command=self.hide_window
        )
        close_btn.pack(side=tk.RIGHT, padx=8)

        # --- БЛОК АТОМНОГО СЕРДЦА (ARC REACTOR) И СТАТУСА ---
        reactor_bar = tk.Frame(self.main_frame, bg=BG_MAIN, height=90)
        reactor_bar.pack(fill=tk.X, padx=10, pady=6)

        self.canvas = tk.Canvas(
            reactor_bar, width=82, height=82,
            bg=BG_MAIN, highlightthickness=0
        )
        self.canvas.pack(side=tk.LEFT)

        info_frame = tk.Frame(reactor_bar, bg=BG_MAIN)
        info_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=12)

        self.status_lbl = tk.Label(
            info_frame, text="ONLINE // ОЖИДАНИЕ",
            bg=BG_MAIN, fg=CYAN, font=("Consolas", 10, "bold"), anchor="w"
        )
        self.status_lbl.pack(fill=tk.X, pady=(12, 2))

        self.sub_lbl = tk.Label(
            info_frame, text="Контур: Vosk + RTX 3070 Ti (qwen3.5:9b)\n[F9] Голос | [F8] Мик | [F6] Стоп | [F10/Esc] Скрыть | [Ctrl+Alt+F12] Выход",
            bg=BG_MAIN, fg=SYS_COLOR, font=("Consolas", 8), justify=tk.LEFT, anchor="w"
        )
        self.sub_lbl.pack(fill=tk.X)

        # --- ПАНЕЛЬ БЫСТРЫХ КНОПОК ---
        btn_bar = tk.Frame(self.main_frame, bg=BG_MAIN)
        btn_bar.pack(fill=tk.X, padx=10, pady=(0, 6))

        btn_style = {
            "bg": BG_PANEL, "fg": TEXT_COLOR, "activebackground": CYAN_DIM,
            "activeforeground": "white", "bd": 0, "font": ("Consolas", 8, "bold"),
            "cursor": "hand2", "padx": 6, "pady": 4
        }

        tk.Button(btn_bar, text="🎙 Голос (F9)", command=lambda: self._trigger("ptt"), **btn_style).pack(side=tk.LEFT, padx=(0, 4))
        self.mute_btn = tk.Button(btn_bar, text="🎙 Мик (F8)", command=lambda: self._trigger("mute"), **btn_style)
        self.mute_btn.pack(side=tk.LEFT, padx=3)
        tk.Button(btn_bar, text="🛑 Стоп", command=lambda: self._trigger("stop"), **btn_style).pack(side=tk.LEFT, padx=4)
        tk.Button(btn_bar, text="📋 Инбокс", command=lambda: self._send_quick("Что там по инбоксу"), **btn_style).pack(side=tk.LEFT, padx=4)
        tk.Button(btn_bar, text="🎮 VRAM", command=lambda: self._send_quick("Включи игровой режим"), **btn_style).pack(side=tk.LEFT, padx=4)
        tk.Button(btn_bar, text="💾 В Obsidian", command=self._save_chat_to_obsidian, **btn_style).pack(side=tk.RIGHT)

        # --- ИСТОРИЯ ЧАТА ---
        self.chat_box = scrolledtext.ScrolledText(
            self.main_frame, bg=BG_PANEL, fg=TEXT_COLOR,
            insertbackground=CYAN, font=("Consolas", 9),
            wrap=tk.WORD, bd=0, padx=8, pady=8, state=tk.DISABLED
        )
        self.chat_box.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 8))

        self.chat_box.tag_config("user", foreground=USER_COLOR, font=("Consolas", 9, "bold"))
        self.chat_box.tag_config("jarvis", foreground=JARVIS_COLOR, font=("Consolas", 9, "bold"))
        self.chat_box.tag_config("sys", foreground=SYS_COLOR, font=("Consolas", 8, "italic"))
        self.chat_box.tag_config("body", foreground=TEXT_COLOR, font=("Consolas", 9))
        self.chat_box.bind("<Button-1>", lambda e: self.chat_box.focus_set())
        self.chat_box.bind("<Control-KeyPress>", self._handle_chat_ctrl_keys)
        self._chat_menu = tk.Menu(self.root, tearoff=0, bg=BG_PANEL, fg=TEXT_COLOR)
        self._chat_menu.add_command(label="Копировать (Ctrl+C)", command=self._copy_chat_selection)
        self._chat_menu.add_command(label="Копировать всё", command=self._copy_chat_all)
        self.chat_box.bind("<Button-3>", self._show_chat_menu)

        # --- ПОЛЕ ВВОДА КОМАНДЫ ---
        input_frame = tk.Frame(self.main_frame, bg=BG_INPUT)
        input_frame.pack(fill=tk.X, padx=10, pady=(0, 10))

        self.entry = tk.Entry(
            input_frame, bg=BG_INPUT, fg="white",
            insertbackground=CYAN, font=("Consolas", 10),
            bd=0, relief=tk.FLAT
        )
        self.entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=8, pady=8)
        self.entry.bind("<Return>", self._on_enter)
        self.entry.bind("<Escape>", lambda e: self.hide_window())

        # Явная поддержка Ctrl+V / Ctrl+C на русской и английской раскладках Windows
        self.entry.bind("<Control-KeyPress>", self._handle_ctrl_keys)

        send_btn = tk.Button(
            input_frame, text="➤", bg=CYAN_DIM, fg="white",
            activebackground=CYAN, activeforeground="black",
            bd=0, font=("Consolas", 10, "bold"), padx=12, cursor="hand2",
            command=self._on_enter
        )
        send_btn.pack(side=tk.RIGHT, fill=tk.Y)

    def _copy_chat_selection(self):
        try:
            sel = self.chat_box.get(tk.SEL_FIRST, tk.SEL_LAST)
            if sel:
                self.root.clipboard_clear()
                self.root.clipboard_append(sel)
                self.root.update()
        except Exception:
            pass

    def _copy_chat_all(self):
        try:
            txt = self.chat_box.get("1.0", "end-1c").strip()
            if txt:
                self.root.clipboard_clear()
                self.root.clipboard_append(txt)
                self.root.update()
        except Exception:
            pass

    def _show_chat_menu(self, event):
        try:
            self._chat_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._chat_menu.grab_release()

    def _handle_chat_ctrl_keys(self, event):
        if event.keycode == 67:
            self._copy_chat_selection()
            return "break"
        if event.keycode == 65:
            self.chat_box.tag_add(tk.SEL, "1.0", "end-1c")
            return "break"

    def _handle_ctrl_keys(self, event):
        # Коды клавиш V (86), C (67), A (65) не зависят от выбранной раскладки (RU/EN)
        if event.keycode == 86:
            try:
                self.entry.insert(tk.INSERT, self.root.clipboard_get())
                return "break"
            except Exception:
                pass
        elif event.keycode == 65:
            self.entry.select_range(0, tk.END)
            return "break"

    def _start_move(self, event):
        self._drag_x = event.x
        self._drag_y = event.y

    def _on_move(self, event):
        x = self.root.winfo_x() + event.x - self._drag_x
        y = self.root.winfo_y() + event.y - self._drag_y
        self.root.geometry(f"+{x}+{y}")

    def _animate_reactor(self):
        """Отрисовка пульсирующего реактора Джарвиса (30 FPS)."""
        self.canvas.delete("all")
        cx, cy = 41, 41
        main_col, dim_col, _ = STATE_COLORS.get("MUTED" if (self.state == "IDLE" and self.mic_muted) else self.state, STATE_COLORS["IDLE"])

        speed = 0.22 if self.state in ("SPEAK", "THINK") else 0.07
        self.phase += speed
        pulse = math.sin(self.phase * 2.0) * 3.5

        # Внешнее статичное кольцо
        self.canvas.create_oval(cx - 36, cy - 36, cx + 36, cy + 36, outline=dim_col, width=2)

        # Вращающиеся дуги сегментов реактора
        deg_offset = int((self.phase * 40) % 360)
        for i in range(0, 360, 90):
            self.canvas.create_arc(
                cx - 31, cy - 31, cx + 31, cy + 31,
                start=deg_offset + i, extent=55,
                style=tk.ARC, outline=main_col, width=2
            )

        # Внутреннее кольцо
        r_mid = 21 + pulse * 0.5
        self.canvas.create_oval(cx - r_mid, cy - r_mid, cx + r_mid, cy + r_mid, outline=main_col, width=1.5)

        # Центральное ядро
        r_core = 11 + pulse
        self.canvas.create_oval(cx - r_core, cy - r_core, cx + r_core, cy + r_core, fill=main_col, outline="")

        self.root.after(35, self._animate_reactor)

    def _poll_queue(self):
        while not _gui_queue.empty():
            try:
                cmd, payload = _gui_queue.get_nowait()
                if cmd == "TOGGLE":
                    if _is_visible:
                        self.hide_window()
                    else:
                        self.show_window()
                elif cmd == "SHOW":
                    self.show_window()
                elif cmd == "STATE":
                    self.set_state(payload)
                elif cmd == "MUTE":
                    self.set_muted(bool(payload))
                elif cmd == "MSG":
                    role, text = payload
                    self.append_message(role, text)
            except queue.Empty:
                break
        self.root.after(40, self._poll_queue)

    def _build_mute_badge(self, sw: int, sh: int):
        b = tk.Toplevel(self.root)
        b.overrideredirect(True)
        b.attributes("-topmost", True)
        b.attributes("-alpha", 0.92)
        b.configure(bg="#ff3b5c")
        b.geometry(f"162x28+{sw - 176}+{sh - 82}")
        lbl = tk.Label(
            b, text="🔇 MIC MUTED [F8]", bg="#200912", fg="#ff5c7a",
            font=("Consolas", 9, "bold"), cursor="hand2", padx=8, pady=4
        )
        lbl.pack(fill=tk.BOTH, expand=True, padx=1, pady=1)
        lbl.bind("<Button-1>", lambda e: self._trigger("mute"))
        b.withdraw()
        self.mute_badge = b

    def set_muted(self, muted: bool):
        self.mic_muted = muted
        if hasattr(self, "mute_btn"):
            self.mute_btn.configure(
                text="🔇 Мьют (F8)" if muted else "🎙 Мик (F8)",
                fg="#ff5c7a" if muted else TEXT_COLOR,
                bg="#2a0f18" if muted else BG_PANEL,
            )
        if hasattr(self, "mute_badge"):
            if muted:
                self.mute_badge.deiconify()
                self.mute_badge.lift()
            else:
                self.mute_badge.withdraw()
        self.set_state(self.state)

    def set_state(self, new_state: str):
        self.state = new_state if new_state in STATE_COLORS else "IDLE"
        eff = "MUTED" if (self.state == "IDLE" and self.mic_muted) else self.state
        main_col, _, label_text = STATE_COLORS[eff]
        self.status_lbl.configure(text=label_text, fg=main_col)
        self.border_frame.configure(bg=main_col if eff != "IDLE" else CYAN_DIM)

    def append_message(self, role: str, text: str):
        ts = datetime.datetime.now().strftime("%H:%M")
        self.chat_box.configure(state=tk.NORMAL)
        if role == "user":
            self.chat_box.insert(tk.END, f"[{ts}] ВЫ: ", "user")
            self.chat_box.insert(tk.END, f"{text}\n\n", "body")
            self.chat_log_lines.append(f"**[{ts}] Вы:** {text}")
        elif role == "jarvis":
            self.chat_box.insert(tk.END, f"[{ts}] ДЖАРВИС: ", "jarvis")
            self.chat_box.insert(tk.END, f"{text}\n\n", "body")
            self.chat_log_lines.append(f"**[{ts}] Джарвис:** {text}")
        else:
            self.chat_box.insert(tk.END, f"• {text}\n", "sys")
        self.chat_box.see(tk.END)
        self.chat_box.configure(state=tk.DISABLED)

    def _on_enter(self, event=None):
        text = self.entry.get().strip()
        if not text:
            return
        self.entry.delete(0, tk.END)
        self.append_message("user", text)
        if _cmd_callback:
            threading.Thread(target=_cmd_callback, args=(text,), daemon=True).start()

    def _send_quick(self, cmd_text: str):
        self.append_message("user", cmd_text)
        if _cmd_callback:
            threading.Thread(target=_cmd_callback, args=(cmd_text,), daemon=True).start()

    def _trigger(self, action_name: str):
        fn = _action_callbacks.get(action_name)
        if fn:
            threading.Thread(target=fn, daemon=True).start()

    def _save_chat_to_obsidian(self):
        if not self.chat_log_lines:
            self.append_message("sys", "История чата пока пуста.")
            return
        vault_inbox = Path(os.getenv("OBSIDIAN_VAULT_PATH", str(Path(__file__).resolve().parent.parent / "sample_vault"))) / "00_Inbox"
        vault_inbox.mkdir(parents=True, exist_ok=True)
        chat_file = vault_inbox / "Чат с Джарвисом.md"
        header = f"\n\n## Сессия {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
        with open(chat_file, "a", encoding="utf-8") as f:
            f.write(header + "\n".join(self.chat_log_lines) + "\n")
        self.append_message("sys", f"Диалог сохранен в {chat_file.name}")

    def show_window(self):
        global _is_visible
        _is_visible = True
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        self.entry.focus_set()

    def hide_window(self):
        global _is_visible
        _is_visible = False
        self.root.withdraw()


def start_hud(on_command_fn, action_callbacks: dict | None = None):
    """Запускает HUD-интерфейс в отдельном фоновом потоке."""
    global _cmd_callback, _action_callbacks, _hud_thread
    _cmd_callback = on_command_fn
    _action_callbacks = action_callbacks or {}

    if _hud_thread and _hud_thread.is_alive():
        return

    def _run_tk():
        root = tk.Tk()
        app = JarvisHUD(root)
        app.append_message("sys", "HUD-интерфейс инициализирован. Нажмите [F10] для скрытия/вызова.")
        root.mainloop()

    _hud_thread = threading.Thread(target=_run_tk, daemon=True)
    _hud_thread.start()


def toggle_hud():
    _gui_queue.put(("TOGGLE", None))


def set_hud_state(state: str):
    """Меняет режим анимации реактора: IDLE | LISTEN | THINK | SPEAK."""
    _gui_queue.put(("STATE", state))


def log_to_hud(role: str, text: str):
    """Добавляет реплику ('user', 'jarvis', 'sys') в ленту HUD-окна."""
    _gui_queue.put(("MSG", (role, text)))


def set_hud_muted(muted: bool):
    _gui_queue.put(("MUTE", bool(muted)))
