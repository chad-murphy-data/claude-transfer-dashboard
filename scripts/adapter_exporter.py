#!/usr/bin/env python3
"""
adapter_exporter.py
Build legacy-compatible JSON from the clustered CSV, preserving per-tweet engagement,
coalescing/deriving timestamps, normalizing asset paths, and writing strict JSON (no NaN).

Example:
  python scripts/adapter_exporter.py ^
    --in-csv data/structured/structured_clustered.csv ^
    --out-json site/final_rumors_clean.json ^
    --player-img-dir site/assets/player_images ^
    --logo-dir site/assets/logos
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import os
import re
import unicodedata
from typing import Dict, List, Optional

import pandas as pd

# =========================
# Config / constants
# =========================
ENG_MAP = {
    "likes":     ["likes", "like_count", "favorite_count"],
    "retweets":  ["retweets", "retweet_count"],
    "replies":   ["replies", "reply_count"],
    "quotes":    ["quotes", "quote_count"],
    "bookmarks": ["bookmarks", "bookmark_count"],
    "views":     ["views", "view_count", "impressions", "impression_count"],
}
TIME_ALIASES = [
    "created_at", "tweet_created_at", "tweeted_at",
    "tweet_time", "tweet_datetime", "twitter_created_at",
    "datetime", "timestamp", "date", "tweet_timestamp",
]
TWEET_ID_ALIASES = ["tweet_id", "id_str", "id"]
TWEET_URL_ALIASES = ["tweet_url", "url", "permalink"]
TWEET_TEXT_ALIASES = ["tweet_text", "full_text", "text"]

TWITTER_EPOCH_MS = 1288834974657  # 2010-11-04 01:42:54.657 UTC

# Common position suffixes that appear in headshot filenames
POS_SUFFIXES = {
    "Goalkeeper", "Centre-Back", "Left-Back", "Right-Back", "Sweeper",
    "Defensive_Midfield", "Central_Midfield", "Attacking_Midfield",
    "Left_Winger", "Right_Winger", "Second_Striker", "Centre-Forward",
    "Left_Midfield", "Right_Midfield", "Wing-Back", "Left_Wing-Back", "Right_Wing-Back",
}

# Club alias shortcuts (both sides canonicalized before use)
CLUB_ALIAS = {
    "psg": "paris saint germain",
    "barca": "barcelona",
    "man city": "manchester city",
    "man utd": "manchester united",
    "spurs": "tottenham hotspur",
    "atleti": "atletico madrid",
    "inter": "inter milan",
    "bayern munich": "bayern munchen",
    "leverkusen": "bayer leverkusen",
    "sporting lisbon": "sporting cp",
    "sporting": "sporting cp",
    "athletic bilbao": "athletic club",
    "psv": "psv eindhoven",
    "real sociedad": "real sociedad",
    "real madrid": "real madrid",
    "fc porto": "porto",
    "sl benfica": "benfica",
    "ol lyon": "olympique lyonnais",
    "ol marseille": "olympique marseille",
    "newcastle": "newcastle united",
    "inter miami": "inter miami",
}
STOP_TOKENS = {"fc", "cf", "afc", "sc", "sv", "ks", "fk", "bk", "club", "de", "the", "sd", "cd", "ud", "ac", "as", "ss"}


# =========================
# Helpers (NaN-safe)
# =========================
def norm_slashes(p: Optional[str]) -> Optional[str]:
    return p.replace("\\", "/") if isinstance(p, str) and p else None


def _to_text(x) -> str:
    """Normalize None/NaN/float to empty string; otherwise cast to str."""
    if x is None:
        return ""
    if isinstance(x, float):
        try:
            if math.isnan(x):
                return ""
        except Exception:
            pass
    return str(x)


def strip_accents(s) -> str:
    s = _to_text(s)
    return "".join(
        ch for ch in unicodedata.normalize("NFD", s)
        if unicodedata.category(ch) != "Mn"
    )


def canon_text(s) -> str:
    """Lowercase, de-accent, normalize separators, drop odd chars."""
    s = strip_accents(_to_text(s))
    s = s.replace("_", " ").replace("-", " ")
    s = re.sub(r"[^\w\s']", " ", s)   # keep letters/digits/space/apostrophe
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def canon_name_only(s: str) -> str:
    """Like canon_text, but remove filler tokens commonly present in club names."""
    s = canon_text(s)
    toks = [t for t in s.split() if t not in STOP_TOKENS]
    return " ".join(toks) if toks else s


def strip_position_suffix(root: str) -> str:
    for pos in POS_SUFFIXES:
        if root.endswith("_" + pos) or root.endswith("-" + pos):
            return root[:-(len(pos) + 1)]
    return root


def first_present(df: pd.DataFrame, names: List[str], out: str) -> str:
    """Create/overwrite df[out] with the first present column in names; else NA."""
    for n in names:
        if n in df.columns:
            df[out] = df[n]
            return out
    df[out] = pd.NA
    return out


def coalesce_numeric(df: pd.DataFrame, targets: Dict[str, List[str]]) -> pd.DataFrame:
    for out, choices in targets.items():
        for c in choices:
            if c in df.columns:
                df[out] = pd.to_numeric(df[c], errors="coerce")
                break
        if out not in df.columns:
            df[out] = pd.NA
    return df


def snowflake_to_iso(val) -> Optional[str]:
    try:
        n = int(val)
        ms = (n >> 22) + TWITTER_EPOCH_MS
        return pd.to_datetime(ms, unit="ms", utc=True).isoformat()
    except Exception:
        return None


def coalesce_time(df: pd.DataFrame) -> str:
    """Create df['created_at'] as ISO-8601. Prefer CSV time columns; backfill from tweet_id."""
    out = "created_at"
    src = next((c for c in TIME_ALIASES if c in df.columns), None)
    if src:
        ts = pd.to_datetime(df[src], errors="coerce", utc=True)
        df[out] = ts.apply(lambda x: x.isoformat() if pd.notna(x) else None)
    else:
        df[out] = None

    # Backfill from snowflake where missing
    if "tweet_id" not in df.columns:
        first_present(df, TWEET_ID_ALIASES, "tweet_id")
    if "tweet_id" in df.columns:
        mask = df[out].isna() & df["tweet_id"].notna()
        if mask.any():
            df.loc[mask, out] = df.loc[mask, "tweet_id"].map(snowflake_to_iso)
    return out


def nan_to_none(x):
    """Recursively convert NaN to None so json.dump(..., allow_nan=False) succeeds."""
    if isinstance(x, float) and math.isnan(x):
        return None
    if isinstance(x, dict):
        return {k: nan_to_none(v) for k, v in x.items()}
    if isinstance(x, list):
        return [nan_to_none(v) for v in x]
    return x


# =========================
# Asset indexing & matching
# =========================
def compute_public_prefix(base_dir: Optional[str]) -> str:
    """
    Return the web-facing prefix that should precede filenames.
    If base_dir contains '/assets/...', keep from 'assets/' onward. Else, default to 'assets/<leaf>'.
    """
    if not base_dir:
        return "assets"
    normalized = (norm_slashes(base_dir) or "").rstrip("/")
    parts = normalized.split("/")
    if "assets" in parts:
        i = parts.index("assets")
        return "/".join(parts[i:])  # e.g., 'assets/player_images'
    leaf = parts[-1] if parts else "assets"
    return f"assets/{leaf}"


def index_player_images(base_dir: Optional[str]) -> Dict[str, str]:
    """Map canonical player name -> web path (assets/.../file.ext)."""
    idx: Dict[str, str] = {}
    if not base_dir or not os.path.isdir(base_dir):
        return idx
    pub = compute_public_prefix(base_dir)
    for ext in ("*.jpg", "*.jpeg", "*.png", "*.webp", "*.JPG", "*.JPEG", "*.PNG", "*.WEBP"):
        for fpath in glob.glob(os.path.join(base_dir, ext)):
            fname = os.path.basename(fpath)
            root = os.path.splitext(fname)[0]
            base = strip_position_suffix(root)
            key = canon_text(base)  # 'aaron wan bissaka'
            web = norm_slashes(f"{pub}/{fname}")  # ensure 'assets/...'
            idx.setdefault(key, web)  # keep first seen; change to overwrite if you prefer
    return idx


def index_club_logos(base_dir: Optional[str]) -> Dict[str, str]:
    """Map canonical club name (with/without fillers) -> web path."""
    idx: Dict[str, str] = {}
    if not base_dir or not os.path.isdir(base_dir):
        return idx
    pub = compute_public_prefix(base_dir)
    for ext in ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.PNG", "*.JPG", "*.JPEG", "*.WEBP", "*.svg", "*.SVG"):
        for fpath in glob.glob(os.path.join(base_dir, ext)):
            fname = os.path.basename(fpath)
            root = os.path.splitext(fname)[0]
            keys = set()
            base_canon = canon_text(root)
            base_no_fillers = canon_name_only(root)
            keys.add(base_canon)
            keys.add(base_no_fillers)
            # compressed variants
            keys.add(base_canon.replace(" ", ""))
            keys.add(base_no_fillers.replace(" ", ""))
            web = norm_slashes(f"{pub}/{fname}")
            for k in keys:
                idx.setdefault(k, web)
    return idx


def club_lookup_key(raw: Optional[str]) -> List[str]:
    """
    Produce candidate keys for a club string from the CSV.
    Order: exact (canon), no fillers, alias target, compressed variants.
    """
    if not raw:
        return []
    base = canon_text(raw)
    keys = [base, canon_name_only(raw)]
    # apply alias if present
    alias_target = CLUB_ALIAS.get(base) or CLUB_ALIAS.get(canon_name_only(raw))
    if alias_target:
        keys.append(canon_text(alias_target))
        keys.append(canon_name_only(alias_target))
    # compressed forms (no spaces)
    keys.extend([k.replace(" ", "") for k in list(keys)])
    # unique while preserving order
    seen, out = set(), []
    for k in keys:
        if k and k not in seen:
            out.append(k)
            seen.add(k)
    return out


# =========================
# Exporter
# =========================
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in-csv", required=True)
    ap.add_argument("--out-json", required=True)
    ap.add_argument("--legacy-json", default=None)
    ap.add_argument("--player-img-dir", default=None)
    ap.add_argument("--logo-dir", default=None)
    args = ap.parse_args()

    df = pd.read_csv(args.in_csv, low_memory=False)

    # Coalesce id/url/text columns to canonical names
    id_col = first_present(df, TWEET_ID_ALIASES, "tweet_id")
    url_col = first_present(df, TWEET_URL_ALIASES, "tweet_url")
    text_col = first_present(df, TWEET_TEXT_ALIASES, "tweet_text")

    # Coalesce/derive time to ISO-8601 'created_at'
    time_col = coalesce_time(df)

    # Engagement -> ensure numeric versions exist
    df = coalesce_numeric(df, ENG_MAP)

    # Sort newest first if we can
    sort_key = "last_seen_at" if "last_seen_at" in df.columns else time_col
    if sort_key in df.columns:
        df = df.sort_values(sort_key, ascending=False, na_position="last")

    # Build per-tweet dicts (keep engagement + created_at + a few useful fields)
    tweet_cols = ["cluster_id", id_col, url_col, text_col, time_col] + list(ENG_MAP.keys()) + [
        c for c in ["normalized_destination_club", "destination_club", "certainty_score", "move_type"] if c in df.columns
    ]
    tweets_df = df[[c for c in tweet_cols if c in df.columns]].copy()

    # Group (avoid groupby.apply deprecation)
    tweets_by_cluster: Dict[object, List[dict]] = {}
    for cid, g in tweets_df.groupby("cluster_id", dropna=False, sort=False):
        g2 = g.drop(columns=["cluster_id"], errors="ignore")
        tweets_by_cluster[cid] = g2.to_dict(orient="records")

    # Top-level cluster fields (keep what's present)
    cluster_keep = [
        "cluster_id",
        "player_name_display", "normalized_player_name",
        "origin_club", "normalized_origin_club", "origin_logo_url",
        "destination_club", "normalized_destination_club", "destination_logo_url",
        "display_origin_club", "move_type", "is_renewal_or_stay",
        "certainty_score", "decayed_certainty", "status_bin",
        "hotness_score", "hotness_7d", "player_image_url", "last_seen_at",
    ]
    cluster_keep = [c for c in cluster_keep if c in df.columns]

    clusters = df.drop_duplicates(subset=["cluster_id"], keep="first")[cluster_keep].to_dict(orient="records")

    # ---- Asset indexes (player headshots & club logos) ----
    player_idx = index_player_images(args.player_img_dir)
    logo_idx = index_club_logos(args.logo_dir)

    # ---- Attach tweets & fill asset URLs ----
    for c in clusters:
        c["tweets"] = tweets_by_cluster.get(c["cluster_id"], [])

        # Normalize any preexisting paths (if present)
        for k in ("origin_logo_url", "destination_logo_url", "player_image_url"):
            if k in c:
                c[k] = norm_slashes(c.get(k))

        # Player image: prefer provided path; else index lookup by display or normalized name
        if not c.get("player_image_url"):
            name_cands = [c.get("player_name_display"), c.get("normalized_player_name")]
            player_hit = None
            for nm in name_cands:
                key = canon_text(nm)
                if key and key in player_idx:
                    player_hit = player_idx[key]
                    break
            if player_hit:
                c["player_image_url"] = player_hit

        # Club logos: prefer provided; else lookup with tolerant keys
        if not c.get("origin_logo_url"):
            for key in club_lookup_key(c.get("normalized_origin_club") or c.get("origin_club")):
                hit = logo_idx.get(key)
                if hit:
                    c["origin_logo_url"] = hit
                    break

        if not c.get("destination_logo_url"):
            for key in club_lookup_key(c.get("normalized_destination_club") or c.get("destination_club")):
                hit = logo_idx.get(key)
                if hit:
                    c["destination_logo_url"] = hit
                    break

    # Validate engagement presence (warn if sparse)
    total_tweets = sum(len(c["tweets"]) for c in clusters)
    with_eng = sum(
        sum(1 for t in c["tweets"] if all(k in t for k in ENG_MAP.keys()))
        for c in clusters
    )
    if total_tweets == 0:
        raise SystemExit("❌ No tweets found to export.")
    if with_eng < max(1, int(0.80 * total_tweets)):
        print(f"⚠️  Engagement present on {with_eng}/{total_tweets} tweets — check upstream columns.")

    # Write strict JSON (no NaN), using web-ready asset paths (assets/…)
    output = nan_to_none(clusters)
    out_dir = os.path.dirname(args.out_json)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(args.out_json, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2, allow_nan=False)

    print(
        f"✅ Exported {len(output)} clusters → {args.out_json} "
        f"(tweets: {total_tweets}, with engagement: {with_eng})"
    )
    if player_idx:
        print(f"🔎 Player headshots indexed: {len(player_idx)} (from {args.player_img_dir})")
    if logo_idx:
        print(f"🔎 Club logos indexed: {len(logo_idx)} (from {args.logo_dir})")


if __name__ == "__main__":
    main()
