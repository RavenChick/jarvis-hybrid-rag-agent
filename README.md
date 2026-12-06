# Jarvis v3.5 — Distributed Hybrid RAG & Multi-LLM AI Agent

> **Note:** Git history was squashed into a single initial commit prior to publication to remove local environment paths and API credentials.

A two-tier, privacy-first personal AI assistant combining **deterministic 0-token command routing**, **SQLite FTS5 + graph-based RAG** over a Markdown knowledge base (Obsidian), **low-latency local LLM inference on 8 GB VRAM**, and a **24/7 Home Assistant edge node**.

## Architecture Overview

```mermaid
flowchart TD
    User[Voice / HUD / Mobile] --> Router{Tier-0 Deterministic Router<br/>0 Tokens / <10 ms}
    Router -->|~70% Routine Intents: Tasks, Backlinks, Smart Home| Direct[SQLite FTS5 / Home Assistant API]
    Router -->|Knowledge Base Q&A & Ingest| RAG[Hybrid RAG Engine<br/>FTS5 BM25 + 1-Hop Wikilink Graph]
    RAG -->|Budgeted Context <= 6.5k chars| Ollama[Local GPU Inference<br/>Ollama / Qwen 3.5 9B on RTX 3070 Ti]
    Router -->|Complex Reasoning / Fallback| Cloud[Multi-LLM Cascade<br/>DeepSeek / Gemini / Groq / OpenRouter]
    Edge[24/7 Debian Edge Server<br/>Home Assistant + Piper TTS + Groq STT] <-->|LAN REST Bridge :8765| Router
```

## Key Engineering Highlights

- **Hybrid RAG with 0-Token Fast Path (`vault_index.py`, `wiki_agent.py`):**
  - Indexes Markdown notes, YAML frontmatter, tags, tasks, and `[[wikilinks]]` into `SQLite FTS5` with Russian stop-word filtering (~50 ms full sync).
  - **~70%** of operational intents (task capture/completion, inbox status, backlink lookup, device triggers) execute deterministically with **zero LLM tokens**.
  - Semantic queries retrieve top BM25 matches plus 1-hop graph neighbors, dynamically truncating chunks to fit strict context budgets.
- **VRAM & Latency Optimization (`8 GB VRAM`):**
  - Tuned `Qwen 3.5 9B` (~5.6 GB weights) on an RTX 3070 Ti by disabling hidden reasoning tokens (`think: false`), bounding `num_ctx: 4096` / `num_predict`, and capping retrieved context to 6,500 characters.
  - Eliminated PCIe KV-cache spilling into system RAM, cutting RAG response latency from **>60 s timeouts down to 2–4 s**.
- **Guardrails & Hallucination Prevention:**
  - Structured JSON output validation during automated inbox note classification (`cmd_ingest`), enforcing strict directory allowlists and preventing LLM-generated task hallucinations.
  - Two-step confirmation workflow (`PENDING_NOTE_DELETE`) with incoming backlink inspection before moving files to `.trash/`.
- **Two-Node Distributed Topology:**
  - **GPU Workstation (Windows 10):** Local LLM inference, Vosk/Whisper STT, Win32 HUD, and Bearer-authenticated HTTP LAN Bridge (`:8765`).
  - **24/7 Edge Node (Debian Linux, 2 GB RAM):** Dockerized Home Assistant, local `wyoming-piper` TTS, and a custom async `groq_stt` component (`ha_edge/custom_components/groq_stt/`).

## Quickstart (Demo Vault)

1. Copy environment and provider templates:
   ```bash
   cp .env.example .env
   cp providers.example.json providers.json
   ```
2. Test the local FTS5 + graph index on the included `sample_vault/`:
   ```bash
   python -c "import vault_index; print(vault_index.sync_index()); print([h['rel_path'] for h in vault_index.search_notes('VRAM KV-cache')])"
   ```
3. Query the knowledge base via local Ollama (`qwen3.5:9b`):
   ```bash
   python wiki_agent.py -p ollama query "Как оптимизирован инференс под 8 ГБ VRAM?"
   ```

## Roadmap

- **Dense Vector Retrieval & Hybrid Reranking:** Add embedding-based semantic search (`Qdrant` / `pgvector`) alongside `SQLite FTS5` BM25 with Reciprocal Rank Fusion (RRF) for unstructured PDF and long-form document collections.
- **LLM Observability & Tracing:** Integrate `Langfuse` to trace prompt versions, token consumption, retrieval relevance scores, and end-to-end latency across local and cloud providers.

---

## О проекте (RU)

**Jarvis v3.5** — персональный распределённый ИИ-ассистент и локальная RAG-система для работы с Markdown-базой знаний (Obsidian), голосового управления и автоматизации рутинных задач.

- **Гибридный RAG и 0-token маршрутизация:** индексация заметок, тегов, задач и графа связей `[[wikilinks]]` в `SQLite FTS5`. Около **70%** повседневных команд (задачи, статус инбокса, поиск обратных ссылок, управление устройствами) выполняются детерминированно за миллисекунды без обращения к LLM.
- **Оптимизация инференса под 8 ГБ VRAM:** настройка `Qwen 3.5 9B` на `RTX 3070 Ti` (отключение reasoning-токенов `think: false`, ограничение `num_ctx` и сжатие контекста до 6500 символов) устранила вытеснение KV-кэша в системную ОЗУ и сократила время ответа с >60 с до **2–4 с**.
- **Каскад моделей и защита от галлюцинаций:** маршрутизация между локальной моделью и облачными API (`DeepSeek`, `Gemini`, `Groq`, `OpenRouter`) с fallback при таймаутах, строгой JSON-валидацией при разборе входящих заметок и двухшаговым подтверждением удаления файлов.
- **В планах (Roadmap):** подключение векторного поиска на эмбеддингах (`Qdrant` / `pgvector`) для длинных PDF-документов и интеграция `Langfuse` для трейсинга промптов, метрик качества поиска и задержек.
