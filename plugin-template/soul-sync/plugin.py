#!/usr/bin/env python3
"""Nightingale data-source plugin for a SoulSync instance."""

import base64
import json
import math
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path, PurePosixPath

API_TIMEOUT_SECONDS = 30
DOWNLOAD_TIMEOUT_SECONDS = 55 * 60
POLL_INTERVAL_SECONDS = 5
MAX_API_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_REF_PAYLOAD_BYTES = 8192
MAX_REF_CHARS = 512
DEFAULTS = {
    "base_url": "",
    "api_key": "",
    "soul_sync_path_prefix": "",
    "nightingale_path_prefix": "",
    "audio_format": "flac",
}


class SoulSyncError(RuntimeError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def emit(message):
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _api_error_message(payload):
    if not isinstance(payload, dict):
        return "SoulSync returned an invalid response"
    error = payload.get("error")
    if isinstance(error, dict):
        message = error.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()[:500]
    if isinstance(error, str) and error.strip():
        return error.strip()[:500]
    return "SoulSync request failed"


def encode_ref(track):
    packed = dict(track)
    if len(str(packed.get("cover_url") or "")) > 200:
        packed["cover_url"] = None
    encoded = base64.urlsafe_b64encode(
        zlib.compress(json.dumps(packed, ensure_ascii=False, separators=(",", ":")).encode())
    ).decode("ascii").rstrip("=")
    ref_id = "ss1:" + encoded
    if len(ref_id) > MAX_REF_CHARS and packed.get("cover_url"):
        packed["cover_url"] = None
        encoded = base64.urlsafe_b64encode(
            zlib.compress(
                json.dumps(packed, ensure_ascii=False, separators=(",", ":")).encode()
            )
        ).decode("ascii").rstrip("=")
        ref_id = "ss1:" + encoded
    if len(ref_id) > MAX_REF_CHARS:
        raise SoulSyncError("SoulSync track metadata is too large to reference")
    return ref_id


def decode_ref(ref_id):
    if not isinstance(ref_id, str) or not ref_id.startswith("ss1:"):
        raise SoulSyncError("invalid SoulSync reference")
    encoded = ref_id[4:]
    try:
        padded = encoded + ("=" * (-len(encoded) % 4))
        compressed = base64.urlsafe_b64decode(padded)
        decoder = zlib.decompressobj()
        decoded = decoder.decompress(compressed, MAX_REF_PAYLOAD_BYTES + 1)
        if (
            len(decoded) > MAX_REF_PAYLOAD_BYTES
            or decoder.unconsumed_tail
            or decoder.unused_data
            or not decoder.eof
        ):
            raise ValueError("invalid or oversized SoulSync reference")
        value = json.loads(decoded.decode("utf-8"))
    except (ValueError, zlib.error, UnicodeDecodeError) as error:
        raise SoulSyncError("invalid SoulSync reference") from error
    if not isinstance(value, dict):
        raise SoulSyncError("invalid SoulSync reference")
    for key in ("id", "title", "artist"):
        if not isinstance(value.get(key), str) or not value[key].strip():
            raise SoulSyncError("invalid SoulSync reference")
    return value


def _clean_text(value, max_length=150):
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:max_length] if value else None


def _artists(value):
    if not isinstance(value, list):
        return None
    names = []
    for artist in value:
        name = artist if isinstance(artist, str) else (
            artist.get("name") if isinstance(artist, dict) else None
        )
        name = _clean_text(name)
        if name and name not in names:
            names.append(name)
    return ", ".join(names) if names else None


def _track_result(track, audio_format):
    if not isinstance(track, dict):
        return None
    track_id = _clean_text(track.get("id"), 128)
    title = _clean_text(track.get("name"))
    artist = _artists(track.get("artists"))
    duration_ms = track.get("duration_ms")
    if (
        not track_id
        or not title
        or not artist
        or isinstance(duration_ms, bool)
        or not isinstance(duration_ms, (int, float))
        or duration_ms > 86_400_000
        or not math.isfinite(duration_ms)
        or duration_ms <= 0
    ):
        return None
    album_value = track.get("album")
    album = _clean_text(album_value if isinstance(album_value, str) else (
        album_value.get("name") if isinstance(album_value, dict) else None
    ))
    image_url = _clean_text(track.get("image_url"), 2048)
    if image_url:
        try:
            parsed = urllib.parse.urlsplit(image_url)
        except ValueError:
            image_url = None
        if image_url and (parsed.scheme not in ("http", "https") or not parsed.netloc):
            image_url = None
    packed = {
        "id": track_id,
        "title": title,
        "artist": artist,
        "album": album,
        "duration_ms": int(duration_ms),
        "cover_url": image_url,
    }
    return {
        "ref_id": encode_ref(packed),
        "title": title,
        "artist": artist,
        "album": album,
        "genre": None,
        "duration_secs": float(duration_ms) / 1000,
        "is_video": False,
        "cover_url": image_url,
        "container": audio_format,
    }


