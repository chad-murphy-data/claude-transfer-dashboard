#!/usr/bin/env python3
r"""
run_all.py
----------
One-command pipeline:
raw tweets → scaffold → rumor-filter → entities → cluster/bins/recency → legacy JSON (with images)

Repo layout assumed (defaults can be overridden by flags):
transfer-credibility/
├─ data/
│  ├─ raw/            fabrizio may to july4.csv
│  ├─ canon/          canonical_players_fbref_2024_25.csv, club_canon_fbref.csv, club_aliases.csv
│  └─ structured/     structured_scaffold.csv, structured_rumors.csv, structured_entities.csv, structured_clustered.csv
├─ site/              final_rumors_clean.json
└─ scripts/           run_all.py, pass12_scaffold.py, pass1_rumor_filter.py, pass2_entities.py, pass3_cluster_bins.py, adapter_exporter.py

Examples (PowerShell):
  python .\scripts\run_all.py `
    --tweets ".\data\raw\fabrizio may to july4.csv" `
    --out-json ".\site\final_rumors_clean.json" `
    --player-img-dir ".\assets\player_images" `
    --logo-dir ".\assets\logos"
"""

import argparse
import os
import subprocess
import sys


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tweets", help="Raw tweets CSV (e.g., Fabrizio export).")
    ap.add_argument("--structured", help="If provided, skip scaffold and use this CSV directly.")

    ap.add_argument("--players", default=None, help="Canonical players CSV.")
    ap.add_argument("--clubs", default=None, help="Club canon CSV.")
    ap.add_argument("--aliases", default=None, help="Club aliases CSV (optional).")

    ap.add_argument("--out-json", default=None, help="Output JSON path (legacy-compatible).")
    ap.add_argument("--legacy-json", help="Known-good JSON for schema checking (optional).")

    ap.add_argument("--work-scaffold", default=None, help="Path to write structured scaffold CSV.")
    ap.add_argument("--work-rumors", default=None, help="Path to write rumor-filtered CSV.")
    ap.add_argument("--work-entities", default=None, help="Path to write structured entities CSV.")
    ap.add_argument("--work-clustered", default=None, help="Path to write clustered CSV (with bins/decay).")

    ap.add_argument("--keep-nonrumors", action="store_true", help="Keep non-rumors (only tag is_rumor).")
    ap.add_argument("--use-llm", action="store_true", help="Apply LLM votes on ambiguous rows (OFF by default).")
    ap.add_argument("--llm-jsonl", default=None, help="Path to JSONL with LLM decisions (tweet_id, is_rumor, explanation).")

    ap.add_argument("--skip-scaffold", action="store_true", help="Skip scaffold even if --structured not provided.")
    ap.add_argument("--skip-entities", action="store_true", help="Skip entity extraction; export whatever columns exist.")

    # Images (optional)
    ap.add_argument("--player-img-dir", help="Directory with player headshots (optional)")
    ap.add_argument("--logo-dir", help="Directory with club logos (optional)")

    args = ap.parse_args()

    # Resolve repo_root (parent of scripts/) and helper script paths
    script_dir = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.abspath(os.path.join(script_dir, os.pardir))

    scaffold_py = os.path.join(script_dir, "pass12_scaffold.py")
    rumor_py = os.path.join(script_dir, "pass1_rumor_filter.py")
    entities_py = os.path.join(script_dir, "pass2_entities.py")
    cluster_py = os.path.join(script_dir, "pass3_cluster_bins.py")
    exporter_py = os.path.join(script_dir, "adapter_exporter.py")

    # Sanity check helper scripts
    for helper in (scaffold_py, rumor_py, entities_py, cluster_py, exporter_py):
        if not os.path.exists(helper):
            print(f"❌ Missing helper script: {helper}")
            sys.exit(2)

    # Defaults for data paths
    def rp(*p: str) -> str:
        return os.path.normpath(os.path.join(repo_root, *p))

    if args.players is None:
        args.players = rp("data", "canon", "canonical_players_fbref_2024_25.csv")
    if args.clubs is None:
        args.clubs = rp("data", "canon", "club_canon_fbref.csv")
    if args.aliases is None:
        default_aliases = rp("data", "canon", "club_aliases.csv")
        args.aliases = default_aliases if os.path.exists(default_aliases) else None

    if args.work_scaffold is None:
        args.work_scaffold = rp("data", "structured", "structured_scaffold.csv")
    if args.work_rumors is None:
        args.work_rumors = rp("data", "structured", "structured_rumors.csv")
    if args.work_entities is None:
        args.work_entities = rp("data", "structured", "structured_entities.csv")
    if args.work_clustered is None:
        args.work_clustered = rp("data", "structured", "structured_clustered.csv")

    if args.out_json is None:
        args.out_json = rp("site", "final_rumors_clean.json")

    # Ensure output dirs exist
    for p in (args.out_json, args.work_scaffold, args.work_rumors, args.work_entities, args.work_clustered):
        d = os.path.dirname(p)
        if d:
            os.makedirs(d, exist_ok=True)

    # ---- Pass 1: Scaffold (raw -> structured) ----
    structured = args.structured
    if not structured and not args.skip_scaffold:
        if not args.tweets:
            ap.error("Provide --tweets or --structured (or use --skip-scaffold if you've already created the file).")
        cmd = [
            sys.executable, scaffold_py,
            "--tweets", args.tweets,
            "--players", args.players,
            "--clubs", args.clubs,
            "--out", args.work_scaffold,
        ]
        print("[RUN] scaffold:", " ".join(cmd))
        subprocess.run(cmd, check=True)
        structured = args.work_scaffold
    elif not structured and args.skip_scaffold:
        structured = args.work_scaffold
        print(f"[WARN] --skip-scaffold set. Using {structured} as-is.")
    # else: user provided --structured; use as-is

    # ---- Pass 1b: Rumor filter (structured -> rumors) ----
    rumor_in = structured
    rumor_out = args.work_rumors
    cmd = [
        sys.executable, rumor_py,
        "--in", rumor_in,
        "--out", rumor_out,
    ]
    if args.keep_nonrumors:
        cmd.append("--keep-all")
    if args.use_llm and args.llm_jsonl:
        cmd += ["--use-llm", "--llm-jsonl", args.llm_jsonl]
    print("[RUN] rumor filter:", " ".join(cmd))
    subprocess.run(cmd, check=True)
    structured = rumor_out

    # ---- Pass 2: Entities (rumors -> +player/+clubs) ----
    entities_csv = args.work_entities
    if args.skip_entities:
        print("[SKIP] entities: using rumor-filtered CSV as entities CSV")
        entities_csv = structured
    else:
        cmd = [
            sys.executable, entities_py,
            "--in", structured,
            "--players", args.players,
            "--clubs", args.clubs,
            "--out", entities_csv,
        ]
        if args.aliases:
            cmd += ["--aliases", args.aliases]
        print("[RUN] entities:", " ".join(cmd))
        subprocess.run(cmd, check=True)

    # ---- Pass 3: Cluster/bins/recency (entities -> clustered) ----
    clustered_csv = args.work_clustered
    cmd = [
        sys.executable, cluster_py,
        "--in", entities_csv,
        "--out", clustered_csv,
    ]
    print("[RUN] cluster/bins:", " ".join(cmd))
    subprocess.run(cmd, check=True)

    # ---- Export: clustered -> legacy JSON ----
    cmd = [
        sys.executable, exporter_py,
        "--in-csv", clustered_csv,
        "--out-json", args.out_json,
    ]
    if args.legacy_json:
        cmd += ["--legacy-json", args.legacy_json]
    if args.player_img_dir:
        cmd += ["--player-img-dir", args.player_img_dir]
    if args.logo_dir:
        cmd += ["--logo-dir", args.logo_dir]

    print("[RUN] exporter:", " ".join(cmd))
    subprocess.run(cmd, check=True)

    print(f"✅ Done. Wrote JSON → {args.out_json}")


if __name__ == "__main__":
    main()
