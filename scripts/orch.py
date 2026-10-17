#!/usr/bin/env python3
"""orch: a small task board for a master agent that dispatches subagents in waves.

The board is the single source of truth: tasks, roles, dependencies, depth, results.
Any agent that starts a subagent first files the child here (`add --parent`), so the
depth, total-task and parallel limits are enforced for the whole tree, not per agent.
An agent that cannot or should not nest (read-only roles) reports "spawn requests" in
its final report instead and the master files and dispatches them in the next wave.

Commands
  init "<goal>" [--max-depth 3] [--live-depth 2] [--max-parallel 4] [--max-tasks 30] [--max-tokens 0]
  add --title T --role R [--prompt P] [--depends 1,2] [--parent N] [--owns a.py,dir/] [--live]
  ready                  tasks whose dependencies are done (up to the free parallel slots)
  start N                mark a task running
  done N --report FILE [--tokens N]   store a report (format below), file its spawn requests, count tokens
  fail N --reason TEXT   mark a task failed (dependants become blocked)
  retry N                put a failed task back to pending (max 2 retries)
  status [--json]        counts and one line per task
  tree                   the task tree with depth
  report                 final summary of all results
  tokens N --add M       add tokens to a task after the fact (works on finished tasks too)
  stale [--minutes 15]   running tasks that have not finished for too long

Report format: free text, then a fenced block
  ```orch-report
  {"status": "done|partial|failed", "summary": "...", "files": ["a.py"],
   "spawn": [{"title": "...", "role": "orch-explorer", "prompt": "...", "depends": []}]}
  ```
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import sys
import time
from pathlib import Path

ROLES = {"orch-master", "orch-lead", "orch-explorer", "orch-researcher", "orch-implementer", "orch-reviewer", "orch-tester", "orch-watcher"}
STATES = ("pending", "running", "done", "failed", "blocked", "rejected")
BOARD_DIR = Path(os.environ.get("ORCH_DIR", ".orchestra"))


def path():
    return BOARD_DIR / "board.json"


@contextlib.contextmanager
def locked():
    BOARD_DIR.mkdir(parents=True, exist_ok=True)
    with open(BOARD_DIR / ".lock", "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def load():
    p = path()
    if not p.exists():
        sys.exit("orch: board yok, önce `init` çalıştır")
    return json.loads(p.read_text(encoding="utf-8"))


def save(b):
    tmp = path().with_suffix(".tmp")
    tmp.write_text(json.dumps(b, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path())


def find(b, n):
    for t in b["tasks"]:
        if t["id"] == n:
            return t
    sys.exit(f"orch: görev {n} yok")


def dep_closure(b, ids):
    by_id = {t["id"]: t for t in b["tasks"]}
    seen, stack = set(), list(ids)
    while stack:
        i = stack.pop()
        if i in seen or i not in by_id:
            continue
        seen.add(i)
        stack.extend(by_id[i]["depends"])
    return seen


def overlaps(a, b):
    a, b = a.rstrip("/"), b.rstrip("/")
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def budget_left(b):
    return not b.get("max_tokens") or b.get("tokens_used", 0) < b["max_tokens"]


def add_task(b, title, role, prompt="", depends=(), parent=None, by="master", owns=(), live=False):
    """Returns (task, error). Enforces role, depth, total and dependency limits."""
    if role not in ROLES:
        return None, f"bilinmeyen rol {role!r} (geçerli: {', '.join(sorted(ROLES))})"
    depth = 0 if parent is None else find(b, parent)["depth"] + 1
    if depth > b["max_depth"]:
        return None, f"derinlik sınırı aşıldı ({depth} > {b['max_depth']})"
    if live and depth > b.get("live_depth", 2):
        return None, (f"canlı başlatma sınırı aşıldı ({depth} > {b.get('live_depth', 2)}): bu derinlikteki ajanların Agent aracı yok. "
                      "İşi kendin yap ya da raporda `spawn` isteği olarak bırak, master sonraki dalgada başlatır")
    if len(b["tasks"]) >= b["max_tasks"]:
        return None, f"toplam görev sınırı aşıldı ({b['max_tasks']})"
    if not budget_left(b):
        return None, f"token bütçesi doldu ({b.get('tokens_used', 0)}/{b['max_tokens']})"
    ids = {t["id"] for t in b["tasks"]}
    bad = [d for d in depends if d not in ids]
    if bad:
        return None, f"bağımlı görev yok: {bad}"
    owns = [o for o in owns if o]
    if owns:  # two unfinished tasks may not claim the same path unless one waits for the other
        ordered = dep_closure(b, depends)
        for t2 in b["tasks"]:
            if t2["status"] in ("pending", "running") and t2["id"] not in ordered:
                hit = [(x, y) for x in owns for y in t2.get("owns", []) if overlaps(x, y)]
                if hit:
                    return None, f"dosya çakışması: {hit[0][0]} zaten görev {t2['id']} tarafından sahipleniliyor (--depends ile sıraya sok)"
    t = {
        "id": max([x["id"] for x in b["tasks"]] + [0]) + 1, "title": title, "role": role, "prompt": prompt,
        "depends": list(depends), "parent": parent, "depth": depth, "status": "pending", "by": by,
        "owns": list(owns), "created": int(time.time()), "started": None, "finished": None, "summary": "", "files": [], "retries": 0,
    }
    b["tasks"].append(t)
    return t, None


def refresh_blocked(b):
    """A pending task whose dependency failed, was rejected or is blocked can never run."""
    changed = True
    while changed:
        changed = False
        by_id = {t["id"]: t for t in b["tasks"]}
        for t in b["tasks"]:
            if t["status"] == "pending" and any(by_id[d]["status"] in ("failed", "blocked", "rejected") for d in t["depends"]):
                t["status"] = "blocked"
                changed = True


def parse_report(text):
    m = re.search(r"```orch-report\s*(\{.*?\})\s*```", text, flags=re.S)
    if not m:
        return None, "raporda ```orch-report``` bloğu yok"
    try:
        r = json.loads(m.group(1))
    except ValueError as e:
        return None, f"orch-report JSON bozuk: {e}"
    if r.get("status") not in ("done", "partial", "failed"):
        return None, "orch-report.status done|partial|failed olmalı"
    return r, None


def ready_list(b):
    done = {t["id"] for t in b["tasks"] if t["status"] == "done"}
    running = sum(1 for t in b["tasks"] if t["status"] == "running" and t["role"] != "orch-master")  # the master itself holds no slot
    free = max(b["max_parallel"] - running, 0)
    ready = [t for t in b["tasks"] if t["status"] == "pending" and all(d in done for d in t["depends"])]
    return ready[:free], len(ready) - min(len(ready), free)


def cmd_init(a):
    with locked():
        if path().exists() and not a.force:
            sys.exit("orch: board zaten var (--force ile sıfırla)")
        save({"goal": a.goal, "created": int(time.time()), "max_depth": a.max_depth, "live_depth": a.live_depth, "max_parallel": a.max_parallel,
              "max_tasks": a.max_tasks, "max_tokens": a.max_tokens, "tokens_used": 0, "tasks": [], "log": []})
    ex = Path(".git/info/exclude")
    if ex.parent.is_dir():
        cur = ex.read_text(encoding="utf-8") if ex.exists() else ""
        if ".orchestra/" not in cur.splitlines():
            ex.write_text(cur + ("" if cur.endswith("\n") or not cur else "\n") + ".orchestra/\n", encoding="utf-8")
    print(f"orch: board hazır (derinlik ≤{a.max_depth}, paralel ≤{a.max_parallel}, görev ≤{a.max_tasks}" + (f", token ≤{a.max_tokens}" if a.max_tokens else "") + ")")


def cmd_add(a):
    with locked():
        b = load()
        deps = [int(x) for x in a.depends.split(",") if x.strip()] if a.depends else []
        t, err = add_task(b, a.title, a.role, a.prompt or a.title, deps, a.parent,
                          owns=[x.strip() for x in (a.owns or "").split(",")], live=a.live)
        if err:
            sys.exit("orch: " + err)
        save(b)
    print(f"görev {t['id']} eklendi (derinlik {t['depth']}, rol {t['role']})")


def cmd_ready(a):
    with locked():
        b = load()
        refresh_blocked(b)
        save(b)
        ready, waiting = ready_list(b)
        if not budget_left(b):
            ready, waiting = [], 0
            print(f"token bütçesi doldu ({b['tokens_used']}/{b['max_tokens']}): yeni ajan başlatma, durumu kullanıcıya bildir")
            return
    if a.json:
        print(json.dumps(ready, ensure_ascii=False, indent=1))
        return
    if not ready:
        running = [t for t in b["tasks"] if t["status"] == "running"]
        print("hazır görev yok" + (f" ({len(running)} görev çalışıyor)" if running else ""))
        return
    for t in ready:
        print(f"[{t['id']}] {t['role']}  {t['title']}")
        print(f"    {t['prompt']}")
    if waiting:
        print(f"({waiting} hazır görev paralel sınırı yüzünden sırada)")


def cmd_start(a):
    with locked():
        b = load()
        t = find(b, a.id)
        if t["status"] != "pending":
            sys.exit(f"orch: görev {a.id} {t['status']}, başlatılamaz")
        t["status"], t["started"] = "running", int(time.time())
        save(b)
    print(f"görev {a.id} çalışıyor")


def cmd_done(a):
    text = Path(a.report).read_text(encoding="utf-8") if a.report != "-" else sys.stdin.read()
    r, err = parse_report(text)
    with locked():
        b = load()
        t = find(b, a.id)
        if t["status"] != "running":
            sys.exit(f"orch: görev {a.id} {t['status']}, çalışıyor değil")
        if err:
            t["status"], t["summary"], t["finished"] = "failed", "rapor okunamadı: " + err, int(time.time())
            refresh_blocked(b)
            save(b)
            sys.exit("orch: " + err + " (görev failed işaretlendi, `retry` ile yeniden dene)")
        t["status"] = "failed" if r["status"] == "failed" else "done"
        t["summary"] = str(r.get("summary", ""))[:2000]
        t["files"] = [str(f) for f in r.get("files", [])][:50]
        t["partial"] = r["status"] == "partial"
        t["finished"] = int(time.time())
        b["tokens_used"] = b.get("tokens_used", 0) + max(a.tokens or 0, 0)
        t["tokens"] = a.tokens or 0
        added, rejected = [], []
        for sp in r.get("spawn", []) or []:
            nt, e2 = add_task(b, str(sp.get("title", ""))[:120], sp.get("role", ""), str(sp.get("prompt", ""))[:4000],
                              [d for d in sp.get("depends", []) if isinstance(d, int)], a.id, by=f"task {a.id}",
                              owns=[str(x) for x in sp.get("owns", [])])
            (added if nt else rejected).append(nt["id"] if nt else {"title": sp.get("title"), "neden": e2})
        for x in rejected:
            b["log"].append({"t": int(time.time()), "task": a.id, "rejected_spawn": x})
        refresh_blocked(b)
        save(b)
    print(f"görev {a.id} {t['status']}" + (" (kısmi)" if t.get("partial") else ""))
    if added:
        print(f"  alt görevler eklendi: {added}")
    for x in rejected:
        print(f"  alt görev reddedildi: {x['title']!r}: {x['neden']}")


def cmd_fail(a):
    with locked():
        b = load()
        t = find(b, a.id)
        t["status"], t["summary"], t["finished"] = "failed", a.reason[:2000], int(time.time())
        refresh_blocked(b)
        save(b)
    print(f"görev {a.id} failed")


def cmd_retry(a):
    with locked():
        b = load()
        t = find(b, a.id)
        if t["status"] != "failed":
            sys.exit(f"orch: görev {a.id} failed değil")
        if t["retries"] >= 2:
            sys.exit("orch: en fazla 2 yeniden deneme, görevi bölmeyi ya da kullanıcıya sormayı düşün")
        t["retries"] += 1
        t["status"], t["started"], t["finished"] = "pending", None, None
        for x in b["tasks"]:
            if x["status"] == "blocked" and a.id in x["depends"]:
                x["status"] = "pending"
        refresh_blocked(b)
        save(b)
    print(f"görev {a.id} yeniden beklemede (deneme {t['retries']}/2)")


def counts(b):
    return {s: sum(1 for t in b["tasks"] if t["status"] == s) for s in STATES}


def cmd_status(a):
    b = load()
    if a.json:
        print(json.dumps({"goal": b["goal"], "counts": counts(b), "tasks": b["tasks"]}, ensure_ascii=False, indent=1))
        return
    c = counts(b)
    print(f"hedef: {b['goal']}")
    print("  " + ", ".join(f"{k} {v}" for k, v in c.items() if v) + f"  (toplam {len(b['tasks'])}/{b['max_tasks']})"
          + (f", token {b.get('tokens_used', 0)}/{b['max_tokens']}" if b.get("max_tokens") else f", token {b.get('tokens_used', 0)}"))
    mark = {"pending": "·", "running": "▶", "done": "✓", "failed": "✗", "blocked": "⊘", "rejected": "✗"}
    for t in b["tasks"]:
        dep = f" ← {t['depends']}" if t["depends"] else ""
        print(f"  {mark[t['status']]} [{t['id']}] d{t['depth']} {t['role']}: {t['title']}{dep}")


def cmd_tree(a):
    b = load()
    kids = {}
    for t in b["tasks"]:
        kids.setdefault(t["parent"], []).append(t)

    def show(t, ind):
        print("  " * ind + f"[{t['id']}] {t['status']:<8} {t['role']}: {t['title']}")
        for k in kids.get(t["id"], []):
            show(k, ind + 1)

    for t in kids.get(None, []):
        show(t, 0)


def cmd_report(a):
    b = load()
    c = counts(b)
    print(f"# {b['goal']}\n")
    print(", ".join(f"{k} {v}" for k, v in c.items() if v) + "\n")
    for t in b["tasks"]:
        print(f"## [{t['id']}] {t['title']}  ({t['role']}, derinlik {t['depth']}, {t['status']}{', kısmi' if t.get('partial') else ''})")
        if t["summary"]:
            print(t["summary"])
        if t["files"]:
            print("dosyalar: " + ", ".join(t["files"]))
        print()
    if b["log"]:
        print("## Reddedilen alt görevler")
        for x in b["log"]:
            print(f"- görev {x['task']}: {x['rejected_spawn']}")


def cmd_tokens(a):
    with locked():
        b = load()
        t = find(b, a.id)
        if a.add < 0:
            sys.exit("orch: --add negatif olamaz")
        t["tokens"] = t.get("tokens", 0) + a.add
        b["tokens_used"] = b.get("tokens_used", 0) + a.add
        save(b)
    print(f"görev {a.id}: +{a.add} token, toplam {b['tokens_used']}" + (f"/{b['max_tokens']}" if b.get("max_tokens") else ""))


def cmd_stale(a):
    b = load()
    now = int(time.time())
    old = [t for t in b["tasks"] if t["status"] == "running" and t["started"] and now - t["started"] > a.minutes * 60]
    if not old:
        print("takılan görev yok")
    for t in old:
        print(f"[{t['id']}] {t['title']}: {(now - t['started']) // 60} dk'dır çalışıyor")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="orch", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", help="board klasörü (varsayılan .orchestra, ORCH_DIR ile de verilir)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init")
    p.add_argument("goal")
    p.add_argument("--max-depth", type=int, default=3)
    p.add_argument("--live-depth", type=int, default=2, help="ajanın kendi başlatabileceği en derin görev derinliği (ölçüldü: 2)")
    p.add_argument("--max-parallel", type=int, default=4)
    p.add_argument("--max-tasks", type=int, default=30)
    p.add_argument("--max-tokens", type=int, default=0, help="0 = sınırsız; done --tokens ile sayılır")
    p.add_argument("--force", action="store_true")
    p = sub.add_parser("add")
    p.add_argument("--title", required=True)
    p.add_argument("--role", required=True)
    p.add_argument("--prompt")
    p.add_argument("--depends")
    p.add_argument("--parent", type=int)
    p.add_argument("--live", action="store_true", help="ekleyen ajan bu çocuğu hemen kendi başlatacak (canlı derinlik sınırı uygulanır)")
    p.add_argument("--owns", help="dosya/klasör yolları, virgülle; aynı yolu iki bitmemiş görev sahiplenemez")
    p = sub.add_parser("ready")
    p.add_argument("--json", action="store_true")
    for n in ("start", "retry"):
        p = sub.add_parser(n)
        p.add_argument("id", type=int)
    p = sub.add_parser("done")
    p.add_argument("id", type=int)
    p.add_argument("--report", required=True, help="rapor dosyası ya da - (stdin)")
    p.add_argument("--tokens", type=int, default=0, help="bu ajanın harcadığı token (görev bildiriminden)")
    p = sub.add_parser("fail")
    p.add_argument("id", type=int)
    p.add_argument("--reason", required=True)
    p = sub.add_parser("status")
    p.add_argument("--json", action="store_true")
    sub.add_parser("tree")
    sub.add_parser("report")
    p = sub.add_parser("tokens")
    p.add_argument("id", type=int)
    p.add_argument("--add", type=int, required=True)
    p = sub.add_parser("stale")
    p.add_argument("--minutes", type=int, default=15)
    a = ap.parse_args(argv)
    global BOARD_DIR
    if a.dir:
        BOARD_DIR = Path(a.dir)
    globals()["cmd_" + a.cmd](a)


if __name__ == "__main__":
    main()
