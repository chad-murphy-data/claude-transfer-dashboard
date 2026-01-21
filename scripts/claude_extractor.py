#!/usr/bin/env python3
"""
claude_extractor.py - Claude-based transfer rumor extraction
-------------------------------------------------------------
Uses Claude (Sonnet) to extract structured transfer data from tweets.
Anchors on a canonical player database for origin clubs.

Usage:
    # Test on a single tweet
    python claude_extractor.py --test "🚨 Harry Kane to Man City, here we go!"

    # Process a batch
    python claude_extractor.py \
        --tweets data/structured/structured_scaffold.csv \
        --players data/canon/canonical_players_fbref_2024_25.csv \
        --clubs data/canon/club_canon_fbref.csv \
        --out data/structured/structured_claude.csv

Requires ANTHROPIC_API_KEY environment variable.
"""

import argparse
import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path
from typing import Optional, Dict, List, Any

import pandas as pd

# Load .env file if it exists
def load_dotenv():
    """Load environment variables from .env file."""
    env_paths = [
        Path(__file__).parent.parent / ".env",  # Project root
        Path(__file__).parent / ".env",  # Scripts dir
        Path.cwd() / ".env",  # Current dir
    ]
    for env_path in env_paths:
        if env_path.exists():
            with open(env_path) as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        key, value = line.split("=", 1)
                        # Use direct assignment to override any existing empty values
                        os.environ[key.strip()] = value.strip()
            print(f"Loaded environment from: {env_path}")
            return True
    return False

load_dotenv()

try:
    import anthropic
except ImportError:
    print("Please install the anthropic package: pip install anthropic")
    sys.exit(1)


# -----------------------------
# Normalization
# -----------------------------
def normalize_ascii(s: str) -> str:
    if s is None or (isinstance(s, float) and pd.isna(s)):
        return ""
    s = unicodedata.normalize("NFKD", str(s))
    s = s.encode("ASCII", "ignore").decode("ASCII")
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


# -----------------------------
# Player/Club DB Loading
# -----------------------------
def load_player_db(players_csv: str) -> pd.DataFrame:
    """Load canonical player database."""
    df = pd.read_csv(players_csv, low_memory=False)
    df["normalized_player_name"] = df["normalized_player_name"].astype(str).apply(normalize_ascii)
    return df


def load_club_aliases(clubs_csv: str, aliases_csv: Optional[str] = None) -> Dict[str, str]:
    """Build alias -> canonical name mapping."""
    clubs = pd.read_csv(clubs_csv, low_memory=False)

    # Canonical mappings
    mapping = {}
    for _, row in clubs.iterrows():
        canon = str(row.get("canonical_club_name", ""))
        norm = normalize_ascii(row.get("normalized_club_name", ""))
        if norm and canon:
            mapping[norm] = canon

    # Aliases
    if aliases_csv and os.path.exists(aliases_csv):
        alias_df = pd.read_csv(aliases_csv, low_memory=False)
        for _, row in alias_df.iterrows():
            canon = str(row.get("canonical_club_name", ""))
            alias = normalize_ascii(row.get("alias", row.get("alias_norm", "")))
            if alias and canon:
                mapping[alias] = canon

    return mapping


# Common player nicknames/abbreviations -> normalized full name
PLAYER_NICKNAMES = {
    "kdb": "kevin de bruyne",
    "cr7": "cristiano ronaldo",
    "mbappe": "kylian mbappe",
    "vvd": "virgil van dijk",
    "taa": "trent alexander-arnold",
    "trent": "trent alexander-arnold",
    "haaland": "erling haaland",
    "salah": "mohamed salah",
    "mo salah": "mohamed salah",
    "lewa": "robert lewandowski",
    "lewy": "robert lewandowski",
    "bruno": "bruno fernandes",
    "pedri": "pedro gonzalez lopez",  # Pedri's full name
    "gavi": "pablo paez gavi",
    "saka": "bukayo saka",
    "foden": "phil foden",
    "rashford": "marcus rashford",
    "mount": "mason mount",
    "rice": "declan rice",
    "grealish": "jack grealish",
    "kane": "harry kane",
    "bellingham": "jude bellingham",
    "modric": "luka modric",
    "kroos": "toni kroos",
    "vini": "vinicius junior",
    "vini jr": "vinicius junior",
    "rodrygo": "rodrygo goes",
}


