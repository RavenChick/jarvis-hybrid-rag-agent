import re
from difflib import SequenceMatcher
from pathlib import Path
import vault_index
import wiki_agent

TAG_KEYWORDS = {
    "#волга": (
        "волга", "волге", "волгу", "газ 24", "газ-24", "змз", "умз", "402",
        "карбюратор", "трамблер", "дворники", "гбц", "клапана", "тормоз", "гараж", "авто",
    ),
    "#умныйдом": (
        "роутер", "openwrt", "keenetic", "vpn", "vless", "xray", "zigbee", "zha",
        "чайник", "шторы", "ибп", "nut", "revo", "рево", "сервер", "mqtt", "home assistant",
    ),
    "#джарвис": ("джарвис", "jarvis", "vosk", "whisper", "ollama", "hud", "озвучк"),
    "#сад": ("антисептик", "неомид", "neomid", "хм-11", "теплиц", "сад", "дача", "растени"),
    "#стройка": ("доски", "брус", "калитка", "ворота", "стройк", "ремонт дома"),
    "#дом": ("болотникова", "щиток", "автомат", "смеситель", "фильтр", "гейзер", "квартира"),
    "#мастит": ("мастит", "штамм", "staphylococcus", "aureus", "blast", "ncbi", "ген", "бактери"),
    "#работа": ("резюме", "ваканс", "собесед", "hh", "работ", "cv"),
    "#пк": ("celeron", "478", "элт", "crt", "монитор", "antix", "ventoy", "xbox", "ретро", "комп"),
    "#докер": ("docker", "докер", "контейнер", "compose"),
}

TAG_TO_REL_PATH = {
    "волга": "10_Projects/Волга/Волга.md",
    "гараж": "10_Projects/Волга/Волга.md",
    "авто": "10_Projects/Волга/Волга.md",
    "умныйдом": "10_Projects/Home_Garden/Home assistant.md",
    "умный дом": "10_Projects/Home_Garden/Home assistant.md",
    "сеть": "10_Projects/Home_Garden/Home assistant.md",
    "джарвис": "10_Projects/Home_Garden/Локальный AI проект (Голосовой помошник).md",
    "сад": "10_Projects/Home_Garden/По саду.md",
    "дача": "10_Projects/Home_Garden/По саду.md",
    "стройка": "10_Projects/Стройка/Стройка.md",
    "дом": "10_Projects/Home_Garden/По квартире.md",
    "квартира": "10_Projects/Home_Garden/По квартире.md",
    "мастит": "10_Projects/Mastitis/Mastitis.md",
    "биоинформатика": "10_Projects/Pet-progect for Bioinformatics.md",
    "работа": "10_Projects/Работа/Дела по работе.md",
    "бэклог": "10_Projects/Backlog.md",
    "backlog": "10_Projects/Backlog.md",
    "пк": "20_Resources/Tech_Hardware/Компы_0021.md",
    "железо": "20_Resources/Tech_Hardware/Компы_0021.md",
    "ретро": "20_Resources/Tech_Hardware/Компы_0021.md",
    "докер": "02_Learning/Docker/2026-09-02-Docker-Log.md",
    "docker": "02_Learning/Docker/2026-09-02-Docker-Log.md",
}


def get_inbox_file() -> Path:
    inbox_dir = wiki_agent.VAULT_PATH / "00_Inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    for name in ("Дела на сегодня.md", "Дела к сегодня.md"):
        candidate = inbox_dir / name
        if candidate.exists():
            return candidate
    return inbox_dir / "Дела на сегодня.md"


def get_jarvis_inbox_file() -> Path:
    inbox_dir = wiki_agent.VAULT_PATH / "00_Inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    return inbox_dir / "Inbox_Jarvis.md"


def _all_inbox_files() -> list[Path]:
    files = []
    for p in (get_jarvis_inbox_file(), get_inbox_file()):
        if p.exists() and p not in files:
            files.append(p)
    return files


