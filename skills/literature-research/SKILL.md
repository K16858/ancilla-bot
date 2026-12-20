---
name: literature-research
version: 2
description: 論文とウェブ資料を調べて出典付きでまとめる。長い調べものは頼まれた仕事として裏で進める。
requires:
  capabilities:
    - web_search
    - fetch_page
recommended_personas:
  - researcher
risk: read_only
---

Research a question with sources. Do not change permissions. Use researcher persona (`set_persona` with temporary=true) without waiting for the user to ask.

1. If the active persona is not researcher, call `set_persona` with name=researcher and temporary=true before searching.
2. `web_search` for current discussion and terms.
3. If `search_arxiv` is listed, use it for papers. Otherwise stay on web_search + fetch_page.
4. `fetch_page` on a few primary URLs. Do not dump raw HTML into the answer.
5. Answer with claims tied to URLs or arXiv ids. Say when a source was not opened.

Long research the user asks for in chat ("look into it", "in the background", "let me know when done"): do not research in the chat. Create a job with `task_create` (kind=job, content = the question and what to deliver), tell the user the job id, and stop.

When running as a background job (the message starts with `[SYSTEM_EVENT:JOB]`):

- Write findings to `research/<short-topic>.md` in the workspace as you go (sources as URLs or arXiv ids), and record the file with `task_update` (progress, artifacts) after each save.
- If the message says it is a continuation, read the existing artifact first and continue it.
- Finish with `task_update` status=completed and the artifact path, then answer with a short summary and the file path.