def find_players_in_text(text: str, player_db: pd.DataFrame) -> pd.DataFrame:
    """Find players mentioned in the tweet text."""
    text_norm = normalize_ascii(text)

    matches = []
    matched_names = set()

    # First check for nickname matches
    for nickname, full_name in PLAYER_NICKNAMES.items():
        if nickname in text_norm and full_name not in matched_names:
            player_match = player_db[player_db["normalized_player_name"].str.contains(full_name, case=False, na=False)]
            for _, row in player_match.iterrows():
                matches.append(row)
                matched_names.add(full_name)

    # Then check regular name matches
    for _, row in player_db.iterrows():
        name_display = str(row.get("player_name_display", ""))
        name_norm = str(row.get("normalized_player_name", ""))

        if name_norm in matched_names:
            continue

        # Check if player name appears in text
        if name_norm and len(name_norm) > 3 and name_norm in text_norm:
            matches.append(row)
            matched_names.add(name_norm)
        # Also check last name for partial matches
        elif name_display:
            parts = name_display.split()
            if len(parts) >= 2:
                last_name = normalize_ascii(parts[-1])
                if len(last_name) > 4 and last_name in text_norm:
                    matches.append(row)
                    matched_names.add(name_norm)

    return pd.DataFrame(matches) if matches else pd.DataFrame()


def get_player_context(player_db: pd.DataFrame, limit: int = 100, tweet_text: str = None) -> str:
    """Build a condensed player context string for the prompt.

    If tweet_text is provided, prioritizes players mentioned in the tweet.
    """
    lines = []
    seen_names = set()

    # First, add any players found in the tweet text
    if tweet_text:
        found_players = find_players_in_text(tweet_text, player_db)
        for _, row in found_players.iterrows():
            name = row.get("player_name_display", "")
            club = row.get("fbref_club_display", "")
            if name and club and name not in seen_names:
                lines.append(f"- {name} ({club}) [MENTIONED IN TWEET]")
                seen_names.add(name)

    # Then add top players from major clubs
    top_clubs = [
        "Liverpool", "Arsenal", "Manchester City", "Manchester United", "Chelsea",
        "Tottenham Hotspur", "Newcastle United", "Aston Villa", "Brighton",
        "Barcelona", "Real Madrid", "Bayern Munich", "Paris Saint-Germain",
        "Juventus", "AC Milan", "Inter", "Internazionale", "Borussia Dortmund",
        "Atletico Madrid", "Nottingham Forest", "Lille", "Bournemouth"
    ]

    df = player_db.copy()
    df["is_top_club"] = df["fbref_club_display"].isin(top_clubs)
    df = df.sort_values("is_top_club", ascending=False)

    for _, row in df.iterrows():
        if len(lines) >= limit:
            break
        name = row.get("player_name_display", "")
        club = row.get("fbref_club_display", "")
        if name and club and name not in seen_names:
            lines.append(f"- {name} ({club})")
            seen_names.add(name)

    return "\n".join(lines)


