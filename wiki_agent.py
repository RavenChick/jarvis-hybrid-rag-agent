import argparse
from collections import defaultdict
import datetime
import json
import os
import re
import socket
import urllib.error
import urllib.request
from pathlib import Path
import vault_index

# Принудительный IPv4 для стабильной работы через sing-box tun0
_orig_getaddrinfo = socket.getaddrinfo
def _ipv4_only_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    return _orig_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)
socket.getaddrinfo = _ipv4_only_getaddrinfo

# === ПУТИ И ЛИМИТЫ ===
VAULT_PATH = Path(os.getenv("OBSIDIAN_VAULT_PATH", str(Path(__file__).resolve().parent / "sample_vault")))
AGENT_DIR = Path(str(Path(__file__).resolve().parent))
PROVIDERS_FILE = AGENT_DIR / "providers.json"

MAX_CONTEXT_CHARS = 45000
MAX_FILES_TO_READ = 35

FORBIDDEN_PARTS = {"Personal", "Finance", "Health", "Attachments", ".obsidian", ".trash", ".stfolder"}
TARGET_DIRS = ["02_Learning", "10_Projects", "20_Resources"]

DEFAULT_PROVIDERS_CONFIG = {
    "default": "openrouter",
    "providers": {
        "openrouter": {
            "url": "https://openrouter.ai/api/v1/chat/completions",
            "api_key": "ВСТАВЬ_КЛЮЧ_OPENROUTER_ЗДЕСЬ",
            "model": "openrouter/free"
        },
        "aistudio": {
            "url": "https://generativelanguage.googleapis.com/v1beta",
            "api_key": "ВСТАВЬ_КЛЮЧ_AISTUDIO_ЗДЕСЬ",
            "model": "gemini-3.5-flash"
        },
        "deepseek": {
            "url": "https://api.deepseek.com/v1/chat/completions",
            "api_key": "ВСТАВЬ_КЛЮЧ_DEEPSEEK_ЗДЕСЬ",
            "model": "deepseek-chat"
        },
        "ollama": {
            "url": "http://localhost:11434/v1/chat/completions",
            "api_key": "ollama",
            "model": "qwen2.5:7b"
        }
    }
}


def ensure_providers_config() -> dict:
    AGENT_DIR.mkdir(parents=True, exist_ok=True)
    if not PROVIDERS_FILE.exists():
        PROVIDERS_FILE.write_text(
            json.dumps(DEFAULT_PROVIDERS_CONFIG, indent=4, ensure_ascii=False),
            encoding="utf-8"
        )
        print(f"[+] Создан шаблон ключей: {PROVIDERS_FILE}")
    # utf-8-sig автоматически игнорирует BOM от PowerShell и Notepad
    return json.loads(PROVIDERS_FILE.read_text(encoding="utf-8-sig"))


def get_active_provider(provider_name: str | None, model_override: str | None) -> tuple[str, str, str, str]:
    cfg = ensure_providers_config()
    active_name = provider_name or cfg.get("default", "openrouter")
    providers = cfg.get("providers", {})
    if active_name not in providers:
        raise ValueError(f"Провайдер '{active_name}' не найден. Доступны: {list(providers.keys())}")
    p = providers[active_name]
    return active_name, p["url"], p["api_key"], (model_override or p["model"])


def is_safe_path(path: Path) -> bool:
    try:
        rel = path.resolve().relative_to(VAULT_PATH.resolve())
        return not any(part in FORBIDDEN_PARTS for part in rel.parts)
    except ValueError:
        return False


def cmd_reindex():
    ensure_providers_config()
    index_file = VAULT_PATH / "00_Index.md"
    raw = index_file.read_text(encoding="utf-8-sig") if index_file.exists() else "# Главный индекс базы знаний\n"

    clean_header = re.split(r"\n---\s*\n## [Аа]?втоматический реестр", raw)[0].rstrip()
    today = datetime.date.today().isoformat()
    lines = [
        clean_header,
        "\n---",
        f"## Автоматический реестр существующих заметок ({today})\n",
    ]

    total_count = 0
    for d in TARGET_DIRS:
        folder = VAULT_PATH / d
        if not folder.exists():
            continue
        lines.append(f"### Раздел: {d}")
        for md in sorted(folder.rglob("*.md")):
            if not is_safe_path(md):
                continue
            rel_dir = md.parent.relative_to(VAULT_PATH).as_posix()
            lines.append(f"* [[{md.stem}]] *(папка: `{rel_dir}`)*")
            total_count += 1
        lines.append("")

    index_file.write_text("\n".join(lines), encoding="utf-8")
    print(f"[OK] 00_Index.md успешно обновлен! Проиндексировано заметок: {total_count}")


