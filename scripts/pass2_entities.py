#!/usr/bin/env python3
"""
pass2_entities.py — player‑clause + proximity + negation→0% + loan aware
-----------------------------------------------------------------------
This pass:
- Works on the *player's own clause/segment* (prevents stealing another player's club).
- Uses proximity + direction verbs between the player and club.
- Treats explicit negations ("not going to {club}") as destination at 0% certainty (No Shot).
- Detects loans (loan to / loan return) without overwriting FBref origin; respects origin lock.
- Backward‑compatible CLI: accepts --tweets (new) or --in (legacy).
- Append‑only: keeps all columns and adds fields.

Usage
  python pass2_entities.py \
    --tweets data/structured/structured_rumors.csv \
    --players data/canon/canonical_players_fbref_2024_25.csv \
    --clubs   data/canon/club_canon_fbref.csv \
    --out     data/structured/structured_entities.csv \
    [--aliases data/canon/club_aliases.csv] [--keep-staff]
"""

import argparse
import os
import re
import unicodedata
from typing import Dict, List, Tuple, Optional

import numpy as np
import pandas as pd

# -----------------------------
# Normalization helpers
# -----------------------------

def normalize_ascii(s: str) -> str:
    if s is None or (isinstance(s, float) and np.isnan(s)):
        return ""
    s = unicodedata.normalize("NFKD", str(s))
    s = s.encode("ASCII", "ignore").decode("ASCII")
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s

# -----------------------------
# Loaders (players, clubs, aliases)
# -----------------------------

def load_players(players_csv: str) -> pd.DataFrame:
    df = pd.read_csv(players_csv, low_memory=False)
    need = ["player_name_display", "normalized_player_name", "fbref_club_display"]
    missing = [c for c in need if c not in df.columns]
    if missing:
        raise ValueError(f"players CSV missing required columns: {missing} in {players_csv}")
    df = df.drop_duplicates(subset=["normalized_player_name"]).reset_index(drop=True)
    df["normalized_player_name"] = df["normalized_player_name"].astype(str).apply(normalize_ascii)
    return df


