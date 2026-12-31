"""Zero-dependency API adapters for YouTube Shorts, Bluesky, Instagram, Threads, Pinterest, TikTok Inbox."""

from __future__ import annotations

import base64
import datetime as dt
import json
import re
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .http_utils import (
    HttpError,
    build_multipart_form,
    env_bool,
    env_str,
    http_json,
    http_request,
)
from .state import DayItem


@dataclass
class PublishResult:
    status: str  # "published" | "scheduled" | "draft_uploaded"
    remote_id: str
    url: str = ""
    scheduled_for: str = ""
    note: str = ""


# =============================================================================
# 1. YouTube Shorts (YouTube Data API v3, native publishAt scheduling)
# =============================================================================

def youtube_configured() -> bool:
    return bool(env_str("YT_CLIENT_ID") and env_str("YT_CLIENT_SECRET") and env_str("YT_REFRESH_TOKEN"))


def _youtube_access_token() -> str:
    resp = http_json(
        "POST",
        "https://oauth2.googleapis.com/token",
        form_body={
            "client_id": env_str("YT_CLIENT_ID"),
            "client_secret": env_str("YT_CLIENT_SECRET"),
            "refresh_token": env_str("YT_REFRESH_TOKEN"),
            "grant_type": "refresh_token",
        },
        timeout=30,
    )
    token = resp.get("access_token", "")
    if not token:
        raise RuntimeError(f"YouTube OAuth refresh failed: {resp}")
    return token


def publish_youtube(item: DayItem, video_path: Path) -> PublishResult:
    token = _youtube_access_token()
    now_utc = dt.datetime.now(dt.timezone.utc)
    target_dt = dt.datetime.fromisoformat(item.publish_datetime_utc.replace("Z", "+00:00"))
    is_future = target_dt > (now_utc + dt.timedelta(minutes=15))

    status_block: dict[str, Any] = {
        "privacyStatus": "private" if is_future else "public",
        "selfDeclaredMadeForKids": item.made_for_kids,
    }
    if is_future:
        status_block["publishAt"] = item.publish_datetime_utc

    metadata = {
        "snippet": {
            "title": item.yt_title[:100],
            "description": item.yt_description,
            "tags": item.yt_tags,
            "categoryId": item.category_id or "1",
        },
        "status": status_block,
    }

    file_size = video_path.stat().st_size
    init_status, init_headers, _ = http_request(
        "POST",
        "https://www.googleapis.com/upload/youtube/v3/videos",
        params={"uploadType": "resumable", "part": "snippet,status"},
        headers={
            "Authorization": f"Bearer {token}",
            "X-Upload-Content-Length": str(file_size),
            "X-Upload-Content-Type": "video/mp4",
        },
        json_body=metadata,
        timeout=60,
    )
    if init_status not in (200, 201):
        raise RuntimeError(f"YouTube resumable init returned HTTP {init_status}")

    upload_url = init_headers.get("location")
    if not upload_url:
        raise RuntimeError("YouTube resumable init did not return a Location header")

    # Upload in 8 MB chunks (YouTube requires multiples of 256 KB)
    chunk_size = 8 * 1024 * 1024
    offset = 0
    resp_data = b""
    with video_path.open("rb") as fh:
        while offset < file_size:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            end = offset + len(chunk) - 1
            try:
                status, _, body = http_request(
                    "PUT",
                    upload_url,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "video/mp4",
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {offset}-{end}/{file_size}",
                    },
                    raw_body=chunk,
                    timeout=300,
                    retries=3,
                )
                if status in (200, 201):
                    resp_data = body
                    break
            except HttpError as exc:
                # 308 Resume Incomplete is expected between chunks in Google resumable uploads
                if exc.status == 308:
                    offset = end + 1
                    continue
                raise
            offset = end + 1

    if not resp_data:
        raise RuntimeError("YouTube upload finished without returning video JSON")

    video_obj = json.loads(resp_data.decode("utf-8"))
    video_id = video_obj.get("id", "")
    if not video_id:
        raise RuntimeError(f"YouTube upload response missing video id: {video_obj}")

    note = ""
    playlist_id = env_str("YT_PLAYLIST_ID")
    if playlist_id:
        try:
            http_json(
                "POST",
                "https://www.googleapis.com/youtube/v3/playlistItems",
                params={"part": "snippet"},
                headers={"Authorization": f"Bearer {token}"},
                json_body={
                    "snippet": {
                        "playlistId": playlist_id,
                        "resourceId": {"kind": "youtube#video", "videoId": video_id},
                    }
                },
                timeout=30,
            )
            note = f"added to playlist {playlist_id}"
        except Exception as exc:  # noqa: BLE001 — never lose video_id if playlist fails
            note = f"playlist insert skipped: {exc}"

    return PublishResult(
        status="scheduled" if is_future else "published",
        remote_id=video_id,
        url=f"https://youtube.com/shorts/{video_id}",
        scheduled_for=item.publish_datetime_utc if is_future else "",
        note=note,
    )