def extract_json(text: str) -> dict:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.MULTILINE)
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    return json.loads(match.group(0) if match else cleaned)


def call_llm(system_prompt: str, user_prompt: str, url: str, api_key: str, model: str, json_mode: bool = False) -> str:
    # Если выбран Google AI Studio — используем прямой нативный протокол generateContent (без зависаний /openai/)
    if "generativelanguage.googleapis.com" in url:
        clean_model = model.replace("models/", "")
        native_url = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_model}:generateContent?key={api_key}"
        gen_cfg = {"temperature": 0.2}
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"

        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": gen_cfg,
        }
        req = urllib.request.Request(
            native_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JarvisAgent/2.1",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data["candidates"][0]["content"]["parts"][0]["text"]
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")
            raise RuntimeError(f"HTTP ошибка {e.code} от Google AI Studio (модель {clean_model}):\n{err_body}")
        except (urllib.error.URLError, TimeoutError) as e:
            raise RuntimeError(f"Таймаут или ошибка сети Google AI Studio ({clean_model}): {e}")

    if "11434" in url:
        o_url = url.split("/v1/")[0].split("/api/")[0].rstrip("/") + "/api/chat"
        o_payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
            "options": {"temperature": 0.2, "num_ctx": 4096, "num_predict": 2400 if json_mode else 700},
        }
        if "qwen3" in model:
            o_payload["think"] = False
        if json_mode:
            o_payload["format"] = "json"
        req = urllib.request.Request(o_url, data=json.dumps(o_payload).encode("utf-8"), headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                txt = ((data.get("message") or {}).get("content") or "").strip()
                txt = __import__("re").sub(r"<think>.*?</think>", "", txt, flags=__import__("re").S).strip()
                if not txt:
                    raise RuntimeError(f"Пустой ответ от {model}")
                return txt
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"HTTP ошибка {e.code} от {o_url} (модель {model}):\n{e.read().decode('utf-8', errors='ignore')}")
        except (urllib.error.URLError, TimeoutError) as e:
            raise RuntimeError(f"Таймаут или ошибка сети при обращении к {o_url} ({model}): {e}")
    # Стандартный OpenAI-совместимый вызов (OpenRouter, DeepSeek, Ollama)
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.2,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    if "openrouter.ai" in url and "nemotron" in model:
        payload["reasoning"] = {"effort": "none"}
    elif "api.groq.com" in url and "gpt-oss" in model:
        payload["reasoning_effort"] = "low"
    elif "api.groq.com" in url and "qwen" in model:
        payload["max_tokens"] = 512
    elif "localhost:11434" in url and "qwen3" in model:
        payload["think"] = False

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "HTTP-Referer": "http://localhost",
            "X-Title": "Jarvis-Obsidian-Agent",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JarvisAgent/2.1",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            txt = (data["choices"][0]["message"].get("content") or "").strip()
            txt = __import__("re").sub(r"<think>.*?</think>", "", txt, flags=__import__("re").S).strip()
            if not txt:
                raise RuntimeError(f"Пустой ответ от {model}")
            return txt
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"HTTP ошибка {e.code} от {url} (модель {model}):\n{err_body}")
    except (urllib.error.URLError, TimeoutError) as e:
        raise RuntimeError(f"Таймаут или ошибка сети при обращении к {url} ({model}): {e}")


def read_vault_file(rel_path: str) -> str:
    target = VAULT_PATH / rel_path
    if target.exists() and is_safe_path(target):
        return target.read_text(encoding="utf-8-sig")
    return ""


def find_note_by_name(note_name: str) -> Path | None:
    clean_name = note_name.replace("[[", "").replace("]]", "").strip()
    if not clean_name.endswith(".md"):
        clean_name += ".md"
    for p in VAULT_PATH.rglob("*.md"):
        if p.name.lower() == clean_name.lower() and is_safe_path(p):
            return p
    return None


