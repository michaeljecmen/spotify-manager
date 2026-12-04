import os
import json
import datetime

from util.config import get_absolute_spotify_repo_path
from util.debug import debug_print

# Last.fm put its whole API behind Pro (2026-12), so plays come from
# Spotify instead. Spotify only returns the last 50 plays, so a cron job
# calls record_recent_plays often and this file keeps every play it saw.
# One JSON object per line: played_at (unix seconds), uri, name, artists.
PLAY_LOG_PATH = "spotify/play_log/data/plays.jsonl"


def _log_path():
    return get_absolute_spotify_repo_path() + PLAY_LOG_PATH


def load_plays():
    path = _log_path()
    if not os.path.exists(path):
        return []
    with open(path, "r") as f:
        return [json.loads(line) for line in f if line.strip()]


def _to_unix(played_at):
    # spotify gives ISO 8601 UTC with any number of fraction digits,
    # which python 3.9 can't parse, so drop the fraction
    whole = played_at.rstrip("Z").split(".")[0]
    dt = datetime.datetime.strptime(whole, "%Y-%m-%dT%H:%M:%S")
    return int(dt.replace(tzinfo=datetime.timezone.utc).timestamp())


# fetch the last 50 plays and append the ones not already logged.
# returns how many new plays were written
def record_recent_plays(spotify):
    plays = load_plays()
    last_ts = max((p["played_at"] for p in plays), default=0)
    seen = {(p["played_at"], p["uri"]) for p in plays}

    items = spotify.current_user_recently_played(limit=50)["items"]
    new = []
    for item in items:
        ts = _to_unix(item["played_at"])
        track = item["track"]
        if ts < last_ts or (ts, track["uri"]) in seen:
            continue
        new.append({
            "played_at": ts,
            "uri": track["uri"],
            "name": track["name"],
            "artists": [a["name"] for a in track["artists"]],
        })
    new.sort(key=lambda p: p["played_at"])

    if items and plays and _to_unix(items[-1]["played_at"]) > last_ts:
        # the oldest play spotify returned is newer than our newest one,
        # so plays in between were lost. log it; nothing can recover them
        debug_print("play log: gap between", last_ts, "and", items[-1]["played_at"])

    os.makedirs(os.path.dirname(_log_path()), exist_ok=True)
    with open(_log_path(), "a") as f:
        for p in new:
            f.write(json.dumps(p) + "\n")
    debug_print("play log: wrote", len(new), "new plays")
    return len(new)


class PlayCounter:
    """Counts logged plays of a track, matched by uri or by name and first artist."""

    def __init__(self, plays=None):
        self.plays = load_plays() if plays is None else plays

    def count(self, track, before_ts=None):
        uri = track.get("uri")
        name = track["name"].lower()
        artist = track["artists"][0].lower() if track["artists"] else ""
        n = 0
        for p in self.plays:
            if before_ts is not None and p["played_at"] >= before_ts:
                continue
            if p["uri"] == uri or (p["name"].lower() == name and p["artists"] and p["artists"][0].lower() == artist):
                n += 1
        return n
