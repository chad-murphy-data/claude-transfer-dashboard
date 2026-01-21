#!/usr/bin/env python3
"""
pass12_scaffold.py
------------------
Quick-and-clean scaffold to convert a raw tweets CSV + FBref canonical player/club tables
into a *structured* CSV ready for later passes and the exporter.

Policy:
- `origin_club` comes from FBref and is locked (downstream never overwrites it).
- Destination is a light, best-effort infer from club mentions (pass2 will do direction-aware fixes).

Usage:
  python pass12_scaffold.py \
    --tweets fabrizio_tweets.csv \
    --players canonical_players_fbref_2024_25.csv \
    --clubs   club_canon_fbref.csv \
    --out     structured_scaffold.csv
"""

import argparse
import os
import re
import unicodedata
from datetime import datetime, timezone
import math

import numpy as np
import pandas as pd

# -----------------------------
# Utilities
# -----------------------------

def normalize_ascii(s: str) -> str:
    if pd.isna(s):
        return ""
    s = unicodedata.normalize("NFKD", str(s))
    s = s.encode("ASCII", "ignore").decode("ASCII")
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s

# -----------------------------
# Origin lock helper
# -----------------------------

def apply_origin_lock(df: pd.DataFrame) -> pd.DataFrame:
    """Preserve canonical origin from scaffold and tag provenance.
    - Creates origin_club if missing (empty string)
    - Adds normalized_origin_club (string), origin_source, origin_locked
    - origin_locked = True when origin_club is non-empty; else False
    - Defensive: won't throw on missing columns / mixed types.
    """
    df = df.copy()

    if "origin_club" not in df.columns:
        # Try common fallbacks from a player merge
        for alt in ("current_club", "player_current_club", "club_current", "club"):
            if alt in df.columns:
                df["origin_club"] = df[alt]
                break
        else:
            df["origin_club"] = ""

    # Clean to string
    df["origin_club"] = (
        df["origin_club"].astype(str).replace({"nan": "", "None": ""}).str.strip()
    )

    # Normalized copy (keep display form in origin_club; normalized is lowercase/ascii)
    if "normalized_origin_club" not in df.columns:
        df["normalized_origin_club"] = df["origin_club"].astype(str).apply(normalize_ascii)
    else:
        mask_blank = df["normalized_origin_club"].isna() | (df["normalized_origin_club"].astype(str).str.strip() == "")
        df.loc[mask_blank, "normalized_origin_club"] = df.loc[mask_blank, "origin_club"].astype(str).apply(normalize_ascii)

    # Provenance + lock
    has_origin = df["origin_club"].astype(str).str.len() > 0
    df["origin_source"] = np.where(has_origin, "fbref", "")
    df["origin_locked"] = has_origin

    # QA print (optional)
    try:
        total = len(df)
        locked = int(df["origin_locked"].sum())
        print(f"[scaffold] origin lock: {locked}/{total} rows locked (non-empty origin)")
    except Exception:
        pass

    return df

# -----------------------------
# Canon loaders
# -----------------------------

def load_canon_players(players_csv: str) -> pd.DataFrame:
    df = pd.read_csv(players_csv, low_memory=False)
    need = ["player_name_display", "normalized_player_name", "fbref_club_display"]
    missing = [c for c in need if c not in df.columns]
    if missing:
        raise ValueError(f"players CSV missing required columns: {missing} in {players_csv}")
    # Deduplicate on normalized name
    df = df.drop_duplicates(subset=["normalized_player_name"]).reset_index(drop=True)
    return df


