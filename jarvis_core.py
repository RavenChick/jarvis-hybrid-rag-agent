import skills.skill_humanizer as skill_humanizer
import asyncio
from difflib import SequenceMatcher
import hashlib
import json
import math
import os
import random
import re
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import wave
from pathlib import Path

import edge_tts
import keyboard
import pyaudio
import pygame
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wiki_agent
from skills import skill_audio, skill_ears, skill_ha, skill_obsidian, skill_pc, skill_hud, skill_web_ui

_orig_wiki_call_llm = wiki_agent.call_llm

AGENT_DIR = Path(str(Path(__file__).resolve().parent))
COMMANDS_FILE = AGENT_DIR / "commands.yaml"
PROVIDERS_FILE = AGENT_DIR / "providers.json"
TTS_CACHE_DIR = AGENT_DIR / "tts_cache"
VOICE_PACK_DIR = AGENT_DIR / "voice_pack"
BEEP_FILE = TTS_CACHE_DIR / "_radar_beep.wav"

VOICE_NAME = "ru-RU-DmitryNeural"
# Оставляем только четкие фонетические варианты имени Джарвис, чтобы исключить ложные срабатывания
WAKE_WORDS = ("джарвис", "jarvis", "жарвис", "дарвис", "джордж")
FAST_MATCH_THRESHOLD = 0.84
ACTIVE_DIALOGUE_WINDOW = 12.0  # Секунд активного диалога после ответа Джарвиса (без повторения имени)

STOP_WORDS = {"стоп", "хватит", "тихо", "замолчи", "отмена", "отбой", "прекрати", "пауза"}
EXIT_WORDS = {"отключись", "выключись", "заверши работу", "конец связи", "отключайся"}

CHAT_HISTORY: list[tuple[str, str]] = []
last_interaction_ts: float = 0.0
pending_confirmation_action: str | None = None

DICTATION_PREFIXES = (
    "запиши", "добавь", "создай", "закинь", "отметь задачу", "закрой задачу", "заверши задачу", "удали задачу", "загугли", "погугли",
    "открой сайт", "открой страницу", "перейди на сайт",
    "найди в", "поищи в", "найди на", "что у меня записано", "какие заметки",
    "спроси в нашем чате", "отправь в наш чат", "отправь последнюю", "отправь задачу"
)

POSITIVE_VERBS = {
    "открой", "включи", "запусти", "зажги", "прибавь", "увеличь",
    "разверни", "восстанови", "верни", "поставь", "вскипяти", "разблокируй"
}
NEGATIVE_VERBS = {
    "закрой", "выключи", "отключи", "погаси", "убавь", "уменьши",
    "сверни", "останови", "заблокируй"
}

BRAND_NORMALIZATION = {
    "telegram": "телеграм",
    "obsidian": "обсидиан",
    "youtube": "ютуб",
    "home assistant": "хоум ассистент",
    "syncthing": "синктинг",
    "steam": "стим",
    "docker": "докер",
    "chrome": "хром",
    "browser": "браузер",
    "google": "гугл",
    "github": "гитхаб",
    "avito": "авито",
    "ozon": "озон",
    "yandex": "яндекс",
    "inbox": "инбокс",
    "иксбокса": "инбокса",
    "бокса": "инбокса",
    "gemini": "джемини",
    "ai studio": "аи студио",
    "accuweather": "акьювезер",
}

LATIN_TO_CYR = str.maketrans("abvgdezijklmnoprstufhcy", "абвгдезийклмнопрстуфхцы")

pygame.mixer.init()
_speech_tls = threading.local()

wake_word_enabled = True
force_ptt_requested = False
text_input_requested = False
mic_select_requested = False
stop_requested = False
speech_abort_requested = False
is_busy = False
active_mic_index = None


def mark_interaction():
    """Продлевает 12-секундное окно активного диалога после успешного ответа Джарвиса."""
    global last_interaction_ts
    last_interaction_ts = time.time()


def is_in_dialogue_window() -> bool:
    return (time.time() - last_interaction_ts) <= ACTIVE_DIALOGUE_WINDOW


def is_noise_or_garbage(text: str) -> bool:
    """Отсекает шипение микрофона ('с с с', 'а а') и случайные короткие обрывки."""
    norm = normalize_phrase(text)
    no_spaces = re.sub(r"\s+", "", norm)
    if len(no_spaces) < 4:
        return True
    # Если строка состоит из одной и той же повторяющейся буквы ('ссс', 'аааа')
    if len(set(no_spaces)) <= 1:
        return True
    # Если все слова в строке — одиночные буквы ('с с с', 'а б в')
    words = norm.split()
    if all(len(w) <= 1 for w in words):
        return True
    if norm in ("статут", "тут", "при", "все", "вот", "так"):
        return True
    return False


