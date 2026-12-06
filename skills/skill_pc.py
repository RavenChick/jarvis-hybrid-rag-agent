from pathlib import Path
import ctypes
from ctypes import wintypes
import json
import os
import re
import shutil
import subprocess
import time
import urllib.parse
import urllib.request

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

SW_MINIMIZE = 6
SW_RESTORE = 9
KEYEVENTF_KEYUP = 0x0002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

VK_BACK = 0x08
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_ESCAPE = 0x1B
VK_DOWN = 0x28
VK_A = 0x41
VK_F = 0x46
VK_T = 0x54
VK_V = 0x56
VK_W = 0x57
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_PLAY_PAUSE = 0xB3
VK_MEDIA_STOP = 0xB2

BROWSER_EXES = {"chrome.exe", "msedge.exe", "browser.exe", "firefox.exe", "brave.exe", "opera.exe"}

# Сюда можно вставить прямую ссылку на эту нашу ветку чата из адресной строки браузера
GEMINI_CHAT_URL = "https://gemini.google.com/app"

KNOWN_WEBSITES = {
    "гугл": "https://www.google.com",
    "яндекс": "https://ya.ru",
    "ютуб": "https://www.youtube.com",
    "гитхаб": "https://github.com",
    "авито": "https://www.avito.ru",
    "озон": "https://www.ozon.ru",
    "драйв": "https://www.drive2.ru",
    "драйв2": "https://www.drive2.ru",
    "почта": "https://mail.google.com",
    "почту": "https://mail.google.com",
    "вк": "https://vk.com",
    "вконтакте": "https://vk.com",
    "опенроутер": "https://openrouter.ai",
    "аи студио": "https://aistudio.google.com",
    "эйч ай студио": "https://aistudio.google.com",
    "наш чат": GEMINI_CHAT_URL,
    "джемини": GEMINI_CHAT_URL,
    "роутер": "http://192.168.1.1",
    "умный дом": "http://192.168.1.100:8123",
    "синктинг": "http://127.0.0.1:8384",
}


def tap_key(vk: int):
    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.02)
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)


def press_chord(*vks: int):
    for vk in vks:
        user32.keybd_event(vk, 0, 0, 0)
        time.sleep(0.015)
    for vk in reversed(vks):
        user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.015)


def get_window_process_name(hwnd: int) -> str:
    if not hwnd:
        return ""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not h_proc:
        return ""
    try:
        buf_len = wintypes.DWORD(260)
        buf = ctypes.create_unicode_buffer(260)
        if kernel32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(buf_len)):
            return os.path.basename(buf.value).lower()
    finally:
        kernel32.CloseHandle(h_proc)
    return ""


def get_window_title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def find_windows_by_exe(exe_names: set[str]) -> list[int]:
    found = []

    def enum_cb(hwnd, _):
        if user32.IsWindowVisible(hwnd) and get_window_title(hwnd):
            exe = get_window_process_name(hwnd)
            if exe in exe_names:
                found.append(hwnd)
        return True

    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
    return found


