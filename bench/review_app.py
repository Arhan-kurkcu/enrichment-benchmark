"""Data behind the hand-check page (bench/review_page.html), served by the control panel
(bench/app.py): `python benchmark.py review` opens it directly.

Shows one company at a time: the truth form, every provider's answer under a shuffled letter with
the automatic verdicts, and buttons for the few things a person has to decide. Every click is saved
to review/review.json straight away, so you can close the page at any time and continue later.
"""
from __future__ import annotations

import threading

import pandas as pd

from . import review_store as RS

HINT_COLS = {"ref_team_size": "team size (source list)", "ref_location": "location (source list)",
             "ref_industry": "industry (source list)", "country": "country (dataset)",
             "ref_status": "status (source list)", "parent_names": "parent company",
             "old_names": "former name", "old_domains": "former website", "change_year": "renamed in"}


class ReviewApp:
    def __init__(self, store: RS.ReviewStore, norm: pd.DataFrame, dataset_rows: list[dict]):
        self.store = store
        self.lock = threading.Lock()
        self.ds = {r["row_id"]: r for r in dataset_rows}
        self.recs: dict[tuple[str, str], dict] = {(r["row_id"], r["provider"]): r for r in norm.to_dict("records")}
        mism = norm[(norm["status"] == "found") & (norm["domain_match"] == False)]  # noqa: E712
        self.mismatch = {(r, p) for r, p in zip(mism["row_id"], mism["provider"])}
        self.hand = [r["row_id"] for r in dataset_rows if r["hand_check"]]
        self.other_only = sorted({r for r, _ in self.mismatch} - set(self.hand))

    # ---------------------------------------------------------------- payloads
    def _answers(self, rid: str, truth: dict | None) -> list[dict]:
        out = []
        for label, prov in sorted(self.store.key.get(rid, {}).items()):
            rec = self.recs.get((rid, prov))
            if rec is None or rec.get("status") in (None, "not_attempted"):
                continue
            human = self.store.data["answers"].get(rid, {}).get(label, {})
            vals = RS.provider_values(rec) if rec["status"] == "found" else None
            grades = RS.grade_answer(truth or {}, vals, human, rec["status"]) if truth else {}
            if prov != "companyenrich":
                grades.pop("employees_alt", None)
                if vals:
                    vals.pop("employees_alt", None)
            out.append({"label": label, "status": rec["status"], "values": vals, "grades": grades,
                        "human": human, "mismatch": (rid, prov) in self.mismatch,
                        "other": self.store.other(rid, label)})
        return out

    def waiting(self, rid: str) -> int:
        c = self.store.data["companies"].get(rid)
        n = 0
        for a in self._answers(rid, (c or {}).get("truth") if rid in self.hand else None):
            n += sum(1 for f, v in a["grades"].items() if v == "review" and f in RS.HUMAN_FIELDS)
            n += int(a["mismatch"] and not a["other"].get("verdict"))
        return n

    def index(self) -> dict:
        items = []
        for rid in self.hand:
            r, c = self.ds[rid], self.store.data["companies"].get(rid, {})
            items.append({"id": rid, "name": r["company_name"], "segment": r["segment"], "kind": "hand",
                          "status": c.get("status", "todo"), "waiting": self.waiting(rid)})
        for rid in self.other_only:
            r = self.ds.get(rid, {})
            items.append({"id": rid, "name": r.get("company_name", rid), "segment": r.get("segment", ""),
                          "kind": "other", "status": "", "waiting": self.waiting(rid)})
        return {"items": items, "progress": RS.progress(self.store)}

    def company(self, rid: str) -> dict:
        r = self.ds[rid]
        hand = rid in self.hand
        c = self.store.data["companies"].get(rid, {"truth": {}, "notes": "", "status": "todo"})
        hints = {label: r.get(col) for col, label in HINT_COLS.items() if not RS._blank(r.get(col))}
        return {"id": rid, "kind": "hand" if hand else "other", "name": r["company_name"],
                "segment": r["segment"], "input_value": r["input_value"], "domain": r["clean_domain"],
                "hints": hints, "truth": c.get("truth", {}), "notes": c.get("notes", ""),
                "status": c.get("status", "todo"),
                "answers": self._answers(rid, c.get("truth") if hand else None)}

    # ---------------------------------------------------------------- changes
    def save_truth(self, body: dict) -> dict:
        rid = body["id"]
        with self.lock:
            c = self.store.company(rid)
            truth = {k: (str(v).strip() if v is not None else "") for k, v in (body.get("truth") or {}).items()
                     if k in RS.TRUTH_FIELDS}
            c["truth"] = {k: v for k, v in truth.items() if v}
            c["notes"] = str(body.get("notes") or "")
            if body.get("status") in RS.STATUSES:
                c["status"] = body["status"]
            elif c.get("status", "todo") == "todo" and c["truth"]:
                c["status"] = "todo"
            c["updated_at"] = RS.now()
            self.store.save()
        return self.company(rid)

    def save_verdict(self, body: dict) -> dict:
        rid, label, field, verdict = body["id"], body["label"], body["field"], body.get("verdict") or ""
        if field not in RS.HUMAN_FIELDS or verdict not in ("correct", "wrong", ""):
            raise ValueError("bad verdict")
        with self.lock:
            a = self.store.answer(rid, label)
            if verdict:
                a[field], a[f"{field}_by"] = verdict, "you"
            else:
                a.pop(field, None)
                a.pop(f"{field}_by", None)
            self.store.save()
        return self.company(rid)

    def save_other(self, body: dict) -> dict:
        rid, label, verdict = body["id"], body["label"], body.get("verdict") or ""
        if verdict and verdict not in RS.MISMATCH_VERDICTS:
            raise ValueError("bad verdict")
        with self.lock:
            od = self.store.data["other_domain"].setdefault(rid, {})
            if verdict:
                od[label] = {"verdict": verdict, "note": str(body.get("note") or od.get(label, {}).get("note", ""))}
            else:
                od.pop(label, None)
            self.store.save()
        return self.company(rid)