def prewarm_ollama() -> bool:
    cfg = wiki_agent.ensure_providers_config()
    model_name = cfg.get("providers", {}).get("ollama", {}).get("model", "qwen3.5:9b")
    print(f"[*] Прогреваю локальную модель {model_name} в видеопамяти RTX 3070 Ti (keep_alive: -1)...")
    try:
        req = urllib.request.Request(
            "http://localhost:11434/api/generate",
            data=json.dumps({
                "model": model_name,
                "prompt": "ok",
                "think": False,
                "stream": False,
                "keep_alive": -1,
                "options": {"num_predict": 1}
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=75) as _:
            print(f"[+] Модель {model_name} закреплена в VRAM и готова к мгновенным ответам!")
            return True
    except Exception as e:
        print(f"[!] Не удалось прогреть Ollama: {e}")
        return False


def init_audio_cache():
    TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    for sub in ("greet", "ok", "ready", "off", "thanks", "other"):
        (VOICE_PACK_DIR / sub).mkdir(parents=True, exist_ok=True)
    if not BEEP_FILE.exists():
        sample_rate = 44100
        duration = 0.12
        n_samples = int(sample_rate * duration)
        with wave.open(str(BEEP_FILE), "w") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(sample_rate)
            for i in range(n_samples):
                t = i / sample_rate
                freq = 880.0 if t < 0.05 else 1320.0
                env = math.sin(math.pi * (i / n_samples))
                val = int(10000 * env * math.sin(2 * math.pi * freq * t))
                wav.writeframesraw(struct.pack("<h", val))


def abort_current_speech():
    global speech_abort_requested
    skill_audio.unduck()
    skill_web_ui.set_state("IDLE")
    speech_abort_requested = True
    try:
        if pygame.mixer.music.get_busy():
            pygame.mixer.music.stop()
    except Exception:
        pass


def play_voice_pack(category: str) -> bool:
    cat_dir = VOICE_PACK_DIR / category
    if not cat_dir.exists():
        return False
    files = [f for f in cat_dir.iterdir() if f.suffix.lower() in (".wav", ".mp3", ".ogg") and f.stat().st_size > 512]
    if not files:
        return False
    chosen = random.choice(files)
    try:
        pygame.mixer.music.load(str(chosen))
        pygame.mixer.music.play()
        while pygame.mixer.music.get_busy():
            if speech_abort_requested or stop_requested:
                pygame.mixer.music.stop()
                break
            time.sleep(0.015)
        pygame.mixer.music.unload()
        return True
    except Exception:
        return False


def play_ready_beep():
    mark_interaction()
    skill_audio.duck()
    skill_hud.set_hud_state("LISTEN")
    skill_web_ui.set_state("LISTEN")
    if play_voice_pack("greet"):
        return
    if BEEP_FILE.exists():
        try:
            pygame.mixer.music.load(str(BEEP_FILE))
            pygame.mixer.music.play()
            while pygame.mixer.music.get_busy():
                time.sleep(0.015)
            pygame.mixer.music.unload()
        except Exception:
            pass


def list_input_microphones() -> list[tuple[int, str]]:
    p = pyaudio.PyAudio()
    mics = []
    try:
        for i in range(p.get_device_count()):
            info = p.get_device_info_by_index(i)
            if info.get("maxInputChannels", 0) > 0:
                name = info.get("name", f"Mic {i}")
                for enc_from, enc_to in (("cp1251", "utf-8"), ("latin1", "cp1251")):
                    try:
                        name = name.encode(enc_from).decode(enc_to)
                        break
                    except Exception:
                        pass
                mics.append((i, name))
    finally:
        p.terminate()
    return mics


def load_saved_mic_index() -> int | None:
    cfg = wiki_agent.ensure_providers_config()
    return cfg.get("mic_device_index", None)


def save_mic_index(idx: int | None):
    cfg = wiki_agent.ensure_providers_config()
    cfg["mic_device_index"] = idx
    PROVIDERS_FILE.write_text(json.dumps(cfg, indent=4, ensure_ascii=False), encoding="utf-8")


def _fallback_windows_sapi_tts(text: str):
    safe_text = text.replace('"', "").replace("'", "").replace("\n", " ")[:280]
    ps_cmd = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$s.Rate = 2; "
        f"$s.Speak('{safe_text}')"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


async def _synthesize_to_cache(text: str, cache_file: Path):
    communicate = edge_tts.Communicate(text, VOICE_NAME, rate="+10%")
    await communicate.save(str(cache_file))


_speak_lock = threading.Lock()

def speak(text: str, pack_category: str = ""):
    if getattr(_speech_tls, "mute_pc", False): return _speak_impl(text, pack_category)
    with _speak_lock: return _speak_impl(text, pack_category)

def _prepare_web_preview(clean_text: str, max_chars: int = 210) -> str:
    txt = re.sub(r"\[\[([^\]]+)\]\]", lambda m: "[" + m.group(1).split("/")[-1].replace(".md", "") + "]", clean_text)
    txt = re.sub(r">\s*\[!\w+\]\s*", "", txt)
    lines = [l.strip() for l in txt.splitlines() if l.strip()]
    out = " ".join(lines)
    if len(out) > max_chars:
        out = out[:max_chars].rsplit(" ", 1)[0].rstrip(".,;:") + "... (подробности в HUD [F10])"
    return out


def _prepare_spoken_text(clean_text: str) -> str:
    txt = re.sub(r"\[\[[^\]]+\]\]", "", clean_text)
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r">\s*\[!\w+\]\s*", "", txt)
    txt = txt.replace("->", ", ").replace("=>", ", ").replace("_", " ")
    raw_lines = [l.strip() for l in txt.splitlines() if l.strip()]
    good = []
    for l in raw_lines:
        l = re.sub(r"^\s*(?:[-*•>]+|\d+[.)])\s*", "", l).strip()
        if not l or l.lower().startswith(("источник", "ссылки:")):
            continue
        good.append(l)
    joined = ". ".join(good)
    joined = re.sub(r"\.{2,}", ".", joined)
    joined = re.sub(r"\s+", " ", joined).strip()
    is_long = len(clean_text) > 260 or len(raw_lines) > 4
    limit = 175 if is_long else 220
    if len(joined) > limit:
        cut = joined[:limit].rsplit(" ", 1)[0].rstrip(".,;:- ")
        return cut + ". Полный отчёт вывел в терминал."
    if is_long and joined:
        return joined.rstrip(".") + ". Подробности в терминале."
    return joined or "Готово, отчёт на экране."


def _speak_impl(text: str, pack_category: str = ""):
    global speech_abort_requested
    speech_abort_requested = False
    clean_text = text.replace("*", "").replace("#", "").replace("`", "").strip()
    if not clean_text:
        return
    print(f"\n[🔊 Джарвис]: {clean_text}")
    cap = getattr(_speech_tls, "capture_list", None)
    if cap is not None:
        cap.append(clean_text)
    if getattr(_speech_tls, "mute_pc", False):
        skill_hud.log_to_hud("jarvis", f"[LAN] {clean_text}")
        skill_web_ui.set_state("IDLE", jarvis_text=_prepare_web_preview(clean_text))
        return
    skill_hud.log_to_hud("jarvis", clean_text)
    skill_audio.duck()
    skill_hud.set_hud_state("SPEAK")
    skill_web_ui.set_state("SPEAK", jarvis_text=_prepare_web_preview(clean_text))

    if pack_category and play_voice_pack(pack_category):
        skill_hud.set_hud_state("IDLE")
        skill_web_ui.set_state("IDLE")
        skill_audio.unduck()
        return

    spoken_summary = _prepare_spoken_text(clean_text)

    try:
        import tts_manager
        cache_file, tts_src = tts_manager.get_audio(spoken_summary)
        if not cache_file: raise RuntimeError("empty tts")
        print(f"  [TTS:{tts_src}]")
    except Exception as e:
        print(f"  [TTS err -> SAPI]: {e}")
        _fallback_windows_sapi_tts(spoken_summary)
        skill_hud.set_hud_state("IDLE")
        skill_web_ui.set_state("IDLE")
        skill_audio.unduck()
        mark_interaction()
        return

    try:
        pygame.mixer.music.load(str(cache_file))
        pygame.mixer.music.play()
        while pygame.mixer.music.get_busy():
            if speech_abort_requested or stop_requested:
                pygame.mixer.music.stop()
                print("  [🛑 Речь прервана пользователем]")
                break
            time.sleep(0.02)
        pygame.mixer.music.unload()
    except Exception:
        _fallback_windows_sapi_tts(spoken_summary)
    skill_hud.set_hud_state("IDLE")
    skill_web_ui.set_state("IDLE")
    skill_audio.unduck()
    if clean_text.endswith("?"):
        mark_interaction()
    else:
        global last_interaction_ts
        last_interaction_ts = 0.0


PENDING_NOTE_DELETE: dict | None = None


def load_yaml_config() -> tuple[dict, dict]:
    if COMMANDS_FILE.exists():
        try:
            data = yaml.safe_load(COMMANDS_FILE.read_text(encoding="utf-8-sig")) or {}
            return data.get("commands", {}), data.get("tg_contacts", {})
        except Exception as e:
            print(f"  [!] Ошибка синтаксиса commands.yaml: {e}")
    return {}, {}


def normalize_phrase(s: str) -> str:
    s = s.lower().strip()
    s = re.sub(r"[^\w\s]", " ", s)
    for w in WAKE_WORDS:
        if s.startswith(w):
            s = s[len(w):].strip()
    for eng, rus in BRAND_NORMALIZATION.items():
        s = re.sub(rf"\b{ re.escape(eng) }\b", rus, s)
    s = s.replace("sh", "ш").replace("ch", "ч").replace("th", "т").replace("ph", "ф").replace("qu", "кв").replace("x", "кс").replace("w", "в")
    s = s.translate(LATIN_TO_CYR)
    return re.sub(r"\s+", " ", s).strip()


def has_verb_conflict(phrase_norm: str, trigger_norm: str) -> bool:
    p_words = set(phrase_norm.split())
    t_words = set(trigger_norm.split())
    if (bool(p_words & POSITIVE_VERBS) and bool(t_words & NEGATIVE_VERBS)) or (
        bool(p_words & NEGATIVE_VERBS) and bool(t_words & POSITIVE_VERBS)
    ):
        return True
    return False


def compute_smart_similarity(phrase_norm: str, trigger_norm: str) -> float:
    if has_verb_conflict(phrase_norm, trigger_norm):
        return 0.0
    if trigger_norm == phrase_norm:
        return 1.0

    p_parts = phrase_norm.split(maxsplit=1)
    t_parts = trigger_norm.split(maxsplit=1)
    if len(p_parts) == 2 and len(t_parts) == 2:
        verb_sim = SequenceMatcher(None, p_parts[0], t_parts[0]).ratio()
        obj_sim = SequenceMatcher(None, p_parts[1], t_parts[1]).ratio()
        if obj_sim < 0.72:
            return obj_sim * 0.6
        return (verb_sim * 0.35) + (obj_sim * 0.65)

    return SequenceMatcher(None, phrase_norm, trigger_norm).ratio()


def call_llm_multi_fallback(system_prompt: str, user_prompt: str, preferred_provider: str | None = None, json_mode: bool = False) -> str:
    cfg = wiki_agent.ensure_providers_config()
    providers_dict = cfg.get("providers", {})
    default_p = preferred_provider or cfg.get("default", "ollama")
    fallback_order = cfg.get("fallback_order", [default_p, "openrouter", "aistudio"])

    chain = []
    for p in [default_p] + fallback_order:
        if p in providers_dict and p not in chain:
            chain.append(p)

    last_err = None
    for p_name in chain:
        p_info = providers_dict[p_name]
        url, key, model = p_info.get("url", ""), p_info.get("api_key", ""), p_info.get("model", "")
        if not url or not key or "ВСТАВЬ" in key:
            continue
        try:
            t0 = time.time()
            res = _orig_wiki_call_llm(system_prompt, user_prompt, url, key, model, json_mode=json_mode)
            print(f"  [⏱️ LLM {p_name}/{model} ответила за {time.time() - t0:.2f} сек]")
            return res
        except Exception as e:
            last_err = e
            print(f"  [!] Провайдер {p_name} недоступен ({e}), переключаюсь на резервный...")
    raise last_err or RuntimeError("Ни один провайдер LLM не ответил.")


def _resilient_wiki_call_llm(system_prompt: str, user_prompt: str, url: str, api_key: str, model: str, json_mode: bool = False) -> str:
    cfg = wiki_agent.ensure_providers_config()
    ollama_cfg = cfg.get("providers", {}).get("ollama")
    if ollama_cfg and ollama_cfg.get("url"):
        t0 = time.time()
        res = _orig_wiki_call_llm(
            system_prompt, user_prompt,
            ollama_cfg["url"], ollama_cfg.get("api_key", "ollama"), ollama_cfg["model"],
            json_mode=json_mode,
        )
        print(f"  [Local Wiki LLM ollama/{ollama_cfg['model']} за {time.time() - t0:.2f} сек]")
        return res
    return _orig_wiki_call_llm(system_prompt, user_prompt, url, api_key, model, json_mode=json_mode)


wiki_agent.call_llm = _resilient_wiki_call_llm


def execute_desktop_ui_task(user_instruction: str, provider_name: str | None = None):
    print("  [🖥️ Agent-Desktop] Снимаю дерево UI-элементов активного окна...")
    snapshot = skill_pc.run_agent_desktop_cmd("snapshot -i --compact")
    if "ERR_" in snapshot or not snapshot:
        speak("Не удалось прочитать элементы окна.")
        return

    sys_prompt = """
Ты — модуль управления интерфейсом Windows на базе утилиты `agent-desktop`.
Тебе дано дерево элементов окна (@e1, @e2...) и команда пользователя.
Верни СТРОГО JSON:
{
  "commands": ["click @e5", "type @e8 \"текст\""],
  "voice_reply": "Нажимаю кнопку..."
}
"""
    user_prompt = f"Дерево элементов окна:\n{snapshot[:6000]}\n\nЗадача пользователя: {user_instruction}"
    try:
        raw = call_llm_multi_fallback(sys_prompt, user_prompt, provider_name, json_mode=True)
        plan = wiki_agent.extract_json(raw)
        for c in plan.get("commands", []):
            print(f"  [🖥️ Agent-Desktop Exec]: agent-desktop {c}")
            skill_pc.run_agent_desktop_cmd(c)
            time.sleep(0.2)
        speak(plan.get("voice_reply", "Выполнено."), pack_category="ok")
    except Exception as e:
        print(f"[!] Ошибка UI-задачи: {e}")
        speak("Не удалось выполнить действие в окне.")


def try_fast_path(user_text: str, provider_name: str | None = None) -> bool:
    global stop_requested, last_interaction_ts
    norm = normalize_phrase(user_text)
    _hm = skill_humanizer.check_and_run(user_text, norm, call_llm_multi_fallback, wiki_agent.ensure_providers_config().get("analytical_provider", "openrouter"))
    if _hm:
        speak(_hm, pack_category="ok")
        return True
    pc_commands, tg_contacts = load_yaml_config()

    global pending_confirmation_action
    # 0.1. ПРОВЕРКА ПОДТВЕРЖДЕНИЯ ОПАСНОЙ КОМАНДЫ (как в Luxify: после "да" / "подтверждаю")
    if pending_confirmation_action:
        if any(w in norm.split() for w in ("да", "подтверждаю", "выполняй", "точно", "ага", "конечно")):
            act = pending_confirmation_action
            pending_confirmation_action = None
            subprocess.Popen(act, shell=True)
            speak("Подтверждение принято. Выполняю, сэр.", pack_category="ok")
            return True
        elif any(w in norm.split() for w in ("нет", "отмена", "стоп", "не", "отбой")):
            pending_confirmation_action = None
            speak("Действие отменено, сэр.", pack_category="ok")
            return True

    # 0.15. ОПАСНЫЕ КОМАНДЫ С ЗАПРОСОМ ПОДТВЕРЖДЕНИЯ (Выключение / Перезагрузка ПК, Спящий режим)
    if any(k in norm for k in ("выключи компьютер", "выключить компьютер", "заверши работу компьютера", "погаси компьютер")):
        pending_confirmation_action = "shutdown /s /t 10"
        speak("Вы уверены, что хотите выключить компьютер, сэр? Скажите да для подтверждения?")
        return True

    if any(k in norm for k in ("перезагрузи компьютер", "перезагрузить компьютер", "ребут компьютера")):
        pending_confirmation_action = "shutdown /r /t 10"
        speak("Подтвердите перезагрузку компьютера, сэр. Скажите да или отмена?")
        return True

    # 0.25. ПОМОЩНИК ВЫДЕЛЕННОГО ТЕКСТА (Фишка Luxify: "прочитай / переведи / объясни / запиши выделенное")
    if "выделенн" in norm:
        sel_text = skill_pc.grab_selected_text()
        if not sel_text:
            speak("Не удалось скопировать текст. Убедитесь, что текст выделен в активном окне.")
            return True
        print(f"  [📋 Выделенный текст ({len(sel_text)} симв.)]: {sel_text[:100]}...")
        if any(k in norm for k in ("прочитай", "озвучь", "скажи")):
            speak(sel_text[:600])
            return True
        if any(k in norm for k in ("инбокс", "заметк", "сохрани", "запиши")):
            skill_obsidian.append_to_inbox("note", sel_text)
            speak("Выделенный текст сохранен в инбокс Обсидиан.", pack_category="ok")
            return True
        if "переведи" in norm:
            ans = call_llm_multi_fallback(
                "Ты профессиональный переводчик. Переведи текст пользователя на русский язык (если он на русском — переведи на английский). Верни только перевод.",
                sel_text[:4000],
                preferred_provider=wiki_agent.ensure_providers_config().get("analytical_provider", "openrouter"),
                json_mode=False
            )
            speak(ans)
            return True
        # Для "объясни выделенное", "исправь выделенное", "сделай выжимку выделенного"
        ans = call_llm_multi_fallback(
            f"Выполни задачу пользователя ({norm}) над предоставленным текстом. Ответь кратко и по сути на русском языке.",
            sel_text[:5000],
            preferred_provider=wiki_agent.ensure_providers_config().get("analytical_provider", "openrouter"),
            json_mode=False
        )
        speak(ans)
        return True

    # 0. МГНОВЕННАЯ КОМАНДА "СТОП / ТИХО / ОТМЕНА"
    if norm in STOP_WORDS or any(norm.startswith(w + " ") for w in ("стоп", "прекрати", "отмени")):
        abort_current_speech()
        last_interaction_ts = 0.0  # Закрываем окно диалога
        print("  [🛑 STOP] Все активные действия и речь остановлены.")
        speak("Принято, останавливаюсь.", pack_category="ok")
        return True

    # 0.2. КОМАНДА ПОЛНОГО ВЫКЛЮЧЕНИЯ ("отключись", "заверши работу")
    if norm in EXIT_WORDS or any(k in norm for k in ("заверши работу", "выключи джарвиса")):
        print("  [🔌 EXIT] Получена голосовая команда завершения работы.")
        stop_requested = True
        return True

    # 0.5. Похвала ("ты молодец", "спасибо")
    if any(k in norm for k in ("ты молодец", "красавчик", "спасибо", "благодарю")):
        speak("Всегда к вашим услугам, сэр.", pack_category="thanks")
        return True

    # 0.7. Проверка связи ("ты тут", "ты здесь")
    if norm in ("ты тут", "ты здесь", "на связи", "джарвис ты тут"):
        speak("Да, сэр. Всегда к вашим услугам.", pack_category="greet")
        return True

    # 1. ИГРОВОЙ РЕЖИМ
    if any(k in norm for k in ("игровой режим", "играл режим", "режим игры", "видеопамять")):
        words = set(norm.split())
        if bool(words & NEGATIVE_VERBS) or "рабочий режим" in norm or "верни" in norm:
            speak("Возвращаю рабочий режим, загружаю локальную модель в видеопамять.", pack_category="ok")
            prewarm_ollama()
            return True
        else:
            speak(skill_pc.unload_ollama_vram(), pack_category="ok")
            return True

    if "рабочий режим" in norm:
        speak("Рабочий режим активирован.", pack_category="ok")
        prewarm_ollama()
        return True

    # 2. МОСТ В НАШ ЧАТ GEMINI
    if any(k in norm for k in ("открой наш чат", "открой чат джемини", "открой джемини")):
        speak(skill_pc.open_website_or_search("наш чат", mode="site"), pack_category="ok")
        return True

    if any(k in norm for k in ("в наш чат", "в нашем чате", "в чат джемини")):
        if "последн" in norm and ("задач" in norm or "дело" in norm or "инбокс" in norm or "бокс" in norm):
            last_task = skill_obsidian.get_last_inbox_task()
            speak(skill_pc.send_to_gemini_chat(f"Помоги разобрать задачу из моего Инбокса: {last_task}"), pack_category="ok")
            return True
        if "инбокс" in norm or "все задач" in norm or "список задач" in norm:
            inbox_ctx = skill_obsidian.read_inbox_summary_local()
            speak(skill_pc.send_to_gemini_chat("Вот мой текущий Инбокс на сегодня:", extra_context=inbox_ctx), pack_category="ok")
            return True
        clean_q = re.sub(r"^(?:отправь|передай|напиши|спроси|закинь)\s+", "", norm)
        clean_q = re.sub(r"\s*(?:в\s+наш\s+чат|в\s+нашем\s+чате|в\s+чат\s+джемини)\s*", " ", clean_q).strip()
        speak(skill_pc.send_to_gemini_chat(clean_q or user_text), pack_category="ok")
        return True

    # 3. Справка
    if any(k in norm for k in ("какие команды", "список команд", "что ты умеешь")):
        titles = [v.get("triggers", [k])[0] for k, v in pc_commands.items()]
        speak("В быстром доступе: " + ", ".join(titles[:10]) + ", игровой режим, мост в наш чат Джемини и умный дом.")
        return True

    # 4. Локальное чтение Инбокса
    if any(k in norm for k in (
        "что там по инбоксу", "что в инбоксе", "проверь инбокс",
        "какие дела на сегодня", "что у меня по делам", "что у меня по задачам",
        "список дел на сегодня", "что по задачам", "какие задачи на сегодня"
    )):
        speak(skill_obsidian.read_inbox_summary_local())
        return True

    # 5. Безопасное сворачивание конкретного окна
    min_match = re.match(r"^сверни\s+(?!все\s+окна)(.+)$", norm)
    if min_match:
        speak(skill_pc.minimize_window_by_name(min_match.group(1).strip()), pack_category="ok")
        return True

    # 5.5. Слот Проводника Windows: открытие дисков и папок
    if any(k in norm for k in ("диск ", "диска ", "папку ", "загрузки", "документы", "проводник")):
        res_msg = skill_pc.open_local_disk_or_folder(norm)
        if res_msg:
            speak(res_msg, pack_category="run")
            last_interaction_ts = 0.0
            return True

    # 6. Слот Telegram
    tg_patterns = [
        r"(?:открой|найди|включи)\s+(?:в\s+телеграм[а-я]*\s+)?(?:чат|канал|диалог|переписку)\s+(?:с\s+)?(.+?)(?:\s+в\s+телеграм[а-я]*)?$",
        r"в\s+телеграм[а-я]*\s+(?:открой|найди)\s+(?:чат\s+)?(.+)$",
    ]
    for pat in tg_patterns:
        m = re.search(pat, norm)
        if m:
            speak(skill_pc.open_telegram_chat(m.group(1).strip(), tg_contacts), pack_category="ok")
            return True

    # 7. Безопасные слоты вкладок браузера
    if any(k in norm for k in ("новая вкладка", "открой новую вкладку", "создай вкладку")):
        speak(skill_pc.browser_tab_action("new_tab"), pack_category="ok")
        return True
    if any(k in norm for k in ("закрой вкладку", "закрыть вкладку", "закрой ютуб", "выключи ютуб")):
        speak(skill_pc.browser_tab_action("close_tab"), pack_category="ok")
        return True
    if any(k in norm for k in ("верни вкладку", "восстанови вкладку")):
        speak(skill_pc.browser_tab_action("restore_tab"), pack_category="ok")
        return True
    if any(k in norm for k in ("следующая вкладка", "переключи вкладку")):
        speak(skill_pc.browser_tab_action("next_tab"), pack_category="ok")
        return True

    # 8. Слоты открытия сайтов и поиска
    if any(k in norm for k in ("открой аи студио", "открой эйч ай студио")):
        speak(skill_pc.open_website_or_search("аи студио", mode="site"), pack_category="ok")
        return True

    yt_match = re.match(r"^(?:найди|поищи|включи|открой)\s+(?:на|в)\s+ютуб[е]?\s+(.+)$", norm)
    if yt_match:
        speak(skill_pc.open_website_or_search(yt_match.group(1), mode="youtube"), pack_category="ok")
        return True

    search_match = re.match(r"^(?:загугли|погугли|найди\s+в\s+(?:интернете|браузере|гугле|сети)|поищи\s+в\s+(?:интернете|браузере|гугле))\s+(.+)$", norm)
    if search_match:
        speak(skill_pc.open_website_or_search(search_match.group(1), mode="search"), pack_category="ok")
        return True

    site_match = re.match(r"^(?:открой|запусти|перейди\s+на)\s+(?:сайт|страницу|вкладку)\s+(.+?)(?:\s+в\s+браузере)?$", user_text, flags=re.IGNORECASE)
    if site_match:
        raw_site = re.sub(r"\s+в\s+браузере$", "", site_match.group(1).strip(), flags=re.IGNORECASE)
        speak(skill_pc.open_website_or_search(raw_site, mode="site", norm_query=normalize_phrase(raw_site)), pack_category="ok")
        return True

    # 9. Прямое обращение к Умному Дому
    ha_match = re.match(r"^(?:умный\s+дом|хоум\s+ассистент|дом)\s+(.+)$", norm)
    if ha_match:
        ha_cmd = ha_match.group(1).strip()
        print(f"  [🏠 Fast-HA] Отправляю в Home Assistant: '{ha_cmd}'")
        speak(skill_ha.call_assist(ha_cmd))
        return True

    # 9.7. Голосовое отключение фонового микрофона (аналог F8)
    if norm in ("выключи микрофон", "отключи микрофон", "замьють микрофон", "отключи прослушку", "выключи прослушку"):
        if wake_word_enabled:
            speak("Отключаю фоновый микрофон. Активация по кнопке F9.")
            on_f8()
        else:
            speak("Фоновый микрофон уже выключен.")
        return True

    # 9.8. Закрытие (выполнение) и удаление задач в Obsidian ("отметь задачу ... выполненной", "закрой задачу ...")
    done_match = re.match(
        r"^(?:отметь|отметить|отменит|закрой|заверши|вычеркни|выполни|выполнить|сделай|сделать)\s+(?:задачу|дело|пункт)?\s*(.+?)(?:\s+(?:выполненн[а-я]+|выполнено|готовой|готово|сделанн[а-я]+))?$",
        norm
    )
    if done_match and ("задач" in norm or "дело" in norm or "выполнен" in norm or "первую" in norm or "последнюю" in norm):
        speak(skill_obsidian.complete_inbox_task(done_match.group(1)), pack_category="ok")
        return True

    global PENDING_NOTE_DELETE
    if PENDING_NOTE_DELETE:
        if time.time() > PENDING_NOTE_DELETE.get("expires", 0):
            PENDING_NOTE_DELETE = None
        elif norm in ("да", "да верно", "верно", "подтверждаю", "удали", "да удали", "удаляй", "согласен"):
            plan = PENDING_NOTE_DELETE["plan"]
            PENDING_NOTE_DELETE = None
            speak(skill_obsidian.execute_note_delete(plan), pack_category="ok")
            return True
        elif norm in ("нет", "отмена", "отмени", "не надо", "стой"):
            PENDING_NOTE_DELETE = None
            speak("Удаление заметки отменено.")
            return True
        else:
            PENDING_NOTE_DELETE = None

    del_note_match = re.match(r"^(?:удали|сотри|убери)\s+(?:заметку|файл|страницу)\s+(.+)$", norm)
    if del_note_match:
        ok, reply_msg, plan = skill_obsidian.prepare_note_delete(del_note_match.group(1))
        if ok and plan:
            PENDING_NOTE_DELETE = {"plan": plan, "expires": time.time() + 45.0}
        speak(reply_msg)
        return True

    del_match = re.match(r"^(?:удали|сотри|убери)\s+(?:задачу|дело|пункт)\s+(.+)$", norm)
    if del_match:
        speak(skill_obsidian.delete_inbox_task(del_match.group(1)), pack_category="ok")
        return True

    move_match = re.match(
        r"^(?:перенеси|перемести|перекинь)\s+(?:задачу|дело|пункт)\s+(.+?)\s+в\s+(.+)$",
        norm,
    )
    if move_match:
        speak(skill_obsidian.move_vault_task(move_match.group(1), move_match.group(2)), pack_category="ok")
        return True

    # 10. Захват задач и мыслей в Obsidian
    task_match = re.match(r"^(?:запиши|добавь|создай)\s+(?:задачу|дело)(?:\s+на\s+сегодня)?\s+(.+)$", user_text, flags=re.IGNORECASE)
    if task_match:
        raw_body = task_match.group(1).strip()
        hint_match = re.search(r"\s+(?:в\s+проект|в\s+папку|в\s+раздел|в\s+ресурс)\s+([а-яa-z0-9_\-\s]+)$", raw_body, flags=re.IGNORECASE)
        hint = f"в {hint_match.group(0).strip()}" if hint_match else ""
        clean_body = raw_body[:hint_match.start()].strip() if hint_match else raw_body
        skill_obsidian.append_to_inbox("task", clean_body, hint)
        speak(f"Задача записана: {clean_body}", pack_category="ok")
        return True

    note_match = re.match(r"^(?:запиши|добавь|закинь)\s+(?:мысль|заметку|в\s+инбокс)\s+(.+)$", user_text, flags=re.IGNORECASE)
    if note_match:
        skill_obsidian.append_to_inbox("note", note_match.group(1).strip())
        speak("Мысль сохранена в инбокс.", pack_category="ok")
        return True

    if any(k in norm for k in ("разбери инбокс", "разбери бокс", "рассортируй инбокс", "разбери заметки", "сделай инжест")):
        speak("Запускаю разбор инбокса.")
        try:
            wiki_agent.cmd_ingest(apply_changes=True, provider_name="ollama", model_override=None)
            speak("Инбокс разобран, индекс обновлен.", pack_category="ok")
        except Exception as e:
            print(f"[!] Ошибка разбора инбокса: {e}")
            speak("Ошибка сети при разборе инбокса.")
        return True

    query_match = re.match(r"^(?:что\s+у\s+меня\s+записано\s+(?:про|о|по)|найди\s+в\s+базе|поищи\s+в\s+базе|какие\s+заметки\s+есть\s+(?:про|по)|какие\s+у\s+меня\s+есть\s+проект[а-я]*)\s*(.*)$", user_text, flags=re.IGNORECASE)
    if query_match:
        q = (query_match.group(1) or user_text).strip()
        speak("Ищу в базе знаний.")
        try:
            ans = wiki_agent.cmd_query(q, "ollama", None)
            speak(ans if ans else "Готово, сводка на экране.")
        except Exception as e:
            print(f"[!] Ошибка поиска по базе: {e}")
            speak("Ошибка локальной модели при поиске по базе.")
        return True

    # 11. Строгое сопоставление с макросами commands.yaml (>= 84%)
    best_cmd_id = None
    hd = skill_ha.try_dynamic_command(norm)
    if hd:
        print(f"  [🏠 Fast-HA Action | '{norm}']")
        speak(hd)
        return True

    hq = skill_ha.match_query(norm)
    if hq:
        print(f"  [🏠 Fast-HA Query: {hq} | '{norm}']")
        speak(skill_ha.run_query(hq))
        return True

    best_score = 0.0

    for cmd_id, cmd_info in pc_commands.items():
        for trig in cmd_info.get("triggers", []):
            score = compute_smart_similarity(norm, normalize_phrase(trig))
            if score > best_score:
                best_score = score
                best_cmd_id = cmd_id

    if best_cmd_id and best_score >= FAST_MATCH_THRESHOLD:
        cmd_info = pc_commands[best_cmd_id]
        print(f"  [⚡ Fast-Path Match: {best_cmd_id} ({int(best_score * 100)}%) | '{norm}']")
        if "ha_query" in cmd_info:
            speak(skill_ha.run_query(cmd_info["ha_query"]))
            return True
        if "ha_service" in cmd_info:
            srv = cmd_info["ha_service"]
            domain, service = srv["call"].split(".", 1)
            skill_ha.call_service(domain, service, srv["entity_id"], srv.get("data"))
        elif "action" in cmd_info:
            subprocess.Popen(cmd_info["action"], shell=True)
        speak(cmd_info.get("voice_reply", "Выполняю."), pack_category="ok")
        return True

    return False


def route_user_command(user_text: str, raw_pcm_bytes: bytes = b"", provider_name: str | None = None, from_hud: bool = False):
    if not from_hud and user_text:
        skill_hud.log_to_hud("user", user_text)
    skill_hud.set_hud_state("THINK")
    skill_web_ui.set_state("THINK", user_text=user_text)
    norm_preview = normalize_phrase(user_text)

    if raw_pcm_bytes and (any(norm_preview.startswith(p) for p in DICTATION_PREFIXES) or "сайт" in norm_preview or "чат" in norm_preview):
        user_text = skill_ears.refine_buffer_with_google(raw_pcm_bytes, user_text)

    if try_fast_path(user_text, provider_name):
        return

    if raw_pcm_bytes:
        user_text = skill_ears.refine_buffer_with_google(raw_pcm_bytes, user_text)
        if try_fast_path(user_text, provider_name):
            return

    if is_noise_or_garbage(user_text):
        print(f"  [🔇 Фильтр шума] Игнорирую короткий шум: '{user_text}'")
        return

    norm_clean = normalize_phrase(user_text)

    # Прямой локальный запрос к заметкам и базе Obsidian (без облачного роутера)
    is_record_cmd = bool(re.match(r"^(?:запиши|добавь|создай|сохрани|напомни|закинь)\b", norm_clean))
    if not is_record_cmd and any(k in norm_clean for k in (
        "в заметке", "заметку", "прочитай заметк", "что записано",
        "в базе знаний", "в обсидиан", "по базе"
    )):
        print(f"  [📚 Local-Wiki] Прямой поиск по Obsidian -> ollama/qwen3.5:9b")
        speak("Сверяюсь с базой знаний.")
        try:
            ans = wiki_agent.cmd_query(user_text, "ollama", None)
            speak(ans if ans else "Готово, сводка на экране.")
        except Exception as e:
            print(f"  [!] Ошибка Local-Wiki: {e}")
            speak("Не удалось получить ответ от локальной модели.")
        return

    # SMART CLOUD ROUTER: сложные, научные и длинные запросы автоматически отправляем в облачный аналитический контур
    is_complex = (
        len(norm_clean) > 42 or
        any(w in norm_clean for w in (
            "модифицир", "комплексн", "объясни", "почему", "как работает", "пошагов",
            "напиши код", "разбор", "анализ", "сравни", "биоинформатик", "гистосовместим",
            "белк", "рнк", "днк", "ген", "алгоритм", "протокол", "сделай"
        ))
    )
    if is_complex and not provider_name:
        cfg_p = wiki_agent.ensure_providers_config()
        analytical_p = cfg_p.get("analytical_provider", "openrouter")
        print(f"  [☁️ Smart-Router] Сложный/аналитический вопрос -> выбираю облачный контур ({analytical_p})...")
        provider_name = analytical_p
    else:
        print(f"  [🧠 LLM-Path] Запрос ('{norm_clean}'), передаю в роутер...")

    pc_commands, tg_contacts = load_yaml_config()
    vault_folders = skill_obsidian.get_vault_folders_summary()

    # ОПТИМИЗАЦИЯ LUXIFY: отправляем в LLM только топ-6 самых близких команд вместо всего YAML
    scored_cmds = []
    for k, v in pc_commands.items():
        max_s = max((compute_smart_similarity(norm_clean, normalize_phrase(t)) for t in v.get("triggers", [k])), default=0.0)
        scored_cmds.append((max_s, k, v.get("description", "")))
    scored_cmds.sort(reverse=True)
    cmd_descriptions = "\n".join([f"- {k}: {desc}" for _, k, desc in scored_cmds[:6]])

    history_str = ""
    if CHAT_HISTORY:
        history_lines = [f"Пользователь: {u}\nДжарвис: {a}" for u, a in CHAT_HISTORY[-3:]]
        history_str = "\nКонтекст предыдущих реплик диалога:\n" + "\n".join(history_lines) + "\n"

    system_prompt = f"""
Ты — голосовой ИИ-ассистент Джарвис (v3.4) в стиле помощника Тони Старка. Отвечай строго в формате JSON.
Учитывай контекст предыдущих реплик диалога! Если пользователь продолжает разговор или задает вопрос — ВСЕГДА выбирай intent "chat".
{history_str}
Возможные значения "intent":
1. "chat" — (ПО УМОЛЧАНИЮ) краткий конкретный ответ на русском языке (1-2 предложения) в поле "content". Начинай сразу с сути без вступлений («Конечно», «Отличный вопрос»), без Markdown, длинных тире и дежурных выводов.
2. "add_task" — ТОЛЬКО если фраза начинается со слов "запиши задачу", "добавь дело", "напомни".
3. "add_note" — ТОЛЬКО если фраза начинается со слов "запиши мысль", "сохрани заметку" ({vault_folders}).
4. "read_inbox" — ТОЛЬКО прочитать список текущих задач/дел из инбокса ("что в инбоксе", "список дел"). Не использовать для конкретных заметок.
5. "wiki_query" — прочитать конкретную заметку ("что в заметке ...") или найти информацию в базе знаний Obsidian.
6. "open_tg_chat" — открыть чат в Telegram (в "content" имя чата).
7. "open_url_or_search" — открыть сайт или поиск в браузере ("target_hint": "site" | "search" | "youtube").
8. "ha_assist" — управление светом/устройствами умного дома.
9. "pc_command" — выполнить команду из списка:
{cmd_descriptions}

Верни СТРОГО JSON:
{{
  "intent": "chat",
  "content": "твой ответ или текст параметра",
  "target_hint": "",
  "command_id": ""
}}
"""
    try:
        raw_json = call_llm_multi_fallback(system_prompt, norm_clean, provider_name or "ollama", json_mode=True)
        decision = wiki_agent.extract_json(raw_json)
    except Exception as e:
        print(f"[!] Ошибка обращения к LLM: {e}")
        speak("Ошибка связи с языковой моделью.")
        return

    intent = decision.get("intent", "chat")
    content_val = str(decision.get("content", "")).strip()

    if intent in ("add_task", "add_note"):
        starts_with_record = re.match(r"^(?:запиши|добавь|создай|сохрани|напомни|закинь)\b", norm_clean)
        is_template_garbage = any(bad in content_val.lower() for bad in ("добавить задачу", "записать задачу", "твой ответ", "задача добавлена"))
        if not starts_with_record or is_template_garbage or "в наш чат" in norm_clean:
            print("  [🛡️ Intent-Guard] Заблокировано ложное создание задачи -> переключаю в chat.")
            intent = "chat"

    try:
        if intent == "add_task":
            skill_obsidian.append_to_inbox("task", content_val or norm_clean, decision.get("target_hint", ""))
            speak(f"Задача добавлена: {content_val}", pack_category="ok")
        elif intent == "add_note":
            skill_obsidian.append_to_inbox("note", content_val or norm_clean, decision.get("target_hint", ""))
            speak("Мысль записана в инбокс.", pack_category="ok")
        elif intent == "read_inbox":
            speak(skill_obsidian.read_inbox_summary_local())
        elif intent == "wiki_query":
            speak("Сверяюсь с базой знаний.")
            ans = wiki_agent.cmd_query(content_val or norm_clean, "ollama", None)
            speak(ans if ans else "Готово, сводка на экране.")
        elif intent == "wiki_ingest":
            speak("Запускаю разбор инбокса.")
            wiki_agent.cmd_ingest(apply_changes=True, provider_name="ollama", model_override=None)
            speak("Инбокс разобран.", pack_category="ok")
        elif intent == "open_tg_chat":
            speak(skill_pc.open_telegram_chat(content_val, tg_contacts), pack_category="ok")
        elif intent == "open_url_or_search":
            mode = decision.get("target_hint", "site")
            if mode not in ("site", "search", "youtube"):
                mode = "site"
            c = content_val or norm_clean
            speak(skill_pc.open_website_or_search(c, mode=mode, norm_query=normalize_phrase(c)), pack_category="ok")
        elif intent == "browser_tab":
            speak(skill_pc.browser_tab_action(content_val or "new_tab"), pack_category="ok")
        elif intent == "pc_command":
            cmd_id = decision.get("command_id", "")
            if cmd_id in pc_commands:
                cmd_info = pc_commands[cmd_id]
                if "ha_query" in cmd_info:
                    speak(skill_ha.run_query(cmd_info["ha_query"]))
                    return
                if "ha_service" in cmd_info:
                    srv = cmd_info["ha_service"]
                    domain, service = srv["call"].split(".", 1)
                    skill_ha.call_service(domain, service, srv["entity_id"], srv.get("data"))
                elif "action" in cmd_info:
                    subprocess.Popen(cmd_info["action"], shell=True)
                speak(cmd_info.get("voice_reply", "Выполняю."), pack_category="ok")
            else:
                ans = call_llm_multi_fallback(
                    "Ты голосовой ассистент Джарвис. Ответь пользователю кратко и по делу на русском языке.",
                    user_text, preferred_provider=provider_name, json_mode=False
                )
                speak(ans)
        elif intent == "ha_assist":
            speak(skill_ha.call_assist(content_val or norm_clean))
        elif intent == "desktop_ui":
            execute_desktop_ui_task(user_text, provider_name)
        else:
            reply_text = content_val or "К вашим услугам, сэр."
            CHAT_HISTORY.append((norm_clean, reply_text))
            if len(CHAT_HISTORY) > 5:
                CHAT_HISTORY.pop(0)
            speak(reply_text)
    except Exception as e:
        print(f"[!] Ошибка выполнения ({intent}): {e}")
        speak("Произошла ошибка при выполнении действия.")


def extract_after_wake_word(text: str) -> tuple[bool, str]:
    lower = text.lower().strip()
    for w in WAKE_WORDS:
        match = re.match(rf"^(?:эй|слушай|привет)?\s*{w}\b(.*)$", lower)
        if match:
            tail_len = len(match.group(1))
            orig_tail = text[len(text) - tail_len:].strip(" ,.!?:;-") if tail_len > 0 else ""
            return True, orig_tail
    return False, ""


def interactive_select_mic():
    global active_mic_index
    mics = list_input_microphones()
    print("\n=== ДОСТУПНЫЕ МИКРОФОНЫ В СИСТЕМЕ ===")
    for idx, name in mics:
        marker = " <-- АКТИВЕН" if idx == active_mic_index else ""
        print(f"  [{idx}] {name}{marker}")
    print("=====================================")
    choice = input("Введите номер [index] вашего рабочего микрофона (или Enter для отмены): ").strip()
    if choice.isdigit():
        active_mic_index = int(choice)
        save_mic_index(active_mic_index)
        print(f"[+] Выбран и сохранен микрофон [{active_mic_index}].")


def _start_win32_hotkeys(bindings: list):
    """Системные хоткеи Win32 RegisterHotKey — не слетают после простоя и сна экрана."""
    import ctypes
    from ctypes import wintypes

    WM_HOTKEY = 0x0312
    MOD_NOREPEAT = 0x4000

    def _safe_call(fn, label):
        try:
            fn()
        except Exception as ex:
            print(f"  [!] Ошибка хоткея {label}: {ex}")

    def _loop():
        user32 = ctypes.windll.user32
        cb_map = {}
        ok_names = []
        for hk_id, (mods, vk, name, cb) in enumerate(bindings, 1):
            if user32.RegisterHotKey(None, hk_id, mods | MOD_NOREPEAT, vk):
                cb_map[hk_id] = (name, cb)
                ok_names.append(name)
            else:
                print(f"  [!] RegisterHotKey занят для {name} -> fallback на keyboard")
                try:
                    keyboard.add_hotkey(
                        name.lower(),
                        lambda f=cb, lb=name: threading.Thread(target=_safe_call, args=(f, lb), daemon=True).start(),
                    )
                except Exception as ex:
                    print(f"  [!] Не удалось назначить {name}: {ex}")
        print(f"  [⌨️ Win32 Hotkeys] Активны: {', '.join(ok_names)}")

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == WM_HOTKEY and msg.wParam in cb_map:
                name, cb = cb_map[msg.wParam]
                threading.Thread(target=_safe_call, args=(cb, name), daemon=True).start()

    threading.Thread(target=_loop, daemon=True).start()


def on_f9():
    global force_ptt_requested
    abort_current_speech()
    if not is_busy:
        force_ptt_requested = True
        print("\n[F9] Активация микрофона...")


def on_f6():
    abort_current_speech()
    print("\n[🛑 F6] Озвучка остановлена.")


def on_f8():
    global wake_word_enabled
    wake_word_enabled = not wake_word_enabled
    muted = not wake_word_enabled
    state = "ВКЛЮЧЕНО (локальный поток Vosk)" if wake_word_enabled else "ВЫКЛЮЧЕНО (только по кнопке F9)"
    print(f"\n[F8] Фоновое прослушивание микрофона: {state}")
    skill_hud.set_hud_muted(muted)
    skill_web_ui.set_mic_muted(muted)
    skill_hud.log_to_hud("sys", "🔇 Микрофон в мьюте (только F9)" if muted else "🎙 Фоновый микрофон включён")
    try:
        import winsound
        sfx = VOICE_PACK_DIR / ("mic_off.wav" if muted else "mic_on.wav")
        if sfx.exists():
            winsound.PlaySound(str(sfx), winsound.SND_FILENAME | winsound.SND_ASYNC)
    except Exception:
        pass


def on_f7():
    global mic_select_requested
    if not is_busy:
        mic_select_requested = True


def on_f10():
    skill_hud.toggle_hud()


def on_esc():
    global stop_requested
    abort_current_speech()
    stop_requested = True


def run_remote_command(text: str, speak_on_pc: bool = False) -> str:
    """Выполняет команду из локальной сети, возвращая текстовый ответ без озвучки на ПК (если speak=False)."""
    _speech_tls.capture_list = []
    _speech_tls.mute_pc = not speak_on_pc
    try:
        route_user_command(text, from_hud=False)
        return " ".join(_speech_tls.capture_list).strip() or "Команда выполнена."
    finally:
        _speech_tls.capture_list = None
        _speech_tls.mute_pc = False
        skill_hud.set_hud_state("IDLE")
        skill_web_ui.set_state("IDLE")


def main():
    global force_ptt_requested, text_input_requested, mic_select_requested, is_busy, active_mic_index

    init_audio_cache()
    skill_ears.ensure_vosk_model()
    prewarm_ollama()
    active_mic_index = load_saved_mic_index()

    print("=====================================================")
    print("  ДЖАРВИС: ЯДРО v3.4 (Howdy Voice + 12s Active Chat) ")
    print("=====================================================")
    print("Новые возможности v3.4:")
    print("  • Подключен голосовой пак из Priler/jarvis (voice_pack/)")
    print("  • 12-секундное окно живого диалога после ответа + фильтр шума ('с с с')")
    print("  • Голосовая команда 'Джарвис, отключись' — штатное выключение")
    print("=====================================================")

    skill_hud.start_hud(
        on_command_fn=lambda txt: route_user_command(txt, from_hud=True),
        action_callbacks={"ptt": on_f9, "stop": abort_current_speech, "mute": on_f8}
    )
    skill_web_ui.start_local_ui_bridge(
        on_command_fn=lambda txt: route_user_command(txt, from_hud=False),
        action_callbacks={"ptt": on_f9, "stop": abort_current_speech, "hud": on_f10, "mute": on_f8},
        on_sync_command_fn=run_remote_command,
        port=8765
    )
    _start_win32_hotkeys([
        (0x0000, 0x78, "F9", on_f9),
        (0x0000, 0x75, "F6", on_f6),
        (0x0000, 0x77, "F8", on_f8),
        (0x0000, 0x76, "F7", on_f7),
        (0x0000, 0x79, "F10", on_f10),
        (0x0002 | 0x0001, 0x7B, "Ctrl+Alt+F12", on_esc),
    ])

    speak("Системы запущены. К вашим услугам, сэр.", pack_category="ready")
    skill_ha.start_ups_watchdog(speak, lambda: stop_requested)

    while not stop_requested:
        if mic_select_requested:
            mic_select_requested = False
            is_busy = True
            interactive_select_mic()
            is_busy = False
            continue

        if force_ptt_requested:
            force_ptt_requested = False
            is_busy = True
            phrase, pcm_buf = skill_ears.listen_stream_phrase(
                active_mic_index, WAKE_WORDS, require_wake_word=False, max_wait_seconds=6.0, play_beep_fn=play_ready_beep
            )
            if phrase:
                print(f"[🎤 Локальный STT (F9)]: {phrase}")
                route_user_command(phrase, pcm_buf)
            else:
                skill_audio.unduck()
                skill_hud.set_hud_state("IDLE")
                skill_web_ui.set_state("IDLE")
            is_busy = False
            continue

        if text_input_requested:
            text_input_requested = False
            is_busy = True
            try:
                typed = input("\n[⌨️ Введите команду]: ").strip()
                if typed:
                    route_user_command(typed)
            except EOFError:
                pass
            is_busy = False
            continue

        if wake_word_enabled:
            heard, pcm_buf = skill_ears.listen_stream_phrase(
                active_mic_index, WAKE_WORDS, require_wake_word=True, max_wait_seconds=1.5, play_beep_fn=play_ready_beep
            )
            if heard:
                if force_ptt_requested:
                    force_ptt_requested = False
                    is_busy = True
                    print(f"\n[🎤 Перехват F9]: {heard}")
                    route_user_command(heard, pcm_buf)
                    is_busy = False
                    continue

                has_wake, command_tail = extract_after_wake_word(heard)
                if has_wake and len(command_tail) > 1:
                    is_busy = True
                    print(f"\n[🎤 Мгновенный Vosk]: {heard}")
                    route_user_command(command_tail, pcm_buf)
                    is_busy = False
                elif not has_wake and is_in_dialogue_window() and not is_noise_or_garbage(heard):
                    is_busy = True
                    print(f"\n[🎤 Активный диалог (12с)]: {heard}")
                    route_user_command(heard, pcm_buf)
                    is_busy = False
        else:
            time.sleep(0.06)

    speak("Отключаюсь, сэр.", pack_category="off")


if __name__ == "__main__":
    main()