def diversify_notes_by_folder(note_names: list[str]) -> list[tuple[str, Path | None]]:
    folder_buckets = defaultdict(list)
    missing = []

    for name in note_names:
        path = find_note_by_name(name)
        if path:
            folder_key = path.parent.relative_to(VAULT_PATH).as_posix()
            folder_buckets[folder_key].append((name, path))
        else:
            missing.append((name, None))

    interleaved = []
    bucket_lists = list(folder_buckets.values())
    max_len = max((len(b) for b in bucket_lists), default=0)
    for i in range(max_len):
        for b in bucket_lists:
            if i < len(b):
                interleaved.append(b[i])

    return interleaved + missing


def _smart_excerpt(body: str, query: str, max_chars: int = 3500) -> str:
    body = body.strip()
    if len(body) <= max_chars:
        return body

    head_len = 700
    tail_len = 1100
    head = body[:head_len].rstrip()
    tail = body[-tail_len:].lstrip()
    middle = body[head_len:-tail_len].strip()

    mid_budget = max_chars - len(head) - len(tail) - 60
    if not middle or mid_budget < 200:
        return f"{head}\n\n...[пропущено]...\n\n{tail}"

    raw_blocks = re.split(r"\n(?=#{1,4}\s)|\n{2,}", middle)
    blocks = [b.strip() for b in raw_blocks if b.strip()]
    terms = vault_index._query_terms(query)

    scored = []
    for idx, blk in enumerate(blocks):
        low = blk.lower()
        uniq = sum(1 for t in terms if t in low)
        total = sum(low.count(t) for t in terms)
        if uniq > 0:
            scored.append((uniq * 10 + min(total, 10), idx, blk))

    scored.sort(key=lambda x: (-x[0], x[1]))
    picked = []
    used = 0
    for _, idx, blk in scored:
        snippet = blk[:900] + ("..." if len(blk) > 900 else "")
        if used + len(snippet) + 20 > mid_budget:
            if not picked:
                picked.append((idx, snippet[:mid_budget]))
            continue
        picked.append((idx, snippet))
        used += len(snippet) + 20

    if not picked:
        return f"{head}\n\n...[пропущено]...\n\n{tail}"

    picked.sort(key=lambda x: x[0])
    mid_text = "\n\n...\n\n".join(txt for _, txt in picked)
    return f"{head}\n\n...[пропущено]...\n\n{mid_text}\n\n...[пропущено]...\n\n{tail}"


def cmd_query(question: str, provider_name: str | None, model_override: str | None) -> str:
    p_name, url, key, model = get_active_provider(provider_name, model_override)
    print(f"[*] Wiki-Query | Провайдер: {p_name} | Модель: {model}")

    hits = vault_index.search_notes(question, limit=5, with_neighbors=True)
    context_blocks = []
    total_chars = 0
    max_local_chars = 6500

    for h in hits:
        body = (h.get("body") or "").strip()
        if not body:
            continue
        body = _smart_excerpt(body, question, max_chars=2600)
        if total_chars + len(body) > max_local_chars and context_blocks:
            break
        rel = h["rel_path"]
        via = h.get("via", "fts")
        print(f"  + [{via}] {rel} ({len(body)} симв.)")
        context_blocks.append(f"=== ФАЙЛ: {rel} ===\n{body}")
        total_chars += len(body)

    if not context_blocks:
        vmap = vault_index.build_compact_map()
        full_context = f"Прямых совпадений в заметках не найдено. Карта хранилища:\n{vmap}"
    else:
        full_context = "\n\n".join(context_blocks)

    sys_prompt = (
        "Ты — личный ИИ-архивариус базы знаний Obsidian. Отвечай строго по фактам из "
        "переданного контекста на русском языке, кратко и сразу с сути (без вводных фраз "
        "вроде «На основе контекста...»). Указывай [[Имя]] заметки-источника. Не выдумывай."
    )
    user_prompt = f"Контекст из базы знаний:\n{full_context}\n\nВопрос: {question}"
    print(f"[*] В контекст ушло {len(context_blocks)} заметок ({total_chars} симв.).")
    answer = call_llm(sys_prompt, user_prompt, url, key, model)
    print("\n=== ОТВЕТ ДЖАРВИСА ===\n")
    print(answer)
    return answer


PERSISTENT_INBOX_NAMES = {"дела на сегодня.md", "дела к сегодня.md", "inbox_jarvis.md"}


def _has_non_task_notes(raw_text: str) -> bool:
    clean = re.sub(r"```.*?```", "", raw_text, flags=re.S)
    for line in clean.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if re.match(r"^[-*]\s*\[[xX\s]\]", s):
            continue
        return True
    return False


