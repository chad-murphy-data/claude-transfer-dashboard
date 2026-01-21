#!/usr/bin/env python3
r"""
pass1_rumor_filter.py
---------------------
Rule-first rumor filter with optional LLM override for *ambiguous* rows.

Default (no flags): rule-only, drop non-rumors.
Enable LLM later with: --use-llm --llm-jsonl path/to/votes.jsonl

JSONL format (one per line):
{"tweet_id":"1918021559244968280","is_rumor":true,"explanation":"... (optional)"}

Usage:
  python pass1_rumor_filter.py --in structured_scaffold.csv --out structured_rumors.csv
  # Keep all rows but mark is_rumor (no dropping):
  python pass1_rumor_filter.py --in structured_scaffold.csv --out structured_rumors.csv --keep-all
  # (Later) apply LLM votes to ambiguous rows only:
  python pass1_rumor_filter.py --in structured_scaffold.csv --out structured_rumors.csv --use-llm --llm-jsonl votes.jsonl
"""
import argparse
import json
import os
import re
import unicodedata

import numpy as np
import pandas as pd


def normalize_ascii(s: str) -> str:
    if pd.isna(s):
        return ""
    s = unicodedata.normalize("NFKD", str(s))
    s = s.encode("ASCII", "ignore").decode("ASCII")
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


# Regex rules (conservative, tuned for precision)
POS_STRONG = [
    r"\bhere we go\b",
    r"\bdeal (?:done|completed|agreed)\b",
    r"\bofficial(?:ly)?\b",
    r"\bconfirmed\b",
    r"\bmedical(?: tests?)?\b",
    r"\bagreement in place\b",
    r"\bverbal agreement\b",
]
POS_GENERAL = [
    r"\bagreement\b",
    r"\b(?:talks|negotiations?)\b",
    r"\badvanced talks\b",
    r"\b(?:bid|bids|offer|offers|proposal)\b",
    r"\brelease clause|buy[- ]?out clause\b",
    r"\bloan(?: deal)?\b",
    r"\boption to buy|obligation to buy\b",
    r"\bsign(?:ed|ing)?\b",
    r"\bcontract(?: until| extension| renewal)?\b",
    r"\bfee|add[- ]?ons\b",
    r"\b(?:interest|linked|monitoring|target)\b",
    r"\bpersonal terms\b",
    r"\bclause|buyback\b",
    r"(?:€|£|\$)\s?\d+[mMkK]?",
    r"\bhijack\b",
    r"\bswap deal\b",
]
NEG = [
    r"\b(?:FT|HT)\b|\bfull[- ]?time\b|\bhalf[- ]?time\b|\bkick[- ]?off\b",
    r"\bline[- ]?ups?\b|\bstarting XI\b|\bbench\b|\bsubs?\b",
    r"\b(?:vs|v\.)\b|\bmatch\b|\bgame\b|\bdefeat\b|\bwin\b|\bdraw\b|\bgoal\b|\b(?:assist|assists)\b|\bscor(?:e|ed|es)\b",
    r"\btraining\b|\bsession\b|\bpreseason\b",
    r"\bgiveaway\b|\bpromo\b|\bsponsor\b|\bdiscount code\b",
    r"\bnot a transfer\b|\bno transfer\b",
]

POS_STRONG_RE = [re.compile(p) for p in POS_STRONG]
POS_GENERAL_RE = [re.compile(p) for p in POS_GENERAL]
NEG_RE = [re.compile(p) for p in NEG]


def score_text(t: str):
    t = t or ""
    strong = any(p.search(t) for p in POS_STRONG_RE)
    pos = sum(bool(p.search(t)) for p in POS_GENERAL_RE) + (1 if strong else 0)
    neg = sum(bool(p.search(t)) for p in NEG_RE)
    return strong, pos, neg


