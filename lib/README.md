# Ye-Playa library

## Modules

| Module | Contents |
|---|---|
| `routing.py` | plugin URL to handler |
| `api.py` | Webshare API client, login, XML checks |
| `ui.py` | main menu, history, file info |
| `search_ui.py`, `series_ui.py`, `favorites_ui.py`, `random_movie_ui.py` | listings and dialogs |
| `playback.py`, `player.py` | play, download, queue; player callbacks |
| `parsing.py` | filename parsing, quality detection |
| `grouping.py` | series/movie grouping, deduplication |
| `keys.py` | canonical identity shared by state, favorites and cache |
| `search.py` | relevance scoring, accent folding |
| `language.py` | audio/subtitle language matching |
| `metadata.py` | video/audio/subtitle details of a file |
| `cache.py` | result cache, locked/atomic file IO, search history, random-played |
| `state.py` | watched and resume state (SQLite) |
| `favorites.py`, `movie_pool.py` | persisted favorites, random-movie pool |
| `wdqs.py` | Wikidata query client |
| `database.py` | experimental backup DB browsing |
| `changelog.py` | after-update changelog dialog |
| `utils.py`, `logging.py` | Kodi helpers, logging |

## Testing

See [tests/README.md](../tests/README.md).
