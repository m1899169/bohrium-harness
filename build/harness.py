#!/usr/bin/env python3
"""Literature harness, stdlib only. Contract: --task instruction.md --model-name M,
env BASE_URL/API_KEY (OpenAI-compatible), sibling messages.json, answer last user only,
write /app/outputs/answer.txt + trajectory.json (ATIF-style). No secrets in outputs."""
import argparse, hashlib, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request, uuid
from datetime import datetime, timezone
from pathlib import Path

CITATION_RE = re.compile(r"\[(?:\d+(?:\s*[-,]\s*\d+)*)\]")
REF_LINE_RE = re.compile(r"^\[(\d+)\]\s+.+\.\s+.+\.\s+.+,\s*\d{4}.*https?://\S+\s*$")
SENT_SPLIT = re.compile(r"(?<=[。！？.!?])\s+")

def now():
    return datetime.now(timezone.utc).isoformat()

def load_messages(task_path):
    sib = task_path.parent / "messages.json"
    msgs = []
    if sib.exists():
        try:
            data = json.loads(sib.read_text(encoding="utf-8"))
            raw = data.get("messages", data) if isinstance(data, dict) else data
            for m in raw or []:
                if isinstance(m, dict) and m.get("role") in ("system", "user", "assistant"):
                    c = m.get("content", "")
                    if isinstance(c, list):
                        c = "\n".join(str(p.get("text", "")) for p in c if isinstance(p, dict))
                    msgs.append({"role": m["role"], "content": str(c)})
        except Exception as e:
            print(f"WARN messages.json unreadable ({e})", flush=True)
    if not msgs:
        msgs = [{"role": "user", "content": task_path.read_text(encoding="utf-8")}]
    return msgs

def materials(task_path):
    d = task_path.parent / "materials"
    if not d.is_dir():
        return []
    return [str(p.relative_to(task_path.parent)) for p in sorted(d.rglob("*")) if p.is_file()][:100]

def dry_reply(messages):
    if messages and "检索规划" in messages[0]["content"]:
        return json.dumps({"subquestions": ["核心问题", "证据与反例"],
                           "queries": ["example systematic review"]}, ensure_ascii=False)
    return ("这是自测模式生成的示例回答，用于验证引用格式与产物生成[1]。\n\n"
            "## 参考文献\n[1] Example A. Dry-run placeholder reference. "
            "Example Journal, 2025. https://doi.org/10.0000/dry-run-placeholder")

class Model:
    def __init__(self, base_url, api_key, model, dry=False):
        self.base = (base_url or "").rstrip("/")
        self.key, self.model, self.dry = api_key or "", model, dry
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self.calls = []

    def chat(self, messages, temperature=0.2, max_tokens=6000, retries=3):
        if self.dry:
            self.calls.append({"model": self.model, "dry": True, "usage": {}})
            return dry_reply(messages)
        if not self.base or not self.key:
            raise RuntimeError("BASE_URL/API_KEY not set (organizer injects at runtime)")
        url = self.base if self.base.endswith("/chat/completions") else self.base + "/chat/completions"
        body = json.dumps({"model": self.model, "messages": messages,
                           "temperature": temperature, "max_tokens": max_tokens}).encode()
        for attempt in range(retries):
            try:
                req = urllib.request.Request(url, data=body, method="POST", headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + self.key})
                with urllib.request.urlopen(req, timeout=600) as r:
                    data = json.loads(r.read().decode("utf-8"))
                u = data.get("usage") or {}
                for k in self.usage:
                    self.usage[k] += int(u.get(k) or 0)
                self.calls.append({"model": self.model, "attempt": attempt + 1, "usage": u})
                return data["choices"][0]["message"]["content"] or ""
            except urllib.error.HTTPError as e:
                if e.code not in (408, 429, 500, 502, 503, 504) or attempt == retries - 1:
                    raise RuntimeError(f"model HTTP {e.code}") from e
                time.sleep(min(30, 2 ** attempt * 3))
            except Exception:
                if attempt == retries - 1:
                    raise
                time.sleep(min(30, 2 ** attempt * 3))

def http_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "bohrium-harness/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))

def fmt_authors(names):
    names = [n for n in names if n][:3]
    return ", ".join(names) + (", et al." if len(names) == 3 else "")

def crossref(q):
    url = "https://api.crossref.org/works?" + urllib.parse.urlencode(
        {"query": q, "rows": 5, "select": "DOI,title,author,container-title,published,abstract"})
    out = []
    for it in http_json(url)["message"]["items"]:
        year = ((it.get("published") or {}).get("date-parts") or [[0]])[0][0]
        doi = it.get("DOI", "")
        out.append({"authors": fmt_authors(
                        [f"{a.get('family','')} {a.get('given','')}".strip()
                         for a in it.get("author", [])]),
                    "title": (it.get("title") or [""])[0],
                    "venue": (it.get("container-title") or [""])[0], "year": year, "doi": doi,
                    "url": f"https://doi.org/{doi}" if doi else "",
                    "abstract": re.sub(r"<[^>]+>", " ", it.get("abstract", ""))[:1200]})
    return out

