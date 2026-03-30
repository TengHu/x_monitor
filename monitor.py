import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
import yaml
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

load_dotenv()

BASE_URL = "https://api.twitter.com/2"
BEARER_TOKEN = os.getenv("X_BEARER_TOKEN")
USER_CACHE_FILE = Path("user_cache.json")
ALERT_LOG_FILE = Path("alerts.log")
TWEET_FIELDS = "created_at,public_metrics,author_id"
USER_FIELDS = "username,name"

console = Console()
seen_tweet_ids: set[str] = set()


def headers():
    return {"Authorization": f"Bearer {BEARER_TOKEN}"}


def load_config(path="config.yaml"):
    with open(path) as f:
        return yaml.safe_load(f)


def load_user_cache():
    if USER_CACHE_FILE.exists():
        with open(USER_CACHE_FILE) as f:
            return json.load(f)
    return {}


def save_user_cache(cache):
    with open(USER_CACHE_FILE, "w") as f:
        json.dump(cache, f, indent=2)


def resolve_usernames(usernames):
    """Resolve usernames to user IDs, using cache when available."""
    cache = load_user_cache()
    to_resolve = [u for u in usernames if u.lower() not in {k.lower() for k in cache}]

    if not to_resolve:
        console.print(f"[dim]All {len(usernames)} user IDs cached.[/dim]")
        return cache

    # API accepts up to 100 usernames per request
    for i in range(0, len(to_resolve), 100):
        batch = to_resolve[i : i + 100]
        resp = requests.get(
            f"{BASE_URL}/users/by",
            headers=headers(),
            params={"usernames": ",".join(batch), "user.fields": USER_FIELDS},
        )
        if resp.status_code != 200:
            console.print(f"[red]Error resolving usernames: {resp.status_code} {resp.text}[/red]")
            continue

        data = resp.json().get("data", [])
        for user in data:
            cache[user["username"]] = user["id"]
            console.print(f"  Resolved @{user['username']} → {user['id']}")

        errors = resp.json().get("errors", [])
        for err in errors:
            console.print(f"  [yellow]Could not resolve: {err.get('value', '?')} — {err.get('detail', '')}[/yellow]")

    save_user_cache(cache)
    return cache


def fetch_user_tweets(user_id, max_results=5):
    """Fetch recent tweets from a user timeline."""
    resp = requests.get(
        f"{BASE_URL}/users/{user_id}/tweets",
        headers=headers(),
        params={
            "max_results": max_results,
            "tweet.fields": TWEET_FIELDS,
            "exclude": "retweets,replies",
        },
    )
    if resp.status_code != 200:
        console.print(f"[red]Error fetching tweets for user {user_id}: {resp.status_code}[/red]")
        return []
    return resp.json().get("data", [])


def search_tweets(keyword, max_results=10):
    """Search recent tweets by keyword."""
    resp = requests.get(
        f"{BASE_URL}/tweets/search/recent",
        headers=headers(),
        params={
            "query": f"{keyword} -is:retweet lang:en",
            "max_results": max_results,
            "tweet.fields": TWEET_FIELDS,
            "expansions": "author_id",
            "user.fields": USER_FIELDS,
        },
    )
    if resp.status_code != 200:
        console.print(f"[red]Error searching '{keyword}': {resp.status_code}[/red]")
        return [], {}
    body = resp.json()
    tweets = body.get("data", [])
    # Build author lookup from includes
    users = {u["id"]: u for u in body.get("includes", {}).get("users", [])}
    return tweets, users


def calculate_velocity(tweet):
    """Calculate engagement velocity score."""
    metrics = tweet.get("public_metrics", {})
    likes = metrics.get("like_count", 0)
    retweets = metrics.get("retweet_count", 0)
    replies = metrics.get("reply_count", 0)

    created = datetime.fromisoformat(tweet["created_at"].replace("Z", "+00:00"))
    age_minutes = max((datetime.now(timezone.utc) - created).total_seconds() / 60, 1)

    score = (likes + retweets * 2 + replies * 1.5) / age_minutes
    return score, age_minutes, metrics


def format_alert(tweet, velocity, age_minutes, metrics, author_name=None):
    """Print a rich alert panel for a high-engagement tweet."""
    author = author_name or tweet.get("author_id", "?")
    tweet_id = tweet["id"]
    # Construct link — author_id works as a fallback, but username is better
    link = f"https://x.com/i/status/{tweet_id}"

    text = tweet.get("text", "")
    if len(text) > 280:
        text = text[:277] + "..."

    stats = (
        f"[green]♥ {metrics['like_count']}[/green]  "
        f"[blue]↻ {metrics['retweet_count']}[/blue]  "
        f"[yellow]💬 {metrics['reply_count']}[/yellow]  "
        f"[magenta]⚡ {velocity:.1f} vel[/magenta]  "
        f"[dim]{age_minutes:.0f}m ago[/dim]"
    )

    panel = Panel(
        f"{text}\n\n{stats}\n[link={link}]{link}[/link]",
        title=f"🔥 @{author}",
        border_style="bright_red",
        expand=False,
    )
    console.print(panel)
    console.print()