# =============================================================================
# 2. Bluesky (AT Protocol direct video upload + UTF-8 byte-offset facets)
# =============================================================================

def bluesky_configured() -> bool:
    return bool(env_str("BSKY_HANDLE") and env_str("BSKY_APP_PASSWORD"))


def _build_bluesky_facets(text: str) -> list[dict[str, Any]]:
    """Create UTF-8 byte-indexed facets for hashtags and URLs so they are clickable on Bluesky."""
    facets: list[dict[str, Any]] = []
    encoded = text.encode("utf-8")

    # Map character index -> UTF-8 byte offset
    char_to_byte: list[int] = []
    byte_pos = 0
    for ch in text:
        char_to_byte.append(byte_pos)
        byte_pos += len(ch.encode("utf-8"))
    char_to_byte.append(len(encoded))

    # Hashtags: (#tag) not preceded by word char
    for match in re.finditer(r"(?:^|(?<=\s))(#[^\s#.,!?;:()\[\]{}]+)", text):
        tag_full = match.group(1)
        tag_value = tag_full[1:]
        if not tag_value or len(tag_value) > 64:
            continue
        start_b = char_to_byte[match.start(1)]
        end_b = char_to_byte[match.end(1)]
        facets.append(
            {
                "index": {"byteStart": start_b, "byteEnd": end_b},
                "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": tag_value}],
            }
        )

    # URLs
    for match in re.finditer(r"https?://[^\s<>()]+", text):
        url_str = match.group(0).rstrip(".,!?;:")
        start_b = char_to_byte[match.start(0)]
        end_b = char_to_byte[match.start(0) + len(url_str)]
        facets.append(
            {
                "index": {"byteStart": start_b, "byteEnd": end_b},
                "features": [{"$type": "app.bsky.richtext.facet#link", "uri": url_str}],
            }
        )

    facets.sort(key=lambda f: f["index"]["byteStart"])
    return facets


def _resolve_pds_endpoint(session: dict[str, Any]) -> str:
    did_doc = session.get("didDoc") or {}
    for svc in did_doc.get("service", []):
        if svc.get("id") == "#atproto_pds" or svc.get("type") == "AtprotoPersonalDataServer":
            endpoint = svc.get("serviceEndpoint", "")
            if endpoint:
                return endpoint.rstrip("/")
    return "https://bsky.social"


