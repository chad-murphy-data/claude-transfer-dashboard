#!/usr/bin/env python3
# ==============================================
# File 1: pass3_cluster_bins.py  (player-only clusters)
# ----------------------------------------------
# Adds cluster_id (player-only), renewal/mobility flags, status_bin mapping,
# hotness_7d, decayed_certainty — WITHOUT dropping any columns.
# ==============================================

import argparse
import hashlib
from datetime import datetime

import numpy as np
import pandas as pd

# --- Helpers ---
ASCII_MAP = str.maketrans({
    "Á":"A","À":"A","Â":"A","Ä":"A","Ã":"A","Å":"A","á":"a","à":"a","â":"a","ä":"a","ã":"a","å":"a",
    "É":"E","È":"E","Ê":"E","Ë":"E","é":"e","è":"e","ê":"e","ë":"e",
    "Í":"I","Ì":"I","Î":"I","Ï":"I","í":"i","ì":"i","î":"i","ï":"i",
    "Ó":"O","Ò":"O","Ô":"O","Ö":"O","Õ":"O","ó":"o","ò":"o","ô":"o","ö":"o","õ":"o",
    "Ú":"U","Ù":"U","Û":"U","Ü":"U","ú":"u","ù":"u","û":"u","ü":"u",
    "Ñ":"N","ñ":"n","Ç":"C","ç":"c","Ý":"Y","ý":"y","ÿ":"y","Š":"S","š":"s","Ž":"Z","ž":"z",
    "Ø":"O","ø":"o","Đ":"D","đ":"d","Ł":"L","ł":"l","Þ":"Th","þ":"th","Æ":"Ae","æ":"ae",
})

def norm_ascii(s: str) -> str:
    s = str(s) if not pd.isna(s) else ""
    return s.translate(ASCII_MAP).lower().strip()

KEYWORDS_RENEWAL = pd.Series([
    r"contract extension", r"new deal", r"renewal", r"extends", r"signs until", r"staying", r"stay at"
])

KEYWORDS_EXIT = pd.Series([
    r"set to leave", r"will leave", r"leaving", r"depart", r"departure", r"exit", r"won't extend", r"not extend", r"not renewing"
])

# Status bins (locked thresholds)
# 0.00 No Shot; <0.05 Ghosted; 0.05–0.24 Speculative; 0.25–0.50 Linked; 0.51–0.84 Advanced; 0.85–0.94 Imminent; ≥0.95 Confirmed

def to_status_bin(cert: float) -> str:
    try:
        c = float(cert)
    except Exception:
        return "Speculative"
    if c == 0.0:
        return "No Shot"
    if c < 0.05:
        return "Ghosted"
    if c < 0.25:
        return "Speculative"
    if c <= 0.50:
        return "Linked"
    if c <= 0.84:
        return "Advanced"
    if c <= 0.94:
        return "Imminent"
    return "Confirmed"


def stable_cluster_id(row: pd.Series) -> str:
    """Cluster by player only (cleaner UI: one card per player)."""
    p = norm_ascii(row.get("normalized_player_name") or row.get("player_name_display") or "")
    return hashlib.md5(p.encode("utf-8")).hexdigest()


def row_hotness(row: pd.Series) -> float:
    # Prefer existing row hotness (0–100) scaled to 0–1
    if "hotness_score" in row and pd.notna(row["hotness_score"]):
        try:
            return float(row["hotness_score"]) / 100.0
        except Exception:
            pass
    like = float(row.get("like_count", 0) or 0)
    rt   = float(row.get("retweet_count", 0) or 0)
    rep  = float(row.get("reply_count", 0) or 0)
    qt   = float(row.get("quote_count", 0) or 0)
    vw   = float(row.get("view_count", 0) or 0)
    raw = like + 2*rt + 0.5*rep + 0.5*qt + 0.01*vw
    return float(np.log1p(raw))


def parse_dt(x):
    if pd.isna(x):
        return pd.NaT
    try:
        return pd.to_datetime(x, utc=True)
    except Exception:
        return pd.NaT


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="in_csv", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    df = pd.read_csv(args.in_csv, low_memory=False)

    # Ensure normalized tweet text for regex
    if "tweet_text_norm" not in df.columns and "tweet_text" in df.columns:
        df["tweet_text_norm"] = df["tweet_text"].astype(str).apply(norm_ascii)

    # Renewal/stay flag
    if "is_renewal_or_stay" not in df.columns:
        pat = "|".join(KEYWORDS_RENEWAL.tolist())
        df["is_renewal_or_stay"] = df["tweet_text_norm"].str.contains(pat, regex=True, na=False)

    # Mobility score for exits without destination
    if "mobility_score" not in df.columns:
        pat_exit = "|".join(KEYWORDS_EXIT.tolist())
        looks_exit = df["tweet_text_norm"].str.contains(pat_exit, regex=True, na=False)
        no_dest = df.get("destination_club", "").fillna("").eq("")
        df["mobility_score"] = np.where(looks_exit & no_dest, 0.70, np.nan)
        df["mobility_reason"] = np.where(looks_exit & no_dest, "confirmed exit, no destination", "")

    # Certainty → status_bin mapping if missing
    if "status_bin" not in df.columns:
        df["status_bin"] = df.get("certainty_score", np.nan).apply(to_status_bin)

    # Player-only cluster id
    df["cluster_id"] = df.apply(stable_cluster_id, axis=1)

    # Timestamps & per-cluster fields
    ts_col = None
    for c in ["created_at", "tweet_created_at", "timestamp", "time", "date"]:
        if c in df.columns:
            ts_col = c
            break

    if ts_col:
        df["_row_dt"] = df[ts_col].apply(parse_dt)
        last_seen = df.groupby("cluster_id")["_row_dt"].max().rename("last_seen_at")
        df = df.merge(last_seen, on="cluster_id", how="left")

        df["_row_hotness"] = df.apply(row_hotness, axis=1)
        cutoff = df["last_seen_at"] - pd.to_timedelta(7, unit="D")
        df["_in7d"] = df["_row_dt"] >= cutoff
        hot7 = df[df["_in7d"]].groupby("cluster_id")["_row_hotness"].sum().rename("hotness_7d")
        df = df.merge(hot7, on="cluster_id", how="left")
        df["hotness_7d"] = df["hotness_7d"].fillna(0.0)

        days_since = (pd.Timestamp.utcnow().tz_localize(None) - df["last_seen_at"].dt.tz_convert(None)).dt.days
        base = pd.to_numeric(df.get("certainty_score", np.nan), errors="coerce")
        protected = df["status_bin"].isin(["Confirmed", "No Shot"]).values
        decay_factor = np.clip(1 - (days_since.fillna(9999) / 42.0), 0.0, 1.0)
        decayed = base * decay_factor
        df["decayed_certainty"] = np.where(protected, base, decayed)

        df.loc[df["decayed_certainty"] < 0.05, "status_bin"] = "Ghosted"

    # Ensure string for last_seen_at if present
    if "last_seen_at" in df.columns:
        df["last_seen_at"] = df["last_seen_at"].astype(str)

    # Keep ALL original columns + our new ones
    extra_cols = [
        "cluster_id", "is_renewal_or_stay", "mobility_score", "mobility_reason",
        "status_bin", "last_seen_at", "hotness_7d", "decayed_certainty"
    ]
    for c in extra_cols:
        if c not in df.columns:
            df[c] = np.nan if c != "is_renewal_or_stay" else False

    df.to_csv(args.out, index=False)
    print(f"Wrote clustered CSV: {args.out} (rows={len(df)})")


if __name__ == "__main__":
    main()

