#!/usr/bin/env python3
# pass8_feature_stamp.py — SOFT-DESTINATION version (verbose)
# Chooses 1 featured tweet per cluster. Destination match helps but never hard-filters.
import argparse, json, math, sys, datetime
from pathlib import Path

UTC = datetime.timezone.utc
TWITTER_EPOCH_MS = 1288834974657

MITCHARD_WEIGHTS = {
    "@FabrizioRomano": 1.00, "@David_Ornstein": 0.99, "@DiMarzio": 0.97,
    "@Plettigoal": 0.95, "@romeoagresti": 0.93, "@Santi_J_FM": 0.85,
    "@JulienLaurens": 0.85, "@relevo": 0.84, "@MelissaReddy_": 0.84,
    "@JacobSteinberg": 0.83, "@SamiMokbel81_DM": 0.82, "@TheAthleticFC": 0.82,
    "@kerry_hau": 0.80, "@Jack_Gaughan": 0.80, "@M_S_Alshaikh": 0.80, "@A_Bin_Ahmad": 0.80,
}
DEFAULT_CRED = 0.60
BIN_SCORE = {"Confirmed":1.00,"Imminent":0.96,"Advanced":0.90,"Linked":0.70,"Speculative":0.50,"Ghosted":0.10,"No Shot":0.05}

def to_lower(s): return (str(s).strip().lower()) if s is not None else ""
def get_handle(t):
    h = t.get("source_handle") or t.get("author") or t.get("screen_name") or t.get("user_handle") or ""
    h = (h or "").replace("https://twitter.com/","").replace("http://twitter.com/","").replace("www.twitter.com/","")
    return h if h.startswith("@") else (("@" + h) if h else "")
def is_denial(t):
    if t.get("is_denial") is not None: return bool(t["is_denial"])
    txt = to_lower(t.get("tweet_text") or "")
    for p in ["deal off","not joining","no longer in talks","no agreement","not happening","denies","denied","rejects","ruled out","won't join","will not join","fake","false"]:
        if p in txt: return True
    return False
def is_single_player(t):
    if t.get("player_count") is not None:
        try: return int(t["player_count"]) == 1
        except: pass
    if "multi_player" in t: return not bool(t["multi_player"])
    if "single_player" in t: return bool(t["single_player"])
    return True
def same_player(t,c):
    cp = to_lower(c.get("normalized_player_name") or c.get("player_name_display") or c.get("player"))
    if not cp: return True
    tp = to_lower(t.get("normalized_player_name") or t.get("player_name") or t.get("player"))
    return (tp == cp) if tp else True

def parse_iso_utc(s):
    try:
        s = str(s).strip()
        if not s: return None
        if s.endswith("Z"): s = s[:-1] + "+00:00"
        dt = datetime.datetime.fromisoformat(s)
        if dt.tzinfo is None: dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except: return None

def snowflake_to_dt_utc(tweet_id):
    try:
        n = int(str(tweet_id))
        ts_ms = TWITTER_EPOCH_MS + (n >> 22)
        return datetime.datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC)
    except: return None

def tweet_date_utc(t):
    d = t.get("created_at") or t.get("date") or t.get("timestamp")
    dt = parse_iso_utc(d) if d else None
    return dt or (snowflake_to_dt_utc(t.get("tweet_id")) if t.get("tweet_id") else None)

def safe_num(x):
    try: return float(x)
    except: return 0.0

def engagement(t):
    likes = safe_num(t.get("likes") or t.get("favorite_count"))
    rts   = safe_num(t.get("retweets") or t.get("retweet_count"))
    quotes= safe_num(t.get("quotes") or t.get("quote_count"))
    replies = safe_num(t.get("replies") or t.get("reply_count"))
    bookmarks = safe_num(t.get("bookmarks") or t.get("bookmark_count"))
    views = safe_num(t.get("views") or t.get("view_count") or t.get("impressions") or t.get("impression_count"))
    return math.log10(1 + likes + 2*rts + 3*quotes + replies + 0.2*bookmarks + 0.01*views)

def score_tweet(t, cluster, now_utc, allow_denial):
    # SOFT destination: +2 bonus if tweet's dest matches cluster dest, but never a filter.
    handle = get_handle(t)
    cred = MITCHARD_WEIGHTS.get(handle, DEFAULT_CRED)
    bin_score = BIN_SCORE.get(cluster.get("status_bin"), 0.70)
    # destination bonus
    cd = to_lower(cluster.get("normalized_destination_club") or cluster.get("destination_club"))
    td = to_lower(t.get("normalized_destination_club") or t.get("destination_club") or t.get("dest_club"))
    dest_bonus = 1.0 if (cd and td and td == cd) else 0.0

    single = 1.0 if is_single_player(t) else 0.0
    eng = engagement(t)
    d = tweet_date_utc(t)
    recency = math.exp(-(((now_utc - d).total_seconds()/86400.0) if d else 0.0) / 21.0)
    denial_pen = 1.0 if (allow_denial or not is_denial(t)) else 0.25

    return (5*cred + 4*bin_score + 2*dest_bonus + 1.5*single + 0.5*eng) * recency * denial_pen

def pick_featured(cluster):
    tweets = [t for t in (cluster.get("tweets") or []) if t and t.get("tweet_id")]
    if not tweets: return None
    status = cluster.get("status_bin") or "Linked"
    allow_denial = (status == "No Shot")
    now = datetime.datetime.now(UTC)

    # Pool = same player, filter out denials unless No Shot
    pool = [t for t in tweets if same_player(t, cluster) and (allow_denial or not is_denial(t))]
    if not pool: pool = tweets[:]  # absolute fallback

    pool.sort(key=lambda x: (
        -score_tweet(x, cluster, now, allow_denial),
        -(tweet_date_utc(x).timestamp() if tweet_date_utc(x) else 0.0),
        -engagement(x),
        str(x.get("tweet_id"))
    ))
    return pool[0]

def main():
    ap = argparse.ArgumentParser(description="Stamp featured tweet fields into final_rumors_clean.json (soft-destination scoring)")
    ap.add_argument("--in",  dest="in_path",  required=True, help="Input JSON path")
    ap.add_argument("--out", dest="out_path", required=True, help="Output JSON path")
    ap.add_argument("--indent", action="store_true", help="Pretty-print JSON")
    args = ap.parse_args()

    in_path  = Path(args.in_path).resolve()
    out_path = Path(args.out_path).resolve()
    print(f"📥 Input : {in_path}")
    print(f"📤 Output: {out_path}")

    if not in_path.exists():
        sys.exit(f"❌ Input not found: {in_path}")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    data = json.loads(in_path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        sys.exit("❌ Expected a top-level JSON array of clusters.")

    changed = 0
    for c in data:
        t = pick_featured(c)
        if not t: 
            continue
        if str(c.get("featured_tweet_id")) != str(t.get("tweet_id")):
            c["featured_tweet_id"]      = str(t.get("tweet_id"))
            c["featured_text"]          = t.get("tweet_text") or ""
            c["featured_url"]           = t.get("tweet_url") or f"https://twitter.com/i/web/status/{t.get('tweet_id')}"
            c["featured_source_handle"] = get_handle(t)
            changed += 1

    print(f"✅ Stamped featured tweets for {changed} clusters.")
    payload = json.dumps(data, ensure_ascii=False, indent=2 if args.indent else None, separators=None if args.indent else (',', ':'))
    out_path.write_text(payload, encoding="utf-8")
    print(f"🎯 Done. Wrote {out_path.name} ({out_path.stat().st_size:,} bytes)")

if __name__ == "__main__":
    main()
