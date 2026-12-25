import argparse
import json
import pandas as pd
import requests
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

# API and fetch settings
API_URL = "https://api.steampowered.com/IUserReviewsService/GetAppReviews/v1/"
APP_DETAILS_URL = "https://store.steampowered.com/api/appdetails"
LIBRARY_IMAGE_URL = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{}/library_600x900.jpg"
STORE_ITEMS_URL = "https://api.steampowered.com/IStoreBrowseService/GetItems/v1"
STORE_ASSETS_URL = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{}/{}"
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
CACHE_DAYS = 90
SLEEP_SECONDS = 1.0
REVIEWS_MIN_INTERVAL = 0.45
STORE_MIN_INTERVAL = 1.5
MAX_INTERVAL = 5.0
RECOVERY_STREAK = 25
MAX_RETRIES = 4

# Per-thread HTTP session so TCP/TLS connections stay warm without sharing a Session across threads
_thread_local = threading.local()

def get_session() -> requests.Session:
    session = getattr(_thread_local, "session", None)
    if session is None:
        session = requests.Session()
        _thread_local.session = session
    return session

# Thread-safe adaptive rate limiter that paces from request start and backs off on HTTP 429
class RateLimiter:
    def __init__(self, base_interval: float):
        self.base_interval = base_interval
        self.interval = base_interval
        self.next_allowed = 0.0
        self.clean_streak = 0
        self.lock = threading.Lock()

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            delay = max(0.0, self.next_allowed - now)
            self.next_allowed = max(now, self.next_allowed) + self.interval
        if delay > 0:
            time.sleep(delay)

    def record_ok(self) -> None:
        with self.lock:
            self.clean_streak += 1
            if self.clean_streak >= RECOVERY_STREAK and self.interval > self.base_interval:
                self.interval = max(self.base_interval, self.interval * 0.9)
                self.clean_streak = 0

    def record_throttled(self) -> float:
        with self.lock:
            self.clean_streak = 0
            self.interval = min(MAX_INTERVAL, self.interval * 1.5)
            return self.interval

REVIEWS_LIMITER = RateLimiter(REVIEWS_MIN_INTERVAL)
STORE_LIMITER = RateLimiter(STORE_MIN_INTERVAL)

# Sample sizes for each part of a game's reviews
HELPFUL_REVIEWS = 1000
RECENT_DAYS = 30
RECENT_WINDOWS = 4
RECENT_REVIEWS = 1000
HISTORY_REVIEWS = 4000
MAX_PER_MONTH = 500

# Playtime groups as (min hours, max hours), where 0 max means no limit
PLAYTIME_BUCKETS = {"<2h": (0, 2), "2-10h": (2, 10), "10-50h": (10, 50), "50h+": (50, 0)}

# Shared query filters
BASE_PARAMS = {"purchase_type": 1, "filter": 0, "day_range": 0}

# Request one page of reviews
def get_page(params: dict) -> dict:
    session = get_session()
    for attempt in range(MAX_RETRIES):
        REVIEWS_LIMITER.wait()
        response = session.get(API_URL, params=params, timeout=30)
        if response.status_code == 429 or response.status_code >= 500:
            new_interval = REVIEWS_LIMITER.record_throttled() if response.status_code == 429 else REVIEWS_LIMITER.interval
            wait = 5 * 2**attempt
            print(f"  Steam returned {response.status_code}, retrying in {wait}s (pacing {new_interval:.2f}s/req)...")
            time.sleep(wait)
            continue
        response.raise_for_status()
        REVIEWS_LIMITER.record_ok()
        return response.json()["response"]
    raise RuntimeError(f"Gave up after {MAX_RETRIES} attempts (last status {response.status_code})")

# Page through reviews up to the cap
def fetch_reviews(appid: int, max_reviews: int, **filters) -> tuple[list[dict], dict]:
    params = {"appid": appid, "cursor": "*", **BASE_PARAMS, **filters}
    reviews: list[dict] = []
    summary: dict = {}
    seen_cursors = set()

    while len(reviews) < max_reviews:
        params["num_per_page"] = min(100, max_reviews - len(reviews))
        data = get_page(params)
        if not summary:
            summary = data.get("query_summary", {})

        page = data.get("reviews", [])
        if not page:
            break
        reviews.extend(page)

        cursor = data.get("cursor")
        if not cursor or cursor in seen_cursors:
            break
        seen_cursors.add(cursor)
        params["cursor"] = cursor

    return reviews[:max_reviews], summary