def load_clubs(clubs_csv: str) -> pd.DataFrame:
    clubs = pd.read_csv(clubs_csv, low_memory=False)
    need = ["canonical_club_name", "normalized_club_name"]
    missing = [c for c in need if c not in clubs.columns]
    if missing:
        raise ValueError(f"clubs CSV missing required columns: {missing} in {clubs_csv}")

    clubs = clubs.drop_duplicates(subset=["normalized_club_name"]).reset_index(drop=True)

    # Also merge aliases from a sibling file named 'club_aliases.csv' if present
    aliases_path = os.path.join(os.path.dirname(clubs_csv), "club_aliases.csv")
    if os.path.exists(aliases_path):
        alias_df = pd.read_csv(aliases_path, low_memory=False)
        # Derive alias_norm if only 'alias' exists
        if "alias_norm" not in alias_df.columns and "alias" in alias_df.columns:
            alias_df["alias_norm"] = alias_df["alias"].astype(str).apply(normalize_ascii)

        if set(["alias_norm", "canonical_club_name"]).issubset(alias_df.columns):
            tmp = pd.DataFrame({
                "canonical_club_name": alias_df["canonical_club_name"].astype(str),
                "normalized_club_name": alias_df["alias_norm"].astype(str),
            })
            base = clubs[["canonical_club_name", "normalized_club_name"]].copy()
            clubs = pd.concat([base, tmp], ignore_index=True)
            clubs = clubs.drop_duplicates(subset=["normalized_club_name"]).reset_index(drop=True)
    return clubs


# -----------------------------
# Tweet standardization & light inference
# -----------------------------

def standardize_tweet_columns(df: pd.DataFrame) -> pd.DataFrame:
    cols_lower = {c.lower(): c for c in df.columns}

    def pick(*names):
        for n in names:
            if n in cols_lower:
                return cols_lower[n]
        return None

    colmap = {
        "tweet_id":         pick("tweet_id", "id", "status_id", "tweetid", "tweet id"),
        "tweet_text":       pick("tweet_text", "text", "full_text", "tweet", "content", "tweet_content"),
        "tweet_created_at": pick("tweet_created_at", "created_at", "time", "date", "datetime", "timestamp", "posted_time"),
        "tweet_author":     pick("tweet_author", "user", "author", "screen_name", "username", "handle", "user_handle", "user_name"),
        "tweet_url":        pick("tweet_url", "url", "status_url", "link"),
        "likes":            pick("likes", "favorite_count", "like_count", "favorites", "likes_count"),
        "retweets":         pick("retweets", "retweet_count", "rts", "reposts_count"),
        "replies":          pick("replies", "reply_count", "replies_count"),
        "quotes":           pick("quotes", "quote_count"),
        "bookmarks":        pick("bookmarks", "bookmark_count"),
        "views":            pick("views", "view_count", "impressions", "views_count"),
    }

    out = pd.DataFrame(index=df.index)
    for k, src in colmap.items():
        out[k] = df[src] if src and src in df.columns else None

    # Normalize basic fields
    if "tweet_text" in out.columns:
        out["tweet_text"] = out["tweet_text"].astype(str)
        out["tweet_text_norm"] = out["tweet_text"].apply(normalize_ascii)
    else:
        raise ValueError("Tweets CSV must have a text-like column (text/tweet_text/full_text).")

    if "tweet_id" in out.columns:
        out["tweet_id"] = out["tweet_id"].astype(str)

    return out


def compile_regexes(names_norm):
    # Precompile word-boundary regexes for speed and precision
    pats = []
    for n in names_norm:
        if not n or len(n) < 3:
            continue
        escaped = re.escape(n)
        pat = re.compile(rf"(^|\b){escaped}(\b|$)")
        pats.append((n, pat))
    return pats


def infer_player(text_norm: str, player_pats):
    for n, pat in player_pats:
        if pat.search(text_norm):
            return n
    return ""


def infer_club(text_norm: str, club_pats):
    for n, pat in club_pats:
        if pat.search(text_norm):
            return n
    return ""