def load_clubs_and_aliases(clubs_csv: str, aliases_csv: Optional[str]) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Return (norm->canonical, canonical->norm) maps."""
    clubs = pd.read_csv(clubs_csv, low_memory=False)
    need = ["canonical_club_name", "normalized_club_name"]
    missing = [c for c in need if c not in clubs.columns]
    if missing:
        raise ValueError(f"clubs CSV missing required columns: {missing} in {clubs_csv}")

    base = clubs[["canonical_club_name", "normalized_club_name"]].copy()
    base["normalized_club_name"] = base["normalized_club_name"].astype(str).apply(normalize_ascii)
    frames = [base]

    if aliases_csv and os.path.exists(aliases_csv):
        alias_df = pd.read_csv(aliases_csv, low_memory=False)
        if "alias_norm" not in alias_df.columns and "alias" in alias_df.columns:
            alias_df["alias_norm"] = alias_df["alias"].astype(str).apply(normalize_ascii)
        if set(["alias_norm", "canonical_club_name"]).issubset(alias_df.columns):
            tmp = pd.DataFrame({
                "canonical_club_name": alias_df["canonical_club_name"].astype(str),
                "normalized_club_name": alias_df["alias_norm"].astype(str),
            })
            frames.append(tmp)

    clubs_all = pd.concat(frames, ignore_index=True)
    clubs_all = clubs_all.drop_duplicates(subset=["normalized_club_name"]).reset_index(drop=True)

    norm_to_canon = dict(zip(clubs_all["normalized_club_name"], clubs_all["canonical_club_name"]))
    canon_to_norm = {v: k for k, v in norm_to_canon.items()}
    return norm_to_canon, canon_to_norm

# -----------------------------
# Direction + loan cues
# -----------------------------
RENEWAL_RE = re.compile(r"\b(contract extension|new deal|renewal|extends|signs until|staying|stay at)\b", re.I)
EXIT_RE = re.compile(r"\b(set to leave|will leave|leav(?:e|es|ing)|depart(?:ure)?|part ways|won't extend|not (?:extend|renew))\b", re.I)

DEST_PATTERNS = [
    r"to\s+{club}", r"join(?:s|ed)?\s+{club}", r"sign(?:s|ed)?\s+for\s+{club}",
    r"move\s+to\s+{club}", r"agree(?:d)?\s+to\s+join\s+{club}", r"in\s+talks\s+with\s+{club}",
    r"close\s+to\s+(?:sign(?:ing)?|join(?:ing)?)\s+{club}", r"offer\s+from\s+{club}", r"bid\s+from\s+{club}",
    r"linked\s+with\s+{club}", r"{club}\s+(?:are|is)\s+interested\s+in", r"{club}\s+(?:have|has)\s+contacted",
    r"contacted\s+by\s+{club}", r"interest\s+from\s+{club}",
]
ORIGIN_PATTERNS = [
    r"leave(?:s|ing)?\s+{club}", r"part\s+ways\s+with\s+{club}", r"from\s+{club}\b", r"{club}\s+to\s+sell",
]
LOAN_TO_PATTERNS = [
    r"on loan to\s+{club}", r"loan to\s+{club}", r"joins .* on loan to\s+{club}",
    r"season[- ]long loan to\s+{club}", r"loan move to\s+{club}", r"loaned to\s+{club}",
]
LOAN_RETURN_PATTERNS = [
    r"returns to\s+{club}", r"back to\s+{club}", r"loan (?:ends|expired|over)",
    r"end of loan (?:at|with)\s+{club}", r"from his loan at\s+{club}", r"after a loan at\s+{club}",
]

AMBIGUOUS_TOKENS = {"inter", "milan", "united", "city", "real", "sporting", "athletic"}

VERB_LINK_RE = re.compile(r"\b(to|join(?:s|ed)?|sign(?:s|ed)?\s+for|loan\s+to)\b", re.I)

# --- segmenting & negations ---
SEG_SPLIT = re.compile(r"(?:\n|[.;]|(?:\s[-–—]\s)|;|\u2022|\*)")
NEGATION_PATTERNS = [
    r"\bnot\s+(?:going|joining|signing|moving)\s+to\s+{club}\b",
    r"\bruled\s+out\s+{club}\b",
    r"\bno\s+chance\s+to\s+(?:join|sign|move)\s+{club}\b",
    r"\bdenied\b.*\b{club}\b",
    r"\b{club}\b.*\bnot\b.*\b(?:join|sign|move)\b",
]


def _cue(patterns: List[str], text: str, club_display: str) -> bool:
    cpat = r"\b" + re.escape(club_display) + r"\b"
    return any(re.search(p.format(club=cpat), text, re.I) for p in patterns)

has_dest_cue = lambda t, c: _cue(DEST_PATTERNS, t, c)
has_origin_cue = lambda t, c: _cue(ORIGIN_PATTERNS, t, c)
has_loan_to = lambda t, c: _cue(LOAN_TO_PATTERNS, t, c)
has_loan_return = lambda t, c: _cue(LOAN_RETURN_PATTERNS, t, c)

def has_negated_dest(text: str, club_display: str) -> bool:
    cpat = r"\b" + re.escape(club_display) + r"\b"
    return any(re.search(p.format(club=cpat), text, re.I) for p in NEGATION_PATTERNS)

# -----------------------------
# Proximity & segmentation
# -----------------------------

def player_segment(raw_text: str, row: pd.Series) -> Tuple[str, str]:
    """Return (raw_seg, norm_seg) limited to the segment that mentions this player."""
    raw_text = str(raw_text or "")
    segs = [s.strip() for s in SEG_SPLIT.split(raw_text) if s and s.strip()]
    if not segs:
        return raw_text, normalize_ascii(raw_text)
    disp = normalize_ascii(row.get("player_name_display", ""))
    pnorm = normalize_ascii(row.get("normalized_player_name", ""))
    last = (disp.split()[-1] if disp else "")
    targets = [t for t in {disp, pnorm, last} if t]
    for s in segs:
        sn = normalize_ascii(s)
        if any(t in sn for t in targets):
            return s, sn
    return raw_text, normalize_ascii(raw_text)


def clubs_in(text_norm: str, norm_to_canon: Dict[str, str]) -> List[Tuple[str, str]]:
    found = []
    for norm, canon in norm_to_canon.items():
        if norm and re.search(rf"(^|\b){re.escape(norm)}(\b|$)", text_norm):
            found.append((norm, canon))
    seen, out = set(), []
    for n, c in found:
        if n not in seen:
            seen.add(n)
            out.append((n, c))
    return out


def nearest_dest_by_proximity(seg_norm: str, player_tokens: List[str], clubs_seg: List[Tuple[str, str]]):
    """Choose a destination by proximity + verb link within this player's segment."""
    pos_p = None
    for tok in player_tokens:
        if tok and tok in seg_norm:
            pos_p = seg_norm.find(tok)
            break
    if pos_p is None:
        return None

    best = None  # (score, norm, canon)
    for n, canon in clubs_seg:
        pos_c = seg_norm.find(n)
        if pos_c == -1:
            continue
        lo, hi = (pos_p, pos_c) if pos_p <= pos_c else (pos_c, pos_p)
        span = seg_norm[lo:hi]
        if VERB_LINK_RE.search(span) and len(span) <= 80:
            score = 100 - len(span)  # closer is better
            if (best is None) or (score > best[0]):
                best = (score, n, canon)
    return (best[1], best[2]) if best else None

