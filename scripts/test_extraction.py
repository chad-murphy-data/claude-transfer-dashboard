#!/usr/bin/env python3
"""
test_extraction.py - Test Claude extraction on sample tweets
------------------------------------------------------------
Run with: python scripts/test_extraction.py

Requires ANTHROPIC_API_KEY in .env file or environment variable.
"""

import os
import sys
import json
from pathlib import Path

# Fix Windows console encoding for emojis
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

# Add scripts dir to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Load .env before importing claude_extractor (which also loads it)
def load_dotenv():
    env_paths = [
        Path(__file__).parent.parent / ".env",
        Path(__file__).parent / ".env",
        Path.cwd() / ".env",
    ]
    for env_path in env_paths:
        if env_path.exists():
            with open(env_path) as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        key, value = line.split("=", 1)
                        # Use direct assignment, not setdefault
                        os.environ[key.strip()] = value.strip()
            return True
    return False

load_dotenv()

from claude_extractor import extract_with_claude, load_player_db, get_player_context

import anthropic


# Test cases with expected results
TEST_TWEETS = [
    # Case 1: Clear "Here we go" confirmation
    {
        "tweet": "🚨⚪️⚫️ EXCLUSIVE: Newcastle have sent £55m bid to Nottingham Forest for Anthony Elanga today.\n\nNegotiations underway with #NUFC now pushing to get it done.",
        "expected": {
            "player": "Anthony Elanga",
            "origin": "Nottingham Forest",
            "destination": "Newcastle United",  # Or "Newcastle"
            "type": "transfer",
            "likelihood": "50-70",  # Negotiations underway
        }
    },
    # Case 2: Medical booked (near-certain)
    {
        "tweet": "🚨⚪️⚫️ Understand Juventus have now booked medical for Jonathan David on Friday!\n\nHere we go, revealed and confirmed since this morning. ✅🇨🇦",
        "expected": {
            "player": "Jonathan David",
            "origin": "Lille",
            "destination": "Juventus",
            "type": "transfer",
            "likelihood": "90+",
        }
    },
    # Case 3: Contract renewal
    {
        "tweet": "🚨⚪️⚫️ Federico Gatti, set to sign new deal at Juventus until June 2030 as planned months ago.",
        "expected": {
            "player": "Federico Gatti",
            "origin": "Juventus",
            "destination": "Juventus",
            "type": "renewal",
            "likelihood": "85+",
        }
    },
    # Case 4: Loan
    {
        "tweet": "🟢⚪️🇧🇷 Antony scores a beautiful free kick making it 8 goals since joining Real Betis in January from Man United.\n\n12 G/A since signing for the Spanish club.",
        "expected": {
            "player": "Antony",
            "origin": "Manchester United",
            "destination": "Real Betis",
            "type": "loan",  # Contextual - "since joining... from" suggests loan
            "likelihood": "N/A",  # Not a rumor, it's describing current state
        }
    },
    # Case 5: Not a transfer (match result)
    {
        "tweet": "🔵⚡️ Jadon Sancho scores for Chelsea and it's his first European goal of the season.\n\n4th goal in all competitions.",
        "expected": {
            "is_transfer_related": False,
        }
    },
    # Case 6: Manager announcement (not player transfer)
    {
        "tweet": "🚨🤍 Xabi Alonso to Real Madrid, here we go! Story confirmed and deal sealed for Xabi as new manager until 2028.\n\nAncelotti farewell soon, then Xabi era.",
        "expected": {
            "is_transfer_related": False,  # Manager, not player
            # Or could be True with transfer_type="other" - either is acceptable
        }
    },
    # Case 7: Interest stage (speculative)
    {
        "tweet": "🚨⚪️ Real Madrid had a direct contact with Dean Huijsen's camp and player's priority is confirmed.",
        "expected": {
            "player": "Dean Huijsen",
            "origin": "Bournemouth",  # His current club
            "destination": "Real Madrid",
            "type": "interest",
            "likelihood": "30-50",
        }
    },
    # Case 8: Player leaving (departure without destination)
    {
        "tweet": "🚨👋🏻 Inter plan to part ways with both Joaquin Correa and Marko Arnautović in the summer remains confirmed.",
        "expected": {
            "player": "Joaquin Correa",  # or both
            "origin": "Inter",  # or Inter Milan
            "destination": None,  # Unknown
            "type": "departure",
            "likelihood": "70+",  # "remains confirmed"
        }
    },
]