def heuristic_certainty(text_norm: str):
    # Ultra-basic signal sniffing; safe defaults
    rules = [
        (r"here we go|deal done|completed|signed and sealed|official", 0.98, "High-confidence phrasing"),
        (r"imminent|final details|medical scheduled|agreement in place", 0.90, "Imminent/closing language"),
        (r"advanced talks|talks progressing|close to an agreement", 0.80, "Talks advanced"),
        (r"linked|interest|monitoring|considering|exploring", 0.35, "Soft links/interest"),
        (r"deal off|not happening|denied|categorically denied|fake", 0.00, "Explicit denial"),
    ]
    for pat, score, reason in rules:
        if re.search(pat, text_norm):
            return score, reason
    return np.nan, None

# -----------------------------
# Main
# -----------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tweets", required=True)
    ap.add_argument("--players", required=True)
    ap.add_argument("--clubs", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    tweets = pd.read_csv(args.tweets, low_memory=False)
    canon = load_canon_players(args.players)
    clubs = load_clubs(args.clubs)

    # Lookup maps
    player_map = dict(zip(canon["normalized_player_name"], canon["player_name_display"]))
    player_to_origin = dict(zip(canon["normalized_player_name"], canon["fbref_club_display"].astype(str)))

    club_disp_by_norm = dict(zip(clubs["normalized_club_name"], clubs["canonical_club_name"]))

    # Compile regexes for matching in normalized tweet text
    player_pats = compile_regexes(list(player_map.keys()))
    club_pats = compile_regexes(list(club_disp_by_norm.keys()))

    # Harmonize tweet columns and normalize text
    tstd = standardize_tweet_columns(tweets)

    # Inference
    tstd["normalized_player_name"] = tstd["tweet_text_norm"].apply(lambda s: infer_player(s, player_pats))
    tstd["player_name_display"] = tstd["normalized_player_name"].map(player_map).fillna("")

    # Origin club from FBref when player known
    tstd["origin_club"] = tstd["normalized_player_name"].map(player_to_origin).fillna("")
    tstd["normalized_origin_club"] = tstd["origin_club"].apply(normalize_ascii)

    # Destination from clubs mentioned (simple; pass2 improves direction later)
    tstd["normalized_destination_club"] = tstd["tweet_text_norm"].apply(lambda s: infer_club(s, club_pats))
    tstd["destination_club"] = tstd["normalized_destination_club"].map(club_disp_by_norm).fillna("")

    # Certainty heuristics
    cs, reasons = zip(*tstd["tweet_text_norm"].apply(heuristic_certainty))
    tstd["certainty_score"] = list(cs)
    tstd["reason"] = list(reasons)

    # Hotness proxy (very rough; log against summed engagements if present)
    for c in ("likes", "retweets", "replies", "quotes", "bookmarks", "views"):
        if c not in tstd.columns:
            tstd[c] = np.nan

    def hotness(row):
        v = 0.0
        for c in ("likes", "retweets", "replies", "quotes", "bookmarks", "views"):
            try:
                v += float(row.get(c, 0) or 0)
            except Exception:
                continue
        if v <= 0:
            return np.nan
        return round(min(100.0, 20.0 * math.log10(1 + v)), 2)

    tstd["hotness_score"] = tstd.apply(hotness, axis=1)

    # Column-preserving concat (avoid duplicate columns)
    std_cols = [
        "tweet_id", "tweet_text", "tweet_created_at", "tweet_author", "tweet_url",
        "likes", "retweets", "replies", "quotes", "bookmarks", "views",
        "player_name_display", "normalized_player_name",
        "origin_club", "normalized_origin_club",
        "destination_club", "normalized_destination_club",
        "certainty_score", "reason", "hotness_score",
    ]
    to_add = [c for c in std_cols if c not in tweets.columns]
    out = pd.concat([tweets, tstd[to_add]], axis=1)

    # Lock FBref origin so later passes can't overwrite it
    out = apply_origin_lock(out)

    out.to_csv(args.out, index=False)
    print(f"Wrote structured scaffold CSV: {args.out} (rows={len(out)})")


if __name__ == "__main__":
    main()