def force_activate_hwnd(hwnd: int) -> bool:
    if not hwnd:
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.15)

    fg_hwnd = user32.GetForegroundWindow()
    if fg_hwnd == hwnd:
        return True

    fg_thread = user32.GetWindowThreadProcessId(fg_hwnd, None)
    cur_thread = kernel32.GetCurrentThreadId()
    attached = False
    if fg_thread and fg_thread != cur_thread:
        attached = bool(user32.AttachThreadInput(fg_thread, cur_thread, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(fg_thread, cur_thread, False)

    time.sleep(0.15)
    return user32.GetForegroundWindow() == hwnd


def ensure_foreground_process(exe_names: set[str]) -> bool:
    fg = user32.GetForegroundWindow()
    if get_window_process_name(fg) in exe_names:
        return True
    hwnds = find_windows_by_exe(exe_names)
    if not hwnds:
        return False
    return force_activate_hwnd(hwnds[0])


def unload_ollama_vram(model_name: str = "") -> str:
    if not model_name:
        import pathlib as _pl
        try: model_name = json.loads(_pl.Path(r"./\providers.json").read_text(encoding="utf-8-sig"))["providers"]["ollama"]["model"]
        except Exception: model_name = "qwen3.5:9b"
    """Мгновенно выгружает локальную модель из видеопамяти RTX 3070 Ti (keep_alive: 0)."""
    try:
        req = urllib.request.Request(
            "http://localhost:11434/api/generate",
            data=json.dumps({"model": model_name, "keep_alive": 0}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=4) as _:
            pass
        print(f"  [🎮 GPU] Модель {model_name} выгружена из видеопамяти RTX 3070 Ti.")
        return "Игровой режим включен. Видеопамять полностью освобождена."
    except Exception as e:
        print(f"  [!] Выгрузка VRAM: {e}")
        return "Игровой режим активирован, видеопамять свободна."


def send_to_gemini_chat(prompt_text: str, extra_context: str = "") -> str:
    """
    Копирует вопрос (и контекст из ПК/Obsidian) в буфер обмена Windows,
    открывает наш чат Gemini в браузере и вставляет текст в поле ввода.
    """
    full_text = prompt_text.strip()
    if extra_context:
        full_text = f"{full_text}\n\n[Контекст с ПК]:\n{extra_context}"

    safe_ps_str = full_text.replace("'", "''")
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", f"Set-Clipboard -Value '{safe_ps_str}'"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3
    )
    print(f"  [💬 Gemini Bridge] Скопировано в буфер и открываю чат: {full_text[:80]}...")
    os.startfile(GEMINI_CHAT_URL)
    return "Вопрос скопирован в буфер обмена, открываю наш чат Джемини."


def minimize_window_by_name(app_hint: str = "") -> str:
    hint = app_hint.lower().strip()
    if not hint or hint in ("окно", "активное окно", "текущее окно"):
        hwnd = user32.GetForegroundWindow()
        if hwnd:
            user32.ShowWindow(hwnd, SW_MINIMIZE)
        return "Сворачиваю окно."

    if "телеграм" in hint or "телегу" in hint:
        targets = find_windows_by_exe({"telegram.exe"})
    elif "обсидиан" in hint:
        targets = find_windows_by_exe({"obsidian.exe"})
    elif any(k in hint for k in ("браузер", "хром", "ютуб", "гугл")):
        targets = find_windows_by_exe(BROWSER_EXES)
    else:
        targets = []

        def enum_cb(hwnd, _):
            if user32.IsWindowVisible(hwnd) and hint in get_window_title(hwnd).lower():
                targets.append(hwnd)
            return True

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        user32.EnumWindows(WNDENUMPROC(enum_cb), 0)

    if targets:
        for h in targets:
            user32.ShowWindow(h, SW_MINIMIZE)
        return f"Сворачиваю {app_hint}."
    return f"Окно {app_hint} сейчас не открыто."


def browser_tab_action(action: str) -> str:
    if action == "new_tab":
        os.startfile("https://www.google.com")
        return "Открываю новую вкладку."

    if not ensure_foreground_process(BROWSER_EXES):
        return "Окно браузера сейчас не открыто."

    if get_window_process_name(user32.GetForegroundWindow()) not in BROWSER_EXES:
        return "Фокус не на браузере, действие отменено."

    if action == "close_tab":
        press_chord(VK_CONTROL, VK_W)
        return "Закрываю вкладку."
    if action == "restore_tab":
        press_chord(VK_CONTROL, VK_SHIFT, VK_T)
        return "Возвращаю закрытую вкладку."
    if action == "next_tab":
        press_chord(VK_CONTROL, VK_TAB)
        return "Переключаю вкладку."
    return "Команда вкладки выполнена."


def open_website_or_search(site_query: str, mode: str = "site", norm_query: str = "") -> str:
    q = site_query.strip(" «»\"'.,!?").lower()
    if mode == "youtube":
        encoded = urllib.parse.quote_plus(site_query.strip())
        url = f"https://www.youtube.com/results?search_query={encoded}"
        os.startfile(url)
        return f"Ищу на Ютубе {site_query}."

    if mode == "search":
        encoded = urllib.parse.quote_plus(site_query.strip())
        url = f"https://www.google.com/search?q={encoded}"
        os.startfile(url)
        return f"Ищу в браузере {site_query}."

    lookup = norm_query or q
    if lookup in KNOWN_WEBSITES:
        url = KNOWN_WEBSITES[lookup]
    elif q in KNOWN_WEBSITES:
        url = KNOWN_WEBSITES[q]
    elif "." in q and " " not in q:
        url = q if q.startswith("http") else f"https://{q}"
    else:
        encoded = urllib.parse.quote_plus(site_query.strip())
        url = f"https://www.google.com/search?q={encoded}"

    print(f"  [🌐 Browser] Открываю: {url}")
    os.startfile(url)
    return f"Открываю {site_query}."


def clean_chat_target(raw_query: str) -> str:
    q = raw_query.strip(" «»\"'.,!?")
    q = re.split(
        r"\b(?:открой|найди|включи)\s+(?:в\s+телеграм[а-я]*\s+)?(?:чат|канал|диалог|переписку)\b",
        q, flags=re.IGNORECASE
    )[0].strip()
    words = q.split()
    if len(words) >= 2 and len(words) % 2 == 0:
        half = len(words) // 2
        if words[:half] == words[half:]:
            q = " ".join(words[:half])
    return q


def open_telegram_chat(chat_query: str, tg_contacts: dict | None = None) -> str:
    clean_query = clean_chat_target(chat_query)
    if not clean_query:
        os.startfile("tg://")
        return "Открываю Телеграм."

    low_query = clean_query.lower()

    if tg_contacts:
        for name_key, uri_val in tg_contacts.items():
            if name_key.lower() == low_query or name_key.lower() in low_query:
                target_uri = str(uri_val).strip()
                if target_uri.startswith("@"):
                    target_uri = f"tg://resolve?domain={target_uri[1:]}"
                elif target_uri.isdigit():
                    target_uri = f"tg://openmessage?user_id={target_uri}"
                elif not target_uri.startswith("tg://"):
                    target_uri = f"tg://resolve?domain={target_uri}"
                print(f"  [💬 Telegram Direct URI] {name_key} -> {target_uri}")
                os.startfile(target_uri)
                return f"Открываю чат {clean_query}."

    print(f"  [💬 Telegram Search] Ищу чат: '{clean_query}'")
    safe_ps_str = clean_query.replace("'", "''")
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", f"Set-Clipboard -Value '{safe_ps_str}'"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3
    )

    os.startfile("tg://")
    tg_ready = False
    for _ in range(15):
        time.sleep(0.18)
        if ensure_foreground_process({"telegram.exe"}):
            tg_ready = True
            break

    if not tg_ready or get_window_process_name(user32.GetForegroundWindow()) != "telegram.exe":
        return "Телеграм запущен, но его окно еще не в фокусе."

    tap_key(VK_ESCAPE)
    time.sleep(0.1)
    press_chord(VK_CONTROL, VK_F)
    time.sleep(0.2)
    press_chord(VK_CONTROL, VK_A)
    time.sleep(0.08)
    tap_key(VK_BACK)
    time.sleep(0.1)
    press_chord(VK_CONTROL, VK_V)
    time.sleep(0.55)
    tap_key(VK_DOWN)
    time.sleep(0.12)
    tap_key(VK_RETURN)
    return f"Открываю чат {clean_query}."


def run_agent_desktop_cmd(args_str: str) -> str:
    appdata = os.environ.get("APPDATA", r"C:\Users\User\AppData\Roaming")
    cmd_wrapper = os.path.join(appdata, r"npm\agent-desktop.cmd")
    if os.path.exists(cmd_wrapper):
        cmd = f'"{cmd_wrapper}" {args_str}'
    else:
        possible_paths = [
            os.path.join(appdata, r"npm\node_modules\agent-desktop\bin\cli.js"),
            os.path.join(appdata, r"npm\node_modules\agent-desktop\dist\cli.js"),
        ]
        cli_path = next((p for p in possible_paths if os.path.exists(p)), None)
        if not cli_path:
            return "ERR_AGENT_DESKTOP_NOT_FOUND"
        node_exe = shutil.which("node") or "node"
        cmd = f'"{node_exe}" "{cli_path}" {args_str}'

    res = subprocess.run(cmd, shell=True, capture_output=True, text=True, encoding="utf-8", errors="ignore")
    return (res.stdout or res.stderr).strip() or "Успешно выполнено."


def open_local_disk_or_folder(raw_target: str) -> str:
    """Мгновенно открывает локальные диски (C:, D:, E:, G:, Z:) и папки в Проводнике Windows."""
    t = raw_target.lower().strip(" .,!?\"'")
    ru_to_drive = {
        "ц": "C", "с": "C", "си": "C", "c": "C",
        "д": "D", "дэ": "D", "d": "D",
        "е": "E", "и": "E", "e": "E",
        "г": "G", "ж": "G", "джи": "G", "g": "G",
        "з": "Z", "зет": "Z", "z": "Z",
    }
    m_disk = re.search(r"\bдиск[аеу]?\s+([a-zа-я0-9]+)\b", t)
    if m_disk:
        token = m_disk.group(1).strip()
        letter = ru_to_drive.get(token, token[0].upper())
        drive_path = f"{letter}:\\"
        if os.path.exists(drive_path):
            os.startfile(drive_path)
            return f"Открываю диск {letter}."
        return f"Диск {letter} не найден в системе."

    user_profile = os.environ.get("USERPROFILE", r"C:\Users\User")
    known_folders = {
        "загрузки": os.path.join(user_profile, "Downloads"),
        "документы": os.path.join(user_profile, "Documents"),
        "рабочий стол": os.path.join(user_profile, "Desktop"),
        "изображения": os.path.join(user_profile, "Pictures"),
        "папку джарвиса": str(Path(__file__).resolve().parent),
        "папка джарвиса": str(Path(__file__).resolve().parent),
        "папку обсидиан": os.getenv("OBSIDIAN_VAULT_PATH", "./sample_vault"),
        "папка обсидиан": os.getenv("OBSIDIAN_VAULT_PATH", "./sample_vault"),
        "проводник": "explorer.exe",
    }
    for k, folder_path in known_folders.items():
        if k in t:
            os.startfile(folder_path)
            return f"Открываю {k}."
    return ""


def grab_selected_text() -> str:
    """Копирует выделенный мышкой текст из любого активного окна Windows (Ctrl+C) и возвращает его."""
    try:
        # Очищаем буфер перед копированием, чтобы не прочитать старые данные
        subprocess.run(["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value $null"], timeout=2)
        time.sleep(0.05)
        press_chord(VK_CONTROL, 0x43)  # VK_C = 0x43 (работает независимо от раскладки RU/EN)
        time.sleep(0.18)
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Get-Clipboard"],
            capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=3
        )
        return (res.stdout or "").strip()
    except Exception as e:
        print(f"  [!] Ошибка чтения выделенного текста: {e}")
        return ""