def _keep_only_existing_tasks(raw_text: str, filename: str) -> str:
    """Оставляет в постоянном инбоксе только исходные чекбоксы и dataview-блоки, отсекая галлюцинации LLM."""
    kept = []
    in_dv = False
    for line in raw_text.splitlines():
        s = line.strip()
        if s.startswith("```dataview"):
            in_dv = True
            kept.append(line)
            continue
        if in_dv:
            kept.append(line)
            if s.startswith("```"):
                in_dv = False
            continue
        if re.match(r"^[-*]\s*\[[xX\s]\]", s):
            kept.append(line)
    default_hdr = "# Inbox Jarvis" if filename.lower() == "inbox_jarvis.md" else "# Дела на сегодня"
    return (default_hdr + "\n\n" + "\n".join(kept) + "\n") if kept else (default_hdr + "\n")


def cmd_ingest(apply_changes: bool, provider_name: str | None, model_override: str | None):
    p_name, url, key, model = get_active_provider(provider_name, model_override)
    print(f"[*] Ingest | Режим: {'APPLY' if apply_changes else 'DRY-RUN'} | {p_name}/{model}")

    vmap = vault_index.build_compact_map()
    inbox_dir = VAULT_PATH / "00_Inbox"
    raw_files = [
        f for f in inbox_dir.rglob("*")
        if f.is_file() and f.suffix.lower() in {".md", ".txt", ".log"}
    ]
    if not raw_files:
        print("[!] В папке 00_Inbox нет файлов для разбора.")
        return

    sys_prompt = (
        "Ты — локальный ИИ-архивариус Obsidian (метод Wiki LLM). Разбирай свободные мысли "
        "в структурированный Markdown со ссылками [[Имя]] и YAML frontmatter. "
        "ЗАПРЕЩЕНО писать в 20_Resources/Personal/, 20_Resources/Finance/, 20_Resources/Health/. "
        "Задачи (- [ ]) и блоки dataview всегда оставляй в remaining_inbox_text."
    )

    for f in raw_files:
        raw_text = f.read_text(encoding="utf-8-sig").strip()
        if not raw_text or "#no-ingest" in raw_text.lower():
            continue
        is_persistent = f.name.lower() in PERSISTENT_INBOX_NAMES
        if is_persistent and not _has_non_task_notes(raw_text):
            print(f"  [=] {f.name}: только чекбоксы (разбирает Revo), пропускаю (0 токенов).")
            continue

        related = vault_index.search_notes(raw_text[:400], limit=5, with_neighbors=False)
        rel_links = ", ".join(f"[[{r['stem']}]] ({r['rel_path']})" for r in related) or "нет"

        prompt = (
            f"Компактная карта хранилища:\n{vmap}\n\n"
            f"Похожие существующие заметки для связей: {rel_links}\n\n"
            f"Входящий файл ({f.name}):\n{raw_text}\n\n"
            "Правила:\n"
            "1. Свободные мысли оформи связным текстом в целевой файл (target_path) в 02_Learning, 10_Projects или 20_Resources (не в Private). НЕ разбивай мысль на задачи (- [ ]).\n"
            "2. В remaining_inbox_text оставляй ТОЛЬКО уже существующие в исходном файле строки с чекбоксами (- [ ] / - [x]) и блоки ```dataview```.\n"
            "3. ЗАПРЕЩЕНО придумывать новые чекбоксы (- [ ]) или записывать ссылки [[...]] в remaining_inbox_text.\n"
            "4. Если свободных мыслей для переноса нет — верни {\"skip\": true}.\n"
            "5. НЕ создавай новые подпапки с именами существующих файлов (клади только в уже существующие папки из карты).\n\n"
            "Верни СТРОГО валидный JSON:\n"
            "{\n"
            '  "skip": false,\n'
            '  "target_path": "относительный путь (например, 10_Projects/Волга/Заметка.md)",\n'
            '  "markdown_content": "готовый Markdown на русском со ссылками [[...]]",\n'
            '  "index_entry": "- [[Название]] *(папка: `Путь`)* — краткое описание",\n'
            '  "summary_log": "краткая запись для 00_Log.md",\n'
            '  "remaining_inbox_text": "текст, который остаётся в файле инбокса"\n'
            "}"
        )
        plan_raw = call_llm(sys_prompt, prompt, url, key, model, json_mode=True)
        plan = extract_json(plan_raw)

        if plan.get("skip"):
            print(f"  [=] {f.name}: нечего переносить.")
            continue

        target_rel = str(plan.get("target_path", "")).replace("\\", "/").lstrip("/")
        dest_path = VAULT_PATH / target_rel
        if not target_rel or vault_index.is_private_no_touch(target_rel) or not is_safe_path(dest_path):
            print(f"  [ОШИБКА БЕЗОПАСНОСТИ] Запрещённый путь: {target_rel}")
            continue

        print(f"  -> Куда положить: {target_rel}")
        if not apply_changes:
            print(plan.get("markdown_content", ""))
            continue

        dest_path.parent.mkdir(parents=True, exist_ok=True)
        today = datetime.date.today().isoformat()
        if dest_path.exists():
            with open(dest_path, "a", encoding="utf-8") as out:
                out.write(f"\n\n## Дополнение ({today})\n" + plan["markdown_content"])
        else:
            dest_path.write_text(plan["markdown_content"], encoding="utf-8")

        if plan.get("index_entry"):
            idx_file = VAULT_PATH / ("00_index.md" if (VAULT_PATH / "00_index.md").exists() else "00_Index.md")
            with open(idx_file, "a", encoding="utf-8") as idx:
                idx.write(f"\n{plan['index_entry']}")

        log_file = VAULT_PATH / ("00_log.md" if (VAULT_PATH / "00_log.md").exists() else "00_Log.md")
        with open(log_file, "a", encoding="utf-8") as lg:
            lg.write(f"\n* **{today}**: {plan.get('summary_log', 'Ingest')} (`{f.name}` -> `{target_rel}`)")

        archive_file = VAULT_PATH / "30_Archive" / "Notes_Archive" / f"{today[:7]}-Inbox-Archive.md"
        archive_file.parent.mkdir(parents=True, exist_ok=True)
        with open(archive_file, "a", encoding="utf-8") as arch:
            arch.write(f"\n\n## Архив из {f.name} ({today})\n{raw_text}\n")

        if is_persistent:
            f.write_text(_keep_only_existing_tasks(raw_text, f.name), encoding="utf-8")
            print(f"  [OK] Разобрано в {target_rel}, {f.name} очищен от разобранных мыслей.")
        else:
            f.unlink(missing_ok=True)
            print(f"  [OK] Разобрано в {target_rel}, временный файл {f.name} удалён.")

    vault_index.sync_index()


