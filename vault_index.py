import os
import datetime
import re
import sqlite3
import time
from collections import defaultdict
from pathlib import Path

VAULT_PATH = Path(os.getenv("OBSIDIAN_VAULT_PATH", str(Path(__file__).resolve().parent / "sample_vault")))
DB_PATH = Path(__file__).resolve().parent / "cache" / "vault_index.db"

IGNORE_DIRS = {".obsidian", ".trash", ".stfolder", ".stversions", ".git"}
NO_TOUCH_PREFIXES = (
    "20_Resources/Personal/",
    "20_Resources/Finance/",
    "20_Resources/Health/",
)
IMG_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".pdf"}

WIKILINK_RE = re.compile(r"(?<!!)\[\[([^\[\]\vert{}#]+)(?:#[^\[\]|]*)?(?:\|[^\[\]]*)?\]\]")
TAG_RE = re.compile(r"(?<!\w)#([a-zA-Zа-яА-ЯёЁ0-9_/-]+)")
TASK_RE = re.compile(r"^(\s*[-*]\s+\[)([ xX])(\]\s+)(.+)$")
STOP_WORDS = {
    "что", "как", "где", "про", "для", "или", "это", "там", "мне", "мой",
    "мои", "меня", "тебя", "есть", "найти", "найди", "посмотри", "покажи",
    "подскажи", "скажи", "расскажи", "внутри", "написано", "указано",
    "содержимое", "текст", "файл", "файле", "названием", "базе", "базу",
    "обсидиан", "obsidian", "заметк", "задач", "на", "по", "из", "от",
    "до", "за", "во", "со", "не", "ни", "да", "но", "то", "же", "ли",
    "бы", "мы", "вы", "он", "ей", "им", "их", "об", "при", "под", "над",
}


def is_private_no_touch(rel_posix: str) -> bool:
    low = rel_posix.replace("\\", "/").lower()
    return any(low.startswith(p.lower()) for p in NO_TOUCH_PREFIXES)