def publish_bluesky(
    item: DayItem,
    video_path: Path,
    aspect_ratio: tuple[int, int] | None = None,
) -> PublishResult:
    handle = env_str("BSKY_HANDLE")
    app_password = env_str("BSKY_APP_PASSWORD")

    session = http_json(
        "POST",
        "https://bsky.social/xrpc/com.atproto.server.createSession",
        json_body={"identifier": handle, "password": app_password},
        timeout=30,
    )
    did = session["did"]
    access_jwt = session["accessJwt"]
    resolved_handle = session.get("handle", handle)
    pds_url = _resolve_pds_endpoint(session)
    pds_host = urllib.parse.urlparse(pds_url).hostname or "bsky.social"

    # Mint short-lived service auth token for Bluesky video service
    exp = int(time.time()) + 1800
    svc_auth = http_json(
        "GET",
        f"{pds_url}/xrpc/com.atproto.server.getServiceAuth",
        headers={"Authorization": f"Bearer {access_jwt}"},
        params={
            "aud": f"did:web:{pds_host}",
            "lxm": "com.atproto.repo.uploadBlob",
            "exp": exp,
        },
        timeout=30,
    )
    service_token = svc_auth["token"]

    # Upload MP4 binary to video.bsky.app
    video_bytes = video_path.read_bytes()
    job_status: dict[str, Any]
    try:
        job_status = http_json(
            "POST",
            "https://video.bsky.app/xrpc/app.bsky.video.uploadVideo",
            params={"did": did, "name": video_path.name},
            headers={
                "Authorization": f"Bearer {service_token}",
                "Content-Type": "video/mp4",
                "Content-Length": str(len(video_bytes)),
            },
            raw_body=video_bytes,
            timeout=300,
        )
    except HttpError as exc:
        # 409 Conflict happens when the exact video was already uploaded; body includes jobId
        if exc.status == 409 and exc.body:
            job_status = json.loads(exc.body)
        else:
            raise

    # Poll until processing finishes and returns a blob reference
    blob = job_status.get("blob")
    job_id = job_status.get("jobId") or job_status.get("jobStatus", {}).get("jobId")
    deadline = time.time() + 300
    while not blob:
        if not job_id:
            raise RuntimeError(f"Bluesky upload returned neither blob nor jobId: {job_status}")
        if time.time() > deadline:
            raise RuntimeError(f"Bluesky video job {job_id} timed out after 300s")
        time.sleep(3)
        poll = http_json(
            "GET",
            "https://video.bsky.app/xrpc/app.bsky.video.getJobStatus",
            params={"jobId": job_id},
            headers={"Authorization": f"Bearer {service_token}"},
            timeout=30,
        )
        st = poll.get("jobStatus", poll)
        state = st.get("state", "")
        if st.get("blob"):
            blob = st["blob"]
            break
        if state == "JOB_STATE_FAILED":
            raise RuntimeError(f"Bluesky video processing failed: {st}")

    caption = item.reels_caption.strip()
    if len(caption) > 300:
        caption = caption[:297].rstrip() + "…"

    ar_w, ar_h = aspect_ratio if aspect_ratio else (item.width, item.height)
    record: dict[str, Any] = {
        "$type": "app.bsky.feed.post",
        "text": caption,
        "langs": ["en"],
        "createdAt": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "embed": {
            "$type": "app.bsky.embed.video",
            "video": blob,
            "alt": item.bluesky_alt,
            "aspectRatio": {"width": ar_w, "height": ar_h},
        },
    }
    facets = _build_bluesky_facets(caption)
    if facets:
        record["facets"] = facets

    created = http_json(
        "POST",
        f"{pds_url}/xrpc/com.atproto.repo.createRecord",
        headers={"Authorization": f"Bearer {access_jwt}"},
        json_body={
            "repo": did,
            "collection": "app.bsky.feed.post",
            "record": record,
        },
        timeout=30,
    )
    uri = created.get("uri", "")
    rkey = uri.rsplit("/", 1)[-1] if "/" in uri else ""
    post_url = f"https://bsky.app/profile/{resolved_handle}/post/{rkey}" if rkey else ""
    return PublishResult(status="published", remote_id=uri, url=post_url)


# =============================================================================
# 3. Instagram Reels (Meta Graph API v22.0 + Cloudflare R2 public URL)
# =============================================================================

def instagram_configured() -> bool:
    return bool(env_str("IG_USER_ID") and env_str("IG_ACCESS_TOKEN") and env_str("R2_PUBLIC_BASE_URL"))


def publish_instagram(item: DayItem, public_video_url: str) -> PublishResult:
    ig_user_id = env_str("IG_USER_ID")
    access_token = env_str("IG_ACCESS_TOKEN")
    share_to_feed = "true" if env_bool("IG_SHARE_TO_FEED", True) else "false"
    base = "https://graph.facebook.com/v22.0"

    create_resp = http_json(
        "POST",
        f"{base}/{ig_user_id}/media",
        form_body={
            "media_type": "REELS",
            "video_url": public_video_url,
            "caption": item.reels_caption,
            "share_to_feed": share_to_feed,
            "access_token": access_token,
        },
        timeout=60,
    )
    container_id = create_resp.get("id", "")
    if not container_id:
        raise RuntimeError(f"Instagram container creation failed: {create_resp}")

    # Poll until container finishes processing
    deadline = time.time() + 300
    while True:
        if time.time() > deadline:
            raise RuntimeError(f"Instagram container {container_id} timed out after 300s")
        time.sleep(5)
        st = http_json(
            "GET",
            f"{base}/{container_id}",
            params={"fields": "status_code,status", "access_token": access_token},
            timeout=30,
        )
        code = st.get("status_code", "")
        if code == "FINISHED":
            break
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram container {container_id} failed: {st}")

    pub_resp = http_json(
        "POST",
        f"{base}/{ig_user_id}/media_publish",
        form_body={"creation_id": container_id, "access_token": access_token},
        timeout=60,
    )
    media_id = pub_resp.get("id", "")
    if not media_id:
        raise RuntimeError(f"Instagram media_publish failed: {pub_resp}")

    permalink = ""
    try:
        info = http_json(
            "GET",
            f"{base}/{media_id}",
            params={"fields": "permalink", "access_token": access_token},
            timeout=30,
        )
        permalink = info.get("permalink", "")
    except Exception:  # noqa: BLE001
        pass

    return PublishResult(status="published", remote_id=media_id, url=permalink)


