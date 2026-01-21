#!/usr/bin/env python3
"""
merge_claude_results.py - Merge Claude extraction into the pipeline
--------------------------------------------------------------------
Takes Claude's extraction output and merges it with the scaffold data,
overwriting the old rule-based extractions with Claude's results.

Usage:
    python merge_claude_results.py \
        --claude data/structured/structured_claude.csv \
        --scaffold data/structured/structured_scaffold.csv \
        --out data/structured/structured_merged.csv
"""

import argparse
import pandas as pd
import numpy as np


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--claude", required=True, help="Claude extraction results CSV")
    parser.add_argument("--scaffold", required=True, help="Original scaffold CSV")
    parser.add_argument("--out", required=True, help="Output merged CSV")
    args = parser.parse_args()

    print(f"Loading Claude results from: {args.claude}")
    claude_df = pd.read_csv(args.claude, low_memory=False)

    print(f"Loading scaffold from: {args.scaffold}")
    scaffold_df = pd.read_csv(args.scaffold, low_memory=False)

    # Find the ID column
    id_col = None
    for col in ["tweet_id", "Tweet_ID", "id"]:
        if col in claude_df.columns and col in scaffold_df.columns:
            id_col = col
            break

    if id_col is None:
        raise ValueError("No common ID column found between files")

    print(f"Using ID column: {id_col}")

    # Claude columns to use
    claude_cols = [
        "claude_is_transfer", "claude_player", "claude_origin", "claude_destination",
        "claude_likelihood", "claude_likelihood_phrase", "claude_transfer_type",
        "claude_confidence", "claude_reasoning"
    ]

    # Filter to columns that exist
    claude_cols = [c for c in claude_cols if c in claude_df.columns]

    # Merge Claude results into scaffold
    merged = scaffold_df.merge(
        claude_df[[id_col] + claude_cols],
        on=id_col,
        how="left",
        suffixes=("", "_claude")
    )

    # Map Claude results to pipeline columns
    # Only update rows where Claude processed the tweet
    mask = merged["claude_is_transfer"].notna()

    # Filter to transfer-related tweets
    transfer_mask = mask & (merged["claude_is_transfer"] == True)

    print(f"Tweets with Claude results: {mask.sum()}")
    print(f"Transfer-related tweets: {transfer_mask.sum()}")

    # Update player name (prefer Claude's canonical name)
    if "player_name_display" in merged.columns:
        merged.loc[transfer_mask & merged["claude_player"].notna(), "player_name_display"] = \
            merged.loc[transfer_mask & merged["claude_player"].notna(), "claude_player"]

    # Update origin club (only if Claude found it and has high confidence)
    if "origin_club" in merged.columns:
        high_conf_mask = transfer_mask & (merged["claude_confidence"] == "high") & merged["claude_origin"].notna()
        merged.loc[high_conf_mask, "origin_club"] = merged.loc[high_conf_mask, "claude_origin"]

    # Update destination club
    if "destination_club" in merged.columns:
        merged.loc[transfer_mask & merged["claude_destination"].notna(), "destination_club"] = \
            merged.loc[transfer_mask & merged["claude_destination"].notna(), "claude_destination"]

    # Update certainty score from Claude likelihood
    if "certainty_score" in merged.columns and "claude_likelihood" in merged.columns:
        merged.loc[transfer_mask & merged["claude_likelihood"].notna(), "certainty_score"] = \
            merged.loc[transfer_mask & merged["claude_likelihood"].notna(), "claude_likelihood"] / 100.0

    # Update move type
    if "move_type" in merged.columns and "claude_transfer_type" in merged.columns:
        merged.loc[transfer_mask & merged["claude_transfer_type"].notna(), "move_type"] = \
            merged.loc[transfer_mask & merged["claude_transfer_type"].notna(), "claude_transfer_type"]

    # Mark is_rumor based on Claude's classification
    if "is_rumor" in merged.columns:
        merged.loc[mask, "is_rumor"] = merged.loc[mask, "claude_is_transfer"]

    # Handle renewals (origin == destination)
    if "is_renewal_or_stay" in merged.columns:
        renewal_mask = transfer_mask & (merged["claude_transfer_type"] == "renewal")
        merged.loc[renewal_mask, "is_renewal_or_stay"] = True

    # Normalize destination club column
    if "normalized_destination_club" in merged.columns and "claude_destination" in merged.columns:
        merged.loc[transfer_mask & merged["claude_destination"].notna(), "normalized_destination_club"] = \
            merged.loc[transfer_mask & merged["claude_destination"].notna(), "claude_destination"].str.lower().str.strip()

    # Save
    merged.to_csv(args.out, index=False)
    print(f"Wrote merged results to: {args.out}")

    # Summary
    print("\n=== Merge Summary ===")
    print(f"Total rows: {len(merged)}")
    print(f"With Claude extraction: {mask.sum()}")
    print(f"Transfer-related: {transfer_mask.sum()}")

    if "claude_transfer_type" in merged.columns:
        print("\nTransfer types:")
        print(merged.loc[transfer_mask, "claude_transfer_type"].value_counts().to_string())


if __name__ == "__main__":
    main()
