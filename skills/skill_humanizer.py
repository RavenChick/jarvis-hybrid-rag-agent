import re, subprocess, wiki_agent
from pathlib import Path

RULES = Path(r"./\prompts\avoid_ai_writing.md")
TRIGGERS = ("перепиши по человечески", "убери ии стиль", "убери нейросетевой стиль", "убери штампы", "очеловечь", "анти ии")

def _clip_get():
    r = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"], capture_output=True, text=True, encoding="utf-8", errors="ignore")
    return (r.stdout or "").strip()

def _clip_set(t):
    subprocess.run(["clip"], input=t.encode("utf-16le"), check=True)
def check_and_run(user_text, norm_text, call_llm_fn, provider):
    if not any(t in norm_text for t in TRIGGERS):
        return None
    m = re.search(r"(?:перепиши\s+по[-\s]человечески|убери\s+(?:ии|нейросетевой)[-\s]?стиль|убери\s+штампы|очеловечь(?:\s+текст)?|анти[-\s]?ии)[:\s,—-]*(.*)$", user_text.strip(), re.I | re.S)
    payload = (m.group(1).strip() if m else "") or _clip_get()
    if not payload:
        return "Буфер обмена пуст, сэр."
    orig_fn = wiki_agent.ensure_providers_config
    base_cfg = dict(orig_fn())
    clouds = list(dict.fromkeys([p for p in [provider, base_cfg.get("analytical_provider"), *base_cfg.get("fallback_order", [])] if p and p != "ollama"]))
    rules = RULES.read_text(encoding="utf-8")
    cleaned = ""
    for p in clouds:
        print(f"  [Humanizer] Пробую облако: {p}...")
        wiki_agent.ensure_providers_config = lambda p=p: {**base_cfg, "fallback_order": clouds, "default_provider": p}
        try:
            res = call_llm_fn(rules, f"Исходный текст:\n{payload}", preferred_provider=p, json_mode=False).strip()
            if res and not res.startswith(("[Ошибка", "[Error")):
                cleaned = res
                break
        except Exception as e:
            print(f"  [!] {p}: {e}")
        finally:
            wiki_agent.ensure_providers_config = orig_fn
    cleaned = re.sub(r"^```[a-zA-Z]*\n|\n```$", "", cleaned).strip()
    if not cleaned:
        return "Облачные модели недоступны, сэр. Не стал портить текст локальной моделью."
    _clip_set(cleaned)
    return "Текст очищен от ИИ-штампов и скопирован в буфер обмена."
