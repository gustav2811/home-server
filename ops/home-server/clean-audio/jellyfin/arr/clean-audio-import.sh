#!/bin/bash
# "Import Using Script" for Sonarr and Radarr. Runs inside their containers, for every import, for everyone.
#
# It only takes the ready tag off what is about to change, leaves a marker for the reconciler, and hands the
# move back to the app. Whatever goes wrong, it says DeferMove and exits 0: any other ending would fail the
# import for the whole household. So no "set -e", and every wait has a limit.
#
# The linuxserver images have bash, curl and jq but no Python. .NET passes the variable names in lower case.
#
# Settings: clean-audio-import.conf beside this script. Markers: the "imports" folder of the state folder,
# mounted into the container and writable for it. Markers use Jellyfin's view of the paths, which is the same
# as the app's here (/media/movies, /media/series).

done_() {
  trap - EXIT
  echo "[MoveStatus] DeferMove"
  exit 0
}
trap done_ EXIT
trap 'exit 0' HUP INT TERM  # and then EXIT

say() { echo "clean-audio: $*" >&2; }

[ -n "${sonarr_eventtype:-}${radarr_eventtype:-}${Sonarr_EventType:-}${Radarr_EventType:-}" ] && {
  say "called for an event (such as Test), not an import: nothing to do"; exit 0; }

source_path=${1:-${sonarr_sourcepath:-${radarr_sourcepath:-}}}
destination=${2:-${sonarr_destinationpath:-${radarr_destinationpath:-${Sonarr_DestinationPath:-${Radarr_DestinationPath:-}}}}}
if [ -n "${radarr_movie_path:-${Radarr_Movie_Path:-}}" ]; then
  app=radarr folder=${radarr_movie_path:-$Radarr_Movie_Path}
else
  app=sonarr folder=${sonarr_series_path:-${Sonarr_Series_Path:-}}
fi
folder=${folder%/}
[ -n "$folder" ] && [ -n "$destination" ] || { say "no folder or destination in the environment: nothing to do"; exit 0; }

# ---------- settings: KEY=VALUE lines, read rather than run ----------
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)
conf=${CLEAN_AUDIO_IMPORT_CONF:-$here/clean-audio-import.conf}
JELLYFIN_URL= API_KEY_FILE= MARKERS=$here/imports READY_TAG=clean-ready MAX_SECONDS=20
if [ -r "$conf" ]; then
  while IFS='=' read -r name value || [ -n "$name" ]; do
    value=${value%$'\r'}
    case $name in
      JELLYFIN_URL|API_KEY_FILE|MARKERS|READY_TAG|MAX_SECONDS) printf -v "$name" '%s' "$value" ;;
    esac
  done < "$conf"
else
  say "no settings at $conf"
fi
[[ $MAX_SECONDS =~ ^[1-9][0-9]?$ ]] || MAX_SECONDS=20

# ---------- 1. the marker, first, so that it exists even when Jellyfin can't be reached ----------
marker="$MARKERS/$(date +%s)-$$-$RANDOM.json"
if timeout 5 jq -n --arg app "$app" --arg folder "$folder" --arg destination "$destination" --arg source "$source_path" \
     '{schema: 1, app: $app, folder: $folder, destination: $destination, source: $source}' > "$marker.tmp" 2>/dev/null \
   && mv "$marker.tmp" "$marker" 2>/dev/null; then
  timeout 5 sync "$marker" "$MARKERS" 2>/dev/null
else
  rm -f "$marker.tmp" 2>/dev/null
  say "couldn't write a marker in $MARKERS"
fi

# ---------- 2. take the ready tag off ----------
[ -n "$JELLYFIN_URL" ] && [ -r "$API_KEY_FILE" ] || { say "no Jellyfin address or API key: left to the reconciler"; exit 0; }
read -r token < "$API_KEY_FILE"

ask() {  # ask METHOD PATH [JSON] -> body on stdout; fails on an error, or when time is up
  local left=$((MAX_SECONDS - SECONDS))
  [ "$left" -gt 0 ] || return 28
  [ "$left" -le 8 ] || left=8
  # The key goes through a file descriptor, so that it isn't in the process list.
  curl -fsS --noproxy '*' --connect-timeout 3 --max-time "$left" -X "$1" -K <(printf 'header = "Authorization: MediaBrowser Token=\\"%s\\""\n' "$token") \
    -H 'Content-Type: application/json' ${3+--data-binary @-} "${JELLYFIN_URL%/}/$2" <<< "${3-}"
}

# Everything tagged: the film or series itself, its seasons, and any item whose file is being replaced. Finished
# episodes keep theirs. The edit call replaces the whole item, so these are all the fields it would wipe.
types=Movie,Series,Season,Episode
[ "$app" = radarr ] && types=Movie
tag=$(jq -rn --arg t "$READY_TAG" '$t | @uri')
found=$(ask GET "Items?Recursive=true&CollapseBoxSetItems=false&EnableImages=false&IncludeItemTypes=$types&Tags=$tag&Fields=Path,Tags,Settings,Overview,OriginalTitle,CustomRating,SpecialEpisodeNumbers,MediaSources") \
  || { say "Jellyfin can't be reached: left to the reconciler"; exit 0; }
edits=$(jq -c --arg folder "$folder" --arg destination "$destination" --arg tag "$READY_TAG" '
  def under: . == $folder or startswith($folder + "/");
  [.Items[] | . as $i | ([.Path, (.MediaSources // [])[].Path] | map(strings)) as $paths
   | select(if .Type == "Episode" then ($paths | any(. == $destination)) else ($paths | any(under)) end)]
  | sort_by({Series: 0, Movie: 0, Season: 1}[.Type] // 2) | .[]
  | {Id, body: ((with_entries(select(.value != null and (.key | IN("Name", "ForcedSortName", "OriginalTitle",
      "OriginalLanguage", "CriticRating", "CommunityRating", "IndexNumber", "ParentIndexNumber", "Overview",
      "AirsAfterSeasonNumber", "AirsBeforeEpisodeNumber", "AirsBeforeSeasonNumber", "EndDate", "PremiereDate",
      "ProductionYear", "OfficialRating", "CustomRating", "PreferredMetadataCountryCode", "PreferredMetadataLanguage",
      "DisplayOrder", "AspectRatio", "LockData", "RunTimeTicks", "Video3DFormat", "Album", "Status")))))
    + {Tags: (.Tags - [$tag])})}' <<< "$found" 2>/dev/null) \
  || { say "Jellyfin's answer made no sense: left to the reconciler"; exit 0; }

while IFS= read -r edit; do
  [ -n "$edit" ] || continue
  id=$(jq -r .Id <<< "$edit")
  if ask POST "Items/$id" "$(jq -c .body <<< "$edit")" > /dev/null; then
    say "hid item $id"  # never a title: the app reads this output too, line by line
  else
    say "couldn't hide item $id: left to the reconciler"
  fi
done <<< "$edits"
exit 0
