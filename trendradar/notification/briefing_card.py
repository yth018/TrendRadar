"""Upload the private mobile edition once, then send one WeCom news card per bot."""
import os
import re
import time
from pathlib import Path
from secrets import token_hex
from urllib.parse import urlsplit

import requests

from trendradar.core.config import limit_accounts, parse_multi_account_config
from trendradar.report.mobile import MobileBriefing

TTL = 7 * 24 * 60 * 60


def _storage():
    import boto3
    from botocore.config import Config

    if not all(os.environ.get("BRIEFING_S3_" + key) for key in
               ("ACCESS_KEY_ID", "SECRET_ACCESS_KEY", "REGION", "BUCKET")):
        raise ValueError("Missing private storage settings")
    endpoint = os.environ.get("BRIEFING_S3_ENDPOINT_URL") or None
    if endpoint and urlsplit(endpoint).scheme != "https":
        raise ValueError("HTTPS required")
    return boto3.client(
        "s3", endpoint_url=endpoint, region_name=os.environ["BRIEFING_S3_REGION"],
        aws_access_key_id=os.environ["BRIEFING_S3_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["BRIEFING_S3_SECRET_ACCESS_KEY"],
        config=Config(signature_version="s3v4", connect_timeout=8, read_timeout=20,
                      retries={"total_max_attempts": 2}),
    )


def verify(url, data, mime):
    response = requests.get(url, allow_redirects=False, timeout=15)
    if (response.status_code != 200 or response.content != data
            or response.headers.get("Content-Type", "").split(";")[0] != mime
            or "attachment" in response.headers.get("Content-Disposition", "").lower()):
        raise ValueError("Unexpected object response")

def _publish_reader(briefing, base, token):
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?", base) or not token:
        raise ValueError("Expected HTTPS reader and upload token")
    verify(base + "/healthz", b"trendradar-reader OK\n", "text/plain")
    page = briefing.html.encode()
    response = requests.post(base + "/api/editions", data=page, timeout=30, allow_redirects=False,
                             headers={"Content-Type": "text/html; charset=utf-8",
                                      "Authorization": "Bearer " + token})
    if response.status_code != 201:
        raise ValueError("Reader refused upload")
    obj = response.json()
    if (not re.fullmatch(r"/read/[A-Za-z0-9_-]{43}", obj["page"])
            or not re.fullmatch(r"/cover/[A-Za-z0-9_-]{43}", obj["picture"])
            or abs(obj["expires"] - time.time() - TTL) > 120):
        raise ValueError("Invalid reader response")
    link, picture = base + obj["page"], base + obj["picture"]
    verify(link, page, "text/html")
    verify(picture, Path(__file__).parents[1].joinpath("report/briefing-cover.png").read_bytes(), "image/png")
    return briefing.card(link, picture)


def _publish(briefing):
    base = os.environ.get("BRIEFING_READER_URL", "").rstrip("/")
    token = os.environ.get("BRIEFING_UPLOAD_TOKEN", "")
    if base or token:
        return _publish_reader(briefing, base, token)
    client = _storage()
    bucket = os.environ["BRIEFING_S3_BUCKET"]
    prefix = f"briefings/{briefing.date}/{token_hex(16)}"

    def upload(name, data, mime):
        obj = {"Bucket": bucket, "Key": f"{prefix}/{name}"}
        client.put_object(**obj, Body=data, ContentType=mime, ContentDisposition="inline",
                          CacheControl="private, no-store")
        url = client.generate_presigned_url("get_object", Params=obj, ExpiresIn=TTL)
        if not url.startswith("https://") or not urlsplit(url).query:
            raise ValueError("Expected a signed HTTPS URL")
        return url

    cover = Path(__file__).parents[1].joinpath("report/briefing-cover.png").read_bytes()
    picture = upload("cover.png", cover, "image/png")
    verify(picture, cover, "image/png")
    # Use a harmless placeholder at the exact page key before uploading any news.
    probe = upload("index.html", b"private", "text/html; charset=utf-8")
    for url in (picture, probe):
        with requests.get(url.partition("?")[0], stream=True, allow_redirects=False, timeout=10) as r:
            if r.status_code not in (401, 403, 404):
                raise ValueError("Object may be publicly accessible")
    page = briefing.html.encode("utf-8")
    link = upload("index.html", page, "text/html; charset=utf-8")
    verify(link, page, "text/html")
    return briefing.card(link, picture)


def send_briefing_card(briefing: MobileBriefing, webhooks: str, max_accounts: int) -> bool:
    """Never log presigned URLs, secrets or upstream exception text. Never retry a POST."""
    accounts = limit_accounts(list(dict.fromkeys(parse_multi_account_config(webhooks))), max_accounts, "企微早报")
    if not briefing or not accounts:
        print("[企微早报] 缺少早报页面或机器人地址，未发送")
        return False
    try:
        for url in accounts:
            parts = urlsplit(url)
            if (parts.scheme != "https" or parts.netloc != "qyapi.weixin.qq.com"
                    or parts.path != "/cgi-bin/webhook/send" or not parts.query.startswith("key=")):
                raise ValueError("Invalid webhook")
        payload = _publish(briefing)
    except Exception as exc:
        print(f"[企微早报] 配置、上传或私有链接校验失败，未发送 ({type(exc).__name__})")
        return False

    success = True
    for i, url in enumerate(accounts, 1):
        try:
            response = requests.post(url, json=payload, timeout=20, allow_redirects=False)
            ok = response.status_code == 200 and response.json().get("errcode") == 0
        except Exception:
            ok = False
        print(f"[企微早报] 机器人 {i} " + ("接口确认成功" if ok else "未确认成功，不自动重试"))
        success = success and ok
    return success
