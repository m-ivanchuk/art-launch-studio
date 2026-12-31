"""Pure-Python Cloudflare R2 (S3-compatible AWS SigV4) client."""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

from .http_utils import HttpError, env_str, http_request


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret: str, date_stamp: str, region: str = "auto", service: str = "s3") -> bytes:
    k_date = _sign(("AWS4" + secret).encode("utf-8"), date_stamp)
    k_region = _sign(k_date, region)
    k_service = _sign(k_region, service)
    return _sign(k_service, "aws4_request")


class R2Client:
    """Minimal, zero-dependency Cloudflare R2 client using AWS Signature Version 4."""

    def __init__(
        self,
        account_id: str,
        access_key_id: str,
        secret_access_key: str,
        bucket: str,
        public_base_url: str = "",
        key_prefix: str = "videos",
    ):
        self.account_id = account_id.strip()
        self.access_key_id = access_key_id.strip()
        self.secret_access_key = secret_access_key.strip()
        self.bucket = bucket.strip()
        self.public_base_url = public_base_url.strip().rstrip("/")
        self.key_prefix = key_prefix.strip().strip("/")
        self.host = f"{self.account_id}.r2.cloudflarestorage.com"
        self.region = "auto"

    @classmethod
    def from_env(cls) -> "R2Client | None":
        account_id = env_str("R2_ACCOUNT_ID")
        access_key = env_str("R2_ACCESS_KEY_ID")
        secret_key = env_str("R2_SECRET_ACCESS_KEY")
        bucket = env_str("R2_BUCKET", "my-art-project-media")
        public_base = env_str("R2_PUBLIC_BASE_URL")
        key_prefix = env_str("R2_KEY_PREFIX", "videos")
        if not (account_id and access_key and secret_key and bucket):
            return None
        return cls(account_id, access_key, secret_key, bucket, public_base, key_prefix)

    def object_key(self, filename: str) -> str:
        name = Path(filename).name
        return f"{self.key_prefix}/{name}" if self.key_prefix else name

    def public_url(self, filename: str) -> str:
        if not self.public_base_url:
            raise RuntimeError("R2_PUBLIC_BASE_URL is not configured")
        key = self.object_key(filename)
        encoded = urllib.parse.quote(key, safe="/")
        return f"{self.public_base_url}/{encoded}"

    def _signed_request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, str] | None = None,
        payload: bytes = b"",
        extra_headers: dict[str, str] | None = None,
        timeout: int = 300,
    ) -> tuple[int, dict[str, str], bytes]:
        now = dt.datetime.now(dt.timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")

        payload_hash = hashlib.sha256(payload).hexdigest()
        canonical_uri = urllib.parse.quote(path, safe="/-_.~")

        query_pairs = sorted((k, v) for k, v in (query or {}).items())
        canonical_query = "&".join(
            f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}"
            for k, v in query_pairs
        )

        headers: dict[str, str] = {
            "host": self.host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if extra_headers:
            for k, v in extra_headers.items():
                headers[k.lower()] = v.strip()

        sorted_header_keys = sorted(headers.keys())
        canonical_headers = "".join(f"{k}:{headers[k]}\n" for k in sorted_header_keys)
        signed_headers = ";".join(sorted_header_keys)

        canonical_request = "\n".join(
            [
                method.upper(),
                canonical_uri,
                canonical_query,
                canonical_headers,
                signed_headers,
                payload_hash,
            ]
        )

        credential_scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                credential_scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )

        sig_key = _signing_key(self.secret_access_key, date_stamp, self.region, "s3")
        signature = hmac.new(sig_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

        auth_header = (
            f"AWS4-HMAC-SHA256 Credential={self.access_key_id}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )

        req_headers = {k: v for k, v in headers.items() if k != "host"}
        req_headers["Authorization"] = auth_header

        url = f"https://{self.host}{canonical_uri}"
        if canonical_query:
            url = f"{url}?{canonical_query}"

        return http_request(
            method,
            url,
            headers=req_headers,
            raw_body=payload if method.upper() in ("PUT", "POST") else None,
            timeout=timeout,
            retries=3,
        )

    def list_objects(self, prefix: str | None = None) -> dict[str, int]:
        """Return {object_key: size_bytes} for all objects under prefix."""
        pfx = self.key_prefix if prefix is None else prefix
        results: dict[str, int] = {}
        token: str | None = None

        while True:
            query: dict[str, str] = {"list-type": "2", "max-keys": "1000"}
            if pfx:
                query["prefix"] = pfx
            if token:
                query["continuation-token"] = token

            _, _, body = self._signed_request("GET", f"/{self.bucket}", query=query, timeout=60)
            root = ET.fromstring(body)
            ns = ""
            if root.tag.startswith("{"):
                ns = root.tag.split("}")[0] + "}"

            for item in root.findall(f"{ns}Contents"):
                key_el = item.find(f"{ns}Key")
                size_el = item.find(f"{ns}Size")
                if key_el is not None and key_el.text and size_el is not None and size_el.text:
                    results[key_el.text] = int(size_el.text)

            is_trunc = root.find(f"{ns}IsTruncated")
            next_tok = root.find(f"{ns}NextContinuationToken")
            if is_trunc is not None and is_trunc.text == "true" and next_tok is not None and next_tok.text:
                token = next_tok.text
            else:
                break

        return results

    def head_object(self, key: str) -> int | None:
        """Return object size in bytes if present, or None if 404."""
        try:
            _, headers, _ = self._signed_request("HEAD", f"/{self.bucket}/{key}", timeout=30)
            return int(headers.get("content-length", "0"))
        except HttpError as exc:
            if exc.status == 404:
                return None
            raise

    def put_file(self, local_path: Path, key: str | None = None, content_type: str = "video/mp4") -> str:
        """Upload a local file to R2 and return its object key."""
        obj_key = key or self.object_key(local_path.name)
        data = local_path.read_bytes()
        self._signed_request(
            "PUT",
            f"/{self.bucket}/{obj_key}",
            payload=data,
            extra_headers={
                "content-type": content_type,
                "cache-control": "public, max-age=31536000, immutable",
            },
            timeout=600,
        )
        return obj_key