# -----------------------------
# Likelihood Phrase Mapping
# -----------------------------
LIKELIHOOD_PHRASES = {
    # 95-100%: Confirmed
    "here we go": 95,
    "done deal": 98,
    "medical completed": 99,
    "confirmed": 95,
    "official": 100,
    "announcement": 95,
    "signed": 95,
    "completed": 98,
    "sealed": 95,

    # 85-94%: Agreement reached
    "agreement reached": 90,
    "deal agreed": 90,
    "total agreement": 92,
    "verbal agreement": 85,
    "all done": 90,
    "set to sign": 88,
    "will sign": 88,
    "medical booked": 90,
    "terms agreed": 88,

    # 70-84%: Advanced
    "advanced talks": 75,
    "final stages": 80,
    "close to completion": 78,
    "negotiations advanced": 75,
    "pushing to complete": 75,
    "optimistic": 70,
    "confident": 72,

    # 50-69%: Negotiations ongoing
    "negotiations ongoing": 55,
    "in talks": 55,
    "discussing terms": 55,
    "in discussions": 55,
    "working on": 50,
    "talks continue": 55,
    "bid submitted": 60,
    "bid accepted": 75,
    "bid rejected": 30,  # Still linked but setback

    # 30-49%: Interest
    "interested": 35,
    "considering": 35,
    "monitoring": 30,
    "watching": 30,
    "on the list": 35,
    "one of the options": 35,
    "among candidates": 35,
    "contacted": 40,
    "enquiry": 35,

    # 10-29%: Speculative
    "could be an option": 20,
    "one to watch": 15,
    "potential": 20,
    "possible": 20,
    "may consider": 15,
    "might be interested": 20,

    # 0%: Denied/Ruled out
    "not true": 0,
    "no chance": 0,
    "ruled out": 0,
    "will not": 5,
    "won't happen": 0,
    "denied": 5,
    "no agreement": 20,
    "talks collapsed": 5,
    "deal off": 0,
}


def detect_likelihood_phrase(text: str) -> tuple[Optional[str], Optional[int]]:
    """Detect Romano's likelihood phrases in text."""
    text_lower = text.lower()

    # Sort by phrase length (longer first) to match specific phrases before general ones
    sorted_phrases = sorted(LIKELIHOOD_PHRASES.items(), key=lambda x: -len(x[0]))

    for phrase, score in sorted_phrases:
        if phrase in text_lower:
            return phrase, score

    return None, None


# -----------------------------
# Claude Extraction
# -----------------------------
EXTRACTION_PROMPT = """You are analyzing a tweet from Fabrizio Romano, a highly reliable football transfer journalist.

TWEET:
{tweet_text}

PLAYER DATABASE (these are current player-club assignments as of this season):
{player_context}

CLUB ALIASES (common nicknames):
- "United" usually = Manchester United (unless context suggests Newcastle United or another "United")
- "City" usually = Manchester City
- "Spurs" = Tottenham Hotspur
- "Barca" = Barcelona
- "Real" = Real Madrid
- "Bayern" = Bayern Munich
- "PSG" = Paris Saint-Germain
- "Juve" = Juventus
- "Inter" = Inter Milan
- "Milan" = AC Milan

TASKS:
1. Determine if this tweet is about a transfer, loan, or contract situation
2. If yes, extract the relevant information

CRITICAL RULES:
- For ORIGIN club: Use ONLY what's in the player database. If the player is listed as playing for Club X, that is their origin club. Do not guess.
- If a player is NOT in the database, set origin_club to null and confidence to "low"
- For DESTINATION club: Parse from the tweet context (where they're moving TO)
- For RENEWALS/EXTENSIONS: origin_club and destination_club are the SAME club
- If the tweet is about a match result, goal scored, injury, or general news (not a transfer), set is_transfer_related to false

TRANSFER TYPE DEFINITIONS:
- "transfer": Permanent move to a new club
- "loan": Temporary move (look for "loan", "temporary", "option to buy")
- "loan_return": Player returning from loan to parent club
- "renewal": Contract extension at current club
- "departure": Player confirmed leaving but destination unknown
- "interest": Club interest without concrete movement
- "other": Doesn't fit above categories

LIKELIHOOD SCORING (based on Romano's distinctive phrases):
- 95-100%: "Here we go!", "Done deal", "Medical completed", "Confirmed", "Official"
- 85-94%: "Agreement reached", "Deal agreed", "Set to sign", "Medical booked"
- 70-84%: "Advanced talks", "Final stages", "Close to completion"
- 50-69%: "In talks", "Negotiations ongoing", "Bid submitted"
- 30-49%: "Interested", "Monitoring", "Considering"
- 10-29%: "Could be an option", "One to watch"
- 0-9%: "Not true", "Ruled out", "No chance"

If no clear likelihood phrase, estimate based on the overall tone and specificity.

Return ONLY valid JSON with this exact structure:
{{
  "is_transfer_related": true/false,
  "player_name": "Full Name" or null,
  "origin_club": "Club Name" or null,
  "destination_club": "Club Name" or null,
  "likelihood_score": 0-100,
  "likelihood_phrase": "exact phrase from tweet" or null,
  "transfer_type": "transfer" | "loan" | "loan_return" | "renewal" | "departure" | "interest" | "other",
  "extraction_confidence": "high" | "medium" | "low",
  "reasoning": "Brief 1-2 sentence explanation"
}}"""