# =============================================================================
# 4. Threads (Threads API v1.0 + Cloudflare R2 public URL)
# =============================================================================

def threads_configured() -> bool:
    return bool(env_str("THREADS_USER_ID") and env_str("THREADS_ACCESS_TOKEN") and env_str("R2_PUBLIC_BASE_URL"))


def publish_threads(item: DayItem, public_video_url: str) -> PublishResult:
    user_id = env_str("THREADS_USER_ID")
    access_token = env_str("THREADS_ACCESS_TOKEN")
    base = "https://graph.threads.net/v1.0"

    caption = item.reels_caption.strip()
    if len(caption) > 500:
        caption = caption[:497].rstrip() + "…"

    create_resp = http_json(
        "POST",
        f"{base}/{user_id}/threads",
        form_body={
            "media_type": "VIDEO",
            "video_url": public_video_url,
            "text": caption,
            "access_token": access_token,
        },
        timeout=60,
    )
    container_id = create_resp.get("id", "")
    if not container_id:
        raise RuntimeError(f"Threads container creation failed: {create_resp}")

    deadline = time.time() + 300
    while True:
        if time.time() > deadline:
            raise RuntimeError(f"Threads container {container_id} timed out after 300s")
        time.sleep(5)
        st = http_json(
            "GET",
            f"{base}/{container_id}",
            params={"fields": "status,error_message", "access_token": access_token},
            timeout=30,
        )
        status = st.get("status", "")
        if status == "FINISHED":
            break
        if status in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Threads container {container_id} failed: {st}")

    pub_resp = http_json(
        "POST",
        f"{base}/{user_id}/threads_publish",
        form_body={"creation_id": container_id, "access_token": access_token},
        timeout=60,
    )
    post_id = pub_resp.get("id", "")
    if not post_id:
        raise RuntimeError(f"Threads publish failed: {pub_resp}")

    permalink = ""
    try:
        info = http_json(
            "GET",
            f"{base}/{post_id}",
            params={"fields": "permalink", "access_token": access_token},
            timeout=30,
        )
        permalink = info.get("permalink", "")
    except Exception:  # noqa: BLE001
        pass

    return PublishResult(status="published", remote_id=post_id, url=permalink)


# =============================================================================
# 5. Pinterest (API v5 — Standard Access)
# =============================================================================

def pinterest_api_enabled() -> bool:
    return (
        env_str("PINTEREST_MODE", "manual").lower() == "api"
        and bool(
            env_str("PINTEREST_APP_ID")
            and env_str("PINTEREST_APP_SECRET")
            and env_str("PINTEREST_REFRESH_TOKEN")
            and env_str("PINTEREST_BOARD_ID")
        )
    )


def _pinterest_access_token() -> str:
    app_id = env_str("PINTEREST_APP_ID")
    app_secret = env_str("PINTEREST_APP_SECRET")
    basic = base64.b64encode(f"{app_id}:{app_secret}".encode("utf-8")).decode("ascii")
    resp = http_json(
        "POST",
        "https://api.pinterest.com/v5/oauth/token",
        headers={"Authorization": f"Basic {basic}"},
        form_body={
            "grant_type": "refresh_token",
            "refresh_token": env_str("PINTEREST_REFRESH_TOKEN"),
        },
        timeout=30,
    )
    token = resp.get("access_token", "")
    if not token:
        raise RuntimeError(f"Pinterest OAuth refresh failed: {resp}")
    return token


