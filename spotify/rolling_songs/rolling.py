import os
import sys
import json
from pathlib import Path

from spotify.rolling_songs.log import append_to_log

from util.spotify import get_spotify, get_spotify_playlist_object
import datetime

from util.date import get_date
from util.config import read_config, get_absolute_spotify_repo_path
from util.gmail import debug_print_and_email_message, email_error
from util.playlog import record_recent_plays, PlayCounter
from util.debug import debug_print
from util.playlist import add_tracks_in_batches, get_all_track_uris, is_max_change_count_error, rotate_playlist

def create_data_dir_if_dne(config): # TODO have the daily email dump the filesize
    data_dir_path = get_absolute_spotify_repo_path() + config["ROLLING_SONGS"]["DATA_DIR"]
    if not os.path.exists(data_dir_path):
        os.makedirs(data_dir_path)

# tracks stored before the move off last.fm hold last.fm totals, which
# the spotify play log can't be compared against
PLAYCOUNT_SOURCE = "spotify-play-log"

# given a playlist, returns the full tracklist as a dict of uri->{name artists album}
def fetch_full_tracklist(spotify, playlist):
    tracklist = {}

    # because next no longer works, we have to use playlist_items
    # instead of this
    # results = spotify.playlist(playlist['id'], fields="tracks,next")
    current_track_offset = 0
    TRACKS_PER_PAGE = 100
    spotify_tracks = spotify.playlist_items(playlist['id'], limit=TRACKS_PER_PAGE, offset=current_track_offset)
    # print(results)
    # exit()
    # spotify_tracks = results['tracks']
    while spotify_tracks and spotify_tracks['items']:
        # not quite sure why the for loop is needed here
        for item in spotify_tracks['items']:
            spotify_track = item['track']
            debug_print("fetch_full_tracklist: found track!", spotify_track['name'])
            tracklist[spotify_track['uri']] = {
                "name": spotify_track['name'],
                "artists": [ artist['name'] for artist in spotify_track['artists'] ],
                "album": spotify_track['album']['name'],
                "uri": spotify_track['uri'],
            }

        # as of jan 2024 spotify.next no longer works. neat
        # spotify_tracks = spotify.next(spotify_tracks)
        
        # now we have to do the math ourselves
        current_track_offset += TRACKS_PER_PAGE
        spotify_tracks = spotify.playlist_items(playlist['id'], limit=TRACKS_PER_PAGE, offset=current_track_offset)
    
    debug_print("fetch_full_tracklist returning:", tracklist)
    return tracklist


# returns list of { "name": trackname, "artists": [artists], "album": album }
# containing each song in the spotify playlist provided
# also returns the tracklist from the log playlist and its playlist id
def get_rolling_tracklist(config, spotify):
    spotify_username = config["SPOTIFY_USERNAME"]

    log_playlist = get_spotify_playlist_object(spotify, spotify_username, config["ROLLING_SONGS"]["SPOTIFY_LOG_PLAYLIST"])
    log_playlist_id = log_playlist['uri']
    log_tracklist = fetch_full_tracklist(spotify, log_playlist)

    rolling_playlist = get_spotify_playlist_object(spotify, spotify_username, config["ROLLING_SONGS"]["SPOTIFY_PLAYLIST"])
    rolling_tracklist = fetch_full_tracklist(spotify, rolling_playlist)

    return rolling_tracklist, log_tracklist, log_playlist_id

def file_exists(filename):
    return Path(filename).exists()

# load previous tracklist from json file in config
def load_previous_tracklist(config):
    tracklist_filename = get_absolute_spotify_repo_path() + config["ROLLING_SONGS"]["DATA_DIR"] + config["ROLLING_SONGS"]["STORAGE_FILENAME"]
    if not file_exists(tracklist_filename):
        debug_print("first time running this program, previous tracklist not stored yet")
        return {}

    with open(tracklist_filename, "r") as trackfile:
        return json.load(trackfile)

def are_tracks_same(new, old):
    # new have "name", "artists", and "album" fields
    # old have "name", "artists", "album", and "playcount" fields
    if new["name"] != old["name"]:
        return False
    if new["artists"] != old["artists"]:
        return False
    if new["album"] != old["album"]:
        return False

    return True

# linear, who cares. returns track or None if not found
def get_corresponding_track(tracklist, track):
    for corresponding_track in tracklist:
        if are_tracks_same(corresponding_track, track):
            return corresponding_track
    return None

# adds the tracks passed to the log playlist on the users' spotify account
def add_tracks_to_log_playlist(config, spotify, log_playlist_id, new_tracks):
    if len(new_tracks) == 0:
        return
    
    track_uris = [ track['uri'] for track in new_tracks ]
    try:
        add_tracks_in_batches(spotify, log_playlist_id, track_uris)
    except Exception as e:
        if not is_max_change_count_error(e):
            raise
        # the copy already holds whatever got added before the cap hit
        new_playlist_id = rotate_playlist(spotify, config["SPOTIFY_USERNAME"], log_playlist_id)
        already_added = set(get_all_track_uris(spotify, new_playlist_id))
        add_tracks_in_batches(spotify, new_playlist_id, [ uri for uri in track_uris if uri not in already_added ])