def run_tests():
    """Run extraction tests and compare to expected results."""

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        print("ERROR: ANTHROPIC_API_KEY environment variable not set")
        print("\nTo set it, run:")
        print("  export ANTHROPIC_API_KEY=your_key_here")
        sys.exit(1)

    client = anthropic.Anthropic(api_key=api_key)

    # Load player database
    players_path = os.path.join(
        os.path.dirname(__file__),
        "..", "data", "canon", "canonical_players_fbref_2024_25.csv"
    )

    if os.path.exists(players_path):
        player_db = load_player_db(players_path)
        print(f"Loaded {len(player_db)} players from database")
    else:
        player_db = None
        print("Player database not found - using fallback context")

    print("\n" + "="*80)
    print("TESTING CLAUDE EXTRACTION")
    print("="*80 + "\n")

    results = []

    for i, test in enumerate(TEST_TWEETS, 1):
        print(f"\n--- Test {i} ---")
        print(f"Tweet: {test['tweet'][:100]}...")
        print(f"Expected: {test['expected']}")

        # Build player context specific to this tweet
        if player_db is not None:
            player_context = get_player_context(player_db, limit=150, tweet_text=test["tweet"])
        else:
            player_context = """- Anthony Elanga (Nottingham Forest)
- Jonathan David (Lille)
- Federico Gatti (Juventus)
- Antony (Manchester United)
- Jadon Sancho (Chelsea)
- Dean Huijsen (Bournemouth)
- Joaquin Correa (Inter)
- Marko Arnautovic (Inter)
- Bruno Fernandes (Manchester United)
- Harry Kane (Bayern Munich)"""

        result = extract_with_claude(test["tweet"], player_context, client)

        print(f"\nClaude extracted:")
        print(json.dumps(result, indent=2))

        # Basic validation
        passed = True
        notes = []

        expected = test["expected"]

        if "is_transfer_related" in expected:
            if result.get("is_transfer_related") != expected["is_transfer_related"]:
                passed = False
                notes.append(f"is_transfer_related mismatch: got {result.get('is_transfer_related')}")

        if "player" in expected and expected["player"]:
            if not result.get("player_name"):
                passed = False
                notes.append("Missing player name")
            elif expected["player"].lower() not in result.get("player_name", "").lower():
                notes.append(f"Player name: expected '{expected['player']}', got '{result.get('player_name')}'")

        if "destination" in expected and expected.get("destination"):
            dest = result.get("destination_club", "")
            exp_dest = expected["destination"]
            if dest and exp_dest.lower() not in dest.lower() and dest.lower() not in exp_dest.lower():
                notes.append(f"Destination: expected '{exp_dest}', got '{dest}'")

        if passed and not notes:
            print("\n✅ PASSED")
        elif not passed:
            print(f"\n❌ FAILED: {notes}")
        else:
            print(f"\n⚠️ PARTIAL: {notes}")

        results.append({
            "test": i,
            "passed": passed,
            "notes": notes,
            "result": result
        })

    # Summary
    print("\n" + "="*80)
    print("SUMMARY")
    print("="*80)

    passed = sum(1 for r in results if r["passed"] and not r["notes"])
    partial = sum(1 for r in results if r["passed"] and r["notes"])
    failed = sum(1 for r in results if not r["passed"])

    print(f"\nPassed:  {passed}/{len(results)}")
    print(f"Partial: {partial}/{len(results)}")
    print(f"Failed:  {failed}/{len(results)}")

    return results


if __name__ == "__main__":
    run_tests()