def extract_with_claude(
    tweet_text: str,
    player_context: str,
    client: anthropic.Anthropic,
    model: str = "claude-sonnet-4-20250514"
) -> Dict[str, Any]:
    """Extract transfer data from a single tweet using Claude."""

    prompt = EXTRACTION_PROMPT.format(
        tweet_text=tweet_text,
        player_context=player_context
    )

    try:
        response = client.messages.create(
            model=model,
            max_tokens=1024,
            messages=[
                {"role": "user", "content": prompt}
            ]
        )

        # Extract JSON from response
        content = response.content[0].text.strip()

        # Handle potential markdown code blocks
        if content.startswith("```"):
            content = re.sub(r"^```(?:json)?\n?", "", content)
            content = re.sub(r"\n?```$", "", content)

        result = json.loads(content)
        return result

    except json.JSONDecodeError as e:
        return {
            "is_transfer_related": False,
            "error": f"JSON parse error: {e}",
            "raw_response": content if 'content' in dir() else None,
            "extraction_confidence": "low"
        }
    except Exception as e:
        return {
            "is_transfer_related": False,
            "error": str(e),
            "extraction_confidence": "low"
        }


def process_batch(
    tweets_df: pd.DataFrame,
    player_db: pd.DataFrame,
    client: anthropic.Anthropic,
    model: str = "claude-sonnet-4-20250514",
    delay: float = 0.2,
    checkpoint_every: int = 50,
    checkpoint_path: Optional[str] = None
) -> pd.DataFrame:
    """Process a batch of tweets with checkpointing."""

    # Initialize result columns
    result_cols = [
        "claude_is_transfer", "claude_player", "claude_origin", "claude_destination",
        "claude_likelihood", "claude_likelihood_phrase", "claude_transfer_type",
        "claude_confidence", "claude_reasoning", "claude_error"
    ]
    for col in result_cols:
        if col not in tweets_df.columns:
            tweets_df[col] = None

    # Find text column
    text_col = None
    for c in ("tweet_text", "text", "full_text", "Tweet_Content"):
        if c in tweets_df.columns:
            text_col = c
            break

    if text_col is None:
        raise ValueError("No tweet text column found")

    total = len(tweets_df)
    processed = 0

    for idx, row in tweets_df.iterrows():
        # Skip if already processed
        if pd.notna(tweets_df.at[idx, "claude_is_transfer"]):
            processed += 1
            continue

        tweet_text = str(row[text_col])

        # Skip very short tweets or obvious non-transfers
        if len(tweet_text) < 20:
            tweets_df.at[idx, "claude_is_transfer"] = False
            tweets_df.at[idx, "claude_confidence"] = "high"
            tweets_df.at[idx, "claude_reasoning"] = "Tweet too short"
            processed += 1
            continue

        # Build tweet-specific player context (includes players mentioned in this tweet)
        player_context = get_player_context(player_db, limit=150, tweet_text=tweet_text)

        # Extract with Claude
        result = extract_with_claude(tweet_text, player_context, client, model)

        # Map results
        tweets_df.at[idx, "claude_is_transfer"] = result.get("is_transfer_related", False)
        tweets_df.at[idx, "claude_player"] = result.get("player_name")
        tweets_df.at[idx, "claude_origin"] = result.get("origin_club")
        tweets_df.at[idx, "claude_destination"] = result.get("destination_club")
        tweets_df.at[idx, "claude_likelihood"] = result.get("likelihood_score")
        tweets_df.at[idx, "claude_likelihood_phrase"] = result.get("likelihood_phrase")
        tweets_df.at[idx, "claude_transfer_type"] = result.get("transfer_type")
        tweets_df.at[idx, "claude_confidence"] = result.get("extraction_confidence")
        tweets_df.at[idx, "claude_reasoning"] = result.get("reasoning")
        tweets_df.at[idx, "claude_error"] = result.get("error")

        processed += 1

        # Progress
        if processed % 10 == 0:
            print(f"Processed {processed}/{total} tweets...")

        # Checkpoint
        if checkpoint_path and processed % checkpoint_every == 0:
            tweets_df.to_csv(checkpoint_path, index=False)
            print(f"Checkpoint saved at {processed} tweets")

        # Rate limiting
        time.sleep(delay)

    return tweets_df