# Flatten raw reviews into a table
def to_dataframe(reviews: list[dict]) -> pd.DataFrame:
    rows = []
    for r in reviews:
        author = r.get("author", {})
        hardware = r.get("hardware", {})
        rows.append({
            "recommendationid": r["recommendationid"],
            "review": r.get("review", ""),
            "voted_up": r["voted_up"],
            "votes_up": r.get("votes_up", 0),
            "votes_funny": r.get("votes_funny", 0),
            "weighted_vote_score": float(r.get("weighted_vote_score", 0)),
            "created": r["timestamp_created"],
            "updated": r.get("timestamp_updated"),
            "playtime_at_review_h": author.get("playtime_at_review", 0) / 60,
            "playtime_forever_h": author.get("playtime_forever", 0) / 60,
            "author_num_reviews": author.get("num_reviews", 0),
            "steam_purchase": r.get("steam_purchase"),
            "received_for_free": r.get("received_for_free"),
            "early_access": r.get("written_during_early_access"),
            "steam_deck": r.get("primarily_steam_deck"),
            "refunded": r.get("refunded"),
            "os": hardware.get("os"),
            "gpu": hardware.get("adapter_description"),
            "ram_mb": hardware.get("system_ram"),
        })

    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df["created"] = pd.to_datetime(df["created"], unit="s", utc=True)
    df["updated"] = pd.to_datetime(df["updated"], unit="s", utc=True)
    df["ram_mb"] = pd.to_numeric(df["ram_mb"], errors="coerce")
    return df.drop_duplicates("recommendationid")

# Split the last RECENT_DAYS into equal windows
def recent_windows(now: pd.Timestamp) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    step = pd.Timedelta(days=RECENT_DAYS / RECENT_WINDOWS)
    start = now - pd.Timedelta(days=RECENT_DAYS)
    edges = [start + step * i for i in range(RECENT_WINDOWS + 1)]
    return list(zip(edges, edges[1:]))

# Split the time between two dates into calendar months
def month_windows(first: pd.Timestamp, last: pd.Timestamp) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    month_start = first.normalize().replace(day=1)
    edges = [t for t in pd.date_range(month_start, last, freq="MS") if t < last] + [last]
    return list(zip(edges, edges[1:]))

# Fetch reviews and Steam's exact totals for each date window
def fetch_windows(appid: int, sample: str, windows: list, per_window: int) -> tuple[list[pd.DataFrame], list[dict]]:
    frames, periods = [], []
    for i, (start, end) in enumerate(windows, start=1):
        reviews, summary = fetch_reviews(appid, per_window, date_range_start=int(start.timestamp()),
                                         date_range_end=int(end.timestamp()))
        periods.append({
            "sample": sample,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "positive": summary.get("total_positive", 0),
            "negative": summary.get("total_negative", 0),
        })
        if reviews:
            frames.append(to_dataframe(reviews).assign(sample=sample, period=start))
        if i % 12 == 0 or i == len(windows):
            print(f"  {sample}: {i}/{len(windows)} windows")
    return frames, periods

# Look up a game's name, header image, developers, publishers, release date and genres on the Steam store
def fetch_app_details(appid: int) -> dict:
    params = {"appids": appid, "filters": "basic,developers,publishers,release_date,genres"}
    STORE_LIMITER.wait()
    response = get_session().get(APP_DETAILS_URL, params=params, timeout=30)
    if response.status_code == 429:
        STORE_LIMITER.record_throttled()
    elif response.ok:
        STORE_LIMITER.record_ok()
    details = response.json().get(str(appid), {}) if response.ok else {}
    data = details.get("data", {}) if details.get("success") else {}
    return {
        "name": data.get("name"),
        "header_image": data.get("header_image"),
        "developers": data.get("developers", []),
        "publishers": data.get("publishers", []),
        "release_date": data.get("release_date", {}).get("date") or None,
        "genres": [genre["description"] for genre in data.get("genres", [])],
    }