# plays from the start of yesterday onward don't count toward a new track's
# starting playcount (plays on the day the track was added count towards pc)
def get_yesterday_cutoff_ts():
    return (datetime.datetime.today() - datetime.timedelta(days=1)).timestamp()

# for each new track, get number of plays at present and store.
# for each track which was removed from tracklist, get number of plays
# at present and deduct plays when added to get plays since added.
# returns updated tracklist, removed tracks as a pair
def update_tracklist(new_tracklist, tracklist, plays):
    # separate new tracks and kept tracks
    news = []
    kept = []
    for new_track in new_tracklist.values():
        existing_track = get_corresponding_track(tracklist, new_track)
        if existing_track is None:
            news.append(new_track)
        else:
            if existing_track.get("playcount_source") != PLAYCOUNT_SOURCE:
                # rebase a last.fm-era track onto the play log
                existing_track["playcount"] = plays.count(existing_track, get_yesterday_cutoff_ts())
                existing_track["playcount_source"] = PLAYCOUNT_SOURCE
            kept.append(existing_track)

    # now repeat in reverse to find removed tracks
    removed = []
    for existing_track in tracklist:
        if get_corresponding_track(new_tracklist.values(), existing_track) is None:
            # this track must have been removed since we last checked
            removed.append(existing_track)

    # prepare simple log message to email user
    message = ""

    # go through olds, update playcounts and timestamp out
    for track in removed:
        # a last.fm-era track: count every logged play since the log began
        start = track["playcount"] if track.get("playcount_source") == PLAYCOUNT_SOURCE else 0
        track["playcount"] = max(plays.count(track) - start, 0)
        track.pop("playcount_source", None)
        message += "[-] " + track["name"] + " by " + str(track["artists"]) + ", " + str(track["playcount"]) + " plays since added\n"

    # go through news, set playcounts and timestamp in, and append to kept
    for track in news:
        # only track plays before yesterday (plays on day the track was added count towards pc)
        track["playcount"] = plays.count(track, get_yesterday_cutoff_ts())
        track["playcount_source"] = PLAYCOUNT_SOURCE
        kept.append(track)
        message += "[+] " + track["name"] + " by " + str(track["artists"]) + '\n'

    # kept is now the updated current tracklist
    return kept, removed, news, message

# if poss_dupes entry (list of uris) exists in dic, 
# do not add to the final list 
def prune_duplicates(poss_dupes, dic):
    out = []
    for elt in poss_dupes:
        if elt['uri'] not in dic.keys():
            out.append(elt)
            
    return out
    
# if it does not already exist, create logfile
def create_logfile(config, tracklist):
    logfilename = get_absolute_spotify_repo_path() + config["ROLLING_SONGS"]["DATA_DIR"] + config["ROLLING_SONGS"]["LOG_FILENAME"]
    if file_exists(logfilename):
        return

    # create logfile and store current 25 tracks in it
    with open(logfilename, "w") as logfile:
        # playcount is redundant in logfile
        for track in tracklist:
            track.pop("playcount")

        # init must be a list so changelog can be appended to it later
        init = [{
            "date": get_date(),
            "starting_tracks": tracklist
        }]

        logfile.write(json.dumps(init, indent=4))

def write_tracklist_file(config, tracklist):
    with open(get_absolute_spotify_repo_path() + config["ROLLING_SONGS"]["DATA_DIR"] + config["ROLLING_SONGS"]["STORAGE_FILENAME"], "w") as tfile:
        json.dump(tracklist, tfile, indent=4)

def update_rolling_data_and_playlist(config):
    spotify = get_spotify(config)

    # catch the latest plays before counting
    record_recent_plays(spotify)
    plays = PlayCounter()

    # get current tracks and compare to previously stored tracks
    tracklist, log_tracklist, log_playlist_id = get_rolling_tracklist(config, spotify)

    # read previous tracklist from storage file
    previous_tracklist = load_previous_tracklist(config)

    # get diff and update playcounts for new and removed songs
    tracklist, removed, added, message = update_tracklist(tracklist, previous_tracklist, plays)

    # if a song makes it on the rolling playlist more than once, do not add it after the first time
    # in other words, do not add songs to the log playlist that are already on it
    added = prune_duplicates(added, log_tracklist)

    # update the spotify log playlist with the songs that were added
    add_tracks_to_log_playlist(config, spotify, log_playlist_id, added)

    # write the tracklist file to be checked next time,
    # creating the data dir if it does not yet exist
    create_data_dir_if_dne(config)
    write_tracklist_file(config, tracklist)

    # ...and update logfile, creating it if dne
    create_logfile(config, tracklist)
    append_to_log(config, removed, added)

    # finally, log the message and email it to the user
    # debug_print_and_email_message(config, "your rolling playlist was updated!", message)

def update_main():
    try:
        config = read_config()
        update_rolling_data_and_playlist(config)
    except Exception:
        email_error("rolling-songs")
        sys.exit(1)
