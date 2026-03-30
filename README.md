# X Monitor

High-engagement post alert system for AI/Tech. Monitors target accounts and keywords on X, scores engagement velocity, and alerts you in the terminal within the golden 30–60 minute reply window.

## Setup

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## Run

```bash
source venv/bin/activate   # if not already activated
python monitor.py
```

## Configure

Edit `config.yaml` to change:

- **accounts** — X usernames to monitor
- **keywords** — search terms
- **poll_interval_seconds** — how often to poll (default: 300)
- **max_post_age_minutes** — only alert on posts newer than this (default: 60)
- **velocity_threshold** — minimum engagement velocity to trigger alert (default: 5.0)
- **min_likes** — minimum likes to trigger alert (default: 10)

## How velocity is scored

```
velocity = (likes + retweets × 2 + replies × 1.5) / minutes_since_posted
```

Higher velocity = faster-growing post = better opportunity to reply early.

## Tuning

- Too many alerts → raise `velocity_threshold` or `min_likes`
- Too few alerts → lower `velocity_threshold`, add more accounts/keywords
