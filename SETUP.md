# Transfer Credibility Dashboard - Setup Guide

## Overview

This project extracts transfer rumors from Fabrizio Romano's tweets using Claude AI and displays them in an interactive dashboard.

## Architecture

```
Raw Tweets CSV
      ↓
Claude Extraction (scripts/claude_extractor.py)
      ↓
Merge & Cluster (scripts/merge_claude_results.py, pass3_cluster_bins.py)
      ↓
JSON Export (scripts/adapter_exporter.py)
      ↓
Dashboard (site/index.html) → Netlify
```

## Local Development

### Prerequisites

- Python 3.10+
- Anthropic API key

### Setup

1. Clone the repo:
   ```bash
   git clone https://github.com/chad-murphy-data/transfer-credibility-dashboard.git
   cd transfer-credibility-dashboard
   ```

2. Install dependencies:
   ```bash
   pip install pandas anthropic numpy pyyaml
   ```

3. Create `.env` file with your API key:
   ```bash
   echo "ANTHROPIC_API_KEY=sk-ant-api03-your-key-here" > .env
   ```

### Running Extraction

**Test on a single tweet:**
```bash
python scripts/claude_extractor.py --test "🚨 Harry Kane to Man City, here we go!"
```

**Process a batch:**
```bash
python scripts/claude_extractor.py \
    --tweets data/structured/structured_scaffold.csv \
    --players data/canon/canonical_players_fbref_2024_25.csv \
    --out data/structured/structured_claude.csv \
    --limit 100  # Optional: limit for testing
```

**Full pipeline:**
```bash
# 1. Run Claude extraction
python scripts/claude_extractor.py \
    --tweets data/structured/structured_scaffold.csv \
    --players data/canon/canonical_players_fbref_2024_25.csv \
    --out data/structured/structured_claude.csv

# 2. Merge results
python scripts/merge_claude_results.py \
    --claude data/structured/structured_claude.csv \
    --scaffold data/structured/structured_scaffold.csv \
    --out data/structured/structured_merged.csv

# 3. Cluster and bin
python scripts/pass3_cluster_bins.py \
    --tweets data/structured/structured_merged.csv \
    --out data/structured/structured_clustered.csv

# 4. Export to JSON
python scripts/adapter_exporter.py \
    --tweets data/structured/structured_clustered.csv \
    --out site/final_rumors_clean.json
```

## GitHub Actions (Automated)

### One-Time Setup

1. Go to your repo's **Settings → Secrets and variables → Actions**

2. Click **New repository secret**

3. Add secret:
   - Name: `ANTHROPIC_API_KEY`
   - Value: Your API key (starts with `sk-ant-api03-`)

### Running the Workflow

1. Go to **Actions** tab in your repo

2. Click **"Extract Transfer Rumors"** workflow

3. Click **"Run workflow"**

4. Fill in:
   - **Tweet file**: Path to your CSV (default: `data/structured/structured_scaffold.csv`)
   - **Limit**: Number of tweets to process (leave empty for all)

5. Click **"Run workflow"**

The workflow will:
- Process tweets with Claude
- Save results to `data/structured/structured_claude.csv`
- Trigger the "Build Dashboard" workflow
- Commit updated `site/final_rumors_clean.json`
- Netlify auto-deploys

### Adding New Tweet Data

1. Export tweets to CSV with columns:
   - `tweet_id` or `Tweet_ID`
   - `tweet_text` or `Tweet_Content`
   - `created_at` or `Posted_Time`
   - Engagement metrics (optional): `likes`, `retweets`, `replies`, `views`

2. Commit the CSV to `data/structured/`

3. Run the extraction workflow with the new file path

## Data Files

### Input
- `data/canon/canonical_players_fbref_2024_25.csv` - Player database (name, current club)
- `data/canon/club_canon_fbref.csv` - Club canonical names
- `data/canon/club_aliases.csv` - Club nickname mappings

### Output
- `data/structured/structured_claude.csv` - Claude extraction results
- `data/structured/structured_merged.csv` - Merged with pipeline
- `data/structured/structured_clustered.csv` - Clustered by player
- `site/final_rumors_clean.json` - Dashboard data

## Extraction Details

### What Claude Extracts

For each tweet:
- `is_transfer_related`: Boolean
- `player_name`: Canonical player name
- `origin_club`: Current club (from database)
- `destination_club`: Target club
- `likelihood_score`: 0-100 based on Romano's phrases
- `transfer_type`: transfer, loan, renewal, departure, interest, other
- `confidence`: high, medium, low

### Likelihood Mapping

| Romano Phrase | Score |
|---------------|-------|
| "Here we go!" | 95% |
| "Done deal", "Medical completed" | 98% |
| "Agreement reached" | 90% |
| "Advanced talks" | 75% |
| "In talks", "Negotiations ongoing" | 55% |
| "Interested", "Monitoring" | 35% |
| "Could be an option" | 20% |
| "Ruled out", "No chance" | 0% |

### Nickname Support

The extractor handles common abbreviations:
- KDB → Kevin De Bruyne
- TAA → Trent Alexander-Arnold
- VVD → Virgil van Dijk
- CR7 → Cristiano Ronaldo
- etc.

## Cost Estimate

- Claude Sonnet: ~$3/1M input tokens
- Average tweet: ~500 tokens (with context)
- 5,000 tweets ≈ $7-15

## Troubleshooting

**"ANTHROPIC_API_KEY not set"**
- Check `.env` file exists and has correct format
- Key should NOT have quotes around it

**"Player not in database"**
- Claude marks confidence as "low"
- Origin club may be null
- The player might be a youth/obscure player not in FBref

**Workflow fails**
- Check Actions tab for error logs
- Verify ANTHROPIC_API_KEY secret is set correctly
