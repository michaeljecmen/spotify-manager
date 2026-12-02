from util.cache import ConfigCacheHandler
from util.debug import debug_print

from spotipy.oauth2 import SpotifyOAuth
from spotipy import Spotify

from typing import List


def get_spotify(config: dict) -> Spotify:
    oauth = SpotifyOAuth(client_id=config["SPOTIFY_CLIENT_ID"], client_secret=config["SPOTIFY_CLIENT_SECRET"], redirect_uri=config["SPOTIFY_REDIRECT_URI"], cache_handler=ConfigCacheHandler())
    spotify = Spotify(oauth_manager=oauth)
    return spotify


def get_top_tracks_for_user(spotify: Spotify, limit: int = 50, time_range: str = "short_term") -> List[dict]:
    """
        Gets the top <limit> tracks from the user's profile.
        Goes through spotipy so an expired access token is refreshed first.

        Parameters:
            limit: number of tracks to fetch (default 50)
            time_range: [ "short_term", "medium_term", "long_term" ] (default short_term)
                find tracks from last 4 weeks, 6 months, and all time, respectively
    """
    js = spotify.current_user_top_tracks(limit=limit, time_range=time_range)
    debug_print("util::spotify::get_top_tracks_for_user response:", js)
    return js["items"]


def get_current_user_id(spotify: Spotify) -> str:
    return spotify.me()['id']


def get_spotify_playlist_object(spotify, username, playlist_name):
    offset = 0
    playlists = { 'next': True }
    while playlists['next']:
        playlists = spotify.user_playlists(username, limit=50, offset=offset)
        offset += len(playlists["items"])
        for playlist in playlists['items']:
            debug_print(f'found playlist {playlist["name"]}')

            # defense against taking another user's playlist that you have liked
            # not sure if this is even possible but why not
            if playlist['owner']['id'] != username:
                continue

            # only want to request the playlists once, so need to check
            # for the log playlist and the rolling playlist here and remember
            # the log playlist id
            if playlist['name'] == playlist_name:
                return playlist
    
    # yell if the playlist doesn't exist
    raise NameError(f'Error: could not find playlist with name \"{playlist_name}\"')