def load_llm_votes(jsonl_path: str):
    """Load LLM votes from a JSONL file -> dict[tweet_id_str] = (is_rumor_bool, explanation_str)."""
    votes = {}
    if not jsonl_path or not os.path.exists(jsonl_path):
        return votes
    with open(jsonl_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            tid = str(obj.get("tweet_id", "")).strip()
            if not tid:
                continue
            decision = bool(obj.get("is_rumor", False))
            expl = obj.get("explanation", "")
            votes[tid] = (decision, expl)
    return votes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="in_csv", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--keep-all", action="store_true", help="Do not drop non-rumors; only set is_rumor flag.")
    # LLM options (default OFF)
    ap.add_argument("--use-llm", action="store_true", help="Apply LLM votes on ambiguous rows (OFF by default).")
    ap.add_argument("--llm-jsonl", default=None, help="Path to JSONL of LLM decisions (tweet_id, is_rumor, explanation).")
    args = ap.parse_args()

    df = pd.read_csv(args.in_csv, low_memory=False)

    if "tweet_text" not in df.columns:
        raise ValueError("Expected 'tweet_text' in input. Run scaffold first.")
    if "tweet_id" not in df.columns:
        # We can still run but LLM mapping and dedupe by id won't work
        df["tweet_id"] = ""

    df["_text_norm"] = df["tweet_text"].astype(str).apply(normalize_ascii)
    results = df["_text_norm"].apply(score_text)
    strong = [s for (s, p, n) in results]
    pos_hits = [p for (s, p, n) in results]
    neg_hits = [n for (s, p, n) in results]

    df["rumor_strong"] = strong
    df["rumor_pos_hits"] = pos_hits
    df["rumor_neg_hits"] = neg_hits

    # Rule-only classification
    rule_is_rumor = (df["rumor_strong"]) | ((df["rumor_pos_hits"] >= 1) & (df["rumor_neg_hits"] == 0))
    df["is_rumor_rule"] = rule_is_rumor

    # Define ambiguity: no strong, <=1 positive, and zero negatives
    df["rumor_ambiguous"] = (~df["rumor_strong"]) & (df["rumor_pos_hits"] <= 1) & (df["rumor_neg_hits"] == 0)

    # Final decision starts as rule result
    df["is_rumor"] = df["is_rumor_rule"]
    df["is_rumor_source"] = np.where(df["is_rumor_rule"], "rule", "rule")
    df["rumor_reason"] = np.where(
        df["rumor_strong"], "strong_positive_phrase",
        np.where(df["rumor_pos_hits"] > 0, "positive_hits",
                 np.where(df["rumor_neg_hits"] > 0, "negative_hits_present", "no_signal"))
    )

    # Optional LLM override for ambiguous rows only (OFF by default)
    if args.use_llm and args.llm_jsonl:
        votes = load_llm_votes(args.llm_jsonl)

        def apply_llm(row):
            if not row["rumor_ambiguous"]:
                return row["is_rumor"], row["is_rumor_source"], row["rumor_reason"]
            tid = str(row.get("tweet_id", "")).strip()
            if not tid or tid not in votes:
                return row["is_rumor"], row["is_rumor_source"], row["rumor_reason"]
            decision, expl = votes[tid]
            # override
            return bool(decision), "llm", (expl or row["rumor_reason"])

        if votes:
            paired = df.apply(lambda r: apply_llm(r), axis=1, result_type="expand")
            df["is_rumor"], df["is_rumor_source"], df["rumor_reason"] = paired[0], paired[1], paired[2]

    out = df.drop(columns=["_text_norm"])
    if not args.keep_all:
        out = out[out["is_rumor"]].reset_index(drop=True)

    out.to_csv(args.out, index=False)
    kept = int(out.shape[0])
    print(f"Wrote {args.out} — kept {kept}/{len(df)} rows (is_rumor={kept}). LLM used: {'yes' if args.use_llm and args.llm_jsonl else 'no'}")


if __name__ == "__main__":
    main()
