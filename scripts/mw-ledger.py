#!/usr/bin/env python3
"""mw-ledger.py — evidence ledger for MW deliberations.
Stdlib only. append | verify | render | diff. Atomic tmp+rename writes.
Mechanical checks certify PROVENANCE INTEGRITY only — not semantic entailment.
"""
import argparse, json, os, re, subprocess, sys, tempfile
from pathlib import Path

REQ = ["id", "claim", "source", "citable", "status"]
KINDS = {"repo", "snapshot", "grounding"}
STATUSES = {"proposed", "confirmed", "contested", "superseded"}
WS = re.compile(r"\s+")
TAGSTRIP = re.compile(r"[*_`~#>\[\](){}]")

def norm(s: str) -> str:
    return WS.sub(" ", TAGSTRIP.sub("", s)).strip()

def load_jsonl(path: Path):
    out, errs = [], []
    if not path.exists(): return out, errs
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip(): continue
        try: out.append(json.loads(line))
        except json.JSONDecodeError as e:
            errs.append(f"{path.name}:{i}: invalid JSON ({e.msg})")
    return out, errs

def atomic_append(path: Path, line: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        if path.exists(): f.write(path.read_text(encoding="utf-8"))
        f.write(line if line.endswith("\n") else line + "\n")
    os.replace(tmp, path)

def validate_entry(e, i, errs):
    tag = e.get("id", f"line{i}")
    for k in REQ:
        if k not in e: errs.append(f"{tag}: missing required field '{k}'")
    if "id" in e and not re.match(r"^E-[0-9]{3,}$", e["id"]):
        errs.append(f"{tag}: id must match ^E-[0-9]{{3,}}$")
    if "quote" in e and len(e.get("quote") or "") > 300:
        errs.append(f"{tag}: quote exceeds 300 chars")
    src = e.get("source") or {}
    if src.get("kind") not in KINDS:
        errs.append(f"{tag}: source.kind must be one of {sorted(KINDS)}")
    if e.get("status") not in STATUSES:
        errs.append(f"{tag}: status must be one of {sorted(STATUSES)}")
    sup = e.get("supersedes")
    if sup is not None and not (isinstance(sup, dict) and sup.get("id") and sup.get("rationale")):
        errs.append(f"{tag}: supersedes requires explicit {{id, rationale}}")

def check_anchor(e, repo_root, errs):
    tag, src = e.get("id"), e.get("source") or {}
    kind, path = src.get("kind"), src.get("path")
    if kind == "grounding":
        return  # grounding ledger lines not anchored
    if not path:
        errs.append(f"{tag}: citable entry needs source.path"); return
    p = (repo_root / path) if not os.path.isabs(path) else Path(path)
    if not p.exists():
        errs.append(f"{tag}: anchor path missing: {path}"); return
    lines = src.get("lines")
    if lines:
        m = re.match(r"^(\d+)-(\d+)$", lines)
        if not m:
            errs.append(f"{tag}: malformed lines '{lines}'"); return
        a, b = int(m.group(1)), int(m.group(2))
        n = len(p.read_text(encoding="utf-8", errors="replace").splitlines())
        if b > n:
            errs.append(f"{tag}: line range {lines} out of bounds (file has {n})"); return
        q = e.get("quote")
        if q:
            span = "\n".join(p.read_text(encoding="utf-8", errors="replace").splitlines()[a-1:b])
            if norm(q) not in norm(span):
                errs.append(f"{tag}: quote not a normalized substring of {path}:{lines}")
    rev = src.get("rev")
    if rev:
        r = subprocess.run(["git", "cat-file", "-e", rev], cwd=repo_root, capture_output=True)
        if r.returncode != 0:
            errs.append(f"{tag}: git rev does not resolve: {rev}")

def cmd_append(args):
    e = json.loads(args.entry)
    p = Path(args.file)
    existing, _ = load_jsonl(p)
    if any(x.get("id") == e.get("id") for x in existing):
        print(f"ERROR: duplicate id {e.get('id')}", file=sys.stderr); sys.exit(2)
    atomic_append(p, json.dumps(e, ensure_ascii=False))
    print(f"appended {e.get('id')} -> {p}")

def cmd_verify(args):
    errs = []
    p = Path(args.file)
    if not p.exists():
        print(f"PASS: no evidence ledger at {p} (gate inert)"); sys.exit(0)
    entries, errs = load_jsonl(p)
    ids = [e.get("id") for e in entries]
    for i, e in enumerate(entries):
        validate_entry(e, i, errs)
        if e.get("citable"): check_anchor(e, Path(args.repo), errs)
    for x in set(ids):
        if ids.count(x) > 1: errs.append(f"duplicate id {x}")
    known = set(ids)
    for e in entries:
        sup = e.get("supersedes")
        if sup and sup.get("id") not in known:
            errs.append(f"{e.get('id')}: supersedes orphan {sup.get('id')}")
        if e.get("status") == "confirmed" and not e.get("citable"):
            errs.append(f"{e.get('id')}: confirmed claim must be citable")
    if args.report:
        check_report(Path(args.report), known, errs)
    if errs:
        print("FAIL:"); [print(" -", e) for e in errs]; sys.exit(1)
    print(f"PASS: {len(entries)} entries verified")

def check_report(report: Path, known_ids, errs):
    """Findings-lint: every bullet under '## Findings' must cite a known [E-nnn]."""
    if not report.exists():
        errs.append(f"report missing: {report}"); return
    in_f = False
    for i, l in enumerate(report.read_text(encoding="utf-8").splitlines(), 1):
        if l.strip().startswith("## "):
            in_f = l.strip().lower().startswith("## findings")
            continue
        if in_f and l.strip().startswith(("-", "*")) and not re.search(r"E-\d{3,}", l):
            errs.append(f"{report.name}:{i}: Findings bullet lacks [E-nnn] reference")
    for m in re.finditer(r"E-\d{3,}", report.read_text(encoding="utf-8")):
        if m.group(0) not in known_ids:
            errs.append(f"{report.name}: references unknown id {m.group(0)}")

def cmd_render(args):
    entries, errs = load_jsonl(Path(args.file))
    order = {"contested": 0, "proposed": 1, "confirmed": 2, "superseded": 3}
    entries.sort(key=lambda e: (order.get(e.get("status"), 9), e.get("id", "")))
    print("# Evidence ledger\n")
    for e in entries:
        s = e.get("source") or {}
        loc = f"{s.get('path','—')}:{s.get('lines','')}" if s.get("path") else s.get("kind","—")
        cit = "" if e.get("citable") else " [uncitable]"
        print(f"- [{e.get('status','?').upper()}] **{e.get('id')}** ({e.get('provider','?')}, r{e.get('round','?')}){cit}: {e.get('claim')}\n  src: {loc}")

def cmd_diff(args):
    a, _ = load_jsonl(Path(args.a)); b, _ = load_jsonl(Path(args.b))
    am = {e["id"]: e for e in a}; bm = {e["id"]: e for e in b}
    for i in bm.keys() - am.keys(): print(f"+ {i} {bm[i].get('claim','')[:80]}")
    for i in am.keys() - bm.keys(): print(f"- {i} {am[i].get('claim','')[:80]}")
    for i in am.keys() & bm.keys():
        if am[i].get("status") != bm[i].get("status"):
            print(f"~ {i} {am[i].get('status')} -> {bm[i].get('status')}")

if __name__ == "__main__":
    ap = argparse.ArgumentParser(prog="mw-ledger")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("append"); a.add_argument("file"); a.add_argument("entry")
    v = sub.add_parser("verify"); v.add_argument("file"); v.add_argument("--repo", default="."); v.add_argument("--report")
    r = sub.add_parser("render"); r.add_argument("file")
    d = sub.add_parser("diff"); d.add_argument("a"); d.add_argument("b")
    args = ap.parse_args()
    {"append": cmd_append, "verify": cmd_verify, "render": cmd_render, "diff": cmd_diff}[args.cmd](args)