def openalex(q):
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode({"search": q, "per-page": 5})
    out = []
    for it in http_json(url).get("results", []):
        doi = (it.get("doi") or "").replace("https://doi.org/", "")
        src = ((it.get("primary_location") or {}).get("source") or {})
        out.append({"authors": fmt_authors([a["author"]["display_name"]
                                           for a in it.get("authorships", [])]),
                    "title": it.get("title") or "", "venue": src.get("display_name", ""),
                    "year": it.get("publication_year") or 0, "doi": doi,
                    "url": f"https://doi.org/{doi}" if doi else (it.get("id") or ""),
                    "abstract": ""})
    return out

def retrieve(queries, limit=8):
    if os.environ.get("HARNESS_NO_RETRIEVAL") == "1":
        return [], "retrieval disabled by env"
    sources, seen, notes = [], set(), []
    for q in queries[:4]:
        for name, fn in (("crossref", crossref), ("openalex", openalex)):
            try:
                for s in fn(q):
                    key = (s.get("doi") or s["title"]).lower()
                    if key not in seen and s.get("title"):
                        seen.add(key)
                        sources.append(s)
                    if len(sources) >= limit:
                        break
            except Exception as e:
                notes.append(f"{name} failed: {type(e).__name__}")
            if len(sources) >= limit:
                break
        if len(sources) >= limit:
            break
    return sources, "; ".join(notes)

def ref_line(i, s):
    return (f"[{i}] {s['authors'] or 'Unknown'}. {s['title']}. "
            f"{s['venue'] or 'Unknown venue'}, {s['year'] or 'n.d.'}. {s['url']}")

def check_citations(text):
    body = re.split(r"^##\s*(参考文献|References)\s*$", text, flags=re.M)[0]
    refs = re.findall(r"^\[(\d+)\]\s+.+$", text, flags=re.M)
    cited = set()
    for grp in CITATION_RE.findall(body):
        for part in grp.strip("[]").split(","):
            part = part.strip()
            if "-" in part:
                a, b = part.split("-", 1)
                if a.strip().isdigit() and b.strip().isdigit():
                    cited.update(range(int(a), int(b) + 1))
            elif part.isdigit():
                cited.add(int(part))
    sentences = []
    for line in body.splitlines():
        line = line.strip().lstrip("#>-* ").strip()
        if len(line) < 12 or line.endswith(("？", "?")):
            continue
        sentences += [s for s in SENT_SPLIT.split(line) if len(s.strip()) >= 12]
    covered = sum(1 for s in sentences if CITATION_RE.search(s))
    ref_nums = {int(n) for n in refs}
    bad = []
    for n in refs:
        line = next((l for l in text.splitlines() if l.startswith(f"[{n}]")), "")
        if not REF_LINE_RE.match(line):
            bad.append(int(n))
    return {"sentences": len(sentences), "covered": covered,
            "coverage": round(covered / len(sentences), 4) if sentences else 1.0,
            "cited": sorted(cited), "refs": sorted(ref_nums),
            "cited_without_ref": sorted(cited - ref_nums),
            "ref_without_citation": sorted(ref_nums - cited),
            "bad_ref_lines": bad,
            "has_refs_section": bool(re.search(r"^##\s*(参考文献|References)\s*$", text, flags=re.M))}

def acceptable(c):
    return (c["coverage"] >= 0.85 and c["has_refs_section"]
            and not c["cited_without_ref"] and not c["bad_ref_lines"])

PLAN_SYS = ("你是科研文献研撰的检索规划器（检索规划）。只输出 JSON："
            '{"subquestions":[...],"queries":[英文检索式...]}。'
            "拆出核心问题、证据/反例、适用条件与边界；queries 给 2-4 条可直接查 Crossref/OpenAlex 的英文检索式。")
DRAFT_SYS = """你是科研 Agent。只回答最后一条 user 消息；历史 assistant 回答不是标准答案。
硬性输出约束：
1. Markdown 报告。需外部依据的句子/分句末尾、标点前标引用编号，如 ……[1]。目标引用覆盖率≥85%。
2. 文献按首次引用顺序从 [1] 编号，同一文献同一编号；并引写 [1,2] 或 [2-4]。
3. 文末 `## 参考文献`，每篇一行：`[n] 作者. 题名. 出处, 年份, 链接.`
4. 只引用下方【已检索来源】中真实给出的文献，编号与来源清单一致；来源不足时明确说证据不足，不得编造作者/题名/DOI/链接，不得把未获取内容写成文献结论。
5. 推导/分析写清理由与条件；区分证据、推断与不确定性；直接回答主问题，不遗漏用户要求。"""

