---
tags: [rag, sqlite, llm]
---
# Гибридный RAG на SQLite FTS5 и графе ссылок

Связка полнотекстового поиска SQLite FTS5 (BM25) и 1-hop обхода [[wikilinks]] обеспечивает детерминированный отбор контекста за ~50 мс без расхода видеопамяти на отдельную embedding-модель.

Связано с [[LLM_Inference_Optimization]].