# -----------------------------
# Staff filter
# -----------------------------
STAFF_LIKE = re.compile(
    r"\b(manager|head coach|assistant coach|coach|director of|sporting director|technical director|ceo|president|chairman)\b",
    re.I,
)

# -----------------------------
# Core processing
# -----------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tweets", help="Input CSV (rumor-filtered).", required=False)
    ap.add_argument("--in", dest="tweets", help="Alias for --tweets (legacy).", required=False)
    ap.add_argument("--players", required=True)
    ap.add_argument("--clubs", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--aliases", default=None)
    ap.add_argument("--keep-staff", action="store_true", help="Keep staff-like rows even if no player match.")
    args = ap.parse_args()

    if not args.tweets:
        ap.error("Provide --tweets (or --in) pointing to the rumor-filtered CSV.")

    df = pd.read_csv(args.tweets, low_memory=False)

    players = load_players(args.players)
    norm_to_canon, canon_to_norm = load_clubs_and_aliases(args.clubs, args.aliases)

    # Ensure normalized text exists
    if "tweet_text_norm" not in df.columns:
        text_col = None
        for c in ("tweet_text", "text", "full_text", "content"):
            if c in df.columns:
                text_col = c
                break
        if text_col is None:
            raise ValueError("Input CSV must have a tweet text column (tweet_text/text/full_text).")
        df["tweet_text_norm"] = df[text_col].astype(str).apply(normalize_ascii)

    # Ensure player fields exist
    if "normalized_player_name" not in df.columns:
        names = players["normalized_player_name"].tolist()
        pats = [(n, re.compile(rf"(^|\b){re.escape(n)}(\b|$)")) for n in names if n]
        def _infer_p(t):
            for n, pat in pats:
                if pat.search(t):
                    return n
            return ""
        df["normalized_player_name"] = df["tweet_text_norm"].apply(_infer_p)
    if "player_name_display" not in df.columns:
        mp = dict(zip(players["normalized_player_name"], players["player_name_display"]))
        df["player_name_display"] = df["normalized_player_name"].map(mp).fillna("")

    # Map player's current club for direction decisions
    player_current_map = dict(zip(players["normalized_player_name"], players["fbref_club_display"].astype(str)))
    df["player_current_club"] = df["normalized_player_name"].map(player_current_map).fillna("")

    # Staff filter
    if not args.keep_staff:
        mask_no_player = df["normalized_player_name"].fillna("") == ""
        mask_staffy = df["tweet_text_norm"].str.contains(STAFF_LIKE)
        drop_mask = mask_no_player & mask_staffy
        n_drop = int(drop_mask.sum())
        if n_drop:
            print(f"Staff filter: dropped {n_drop} rows (no-player & staff-like).")
            df = df.loc[~drop_mask].copy()

    # Ensure output columns exist
    init_cols = {
        "destination_club": "",
        "normalized_destination_club": "",
        "is_renewal_or_stay": False,
        "origin_conflict": False,
        "origin_conflict_hint": "",
        "move_type": "",
        "loan_to_club": "",
        "loan_from_club": "",
    }
    for c, v in init_cols.items():
        if c not in df.columns:
            df[c] = v

    # Row-wise direction logic (uses player's segment for precision)
    def apply_direction(row: pd.Series) -> pd.Series:
        raw_full = str(row.get("tweet_text", row.get("text", "")))
        seg_raw, seg_norm = player_segment(raw_full, row)
        origin = str(row.get("origin_club", ""))
        origin_locked = bool(row.get("origin_locked", False))
        cur = str(row.get("player_current_club", ""))
        dest = str(row.get("destination_club", ""))

        # Clubs present in this player's segment
        clubs_seg = clubs_in(seg_norm, norm_to_canon)
        if not clubs_seg:
            return row

        # Proximity + verb link chooser (highest precedence)
        disp_norm = normalize_ascii(row.get("player_name_display", ""))
        pnorm = normalize_ascii(row.get("normalized_player_name", ""))
        last = (disp_norm.split()[-1] if disp_norm else "")
        player_tokens = [t for t in {pnorm, disp_norm, last} if t]

        choice = nearest_dest_by_proximity(seg_norm, player_tokens, clubs_seg)
        if choice:
            n, canon = choice
            if has_negated_dest(seg_raw, canon):
                row["destination_club"] = canon
                row["normalized_destination_club"] = n
                # force to 0% so exporter bins it as "No Shot"
                try:
                    row["certainty_score"] = 0.0
                except Exception:
                    pass
                return row
            else:
                row["destination_club"] = canon
                row["normalized_destination_club"] = n
                return row

        # Single-club fallback logic
        if len(clubs_seg) == 1:
            n, canon = clubs_seg[0]
            if normalize_ascii(canon) in AMBIGUOUS_TOKENS:
                return row

            # Negation → set 0% destination (No Shot)
            if has_negated_dest(seg_raw, canon):
                row["destination_club"] = canon
                row["normalized_destination_club"] = n
                try:
                    row["certainty_score"] = 0.0
                except Exception:
                    pass
                return row

            dcue = has_dest_cue(seg_raw, canon)
            ocue = has_origin_cue(seg_raw, canon)
            l_to = has_loan_to(seg_raw, canon)
            l_ret = has_loan_return(seg_raw, canon)

            if RENEWAL_RE.search(seg_raw) and (not dest or dest.strip().lower() == canon.lower()):
                if not origin_locked and not origin:
                    row["origin_club"] = canon
                row["destination_club"] = canon
                row["normalized_destination_club"] = n
                row["is_renewal_or_stay"] = True
                return row

            if l_to:
                row["move_type"] = "loan"
                row["loan_to_club"] = canon
                row["destination_club"] = canon
                row["normalized_destination_club"] = n
                return row

            if l_ret:
                row["move_type"] = "loan_return"
                # destination is the explicit club in "returns to {club}"
                row["destination_club"] = canon
                row["normalized_destination_club"] = n
                if origin and canon.lower() != origin.lower():
                    row["origin_conflict"] = True
                    row["origin_conflict_hint"] = origin
                return row

            if ocue and cur and canon.lower() == cur.lower():
                if not origin_locked and not origin:
                    row["origin_club"] = canon
                row["destination_club"] = ""
                row["normalized_destination_club"] = ""
                return row

            if dcue and (not dest):
                row["destination_club"] = canon
                row["normalized_destination_club"] = n
                return row

            if cur and canon.lower() == cur.lower() and not dcue:
                if not origin_locked and not origin:
                    row["origin_club"] = canon
                row["destination_club"] = ""
                row["normalized_destination_club"] = ""
                return row

            return row

        # Multi-club branch: prefer loan cues, then strong dest cues; if none, record a negated 0% if present
        # loan to
        loan_dests = [(n, c) for (n, c) in clubs_seg if has_loan_to(seg_raw, c)]
        if len(loan_dests) == 1:
            n, c = loan_dests[0]
            if has_negated_dest(seg_raw, c):
                row["destination_club"] = c
                row["normalized_destination_club"] = n
                row["certainty_score"] = 0.0
            else:
                row["move_type"] = "loan"
                row["loan_to_club"] = c
                row["destination_club"] = c
                row["normalized_destination_club"] = n
            return row

        # loan return
        loan_returns = [(n, c) for (n, c) in clubs_seg if has_loan_return(seg_raw, c)]
        if loan_returns:
            n, c = loan_returns[0]  # explicit returns-to club wins
            if has_negated_dest(seg_raw, c):
                row["destination_club"] = c
                row["normalized_destination_club"] = n
                row["certainty_score"] = 0.0
            else:
                row["move_type"] = "loan_return"
                row["destination_club"] = c
                row["normalized_destination_club"] = n
            return row

        # strong dest cues
        strong = list({c: (n, c) for (n, c) in clubs_seg if has_dest_cue(seg_raw, c)}.values())
        if len(strong) == 1 and not dest:
            n, c = strong[0]
            if has_negated_dest(seg_raw, c):
                row["destination_club"] = c
                row["normalized_destination_club"] = n
                row["certainty_score"] = 0.0
            else:
                row["destination_club"] = c
                row["normalized_destination_club"] = n
            return row

        # If still nothing positive, record a negated club at 0% (so it shows as No Shot for the cluster)
        if not row.get("destination_club"):
            for n, c in clubs_seg:
                if has_negated_dest(seg_raw, c):
                    row["destination_club"] = c
                    row["normalized_destination_club"] = n
                    row["certainty_score"] = 0.0
                    break

        return row

    df = df.apply(apply_direction, axis=1)

    # Respect origin lock strictly
    def enforce_origin_lock(row: pd.Series) -> pd.Series:
        if bool(row.get("origin_locked", False)):
            scaffold_origin = str(row.get("origin_club", ""))
            row["origin_club"] = scaffold_origin
        return row

    df = df.apply(enforce_origin_lock, axis=1)

    # Append-only: ensure core columns exist
    add_cols = [
        "player_name_display", "normalized_player_name",
        "origin_club", "normalized_origin_club",
        "destination_club", "normalized_destination_club",
        "player_current_club", "is_renewal_or_stay",
        "origin_conflict", "origin_conflict_hint",
        "move_type", "loan_to_club", "loan_from_club",
    ]
    for c in add_cols:
        if c not in df.columns:
            df[c] = "" if c.endswith("_club") or c.endswith("_hint") else (False if c.startswith("is_") or c.endswith("_conflict") else "")

    out_path = args.out
    df.to_csv(out_path, index=False)
    print(f"Wrote entities CSV: {out_path} (rows={len(df)})")


if __name__ == "__main__":
    main()