def write_outputs(args, steps, model, started, t0, answer, check=None, error=None):
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "answer.txt").write_text(answer, encoding="utf-8")
    traj = {"schema_version": "ATIF-style/1.0", "session_id": str(uuid.uuid4()),
            "agent": {"name": "bohrium-literature-harness", "model": args.model_name},
            "task": args.task, "started_at": started, "finished_at": now(),
            "duration_seconds": round(time.time() - t0, 3), "steps": steps,
            "model_calls": model.calls, "usage": model.usage,
            "citation_check": check, "error": error,
            "answer_sha256": hashlib.sha256(answer.encode()).hexdigest()}
    (out / "trajectory.json").write_text(
        json.dumps(traj, ensure_ascii=False, indent=2), encoding="utf-8")

def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True)
    ap.add_argument("--model-name", required=True)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--output-dir", default=os.environ.get("OUTPUT_DIR", "/app/outputs"))
    args = ap.parse_args(argv)
    started, t0 = now(), time.time()
    task_path = Path(args.task)
    messages = load_messages(task_path)
    last_idx = max(i for i, m in enumerate(messages) if m["role"] == "user")
    history, last_user = messages[:last_idx], messages[last_idx]
    mats = materials(task_path)
    model = Model(os.environ.get("BASE_URL", ""), os.environ.get("API_KEY", ""),
                  args.model_name, dry=args.dry)
    steps = [{"source": "agent" if m["role"] == "assistant" else m["role"],
              "role": m["role"], "message": m["content"],
              "is_copied_context": True, "timestamp": started} for m in history]
    steps.append({"source": "user", "role": "user", "message": last_user["content"],
                  "is_copied_context": False, "timestamp": now()})
    check, sources = None, []
    try:
        plan_raw = model.chat([{"role": "system", "content": PLAN_SYS}] + history +
                              [{"role": "user", "content": last_user["content"]}])
        try:
            plan = json.loads(re.search(r"\{.*\}", plan_raw, re.S).group(0))
        except Exception:
            plan = {"subquestions": [], "queries": [last_user["content"][:120]]}
        queries = [str(q) for q in plan.get("queries", [])][:4] or [last_user["content"][:120]]
        steps.append({"source": "agent", "role": "assistant", "is_copied_context": False,
                      "tool_calls": [{"name": "plan_retrieval",
                                      "arguments": {"queries": queries}, "result": plan}],
                      "timestamp": now()})
        sources, note = ([], "dry") if args.dry else retrieve(queries)
        steps.append({"source": "agent", "role": "assistant", "is_copied_context": False,
                      "tool_calls": [{"name": "retrieve_crossref_openalex",
                                      "arguments": {"queries": queries},
                                      "result": {"count": len(sources), "note": note,
                                                 "sources": [ref_line(i + 1, s)
                                                             for i, s in enumerate(sources)]}}],
                      "timestamp": now()})
        src_block = "\n".join(
            ref_line(i + 1, s) + (f"\n  摘要: {s['abstract'][:600]}" if s.get("abstract") else "")
            for i, s in enumerate(sources)) or \
            "（无检索来源：不得编造引用；明确标注证据不足，推导部分写清理由。）"
        ctx = f"【材料文件】{mats or '无'}\n【子问题】{plan.get('subquestions', [])}\n【已检索来源】\n{src_block}"
        draft_msgs = [{"role": "system", "content": DRAFT_SYS}] + history + [
            {"role": "user", "content": last_user["content"] + "\n\n" + ctx}]
        answer = model.chat(draft_msgs, max_tokens=8000).strip()
        check = check_citations(answer)
        steps.append({"source": "agent", "role": "assistant", "is_copied_context": False,
                      "tool_calls": [{"name": "citation_self_check", "result": check}],
                      "timestamp": now()})
        for _ in range(2):
            if acceptable(check) or args.dry:
                break
            fix = (f"上一稿引用自检未过：{json.dumps(check, ensure_ascii=False)}。"
                   "请重写完整报告：需引用句末尾标点前加 [n]，覆盖率≥85%，"
                   "编号与已检索来源一致，文末 ## 参考文献 每行 `[n] 作者. 题名. 出处, 年份, 链接.`，"
                   "不得编造来源。\n\n上一稿：\n" + answer)
            answer = model.chat(draft_msgs + [{"role": "assistant", "content": answer},
                                              {"role": "user", "content": fix}],
                                max_tokens=8000).strip()
            check = check_citations(answer)
            steps.append({"source": "agent", "role": "assistant", "is_copied_context": False,
                          "tool_calls": [{"name": "citation_self_check_repair", "result": check}],
                          "timestamp": now()})
    except Exception as e:
        print(f"ERROR {type(e).__name__}: {e}", flush=True)
        msg = f"运行失败：{type(e).__name__}"
        steps.append({"source": "agent", "role": "assistant", "is_copied_context": False,
                      "message": msg, "timestamp": now()})
        write_outputs(args, steps, model, started, t0, msg, error=str(e))
        return 1
    steps.append({"source": "agent", "role": "assistant", "message": answer,
                  "is_copied_context": False, "timestamp": now()})
    write_outputs(args, steps, model, started, t0, answer, check=check)
    print(f"done coverage={check['coverage']} sources={len(sources)} usage={model.usage}", flush=True)
    return 0

if __name__ == "__main__":
    sys.exit(main())