def _copy_shared_path(file_path, soul_sync_prefix, nightingale_prefix):
    source = PurePosixPath(file_path)
    destination_root = Path(nightingale_prefix)
    if not source.is_absolute():
        raise SoulSyncError("SoulSync returned a non-absolute music file path")
    soul_sync_root = PurePosixPath(soul_sync_prefix)
    if not soul_sync_root.is_absolute() or not destination_root.is_absolute():
        raise SoulSyncError("both music path prefixes must be absolute paths")
    if ".." in source.parts or ".." in soul_sync_root.parts:
        raise SoulSyncError("SoulSync file path is outside the configured music path prefix")
    destination_root = destination_root.resolve(strict=False)
    try:
        relative = source.relative_to(soul_sync_root)
    except ValueError as error:
        raise SoulSyncError(
            "SoulSync file path is outside the configured SoulSync music path prefix"
        ) from error
    destination = (destination_root / Path(*relative.parts)).resolve(strict=False)
    try:
        destination.relative_to(destination_root)
    except ValueError as error:
        raise SoulSyncError(
            "SoulSync file path resolves outside the configured Nightingale music path prefix"
        ) from error
    return destination


class Plugin:
    def __init__(self):
        self.config = {}

    def setting(self, key):
        value = self.config.get(key, DEFAULTS[key])
        return DEFAULTS[key] if value is None else value

    def audio_format(self):
        value = self.setting("audio_format")
        if value not in ("flac", "mp3"):
            raise SoulSyncError("cached audio format must be flac or mp3")
        return value

    def api_url(self, path, query=None):
        base_url = str(self.setting("base_url")).strip().rstrip("/")
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise SoulSyncError("configure a valid SoulSync URL using http or https")
        if parsed.username or parsed.password:
            raise SoulSyncError("put the SoulSync API key in its secret setting, not the URL")
        url = base_url + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        return url

    def api_request(self, method, path, body=None, query=None):
        api_key = str(self.setting("api_key")).strip()
        if not api_key:
            raise SoulSyncError("configure the SoulSync API key in plugin settings")
        payload = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(
            self.api_url(path, query),
            data=payload,
            headers={
                "Accept": "application/json",
                "Authorization": "Bearer " + api_key,
                **({"Content-Type": "application/json"} if payload is not None else {}),
            },
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=API_TIMEOUT_SECONDS) as response:
                raw = response.read(MAX_API_RESPONSE_BYTES + 1)
                if len(raw) > MAX_API_RESPONSE_BYTES:
                    raise SoulSyncError("SoulSync response exceeds the 8 MiB limit")
                data = json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as error:
            raw = error.read(8192)
            try:
                message = _api_error_message(json.loads(raw.decode("utf-8")))
            except (UnicodeDecodeError, json.JSONDecodeError):
                message = "SoulSync returned an HTTP error"
            raise SoulSyncError(
                f"SoulSync API returned HTTP {error.code}: {message}", error.code
            ) from error
        except urllib.error.URLError as error:
            raise SoulSyncError(f"could not reach SoulSync: {error.reason}") from error
        except (TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as error:
            raise SoulSyncError(f"invalid or timed-out response from SoulSync: {error}") from error
        if not isinstance(data, dict):
            raise SoulSyncError("SoulSync returned an invalid response")
        if data.get("success") is False:
            raise SoulSyncError(_api_error_message(data))
        return data

    @staticmethod
    def response_data(response, key):
        data = response.get("data")
        if not isinstance(data, dict) or key not in data:
            raise SoulSyncError(f"SoulSync response is missing {key}")
        return data[key]

    def search(self, request):
        query = request.get("query")
        if not isinstance(query, str) or not query.strip():
            return {"results": []}
        limit = request.get("limit", 10)
        if isinstance(limit, bool) or not isinstance(limit, int):
            limit = 10
        limit = max(1, min(50, limit))
        response = self.api_request(
            "POST",
            "/api/v1/search/tracks",
            {"query": query.strip()[:300], "source": "spotify", "limit": limit},
        )
        tracks = self.response_data(response, "tracks")
        if not isinstance(tracks, list):
            raise SoulSyncError("SoulSync search returned an invalid track list")
        results = []
        for track in tracks:
            try:
                result = _track_result(track, self.audio_format())
            except SoulSyncError:
                continue
            if result is not None:
                results.append(result)
            if len(results) >= limit:
                break
        return {"results": results}

    def resolve(self, ref_id):
        track = decode_ref(ref_id)
        result = _track_result(
            {
                "id": track["id"],
                "name": track["title"],
                "artists": [track["artist"]],
                "album": track.get("album"),
                "duration_ms": track.get("duration_ms"),
                "image_url": track.get("cover_url"),
            },
            self.audio_format(),
        )
        if result is None:
            raise SoulSyncError("invalid SoulSync reference")
        result["ref_id"] = ref_id
        return {"result": result}

    def library_tracks(self, track):
        response = self.api_request(
            "GET",
            "/api/v1/library/tracks",
            query={
                "title": track["title"],
                "artist": track["artist"],
                "limit": 50,
                "fields": "title,artist_name,duration,spotify_track_id,file_path",
            },
        )
        tracks = self.response_data(response, "tracks")
        if not isinstance(tracks, list):
            raise SoulSyncError("SoulSync library lookup returned an invalid track list")
        expected_duration = track.get("duration_ms")
        for item in tracks:
            if not isinstance(item, dict):
                continue
            if str(item.get("title", "")).casefold() != track["title"].casefold():
                continue
            if str(item.get("artist_name", "")).casefold() != track["artist"].casefold():
                continue
            spotify_id = item.get("spotify_track_id")
            if spotify_id and spotify_id != track["id"]:
                continue
            duration = item.get("duration")
            if (
                isinstance(duration, (int, float))
                and not isinstance(duration, bool)
                and expected_duration
                and abs(duration - expected_duration) > 15000
            ):
                continue
            if isinstance(item.get("file_path"), str) and item["file_path"]:
                return item
        return None

    def download_tasks(self):
        response = self.api_request("GET", "/api/v1/downloads")
        tasks = self.response_data(response, "downloads")
        if not isinstance(tasks, list):
            raise SoulSyncError("SoulSync returned an invalid downloads list")
        return tasks

    def matching_task(self, tasks, track):
        matches = []
        for task in tasks:
            if not isinstance(task, dict):
                continue
            if str(task.get("track_name", "")).casefold() != track["title"].casefold():
                continue
            if str(task.get("artist_name", "")).casefold() != track["artist"].casefold():
                continue
            matches.append(task)
        if not matches:
            return None
        return max(
            matches,
            key=lambda task: (
                task.get("status_change_time")
                if isinstance(task.get("status_change_time"), (int, float))
                and not isinstance(task.get("status_change_time"), bool)
                else 0
            ),
        )

    def request_download(self, track):
        spotify_track = {
            "id": track["id"],
            "name": track["title"],
            "artists": [{"name": track["artist"]}],
            "album": {"name": track.get("album") or "Unknown Album"},
            "duration_ms": track.get("duration_ms"),
        }
        self.api_request(
            "POST",
            "/api/v1/wishlist",
            {
                "spotify_track_data": spotify_track,
                "source_type": "api",
            },
        )
        try:
            self.api_request(
                "POST",
                "/api/v1/wishlist/process",
                {"track_ids": [track["id"]]},
            )
        except SoulSyncError as error:
            if error.status != 409 or "already" not in str(error).casefold():
                raise

    def local_path(self, file_path):
        return _copy_shared_path(
            file_path,
            str(self.setting("soul_sync_path_prefix")).strip(),
            str(self.setting("nightingale_path_prefix")).strip(),
        )

    def materialize_file(self, source, destination, audio_format):
        if not source.is_file():
            raise SoulSyncError(
                "SoulSync found the track, but its file is not mounted in Nightingale. "
                "Share the music volume with both containers or configure the path prefixes."
            )
        destination = Path(destination)
        if not destination.is_absolute():
            raise SoulSyncError("Nightingale provided a non-absolute download destination")
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(destination.name + ".part")
        try:
            source_format = source.suffix.lower().lstrip(".")
            if source_format == audio_format:
                shutil.copyfile(source, temporary)
            else:
                codec = "flac" if audio_format == "flac" else "libmp3lame"
                args = [
                    "ffmpeg",
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    str(source),
                    "-vn",
                    "-c:a",
                    codec,
                ]
                if audio_format == "mp3":
                    args.extend(["-b:a", "320k"])
                args.extend(["-f", audio_format, str(temporary)])
                try:
                    completed = subprocess.run(
                        args,
                        capture_output=True,
                        text=True,
                        timeout=DOWNLOAD_TIMEOUT_SECONDS,
                        check=False,
                    )
                except FileNotFoundError as error:
                    raise SoulSyncError("Nightingale's bundled ffmpeg was not found") from error
                except subprocess.TimeoutExpired as error:
                    raise SoulSyncError("audio conversion timed out") from error
                if completed.returncode != 0:
                    detail = (completed.stderr or "ffmpeg conversion failed").strip()[-500:]
                    raise SoulSyncError(detail)
            os.replace(temporary, destination)
        finally:
            if temporary.exists():
                temporary.unlink()

    def download(self, ref_id, destination):
        track = decode_ref(ref_id)
        audio_format = self.audio_format()
        existing = self.library_tracks(track)
        if existing is None:
            self.request_download(track)
        else:
            emit({"event": "download_progress", "ref_id": ref_id, "pct": 10})

        deadline = time.monotonic() + DOWNLOAD_TIMEOUT_SECONDS
        last_progress = -1
        while time.monotonic() < deadline:
            existing = self.library_tracks(track)
            if existing is not None:
                source = self.local_path(existing["file_path"])
                emit({"event": "download_progress", "ref_id": ref_id, "pct": 97})
                self.materialize_file(source, destination, audio_format)
                emit({"event": "download_progress", "ref_id": ref_id, "pct": 100})
                return {"file_hash": "", "path": destination}

            task = self.matching_task(self.download_tasks(), track)
            if task is not None:
                status = str(task.get("status", "")).casefold()
                if status == "failed":
                    raise SoulSyncError(
                        str(task.get("error") or "SoulSync could not download this track")[:500]
                    )
                progress = task.get("progress")
                if isinstance(progress, (int, float)) and not isinstance(progress, bool):
                    pct = max(0, min(95, int(progress)))
                    if pct != last_progress:
                        emit({"event": "download_progress", "ref_id": ref_id, "pct": pct})
                        last_progress = pct
            time.sleep(POLL_INTERVAL_SECONDS)

        raise SoulSyncError(
            "SoulSync has not placed the requested track in its library before the 55-minute timeout"
        )

    def handle(self, request):
        verb = request.get("verb")
        if verb == "capabilities":
            return {"ok": True, "capabilities": ["search", "download"]}
        if verb == "health":
            self.api_request("GET", "/api/v1/system/status")
            return {"ok": True}
        if verb == "get_config":
            return {"ok": True, "config": self.config}
        if verb == "set_config":
            config = request.get("config")
            self.config = config if isinstance(config, dict) else {}
            return {"ok": True}
        if verb == "search":
            return {"ok": True, **self.search(request)}
        if verb == "resolve":
            return {"ok": True, **self.resolve(request.get("ref_id"))}
        if verb == "download":
            result = self.download(request.get("ref_id"), request.get("dest"))
            return {"ok": True, **result}
        return {"ok": False, "error": f"unsupported verb: {verb}"}


def main():
    plugin = Plugin()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            sys.stderr.write("SoulSync plugin: ignored invalid JSON request\n")
            sys.stderr.flush()
            continue
        if not isinstance(request, dict) or not isinstance(request.get("req_id"), int):
            continue
        try:
            response = plugin.handle(request)
        except Exception as error:
            response = {"ok": False, "error": str(error)[:500]}
        response["req_id"] = request["req_id"]
        emit(response)


if __name__ == "__main__":
    main()
