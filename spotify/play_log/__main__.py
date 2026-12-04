import sys

from util.config import read_config
from util.debug import set_debug
from util.gmail import email_error
from util.playlog import record_recent_plays
from util.spotify import get_spotify

if __name__ == "__main__":
    set_debug(len(sys.argv) > 1)
    try:
        record_recent_plays(get_spotify(read_config()))
    except Exception:
        email_error("play-log")
        sys.exit(1)