# Newer games keep their portrait cover under a hashed file name, which only Steam's store API reveals
def fetch_hashed_library_image(appid: int) -> str | None:
    request = {"ids": [{"appid": appid}], "context": {"language": "english", "country_code": "US"}, "data_request": {"include_assets": True}}
    REVIEWS_LIMITER.wait()
    response = get_session().get(STORE_ITEMS_URL, params={"input_json": json.dumps(request)}, timeout=30)
    if response.status_code == 429:
        REVIEWS_LIMITER.record_throttled()
    elif response.ok:
        REVIEWS_LIMITER.record_ok()
    items = response.json().get("response", {}).get("store_items", []) if response.ok else []
    assets = items[0].get("assets", {}) if items else {}
    # Some games (Black Ops 7) have no library cover, only the near-portrait 748x896 store hero capsule
    path = assets.get("library_capsule_2x") or assets.get("hero_capsule_2x")
    return STORE_ASSETS_URL.format(appid, path) if path else None

# Portrait 600x900 library cover: the store API's current one first, since the usual link can be a stale placeholder
# (Battlefield 6's is a blank grey image); None when Steam has neither
def fetch_library_image(appid: int) -> str | None:
    session = get_session()
    hashed = fetch_hashed_library_image(appid)
    if hashed and session.head(hashed, timeout=30).ok:
        return hashed
    url = LIBRARY_IMAGE_URL.format(appid)
    return url if session.head(url, timeout=30).ok else None

# Fetch Steam's exact review totals for each playtime group
def fetch_playtime(appid: int) -> dict:
    totals = {}
    for group, (low, high) in PLAYTIME_BUCKETS.items():
        _, summary = fetch_reviews(appid, 1, playtime_min_hours=low, playtime_max_hours=high)
        totals[group] = {"positive": summary.get("total_positive", 0), "negative": summary.get("total_negative", 0)}
    return totals