def publish_pinterest(item: DayItem, video_path: Path, link_url: str = "") -> PublishResult:
    token = _pinterest_access_token()
    auth_hdr = {"Authorization": f"Bearer {token}"}

    # Step 1: Register video upload
    reg = http_json(
        "POST",
        "https://api.pinterest.com/v5/media",
        headers=auth_hdr,
        json_body={"media_type": "video"},
        timeout=30,
    )
    media_id = reg.get("media_id", "")
    upload_url = reg.get("upload_url", "")
    upload_params = reg.get("upload_parameters") or {}
    if not (media_id and upload_url):
        raise RuntimeError(f"Pinterest media registration failed: {reg}")

    # Step 2: Upload MP4 via multipart/form-data to S3 URL
    ctype, payload = build_multipart_form(
        {str(k): str(v) for k, v in upload_params.items()},
        file_field="file",
        file_path=video_path,
        content_type="video/mp4",
    )
    http_request(
        "POST",
        upload_url,
        headers={"Content-Type": ctype, "Content-Length": str(len(payload))},
        raw_body=payload,
        timeout=300,
        retries=2,
    )

    # Step 3: Poll processing status
    deadline = time.time() + 300
    while True:
        if time.time() > deadline:
            raise RuntimeError(f"Pinterest media {media_id} timed out after 300s")
        time.sleep(5)
        st = http_json(
            "GET",
            f"https://api.pinterest.com/v5/media/{media_id}",
            headers=auth_hdr,
            timeout=30,
        )
        status = st.get("status", "")
        if status == "succeeded":
            break
        if status == "failed":
            raise RuntimeError(f"Pinterest media {media_id} processing failed: {st}")

    # Step 4: Create Video Pin
    pin_payload: dict[str, Any] = {
        "board_id": env_str("PINTEREST_BOARD_ID"),
        "title": item.clean_title[:100],
        "description": item.reels_caption[:500],
        "media_source": {
            "source_type": "video_id",
            "media_id": media_id,
            "cover_image_key_frame_time": 1,
        },
    }
    pin_link = link_url or env_str("PINTEREST_FALLBACK_LINK")
    if pin_link:
        pin_payload["link"] = pin_link

    pin = http_json(
        "POST",
        "https://api.pinterest.com/v5/pins",
        headers=auth_hdr,
        json_body=pin_payload,
        timeout=60,
    )
    pin_id = pin.get("id", "")
    if not pin_id:
        raise RuntimeError(f"Pinterest pin creation failed: {pin}")

    return PublishResult(
        status="published",
        remote_id=pin_id,
        url=f"https://www.pinterest.com/pin/{pin_id}/",
    )


# =============================================================================
# 6. TikTok Inbox Drafts (Optional when TIKTOK_MODE=inbox)
# =============================================================================

def tiktok_inbox_enabled() -> bool:
    return (
        env_str("TIKTOK_MODE", "manual_studio").lower() == "inbox"
        and bool(
            env_str("TIKTOK_CLIENT_KEY")
            and env_str("TIKTOK_CLIENT_SECRET")
            and env_str("TIKTOK_REFRESH_TOKEN")
        )
    )


def _tiktok_access_token() -> str:
    resp = http_json(
        "POST",
        "https://open.tiktokapis.com/v2/oauth/token/",
        form_body={
            "client_key": env_str("TIKTOK_CLIENT_KEY"),
            "client_secret": env_str("TIKTOK_CLIENT_SECRET"),
            "grant_type": "refresh_token",
            "refresh_token": env_str("TIKTOK_REFRESH_TOKEN"),
        },
        timeout=30,
    )
    token = resp.get("access_token", "")
    if not token:
        raise RuntimeError(f"TikTok OAuth refresh failed: {resp}")
    return token


def publish_tiktok_inbox(item: DayItem, video_path: Path) -> PublishResult:
    """Upload MP4 to TikTok Inbox / Drafts (scope: video.upload, no Direct Post Audit needed)."""
    token = _tiktok_access_token()
    data = video_path.read_bytes()
    size = len(data)
    # Single chunk works cleanly for files <= 64 MB (our max clip is 43.7 MB)
    init_resp = http_json(
        "POST",
        "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/",
        headers={"Authorization": f"Bearer {token}"},
        json_body={
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": size,
                "total_chunk_count": 1,
            }
        },
        timeout=60,
    )
    err = init_resp.get("error") or {}
    if err.get("code") not in (None, "", "ok"):
        raise RuntimeError(f"TikTok Inbox init error: {init_resp}")

    payload_data = init_resp.get("data") or {}
    publish_id = payload_data.get("publish_id", "")
    upload_url = payload_data.get("upload_url", "")
    if not (publish_id and upload_url):
        raise RuntimeError(f"TikTok Inbox init missing upload_url/publish_id: {init_resp}")

    http_request(
        "PUT",
        upload_url,
        headers={
            "Content-Type": "video/mp4",
            "Content-Length": str(size),
            "Content-Range": f"bytes 0-{size - 1}/{size}",
        },
        raw_body=data,
        timeout=300,
        retries=2,
    )

    return PublishResult(
        status="draft_uploaded",
        remote_id=publish_id,
        note="Uploaded to TikTok Inbox/Drafts — paste tiktok_caption in app and tap Post",
    )