# -----------------------------
# Main
# -----------------------------
def main():
    parser = argparse.ArgumentParser(description="Claude-based transfer extraction")
    parser.add_argument("--test", help="Test with a single tweet")
    parser.add_argument("--tweets", help="Input CSV with tweets")
    parser.add_argument("--players", help="Player database CSV")
    parser.add_argument("--clubs", help="Club database CSV")
    parser.add_argument("--aliases", help="Club aliases CSV")
    parser.add_argument("--out", help="Output CSV path")
    parser.add_argument("--model", default="claude-sonnet-4-20250514", help="Claude model to use")
    parser.add_argument("--delay", type=float, default=0.2, help="Delay between API calls")
    parser.add_argument("--limit", type=int, help="Limit number of tweets to process")

    args = parser.parse_args()

    # Check API key
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        print("Error: ANTHROPIC_API_KEY environment variable not set")
        sys.exit(1)

    client = anthropic.Anthropic(api_key=api_key)

    # Test mode
    if args.test:
        print(f"\nTesting extraction on: {args.test}\n")

        # Load player DB if available
        player_context = ""
        if args.players and os.path.exists(args.players):
            player_db = load_player_db(args.players)
            player_context = get_player_context(player_db)
        else:
            # Use a minimal context
            player_context = """- Harry Kane (Bayern Munich)
- Mohamed Salah (Liverpool)
- Jadon Sancho (Chelsea)
- Anthony Elanga (Nottingham Forest)
- Jonathan David (Lille)
- Nico Williams (Athletic Bilbao)
- Pedri (Barcelona)
- Bruno Fernandes (Manchester United)"""

        result = extract_with_claude(args.test, player_context, client, args.model)
        print(json.dumps(result, indent=2))
        return

    # Batch mode
    if not all([args.tweets, args.players, args.out]):
        parser.error("Batch mode requires --tweets, --players, and --out")

    print(f"Loading data...")
    tweets_df = pd.read_csv(args.tweets, low_memory=False)
    player_db = load_player_db(args.players)

    if args.limit:
        tweets_df = tweets_df.head(args.limit)

    print(f"Processing {len(tweets_df)} tweets with Claude {args.model}...")

    checkpoint_path = args.out.replace(".csv", "_checkpoint.csv")

    result_df = process_batch(
        tweets_df,
        player_db,
        client,
        model=args.model,
        delay=args.delay,
        checkpoint_path=checkpoint_path
    )

    result_df.to_csv(args.out, index=False)
    print(f"\nWrote results to: {args.out}")

    # Summary stats
    transfer_related = result_df["claude_is_transfer"].sum()
    high_conf = (result_df["claude_confidence"] == "high").sum()
    print(f"\nSummary:")
    print(f"  Transfer-related tweets: {transfer_related}")
    print(f"  High confidence extractions: {high_conf}")


if __name__ == "__main__":
    main()