# Fetch helpful, recent, and monthly samples for one game
def fetch_game(appid: int) -> tuple[pd.DataFrame, dict]:
    now = pd.Timestamp.now(tz="UTC")
    helpful, summary = fetch_reviews(appid, HELPFUL_REVIEWS)
    if not helpful:
        return pd.DataFrame(), {"summary": summary, "periods": []}
    helpful_df = to_dataframe(helpful).assign(sample="helpful", period=pd.NaT)
    print(f"  helpful: {len(helpful_df)} reviews")

    recent_frames, recent_periods = fetch_windows(appid, "recent", recent_windows(now),
                                                  RECENT_REVIEWS // RECENT_WINDOWS)

    months = month_windows(helpful_df["created"].min(), now - pd.Timedelta(days=RECENT_DAYS))
    per_month = min(MAX_PER_MONTH, max(1, HISTORY_REVIEWS // max(1, len(months))))
    monthly_frames, monthly_periods = fetch_windows(appid, "monthly", months, per_month)

    df = pd.concat([helpful_df, *recent_frames, *monthly_frames], ignore_index=True)
    return df, {
        **fetch_app_details(appid),
        "library_image": fetch_library_image(appid),
        "summary": summary,
        "periods": recent_periods + monthly_periods,
        "playtime": fetch_playtime(appid),
    }

# Refresh only what changed since the last fetch: summary, recent 30 days, playtime, and monthly windows from the last saved month onward
def update_game(appid: int, old_df: pd.DataFrame, old_meta: dict) -> tuple[pd.DataFrame, dict]:
    old_periods = [p for p in old_meta.get("periods", []) if p["sample"] == "monthly"]
    helpful_df = old_df[old_df["sample"] == "helpful"]
    if not old_periods or helpful_df.empty:
        return fetch_game(appid)

    now = pd.Timestamp.now(tz="UTC")
    cutoff = now - pd.Timedelta(days=RECENT_DAYS)
    _, summary = fetch_reviews(appid, 1)
    if not summary.get("total_reviews"):
        return fetch_game(appid)

    recent_frames, recent_periods = fetch_windows(appid, "recent", recent_windows(now),
                                                  RECENT_REVIEWS // RECENT_WINDOWS)

    last_start = max(pd.Timestamp(p["start"]) for p in old_periods)
    kept_periods = [p for p in old_periods if pd.Timestamp(p["start"]) < last_start]
    kept_monthly_df = old_df[(old_df["sample"] == "monthly") & (old_df["period"] < last_start)]

    new_months = month_windows(last_start, cutoff) if last_start < cutoff else []
    total_months = len(kept_periods) + len(new_months)
    per_month = min(MAX_PER_MONTH, max(1, HISTORY_REVIEWS // max(1, total_months)))
    new_monthly_frames, new_monthly_periods = (
        fetch_windows(appid, "monthly", new_months, per_month) if new_months else ([], [])
    )

    df = pd.concat([helpful_df, kept_monthly_df, *recent_frames, *new_monthly_frames], ignore_index=True)
    meta = {
        key: old_meta[key]
        for key in ("name", "header_image", "developers", "publishers", "release_date", "genres", "library_image")
        if key in old_meta
    }
    if any(key not in meta for key in ("name", "header_image", "developers", "publishers", "release_date", "genres")):
        meta.update(fetch_app_details(appid))
    if "library_image" not in meta:
        meta["library_image"] = fetch_library_image(appid)
    meta.update({
        "summary": summary,
        "periods": recent_periods + kept_periods + new_monthly_periods,
        "playtime": fetch_playtime(appid),
    })
    return df, meta

# Build cache file paths
def cache_paths(appid: int) -> tuple[Path, Path]:
    stem = DATA_DIR / str(appid)
    return stem.with_suffix(".parquet"), stem.with_suffix(".json")

# Check if the cache is still fresh
def cache_is_fresh(meta_path: Path) -> bool:
    if not meta_path.exists():
        return False
    meta = json.loads(meta_path.read_text())
    fetched_at = datetime.fromisoformat(meta["fetched_at"])
    return (datetime.now(timezone.utc) - fetched_at).days < CACHE_DAYS

# Load reviews from cache or Steam
def load_reviews(appid: int, refresh: bool = False, missing_only: bool = False) -> tuple[pd.DataFrame, dict]:
    data_path, meta_path = cache_paths(appid)

    if not refresh and data_path.exists() and (missing_only or cache_is_fresh(meta_path)):
        meta = json.loads(meta_path.read_text())
        print(f"  using cache from {meta['fetched_at'][:10]}")
        missing = {}
        if any(key not in meta for key in ("name", "header_image", "developers", "publishers", "release_date", "genres")):
            missing.update(fetch_app_details(appid))
        if "library_image" not in meta:
            missing["library_image"] = fetch_library_image(appid)
        if "playtime" not in meta:
            missing["playtime"] = fetch_playtime(appid)
        if missing:
            meta = {**meta, **missing}
            meta_path.write_text(json.dumps(meta, indent=2))
        return pd.read_parquet(data_path), meta

    if not refresh and data_path.exists() and meta_path.exists():
        old_meta = json.loads(meta_path.read_text())
        old_df = pd.read_parquet(data_path)
        print(f"  updating incrementally from {old_meta['fetched_at'][:10]}")
        df, meta = update_game(appid, old_df, old_meta)
    else:
        df, meta = fetch_game(appid)
    if df.empty:
        return df, meta

    DATA_DIR.mkdir(exist_ok=True)
    df.to_parquet(data_path, index=False)
    meta = {"appid": appid, "fetched_at": datetime.now(timezone.utc).isoformat(), **meta}
    meta_path.write_text(json.dumps(meta, indent=2))
    return df, meta

# Stored details of every cached game
def cached_games() -> list[dict]:
    return [{**json.loads(path.read_text()), "appid": int(path.stem)}
            for path in DATA_DIR.glob("*.json") if path.stem.isdigit()]

# Fetch one game and print a summary
def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch and cache Steam reviews for a game.")
    parser.add_argument("appid", type=int, help="Steam app ID (from store.steampowered.com/app/<appid>/)")
    parser.add_argument("--refresh", action="store_true", help="ignore the cache and re-fetch")
    args = parser.parse_args()

    print(f"Fetching reviews for app {args.appid}")
    df, meta = load_reviews(args.appid, args.refresh)
    summary = meta["summary"]
    total = summary.get("total_reviews", 0)
    if df.empty or not total:
        print("\nNo reviews found. Check the app ID.")
        return

    pct = 100 * summary["total_positive"] / total
    print(f"\nSteam score: {summary['review_score_desc']} ({pct:.1f}% positive of {total:,} English reviews)")

    recent = [p for p in meta["periods"] if p["sample"] == "recent"]
    recent_pos = sum(p["positive"] for p in recent)
    recent_total = recent_pos + sum(p["negative"] for p in recent)
    if recent_total:
        print(f"Last {RECENT_DAYS} days: {100 * recent_pos / recent_total:.1f}% positive of {recent_total:,} reviews")

    months = sum(p["sample"] == "monthly" for p in meta["periods"])
    print(f"Sampled {len(df):,} reviews: " + ", ".join(f"{n:,} {s}" for s, n in df["sample"].value_counts().items())
          + f" across {months} months")

# Entry point
if __name__ == "__main__":
    main()
