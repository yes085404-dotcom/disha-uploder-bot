import uuid
from urllib.parse import urlparse, parse_qs

BASE      = "https://dishaonlineclassesapi.classx.co.in"
LOGIN_URL = f"{BASE}/users/login"
DRM_URL   = f"{BASE}/course/video/drm"
ORG_ID    = 0
DEVICE_ID = str(uuid.uuid4())

def hdrs(token=None):
    h = {"User-Agent": "Classplus/1.0.0 (Android 13; Pixel 7)",
         "Accept": "application/json", "app-version": "1.0.0",
         "api-version": "29", "device-id": DEVICE_ID,
         "region": "IN", "orgid": str(ORG_ID)}
    if token: h["x-access-token"] = token
    return h

async def login(sess, email, password):
    async with sess.post(LOGIN_URL, json={"email": email, "password": password,
                                          "orgId": ORG_ID}, headers=hdrs()) as r:
        j = await r.json(content_type=None)
    return (j.get("data") or {}).get("token")

async def tree(sess, token, cid, folder=-1, out=None):
    out = {} if out is None else out
    url = f"{BASE}/course/content/get?courseId={cid}&folderId={folder}"
    async with sess.get(url, headers=hdrs(token)) as r:
        if r.status == 401: raise PermissionError("expired")
        j = await r.json(content_type=None)
    for it in ((j.get("data") or {}).get("materials") or []):
        out[str(it["id"])] = it
        if str(it.get("material_type", "")).upper() == "FOLDER":
            await tree(sess, token, cid, it["id"], out)
    return out

async def item(sess, token, cid, vid):
    for url in (f"{BASE}/course/video/get?videoId={vid}&courseId={cid}",
                f"{BASE}/course/content/get?courseId={cid}&videoId={vid}"):
        async with sess.get(url, headers=hdrs(token)) as r:
            if r.status != 200: continue
            j = await r.json(content_type=None)
            d = j.get("data")
            if isinstance(d, dict) and any(d.get(k) for k in
                    ("webdrm_links", "pdf_link", "download_link", "youtube_url")):
                return d
    return None

async def drm(sess, token, cid, vid):
    async with sess.post(DRM_URL, json={"videoId": vid, "courseId": cid},
                         headers=hdrs(token)) as r:
        if r.status != 200: return None
        j = await r.json(content_type=None)
    d = j.get("data") or {}
    return d.get("drmUrls") or d.get("webdrm_links")

def ids(url):
    qs = parse_qs(urlparse(url).query)
    return qs.get("course_id", [""])[0], qs.get("video_id", [""])[0]