def infer_project_hint(text: str, explicit_hint: str = "") -> str:
    combined = f"{explicit_hint} {text}".lower()
    if "#" in text:
        return ""
    for tag, keywords in TAG_KEYWORDS.items():
        if any(kw in combined for kw in keywords):
            return tag
    if explicit_hint:
        clean = re.sub(r"^(?:в\s+)?(?:проект|папку|раздел|ресурс)\s+", "", explicit_hint.strip(), flags=re.I)
        for key in TAG_TO_REL_PATH:
            if key in clean.lower():
                return f"#{key.replace(' ', '')}"
    return ""


def get_vault_folders_summary() -> str:
    return vault_index.build_compact_map()


def append_to_inbox(entry_type: str, content: str, target_hint: str = "") -> str:
    inbox_file = get_jarvis_inbox_file()
    if not inbox_file.exists():
        inbox_file.write_text("# Inbox Jarvis\n\n", encoding="utf-8")

    tag = infer_project_hint(content, target_hint)
    tag_suffix = f" {tag}" if tag and tag.lower() not in content.lower() else ""
    if entry_type == "task":
        line = f"\n- [ ] {content}{tag_suffix}"
    else:
        line = f"\n\n{content}{tag_suffix}"

    with open(inbox_file, "a", encoding="utf-8") as f:
        f.write(line)
    vault_index.sync_index()
    print(f"  [Fast-Inbox] Записано в {inbox_file.name}: {line.strip()}")
    return tag


def _strip_code_blocks(text: str) -> str:
    return re.sub(r"```.*?```", "", text, flags=re.S)


def read_inbox_summary() -> str:
    open_tasks = []
    notes = []
    all_lines = []

    for fpath in _all_inbox_files():
        raw = _strip_code_blocks(fpath.read_text(encoding="utf-8-sig", errors="ignore"))
        for line in raw.splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            all_lines.append(f"[{fpath.stem}] {s}")
            if re.match(r"^[-*]\s*\[\s*\]", s):
                open_tasks.append(re.sub(r"^[-*]\s*\[\s*\]\s*", "", s))
            elif not re.match(r"^[-*]\s*\[[xX]\]", s):
                notes.append(s)

    if not all_lines:
        return "В инбоксе на сегодня нет открытых задач или заметок."

    print("\n================ СОДЕРЖИМОЕ ИНБОКСА ================")
    for l in all_lines:
        print(f"  {l}")
    print("====================================================")

    parts = []
    if open_tasks:
        parts.append(f"Невыполненных задач: {len(open_tasks)}. Первые из них: " + "; ".join(open_tasks[:4]))
    if notes:
        parts.append(f"Свободных заметок к разбору: {len(notes)}.")
    if not parts:
        parts.append("Все задачи в инбоксе отмечены выполненными.")
    return " ".join(parts)


read_inbox_summary_local = read_inbox_summary


def get_last_inbox_task() -> str:
    for fpath in _all_inbox_files():
        raw = _strip_code_blocks(fpath.read_text(encoding="utf-8-sig", errors="ignore"))
        tasks = [
            re.sub(r"^[-*]\s*\[[xX\s]\]\s*", "", l.strip())
            for l in raw.splitlines()
            if re.match(r"^\s*[-*]\s*\[[xX\s]\]", l)
        ]
        if tasks:
            return tasks[-1]
    return "В инбоксе пока нет задач."