def poll_accounts(user_cache, config, debug=False):
    """Fetch and score tweets from target accounts."""
    alerts = []
    max_age = config.get("max_post_age_minutes", 60)
    threshold = config.get("velocity_threshold", 5.0)
    min_likes = config.get("min_likes", 10)

    for username, user_id in user_cache.items():
        if username.lower() not in {a.lower() for a in config.get("accounts", [])}:
            continue
        tweets = fetch_user_tweets(user_id)
        if debug and tweets:
            console.print(f"[dim]  @{username}: {len(tweets)} tweets fetched[/dim]")
        for tweet in tweets:
            if tweet["id"] in seen_tweet_ids:
                continue
            velocity, age_minutes, metrics = calculate_velocity(tweet)
            if debug:
                likes = metrics.get("like_count", 0)
                console.print(
                    f"[dim]    tweet {tweet['id'][:12]}… | "
                    f"age={age_minutes:.0f}m | vel={velocity:.2f} | "
                    f"likes={likes} | "
                    f"pass={'✓' if (age_minutes <= max_age and velocity >= threshold and likes >= min_likes) else '✗'}[/dim]"
                )
            if age_minutes <= max_age and velocity >= threshold and metrics.get("like_count", 0) >= min_likes:
                alerts.append((tweet, velocity, age_minutes, metrics, username))
            seen_tweet_ids.add(tweet["id"])

    return alerts


def poll_keywords(config, debug=False):
    """Search keywords and score tweets."""
    alerts = []
    max_age = config.get("max_post_age_minutes", 60)
    threshold = config.get("velocity_threshold", 5.0)
    min_likes = config.get("min_likes", 10)

    for keyword in config.get("keywords", []):
        tweets, users = search_tweets(keyword)
        if debug:
            console.print(f"[dim]  keyword '{keyword}': {len(tweets)} tweets found[/dim]")
        for tweet in tweets:
            if tweet["id"] in seen_tweet_ids:
                continue
            velocity, age_minutes, metrics = calculate_velocity(tweet)
            if debug:
                likes = metrics.get("like_count", 0)
                console.print(
                    f"[dim]    tweet {tweet['id'][:12]}… | "
                    f"age={age_minutes:.0f}m | vel={velocity:.2f} | "
                    f"likes={likes} | "
                    f"pass={'✓' if (age_minutes <= max_age and velocity >= threshold and likes >= min_likes) else '✗'}[/dim]"
                )
            if age_minutes <= max_age and velocity >= threshold and metrics.get("like_count", 0) >= min_likes:
                author = users.get(tweet.get("author_id"), {}).get("username", tweet.get("author_id", "?"))
                alerts.append((tweet, velocity, age_minutes, metrics, author))
            seen_tweet_ids.add(tweet["id"])

    return alerts


def log_alerts(alerts):
    """Append triggered alerts to alerts.log with timestamp."""
    if not alerts:
        return
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(ALERT_LOG_FILE, "a") as f:
        f.write(f"\n{'='*60}\n")
        f.write(f"Triggered: {now} | {len(alerts)} alert(s)\n")
        f.write(f"{'='*60}\n")
        for tweet, velocity, age_minutes, metrics, author in alerts:
            tweet_id = tweet["id"]
            link = f"https://x.com/i/status/{tweet_id}"
            text = tweet.get("text", "")
            if len(text) > 280:
                text = text[:277] + "..."
            f.write(f"\n@{author} | vel={velocity:.1f} | {age_minutes:.0f}m ago\n")
            f.write(f"  likes={metrics['like_count']} rt={metrics['retweet_count']} replies={metrics['reply_count']}\n")
            f.write(f"  {text}\n")
            f.write(f"  {link}\n")


def main():
    if not BEARER_TOKEN or BEARER_TOKEN == "your_bearer_token_here":
        console.print("[red]Set X_BEARER_TOKEN in .env file.[/red]")
        return

    config = load_config()
    console.print("[bold]X Monitor[/bold] — High-Engagement Post Alert System\n")

    # Resolve usernames
    console.print("[bold]Resolving user IDs...[/bold]")
    user_cache = resolve_usernames(config.get("accounts", []))

    poll_interval = config.get("poll_interval_seconds", 300)
    console.print(f"\n[bold green]Monitoring started.[/bold green] Polling every {poll_interval}s.\n")

    while True:
        now = datetime.now().strftime("%H:%M:%S")
        console.rule(f"[dim]Poll @ {now}[/dim]")

        debug = config.get("debug", False)
        alerts = poll_accounts(user_cache, config, debug=debug)
        alerts += poll_keywords(config, debug=debug)

        # Sort by velocity descending
        alerts.sort(key=lambda a: a[1], reverse=True)

        if alerts:
            console.print(f"[bold yellow]{len(alerts)} high-engagement post(s) found:[/bold yellow]\n")
            for tweet, velocity, age_minutes, metrics, author in alerts:
                format_alert(tweet, velocity, age_minutes, metrics, author)
            log_alerts(alerts)
            console.print(f"[dim]Logged to {ALERT_LOG_FILE}[/dim]")
        else:
            console.print("[dim]No high-engagement posts this cycle.[/dim]")

        console.print(f"[dim]Next poll in {poll_interval}s... (Ctrl+C to stop)[/dim]\n")
        try:
            time.sleep(poll_interval)
        except KeyboardInterrupt:
            console.print("\n[bold]Stopped.[/bold]")
            break


if __name__ == "__main__":
    main()