def _connect(db_path: Path = DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS notes (
            rel_path TEXT PRIMARY KEY,
            stem TEXT NOT NULL,
            folder TEXT NOT NULL,
            mtime REAL NOT NULL,
            size INTEGER NOT NULL,
            title TEXT NOT NULL,
            tags TEXT NOT NULL,
            preview TEXT NOT NULL,
            body TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
            rel_path UNINDEXED,
            stem,
            title,
            tags,
            body,
            tokenize='unicode61'
        );
        CREATE TABLE IF NOT EXISTS links (
            src_path TEXT NOT NULL,
            target_stem TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_links_src ON links(src_path);
        CREATE INDEX IF NOT EXISTS idx_links_tgt ON links(target_stem);
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rel_path TEXT NOT NULL,
            line_no INTEGER NOT NULL,
            done INTEGER NOT NULL,
            text TEXT NOT NULL,
            raw_line TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_tasks_done ON tasks(done);
        """
    )
    return con


def _extract_meta(path: Path, body: str) -> tuple[str, str, str, list[str], list[tuple]]:
    lines = body.splitlines()
    title = path.stem
    tags = []
    in_fm = False
    fm_done = False
    preview_parts = []

    for idx, line in enumerate(lines):
        s = line.strip()
        if idx == 0 and s == "---":
            in_fm = True
            continue
        if in_fm:
            if s == "---":
                in_fm = False
                fm_done = True
            elif s.startswith("tags:"):
                raw_t = s.split(":", 1)[1].strip(" []")
                for t in re.split(r"[,\s]+", raw_t):
                    t = t.strip("#\"' ")
                    if t:
                        tags.append(t)
            continue
        if s.startswith("# ") and title == path.stem:
            title = s[2:].strip()
        elif s and not s.startswith("```") and len(" ".join(preview_parts)) < 260:
            preview_parts.append(s)

    for t in TAG_RE.findall(body):
        if t not in tags:
            tags.append(t)

    links = []
    for m in WIKILINK_RE.findall(body):
        tgt = m.strip().split("/")[-1]
        if tgt and Path(tgt).suffix.lower() not in IMG_EXTS:
            links.append(tgt)

    tasks = []
    for i, line in enumerate(lines, 1):
        tm = TASK_RE.match(line)
        if tm:
            done = 1 if tm.group(2).lower() == "x" else 0
            tasks.append((i, done, tm.group(4).strip(), line))

    preview = " ".join(preview_parts)[:280]
    return title, " ".join(tags), preview, list(dict.fromkeys(links)), tasks


def sync_index(vault_path: Path = VAULT_PATH) -> dict:
    t0 = time.perf_counter()
    con = _connect()
    existing = {
        r["rel_path"]: (r["mtime"], r["size"])
        for r in con.execute("SELECT rel_path, mtime, size FROM notes")
    }
    seen = set()
    updated = 0

    for md in vault_path.rglob("*.md"):
        try:
            rel = md.relative_to(vault_path)
        except ValueError:
            continue
        if any(part in IGNORE_DIRS for part in rel.parts):
            continue
        rel_posix = rel.as_posix()
        seen.add(rel_posix)
        st = md.stat()
        prev = existing.get(rel_posix)
        if prev and abs(prev[0] - st.st_mtime) < 0.01 and prev[1] == st.st_size:
            continue

        body = md.read_text(encoding="utf-8-sig", errors="ignore")
        folder = rel.parent.as_posix() if rel.parent != Path(".") else ""
        title, tags, preview, links, tasks = _extract_meta(md, body)

        con.execute("DELETE FROM notes WHERE rel_path = ?", (rel_posix,))
        con.execute("DELETE FROM notes_fts WHERE rel_path = ?", (rel_posix,))
        con.execute("DELETE FROM links WHERE src_path = ?", (rel_posix,))
        con.execute("DELETE FROM tasks WHERE rel_path = ?", (rel_posix,))

        con.execute(
            "INSERT INTO notes VALUES (?,?,?,?,?,?,?,?,?)",
            (rel_posix, md.stem, folder, st.st_mtime, st.st_size, title, tags, preview, body),
        )
        con.execute(
            "INSERT INTO notes_fts VALUES (?,?,?,?,?)",
            (rel_posix, md.stem, title, tags, body),
        )
        for tgt in links:
            con.execute("INSERT INTO links VALUES (?,?)", (rel_posix, tgt))
        if not rel_posix.startswith("30_Archive/"):
            for lno, done, txt, raw in tasks:
                con.execute(
                    "INSERT INTO tasks(rel_path,line_no,done,text,raw_line) VALUES (?,?,?,?,?)",
                    (rel_posix, lno, done, txt, raw),
                )
        updated += 1

    removed = set(existing.keys()) - seen
    for rp in removed:
        con.execute("DELETE FROM notes WHERE rel_path = ?", (rp,))
        con.execute("DELETE FROM notes_fts WHERE rel_path = ?", (rp,))
        con.execute("DELETE FROM links WHERE src_path = ?", (rp,))
        con.execute("DELETE FROM tasks WHERE rel_path = ?", (rp,))

    con.commit()
    total = con.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
    open_t = con.execute("SELECT COUNT(*) FROM tasks WHERE done = 0").fetchone()[0]
    link_n = con.execute("SELECT COUNT(*) FROM links").fetchone()[0]
    con.close()
    ms = int((time.perf_counter() - t0) * 1000)
    return {
        "notes": total,
        "updated": updated,
        "removed": len(removed),
        "links": link_n,
        "open_tasks": open_t,
        "ms": ms,
    }


def _query_terms(query: str) -> list[str]:
    words = re.findall(r"[a-zA-Zа-яА-ЯёЁ0-9]+", query.lower())
    out = []
    for w in words:
        if len(w) < 2 or w in STOP_WORDS:
            continue
        if len(w) >= 7:
            stem = w[:-2]
        elif len(w) >= 5:
            stem = w[:-1]
        else:
            stem = w
        out.append(stem)
    return list(dict.fromkeys(out))[:8]


def search_notes(query: str, limit: int = 5, with_neighbors: bool = True) -> list[dict]:
    sync_index()
    terms = _query_terms(query)
    if not terms:
        return []
    fts_expr = " OR ".join(f'"{t}"*' for t in terms)
    con = _connect()
    rows = con.execute(
        """
        SELECT n.rel_path, n.stem, n.folder, n.title, n.tags, n.preview, n.body,
               bm25(notes_fts, 4.0, 3.0, 2.0, 1.0) AS rank
        FROM notes_fts
        JOIN notes n ON n.rel_path = notes_fts.rel_path
        WHERE notes_fts MATCH ?
        ORDER BY rank
        LIMIT ?
        """,
        (fts_expr, limit * 2),
    ).fetchall()

    results = []
    seen = set()
    for r in rows:
        rp = r["rel_path"]
        if rp in seen or rp.lower() in ("00_index.md", "00_log.md", "agents.md", "end_span.md"):
            continue
        seen.add(rp)
        item = dict(r)
        item["via"] = "fts"
        results.append(item)
    results.sort(key=lambda x: (1 if x["rel_path"].startswith("30_Archive/") else 0))
    results = results[:limit]

    if with_neighbors and results:
        extra = []
        for top in results[:2]:
            out_l = con.execute(
                "SELECT target_stem FROM links WHERE src_path = ?", (top["rel_path"],)
            ).fetchall()
            in_l = con.execute(
                "SELECT src_path FROM links WHERE lower(target_stem) = lower(?)",
                (top["stem"],),
            ).fetchall()
            for o in out_l:
                nr = con.execute(
                    "SELECT * FROM notes WHERE lower(stem) = lower(?) LIMIT 1",
                    (o["target_stem"],),
                ).fetchone()
                if nr and nr["rel_path"] not in seen and nr["rel_path"].lower() not in ("00_index.md", "00_log.md", "agents.md", "end_span.md"):
                    seen.add(nr["rel_path"])
                    d = dict(nr)
                    d["via"] = f"link<-{top['stem']}"
                    extra.append(d)
            for i in in_l:
                nr = con.execute(
                    "SELECT * FROM notes WHERE rel_path = ? LIMIT 1", (i["src_path"],)
                ).fetchone()
                if nr and nr["rel_path"] not in seen and nr["rel_path"].lower() not in ("00_index.md", "00_log.md", "agents.md", "end_span.md"):
                    seen.add(nr["rel_path"])
                    d = dict(nr)
                    d["via"] = f"backlink->{top['stem']}"
                    extra.append(d)
        results.extend(extra[:2])

    con.close()
    return results


def build_compact_map() -> str:
    sync_index()
    con = _connect()
    rows = con.execute(
        "SELECT rel_path, stem, folder FROM notes ORDER BY folder, stem"
    ).fetchall()
    con.close()

    by_folder: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        if r["rel_path"].startswith("30_Archive/"):
            continue
        if r["stem"].lower() in ("00_index", "00_log", "agents", "end_span"):
            continue
        by_folder[r["folder"] or "(root)"].append(r["stem"])

    lines = ["# Компактная карта хранилища (VAULT_MAP)"]
    for folder, stems in sorted(by_folder.items()):
        tag = " [PRIVATE/NO-TOUCH]" if is_private_no_touch(folder + "/") else ""
        strains = [s for s in stems if s.startswith("Strain_")]
        old_notes = [s for s in stems if s.startswith("note_")]
        other = [s for s in stems if not s.startswith(("Strain_", "note_"))]
        parts = []
        if other:
            shown = other[:14]
            parts.append(", ".join(shown))
            if len(other) > 14:
                parts.append(f"...(+{len(other) - 14})")
        if strains:
            parts.append(f"Strain_* ({len(strains)} шт.)")
        if old_notes:
            parts.append(f"note_* ({len(old_notes)} шт.)")
        lines.append(f"- `{folder}/`{tag}: " + "; ".join(parts))
    return "\n".join(lines)


def find_tasks(query: str = "", only_open: bool = True, limit: int = 20) -> list[dict]:
    sync_index()
    con = _connect()
    where = "WHERE done = 0" if only_open else ""
    rows = con.execute(
        f"SELECT id, rel_path, line_no, done, text, raw_line FROM tasks {where}"
    ).fetchall()
    con.close()

    terms = _query_terms(query) if query else []
    scored = []
    for r in rows:
        d = dict(r)
        txt = (d["text"] + " " + d["rel_path"]).lower()
        in_inbox = 1 if d["rel_path"].startswith("00_Inbox/") else 0
        if not terms:
            scored.append((in_inbox, d["rel_path"], d["line_no"], d))
            continue
        hits = sum(1 for t in terms if t in txt)
        if hits > 0:
            scored.append((hits * 10 + in_inbox, d["rel_path"], d["line_no"], d))

    scored.sort(key=lambda x: (-x[0], x[1], x[2]))
    return [x[3] for x in scored[:limit]]


def complete_task_in_vault(query: str, vault_path: Path = VAULT_PATH) -> tuple[bool, str]:
    matches = find_tasks(query, only_open=True, limit=5)
    if not matches:
        return False, f"Открытых задач по запросу «{query}» не найдено."
    target = matches[0]
    fpath = vault_path / target["rel_path"]
    if not fpath.exists():
        return False, f"Файл не найден: {target['rel_path']}"

    lines = fpath.read_text(encoding="utf-8-sig").splitlines()
    idx = target["line_no"] - 1
    if idx < 0 or idx >= len(lines):
        return False, "Строка задачи сместилась, повторите запрос."
    m = TASK_RE.match(lines[idx])
    if not m:
        return False, "Не удалось подтвердить строку задачи."
    today = datetime.date.today().isoformat()
    body = m.group(4).strip()
    suffix = "" if "✅" in body else f" ✅ {today}"
    lines[idx] = f"{m.group(1)}x{m.group(3)}{body}{suffix}"
    fpath.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sync_index(vault_path)
    return True, f"Закрыл задачу «{body}» в файле {target['rel_path']}."


def move_task_to_file(
    query: str, target_rel: str, vault_path: Path = VAULT_PATH
) -> tuple[bool, str]:
    if is_private_no_touch(target_rel):
        return False, f"Целевая папка {target_rel} защищена правилом Private/No-Touch."
    matches = find_tasks(query, only_open=True, limit=5)
    if not matches:
        return False, f"Открытых задач по запросу «{query}» не найдено."
    src = matches[0]
    if src["rel_path"] == target_rel:
        return True, f"Задача уже лежит в {target_rel}."

    src_path = vault_path / src["rel_path"]
    dst_path = vault_path / target_rel
    src_lines = src_path.read_text(encoding="utf-8-sig").splitlines()
    idx = src["line_no"] - 1
    if idx < 0 or idx >= len(src_lines):
        return False, "Строка задачи сместилась."
    raw_task = src_lines.pop(idx)
    src_path.write_text("\n".join(src_lines).rstrip() + "\n", encoding="utf-8")

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    if dst_path.exists():
        with open(dst_path, "a", encoding="utf-8") as f:
            f.write(f"\n{raw_task}\n")
    else:
        dst_path.write_text(f"# {dst_path.stem}\n\n{raw_task}\n", encoding="utf-8")

    sync_index(vault_path)
    return True, f"Перенёс задачу «{src['text']}» из {src['rel_path']} в {target_rel}."


def lint_graph() -> dict:
    sync_index()
    con = _connect()
    stems = {
        r["stem"].lower(): r["rel_path"]
        for r in con.execute("SELECT stem, rel_path FROM notes")
    }
    links = con.execute("SELECT src_path, target_stem FROM links").fetchall()
    deg = defaultdict(int)
    broken = []
    for l in links:
        deg[l["src_path"]] += 1
        t_low = l["target_stem"].lower()
        if t_low in stems:
            deg[stems[t_low]] += 1
        else:
            broken.append((l["src_path"], l["target_stem"]))
    top_hubs = sorted(deg.items(), key=lambda x: -x[1])[:8]
    orphans = [
        rp for rp in stems.values()
        if deg[rp] == 0 and not rp.startswith(("30_Archive/", "00_Inbox/"))
    ]
    con.close()
    return {
        "notes": len(stems),
        "links": len(links),
        "broken": broken[:15],
        "top_hubs": top_hubs,
        "orphans_count": len(orphans),
    }


if __name__ == "__main__":
    st = sync_index()
    print("=== INDEX SYNC ===", st)
    vmap = build_compact_map()
    print(f"\n=== VAULT_MAP ({len(vmap)} chars ~ {len(vmap)//3} tokens) ===\n{vmap}")
    for q in ("волга карбюратор", "джарвис автозапуск"):
        hits = search_notes(q, limit=4)
        print(f"\n=== SEARCH '{q}' ({len(hits)} hits) ===")
        for h in hits:
            print(f"  [{h['via']}] {h['rel_path']}")
    lg = lint_graph()
    print("\n=== GRAPH LINT ===", {k: v for k, v in lg.items() if k != "broken"})