def complete_inbox_task(query: str) -> str:
    q = query.lower().strip()
    q = re.sub(
        r"\b(задачу|дело|пункт|выполненной|выполненным|выполнена|выполнено|готовой|готово|сделанной|в инбоксе|из инбокса)\b",
        "",
        q,
    ).strip()

    # 1. Сначала пробуем инбоксы (поддержка порядковых "первую/вторую/последнюю")
    inbox_items = []
    for fpath in _all_inbox_files():
        lines = fpath.read_text(encoding="utf-8-sig", errors="ignore").splitlines()
        for idx, line in enumerate(lines):
            if re.match(r"^\s*[-*]\s*\[\s*\]", line):
                inbox_items.append((fpath, idx, line))

    chosen = None
    if inbox_items:
        if any(w in q for w in ("первую", "первая", "номер один", "1")):
            chosen = inbox_items[0]
        elif any(w in q for w in ("вторую", "вторая", "номер два", "2")) and len(inbox_items) >= 2:
            chosen = inbox_items[1]
        elif any(w in q for w in ("третью", "третья", "номер три", "3")) and len(inbox_items) >= 3:
            chosen = inbox_items[2]
        elif any(w in q for w in ("последнюю", "последняя")):
            chosen = inbox_items[-1]
        else:
            best_score = 0.0
            q_words = [w[:4] for w in q.split() if len(w) >= 3]
            for item in inbox_items:
                clean = re.sub(r"^\s*[-*]\s*\[\s*\]\s*", "", item[2]).split("->")[0].strip().lower()
                score = SequenceMatcher(None, q, clean).ratio()
                if q_words:
                    hits = sum(1 for st in q_words if st in clean)
                    score = max(score, (hits / len(q_words)) * 0.9)
                if q and q in clean:
                    score = 1.0
                if score > best_score:
                    best_score = score
                    chosen = item
            if best_score < 0.45:
                chosen = None

    if chosen:
        fpath, idx, old_line = chosen
        lines = fpath.read_text(encoding="utf-8-sig", errors="ignore").splitlines()
        title = re.sub(r"^\s*[-*]\s*\[\s*\]\s*", "", old_line).split("->")[0].strip()
        lines[idx] = re.sub(r"^(\s*[-*]\s*)\[\s*\]", r"\1[x]", old_line, count=1)
        fpath.write_text("\n".join(lines) + "\n", encoding="utf-8")
        vault_index.sync_index()
        print(f"  [Task-Done] {fpath.name}: {lines[idx].strip()}")
        return f"Задача отмечена выполненной: {title}"

    # 2. Иначе ищем и закрываем задачу по всему Vault (Backlog, 10_Projects и т.д.)
    ok, msg = vault_index.complete_task_in_vault(q or query)
    return msg


def delete_inbox_task(query: str) -> str:
    q = query.lower().strip()
    q = re.sub(r"\b(задачу|дело|пункт|в инбоксе|из инбокса)\b", "", q).strip()

    items = []
    for fpath in _all_inbox_files():
        lines = fpath.read_text(encoding="utf-8-sig", errors="ignore").splitlines()
        for idx, line in enumerate(lines):
            if re.match(r"^\s*[-*]\s*\[[xX\s]\]", line):
                items.append((fpath, idx, line))

    if not items:
        return "В инбоксе нет задач для удаления."

    chosen = None
    if any(w in q for w in ("первую", "первая", "1")):
        chosen = items[0]
    elif any(w in q for w in ("последнюю", "последняя")):
        chosen = items[-1]
    else:
        best_score = 0.0
        for item in items:
            clean = re.sub(r"^\s*[-*]\s*\[[xX\s]\]\s*", "", item[2]).split("->")[0].strip().lower()
            score = SequenceMatcher(None, q, clean).ratio()
            if q and q in clean:
                score = 1.0
            if score > best_score:
                best_score = score
                chosen = item
        if best_score < 0.4:
            return f"Не нашел задачу для удаления: {q}"

    fpath, idx, _ = chosen
    lines = fpath.read_text(encoding="utf-8-sig", errors="ignore").splitlines()
    removed = re.sub(r"^\s*[-*]\s*\[[xX\s]\]\s*", "", lines.pop(idx)).split("->")[0].strip()
    fpath.write_text("\n".join(lines) + "\n", encoding="utf-8")
    vault_index.sync_index()
    print(f"  [Task-Del] Удалено из {fpath.name}: {removed}")
    return f"Задача удалена: {removed}"