def cmd_lint():
    index_text = read_vault_file("00_Index.md")
    all_notes = {}
    for d in TARGET_DIRS:
        folder = VAULT_PATH / d
        if folder.exists():
            for md in folder.rglob("*.md"):
                if is_safe_path(md):
                    all_notes[md.stem.lower()] = md

    unindexed = [p.relative_to(VAULT_PATH).as_posix() for stem, p in all_notes.items() if f"[[{p.stem}]]" not in index_text]
    print(f"[*] Всего заметок в рабочих папках: {len(all_notes)}")
    print(f"[*] Не упомянуты в 00_Index.md: {len(unindexed)}")
    for u in unindexed[:15]:
        print(f"  - {u}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Jarvis Obsidian Wiki Agent v2.2")
    parser.add_argument("-p", "--provider", type=str, default=None, help="Провайдер: openrouter, aistudio, deepseek, ollama")
    parser.add_argument("-m", "--model", type=str, default=None, help="Переопределить имя модели на лету")

    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("reindex", help="Обновить реестр заметок в 00_Index.md")
    sub.add_parser("lint", help="Проверить базу на пропущенные в индексе файлы")

    p_ingest = sub.add_parser("ingest", help="Разобрать 00_Inbox")
    p_ingest.add_argument("--apply", action="store_true", help="Записать изменения на диск (иначе dry-run)")

    p_query = sub.add_parser("query", help="Задать вопрос по базе знаний")
    p_query.add_argument("question", type=str, help="Текст вопроса")

    args = parser.parse_args()
    if args.cmd == "reindex":
        cmd_reindex()
    elif args.cmd == "lint":
        cmd_lint()
    elif args.cmd == "ingest":
        cmd_ingest(apply_changes=args.apply, provider_name=args.provider, model_override=args.model)
    elif args.cmd == "query":
        cmd_query(args.question, provider_name=args.provider, model_override=args.model)
    else:
        parser.print_help()