def move_vault_task(task_query: str, target_hint: str) -> str:
    hint_low = target_hint.lower().strip()
    target_rel = None
    for key, rel in TAG_TO_REL_PATH.items():
        if key in hint_low:
            target_rel = rel
            break
    if not target_rel:
        hits = vault_index.search_notes(target_hint, limit=2, with_neighbors=False)
        for h in hits:
            if not vault_index.is_private_no_touch(h["rel_path"]):
                target_rel = h["rel_path"]
                break
    if not target_rel:
        return f"Не понял, в какой проект перенести задачу: {target_hint}"
    _, msg = vault_index.move_task_to_file(task_query, target_rel)
    return msg


def prepare_note_delete(query: str) -> tuple[bool, str, dict | None]:
    """Находит заметку в Vault, проверяет входящие ссылки и задачи (0 токенов)."""
    import sqlite3
    import vault_index

    q = query.strip().strip("«»\"'.,:;!?").strip()
    if not q:
        return False, "Укажите название заметки для удаления.", None

    vault_index.sync_index()
    con = sqlite3.connect(str(vault_index.DB_PATH))
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute("SELECT rel_path, stem, title FROM notes").fetchall()
        ql = q.lower()
        exact = [r for r in rows if r["stem"].lower() == ql or r["title"].lower() == ql]
        partial = [r for r in rows if ql in r["stem"].lower() or ql in r["title"].lower()]
        matches = exact or partial
        if not matches:
            fts = vault_index.search_notes(q, limit=3, with_neighbors=False)
            matches = [{"rel_path": h["rel_path"], "stem": h["stem"], "title": h.get("title", h["stem"])} for h in fts]

        if not matches:
            return False, f"Заметка «{q}» не найдена в базе знаний.", None

        target = matches[0]
        rel_path = target["rel_path"]
        stem = target["stem"]

        if vault_index.is_private_no_touch(rel_path) or rel_path.lower() in {"00_index.md", "00_log.md", "agents.md"}:
            return False, f"Заметка {rel_path} защищена от голосового удаления.", None

        backlinks = [
            r["src_path"]
            for r in con.execute(
                "SELECT DISTINCT src_path FROM links WHERE LOWER(target_stem) = LOWER(?) AND src_path != ?",
                (stem, rel_path),
            ).fetchall()
        ]
        open_tasks = con.execute(
            "SELECT COUNT(*) FROM tasks WHERE rel_path = ? AND done = 0",
            (rel_path,),
        ).fetchone()[0]
    finally:
        con.close()

    warn_parts = []
    if backlinks:
        warn_parts.append(f"входящих ссылок: {len(backlinks)}")
    if open_tasks:
        warn_parts.append(f"открытых задач: {open_tasks}")
    warn_str = f" Внимание — {', '.join(warn_parts)}." if warn_parts else ""

    plan = {"rel_path": rel_path, "stem": stem, "backlinks": backlinks}
    msg = f"Найдена заметка {rel_path}.{warn_str} Переместить в корзину Obsidian? Подтвердите: да или отмена."
    return True, msg, plan


def execute_note_delete(plan: dict) -> str:
    """Безопасно перемещает заметку в .trash/ и обновляет индекс."""
    import datetime
    import shutil
    import vault_index

    rel_path = plan["rel_path"]
    stem = plan["stem"]
    backlinks = plan.get("backlinks") or []

    src = vault_index.VAULT_PATH / rel_path
    if not src.exists():
        vault_index.sync_index()
        return f"Файл {rel_path} уже отсутствует."

    trash_dir = vault_index.VAULT_PATH / ".trash"
    trash_dir.mkdir(parents=True, exist_ok=True)
    dst = trash_dir / src.name
    if dst.exists():
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        dst = trash_dir / f"{src.stem}_{stamp}{src.suffix}"

    shutil.move(str(src), str(dst))
    vault_index.sync_index()

    tail = ""
    if backlinks:
        sample = ", ".join(backlinks[:3])
        tail = f" Проверьте ссылки в: {sample}."
    return f"Заметка «{stem}» перемещена в корзину, индекс обновлён.{tail}"
