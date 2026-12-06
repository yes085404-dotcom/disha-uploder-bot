import asyncio, base64, html, json, os, re, shutil, sqlite3, subprocess
from pathlib import Path

import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F, BaseMiddleware
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.types import (BotCommand, BufferedInputFile, CallbackQuery, FSInputFile,
                           InlineKeyboardButton, InlineKeyboardMarkup, Message)
from Crypto.Cipher import AES
from PIL import Image, ImageDraw, ImageFont
import classplus as cp

BOT_TOKEN   = os.getenv("BOT_TOKEN", "")
OWNER_ID    = int(os.getenv("OWNER_ID", "0"))
WVD         = os.getenv("WVD", "device.wvd")
LOCAL_API   = os.getenv("LOCAL_API", "http://localhost:8081")
PORT        = int(os.getenv("PORT", "10000"))
WORKDIR     = Path("/tmp/work"); WORKDIR.mkdir(exist_ok=True)
DBP         = os.getenv("DB_PATH", "/tmp/bot.db")
MIN_FREE_GB = 1.2
MAX_MB      = 1900
BRAND       = "MR_Toxic_1"
COURSE_NAME = "12th Science हिंदी माध्यम क्रैश कोर्स 2027"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
BRACKET_RE = re.compile(r'^(?P<sec>[^\[]*?)\s*\[(?P<crumb>[^\]]*)\]\s*(?P<title>.+?)\s*:\s*(?P<url>https?://\S+)$')
PLAIN_RE   = re.compile(r'^(?P<title>.+?)\s*:\s*(?P<url>https?://\S+)$')

db = sqlite3.connect(DBP, check_same_thread=False)
db.executescript("""
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, channel TEXT);
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, owner INTEGER, channel TEXT,
 status TEXT DEFAULT 'ready', total INTEGER DEFAULT 0, done INTEGER DEFAULT 0,
 fail INTEGER DEFAULT 0, cur TEXT DEFAULT '', quality TEXT DEFAULT '720');
CREATE TABLE IF NOT EXISTS items(id INTEGER PRIMARY KEY, job INTEGER, idx INTEGER,
 section TEXT, title TEXT, url TEXT, status TEXT DEFAULT 'wait', err TEXT);
""")
db.commit()

dp = Dispatcher(); lock = asyncio.Lock(); smsg = {}; active = {}; BOT = None
pink_flip = {"on": True}

def q(sql, *a):
    c = db.execute(sql, a); db.commit(); return c

def cfg(k, d=None):
    r = q("SELECT v FROM kv WHERE k=?", k).fetchone()
    return r[0] if r else d

def setcfg(k, v):
    q("INSERT OR REPLACE INTO kv VALUES(?,?)", k, v)

def free_gb():
    return shutil.disk_usage(WORKDIR).free / 1073741824

def clean(t):
    t = re.sub(r'[^\w\s\-.()]', '_', t).strip()
    return re.sub(r'\s+', ' ', t)[:70] or "file"

def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t, callback_data=c) for t, c in r] for r in rows])

class OwnerOnly(BaseMiddleware):
    async def __call__(self, h, e, d):
        u = d.get("event_from_user")
        if u and u.id == OWNER_ID:
            return await h(e, d)

dp.message.middleware(OwnerOnly())
dp.callback_query.middleware(OwnerOnly())

def cap(idx, title, section, ext):
    pink_flip["on"] = not pink_flip["on"]
    c = "🩷" if pink_flip["on"] else "🩵"
    handle = cfg("brand", BRAND)
    return (f"──── ✦ <b>{idx:03d}</b> ✦ ────\n\n"
            f"<blockquote>{c} 💫 {html.escape(section)[:120]}</blockquote>\n\n"
            f"📁 <b>Title :</b> {html.escape(title)[:220]}\n\n"
            f"╰──── File : @{handle}.{ext}\n\n"
            f"<blockquote>{c} 📚 Course : {html.escape(cfg('course_name', COURSE_NAME))}</blockquote>\n\n"
            f"🌟 <b>Extracted By :</b> @{handle}")

def make_thumb(idx, title):
    base = cfg("thumb")
    if not base or not Path(base).exists():
        return None
    img = Image.open(base).convert("RGB")
    img = img.resize((320, int(320 * img.height / img.width)))
    d = ImageDraw.Draw(img)
    try:
        f1 = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 26)
    except Exception:
        f1 = ImageFont.load_default()
    d.rectangle([0, 0, img.width, 38], fill=(255, 182, 213))
    d.text((8, 6), f"#{idx:03d}", font=f1, fill=(20, 20, 20))
    d.rectangle([0, img.height - 46, img.width, img.height], fill=(173, 216, 230))
    d.text((8, img.height - 40), title[:34], font=f1, fill=(20, 20, 20))
    out = WORKDIR / f"th_{idx}.jpg"
    img.save(out, quality=80)
    return out

async def token(sess):
    t = cfg("token")
    if t:
        return t
    e, p = cfg("email"), cfg("pass")
    if not e:
        raise RuntimeError("लॉगिन नहीं — /login")
    t = await cp.login(sess, e, p)
    if not t:
        raise RuntimeError("लॉगिन फेल")
    setcfg("token", t)
    return t

async def with_token(sess, fn):
    try:
        return await fn(await token(sess))
    except PermissionError:
        q("DELETE FROM kv WHERE k='token'")
        return await fn(await token(sess))

async def resolve(sess, url):
    if "youtu" in url:
        return "yt", {"video_id": url}, None, "", ""
    cid, vid = cp.ids(url)
    if not vid:
        if ".m3u8" in url:
            return "raw_hls", {}, url, "", ""
        return "raw_file", {}, url, "", ""
    d = await with_token(sess, lambda t: cp.item(sess, t, cid, vid))
    if not d:
        raise RuntimeError("आइटम नहीं मिला")
    drm = d.get("webdrm_links") or d.get("encrypted_links") or []
    if not drm:
        drm = await with_token(sess, lambda t: cp.drm(sess, t, cid, vid)) or []
    if drm:
        return "drm", d, drm[0], cid, vid
    if d.get("material_type") == "PDF" or d.get("pdf_link"):
        return "pdf", d, None, cid, vid
    if d.get("download_link"):
        return "direct", d, None, cid, vid
    if d.get("youtube_url") or d.get("video_id"):
        return "yt", d, None, cid, vid
    raise RuntimeError("सोर्स नहीं पहचाना")

def decrypt_pdf(src, dst, key, iv_b64):
    iv = base64.b64decode(base64.b64decode(iv_b64))
    data = AES.new(key.encode()[:16], AES.MODE_CBC, iv).decrypt(src.read_bytes())
    p = data[-1]
    dst.write_bytes(data[:-p] if 0 < p <= 16 else data)

async def wv_keys(sess, pssh, lic, extra):
    from pywidevine.cdm import Cdm
    from pywidevine.device import Device
    from pywidevine.pssh import PSSH
    cdm = Cdm.from_device(Device.load(WVD))
    sid = cdm.open()
    ch = cdm.get_license_challenge(sid, PSSH(pssh))
    h = {"User-Agent": UA, "Content-Type": "application/octet-stream",
         "x-access-token": await token(sess), **extra}
    async with sess.post(lic, data=ch, headers=h, timeout=40) as r:
        body = await r.read()
        if r.status != 200:
            raise RuntimeError(f"license {r.status}")
    try:
        lb = (await r.json(content_type=None))["license"]
    except Exception:
        lb = base64.b64encode(body).decode()
    cdm.parse_license(sid, lb)
    ks = [(k.kid.hex, k.key.hex()) for k in cdm.get_keys(sid) if k.type == "CONTENT"]
    cdm.close(sid)
    return ks

async def get_keys(sess, d, link, vid):
    m3 = link.get("url") or link.get("hls_url") or d.get("video_player_url")
    lic = link.get("license_url") or d.get("drm_license_url")
    if not m3 or not lic:
        raise RuntimeError("DRM अधूरा")
    async with sess.get(m3, headers={"User-Agent": UA}) as r:
        txt = await r.text()
    m = re.search(r'URI="data:text/plain;base64,([A-Za-z0-9+/=]+)"', txt)
    if not m:
        raise RuntimeError("PSSH नहीं")
    ex = {}
    if d.get("drm_certificate_url"):
        ex["X-AxDRM-Message"] = d["drm_certificate_url"]
    keys = await wv_keys(sess, m.group(1), lic, ex)
    man = cfg("keysfile")
    if man and Path(man).exists():
        for line in Path(man).read_text().splitlines():
            if line.startswith(vid + " "):
                keys.append(tuple(line.split()[1].split(":")))
    return m3, keys

async def monitor(iid, size=None):
    last, sp = 0, []
    while iid in active:
        cur = sum(p.stat().st_size for p in WORKDIR.glob(f"{iid}_*") if p.is_file())
        dlt = cur - last
        last = cur
        sp = (sp + [dlt])[-5:]
        avg = sum(sp) / len(sp)
        active[iid] = {"bytes": cur, "speed": avg,
                       "eta": int((size - cur) / avg) if size and avg else 0}
        await asyncio.sleep(1)

async def handle(sess, iid, url):
    idx, sec, title = q("SELECT idx,section,title FROM items WHERE id=?", iid).fetchone()
    q("UPDATE items SET status='working' WHERE id=?", iid)
    jid = q("SELECT job FROM items WHERE id=?", iid).fetchone()[0]
    q("UPDATE jobs SET cur=? WHERE id=?", f"{idx}. {title}", jid)
    ch = q("SELECT channel FROM jobs WHERE id=?", jid).fetchone()[0]
    quality = q("SELECT quality FROM jobs WHERE id=?", jid).fetchone()[0]
    base = WORKDIR / f"{iid}_{clean(title)}"
    kind, d, link, cid, vid = await resolve(sess, url)
    size = None; out = None; ext = "mp4"; mon = None

    try:
        if kind in ("drm", "raw_hls"):
            keys = []
            m3 = link
            if kind == "drm":
                m3, keys = await get_keys(sess, d, link, vid)
            active[iid] = {"bytes": 0, "speed": 0, "eta": 0}
            mon = asyncio.create_task(monitor(iid))
            cmd = ["N_m3u8DL-RE", m3, "--save-name", f"{iid}_v", "--save-dir", str(WORKDIR),
                   "--tmp-dir", "/tmp/tmpdl", "--mux-after-done", "format=mp4",
                   "--select-video", f"res={quality}", "--select-audio", "best", "--no-log"]
            for k_, v_ in keys:
                cmd += ["--key", f"{k_}:{v_}"]
            r_ = await asyncio.to_thread(subprocess.run, cmd, capture_output=True)
            got = next(WORKDIR.glob(f"{iid}_v.mp4"), None)
            if r_.returncode != 0 or not got:
                out = base.with_suffix(".mp4")
                enc = base.with_suffix(".enc.mp4")
                r2 = await asyncio.to_thread(subprocess.run,
                    ["ffmpeg", "-y", "-loglevel", "error", "-i", m3, "-c", "copy", str(enc)],
                    capture_output=True)
                if r2.returncode != 0:
                    raise RuntimeError(r2.stderr.decode()[-200:])
                a = ["mp4decrypt"]
                for k_, v_ in keys:
                    a += ["--key", f"{k_}:{v_}"]
                r3 = await asyncio.to_thread(subprocess.run, a + [str(enc), str(out)],
                                             capture_output=True)
                enc.unlink(missing_ok=True)
                if r3.returncode != 0:
                    raise RuntimeError(r3.stderr.decode()[-200:])
            else:
                out = got

        elif kind == "pdf":
            ext = "pdf"
            raw = base.with_suffix(".enc")
            async with sess.get(d["pdf_link"], headers={"User-Agent": UA}) as r:
                raw.write_bytes(await r.read())
            if raw.read_bytes()[:4] == b"%PDF":
                out = raw.rename(base.with_suffix(".pdf"))
            else:
                out = base.with_suffix(".pdf")
                decrypt_pdf(raw, out, d["pdf_encryption_key"], d["iv_string"])
                raw.unlink(missing_ok=True)

        elif kind == "direct":
            out = base.with_suffix(".mp4")
            async with sess.get(d["download_link"], headers={"User-Agent": UA}) as r:
                size = int(r.headers.get("Content-Length", 0)) or None
                active[iid] = {"bytes": 0, "speed": 0, "eta": 0}
                mon = asyncio.create_task(monitor(iid, size))
                with open(out, "wb") as fh:
                    async for chunk in r.content.iter_chunked(262144):
                        fh.write(chunk)
            if d.get("decryption_key"):
                dec = base.with_suffix(".dec.mp4")
                await asyncio.to_thread(subprocess.run,
                                        ["mp4decrypt", "--key", f"1:{d['decryption_key']}",
                                         str(out), str(dec)], check=True)
                out.unlink(); out = dec

        elif kind == "yt":
            ck = cfg("cookies")
            cmd = ["yt-dlp", "-f", f"bv*[height<={quality}]+ba/b[height<={quality}]",
                   "--merge-output-format", "mp4", "-o", str(base) + ".%(ext)s"]
            if ck and Path(ck).exists():
                cmd += ["--cookies", ck]
            cmd.append(d.get("video_id") or url)
            active[iid] = {"bytes": 0, "speed": 0, "eta": 0}
            mon = asyncio.create_task(monitor(iid))
            r_ = await asyncio.to_thread(subprocess.run, cmd, capture_output=True)
            if r_.returncode != 0:
                raise RuntimeError(r_.stderr.decode()[-200:])
            out = next(WORKDIR.glob(f"{iid}_*.mp4"), None)

        else:
            out = base.with_suffix(".mp4")
            async with sess.get(url, headers={"User-Agent": UA}) as r:
                with open(out, "wb") as fh:
                    async for chunk in r.content.iter_chunked(262144):
                        fh.write(chunk)

        if not out or not out.exists():
            raise RuntimeError("फाइल नहीं बनी")
        if out.stat().st_size > MAX_MB * 1048576:
            raise RuntimeError("बहुत बड़ी")

        th = make_thumb(idx, title)
        await upload(ch, out, cap(idx, title, sec, ext),
                     "video" if ext == "mp4" else "document", th)
        q("UPDATE items SET status=CASE WHEN status='skip' THEN 'skip' ELSE 'done' END WHERE id=?", iid)
    finally:
        if mon:
            active.pop(iid, None); mon.cancel()
        for p in WORKDIR.glob(f"{iid}_*"):
            p.unlink(missing_ok=True)
        for p in WORKDIR.glob(f"th_{idx}.jpg"):
            p.unlink(missing_ok=True)

async def upload(ch, path, caption, kind, thumb):
    f = FSInputFile(path)
    kw = {"caption": caption[:1024], "parse_mode": ParseMode.HTML}
    if thumb and thumb.exists():
        kw["thumbnail"] = FSInputFile(thumb)
    if kind == "video":
        kw["supports_streaming"] = True
        await BOT.send_video(ch, f, **kw)
    else:
        await BOT.send_document(ch, f, **kw)

async def run_job(jid):
    async with lock:
        q("UPDATE items SET status='wait' WHERE job=? AND status='working'", jid)
        q("UPDATE jobs SET status='running' WHERE id=?", jid)
        rows = q("SELECT id,url FROM items WHERE job=? AND status='wait' ORDER BY idx", jid).fetchall()
        lim = int(cfg("limit", "0"))
        n = 0
        async with aiohttp.ClientSession() as sess:
            for iid, url in rows:
                if q("SELECT status FROM jobs WHERE id=?", jid).fetchone()[0] == "stopped":
                    break
                if lim and n >= lim:
                    break
                if free_gb() < MIN_FREE_GB:
                    q("UPDATE jobs SET status='paused' WHERE id=?", jid)
                    if jid in smsg:
                        await BOT.send_message(smsg[jid][0], "डिस्क कम — रोका। /clean")
                    return
                for att in (1, 2):
                    try:
                        await handle(sess, iid, url)
                        break
                    except Exception as e:
                        if att == 2:
                            q("UPDATE items SET status='fail', err=? WHERE id=?", str(e)[:250], iid)
                            q("UPDATE jobs SET fail=fail+1 WHERE id=?", jid)
                        await asyncio.sleep(4)
                q("UPDATE jobs SET done=done+1 WHERE id=?", jid)
                if q("SELECT status FROM items WHERE id=?", iid).fetchone()[0] == "skip":
                    q("UPDATE jobs SET done=done-1 WHERE id=?", jid)
                n += 1
                await status(jid)
                if n % 10 == 0:
                    await backup(jid)
                await asyncio.sleep(int(cfg("delay", "3")))
        q("UPDATE jobs SET status='done', cur='' WHERE id=? AND status='running'", jid)
        await status(jid)

async def status(jid):
    if jid not in smsg:
        return
    c, m = smsg[jid]
    st, tot, done, fl, cur = q("SELECT status,total,done,fail,cur FROM jobs WHERE id=?", jid).fetchone()
    left = tot - done
    pct = int(done / tot * 100) if tot else 0
    bar = "█" * (pct // 5) + "░" * (20 - pct // 5)
    cur_i = q("SELECT id FROM items WHERE job=? AND status='working'", jid).fetchone()
    a = active.get(cur_i[0]) if cur_i else None
    sub = ""
    spd = 0.0
    if a:
        mb = a["bytes"] / 1048576
        spd = a["speed"] / 1048576
        eta = a["eta"]
        sub = f"\n▰▰▰▱▱ {mb:.1f} MB · {spd:.1f} MB/s"
        if eta:
            sub += f" · {eta // 60}m{eta % 60}s"
    eta_all = int(left * 320 / spd) if spd > 0.2 else 0
    tail = f" · शेष {eta_all // 3600}h{(eta_all % 3600) // 60}m" if eta_all else ""
    txt = (f"<b>{st.upper()}</b> · डिस्क {free_gb():.1f}GB\n"
           f"<code>{bar}</code> {pct}%\n\n"
           f"पूरा {done}/{tot} · बाकी {left} · फेल {fl}\n"
           f"गति {spd:.1f} MB/s{tail}\n\n"
           f"{html.escape(cur or '-')}{sub}")
    try:
        await BOT.edit_message_text(txt, c, m, parse_mode=ParseMode.HTML)
    except Exception:
        pass

async def backup(jid):
    rows = q("SELECT idx,section,title,url,status FROM items WHERE job=? ORDER BY idx", jid).fetchall()
    data = {"job": jid, "items": rows}
    try:
        await BOT.send_document(OWNER_ID, BufferedInputFile(
            json.dumps(data, ensure_ascii=False).encode(), f"backup_{jid}.json"))
    except Exception:
        pass

@dp.message(Command("start"))
@dp.message(Command("help"))
async def c_help(m: Message):
    await m.answer("setup: /login /channel /quality /brand /thumb /course\n"
                   "chalana: /sync /test /preview /go /pause /resume /stop /skip /limit\n"
                   "dekho: /status /stats /errors /export /verify /jobs\n"
                   "safai: /clean /index /reset")

@dp.message(Command("login"))
async def c_login(m: Message):
    p = (m.text or "").split(maxsplit=1)
    if len(p) < 2 or "|" not in p[1]:
        return await m.answer("/login email|pass")
    e, pw = p[1].split("|", 1)
    setcfg("email", e.strip()); setcfg("pass", pw.strip())
    q("DELETE FROM kv WHERE k='token'")
    async with aiohttp.ClientSession() as s:
        try:
            await token(s)
        except Exception as x:
            return await m.answer(f"fail: {x}")
    await m.answer("login ok ✅")

@dp.message(Command("token"))
async def c_tok(m: Message):
    p = (m.text or "").split(maxsplit=1)
    if len(p) < 2:
        return await m.answer("/token jwt")
    setcfg("token", p[1].strip())
    await m.answer("set")

@dp.message(Command("channel"))
async def c_ch(m: Message):
    p = (m.text or "").split(maxsplit=1)
    if len(p) < 2:
        return await m.answer("/channel @ch")
    q("INSERT OR REPLACE INTO users VALUES(?,?)", m.from_user.id, p[1].strip())
    await m.answer(f"<code>{html.escape(p[1])}</code>", parse_mode=ParseMode.HTML)

@dp.message(Command("quality"))
async def c_q(m: Message):
    p = (m.text or "").split(maxsplit=1)
    setcfg("quality", p[1] if len(p) > 1 else "720")
    await m.answer("ok")

@dp.message(Command("brand"))
async def c_b(m: Message):
    p = (m.text or "").split(maxsplit=1)
    if len(p) > 1:
        setcfg("brand", p[1].strip().lstrip("@"))
    await m.answer(f"brand: @{cfg('brand', BRAND)}")

@dp.message(Command("course"))
async def c_c(m: Message):
    p = (m.text or "").split(maxsplit=1)
    if len(p) > 1:
        setcfg("course_name", p[1].strip())
    await m.answer(cfg("course_name", COURSE_NAME))

@dp.message(Command("thumb"))
async def c_th(m: Message):
    if not m.photo:
        return await m.answer("फोटो भेजो")
    p = WORKDIR / "thumb.jpg"
    await m.bot.download(m.photo[-1], destination=p)
    setcfg("thumb", str(p))
    await m.answer("थंबनेल सेट ✅")

@dp.message(F.document)
async def on_doc(m: Message):
    name = (m.document.file_name or "").lower()
    if name.endswith(".json"):
        p = WORKDIR / "keys.json"
        await m.bot.download(m.document, destination=p)
        setcfg("keysfile", str(p))
        return await m.answer("चाबी फाइल सेट")
    if "cookie" in name:
        p = WORKDIR / "cookies.txt"
        await m.bot.download(m.document, destination=p)
        setcfg("cookies", str(p))
        return await m.answer("कुकीज़ सेट")
    p = WORKDIR / "in.txt"
    await m.bot.download(m.document, destination=p)
    section, items, seen = "", [], set()
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        b = BRACKET_RE.match(line)
        if b:
            sec = b.group("sec").strip() or section
            cr = [c.strip() for c in b.group("crumb").split("→") if c.strip()]
            path = " / ".join([sec] + cr)
            title, url = b.group("title").strip(), b.group("url")
        else:
            pl = PLAIN_RE.match(line)
            if not pl:
                section = line[:80]; continue
            title, url = pl.group("title").strip(), pl.group("url")
            if title.lower().startswith("thumbnail"):
                continue
            if section and title.startswith(section):
                title = title[len(section):].strip()
            path = section
        if not title or url in seen:
            continue
        seen.add(url)
        items.append((path, title, url))
    if not items:
        return await m.answer("लिंक नहीं")
    ch = q("SELECT channel FROM users WHERE id=?", m.from_user.id).fetchone()
    if not ch or not ch[0]:
        return await m.answer("/channel पहले")
    jid = q("INSERT INTO jobs(owner,channel,total,quality) VALUES(?,?,?,?)",
            m.from_user.id, ch[0], len(items), cfg("quality", "720")).lastrowid
    for i, (s, t, u) in enumerate(items, 1):
        q("INSERT INTO items(job,idx,section,title,url) VALUES(?,?,?,?,?)", jid, i, s, t, u)
    await m.answer(f"<b>{len(items)} आइटम</b>",
                   reply_markup=kb([("▶️ शुरू", f"go:{jid}"), ("👁 प्रीव्यू", f"pv:{jid}")]),
                   parse_mode=ParseMode.HTML)

@dp.message(Command("sync"))
async def c_sync(m: Message):
    p = (m.text or "").split(maxsplit=1)
    if len(p) < 2:
        return await m.answer("/sync 57")
    cid = p[1].strip()
    ch = q("SELECT channel FROM users WHERE id=?", m.from_user.id).fetchone()
    if not ch or not ch[0]:
        return await m.answer("/channel पहले")
    w = await m.answer("कोर्स उतार रहा हूँ…")
    async with aiohttp.ClientSession() as s:
        try:
            t = await token(s)
            data = await cp.tree(s, t, cid)
        except Exception as x:
            return await w.edit_text(f"फेल: {x}")
    items = []
    for vid, d in data.items():
        if str(d.get("material_type", "")).upper() == "FOLDER":
            continue
        subj = " → ".join(str(x) for x in (d.get("subject"), d.get("chapter")) if x) or "General"
        items.append((subj, d.get("Title") or d.get("name") or vid,
                      f"{cp.BASE}/course/content/get?courseId={cid}&video_id={vid}"))
    if not items:
        return await w.edit_text("कुछ नहीं मिला")
    jid = q("INSERT INTO jobs(owner,channel,total,quality) VALUES(?,?,?,?)",
            m.from_user.id, ch[0], len(items), cfg("quality", "720")).lastrowid
    for i, (s, t, u) in enumerate(items, 1):
        q("INSERT INTO items(job,idx,section,title,url) VALUES(?,?,?,?,?)", jid, i, s, t, u)
    await w.edit_text(f"<b>{len(items)} आइटम मिले</b>",
                      reply_markup=kb([("▶️ शुरू", f"go:{jid}"), ("👁 प्रीव्यू", f"pv:{jid}"),
                                       ("🔐 सिर्फ DRM", f"dr:{jid}")]),
                      parse_mode=ParseMode.HTML)

@dp.message(Command("test"))
async def c_test(m: Message):
    p = (m.text or "").split(maxsplit=1)
    if len(p) < 2:
        return await m.answer("/test video_id")
    vid = p[1].strip()
    async with aiohttp.ClientSession() as s:
        try:
            d = await with_token(s, lambda t: cp.item(s, t, cfg("course", "57"), vid))
            if not d:
                return await m.answer("आइटम नहीं मिला")
            drm = d.get("webdrm_links") or []
            if not drm:
                return await m.answer("DRM नहीं — सीधे निकलेगा ✅")
            _, keys = await get_keys(s, d, drm[0], vid)
            await m.answer(f"चाबी मिली ✅ {len(keys)} key\n<code>{keys[0][0]}:{keys[0][1]}</code>",
                           parse_mode=ParseMode.HTML)
        except Exception as x:
            await m.answer(f"चाबी नहीं ❌\n<code>{html.escape(str(x))[:200]}</code>",
                           parse_mode=ParseMode.HTML)

async def send_preview(chat, jid):
    rows = q("SELECT idx,section,title,url FROM items WHERE job=? ORDER BY idx LIMIT 5", jid).fetchall()
    for i, sec, title, url in rows:
        ext = "pdf" if "pdf" in url.lower() else "mp4"
        await BOT.send_message(chat, cap(i, title, sec, ext), parse_mode=ParseMode.HTML)
    await BOT.send_message(chat, "ये पहले 5 कैप्शन — ठीक लगे तो /go")

@dp.message(Command("preview"))
async def c_pv(m: Message):
    r = q("SELECT id FROM jobs ORDER BY id DESC").fetchone()
    if not r:
        return await m.answer("जॉब नहीं")
    await send_preview(m.chat.id, r[0])

@dp.callback_query(F.data.startswith("pv:"))
async def cb_pv(c: CallbackQuery):
    await send_preview(c.message.chat.id, int(c.data.split(":")[1]))

@dp.callback_query(F.data.startswith("dr:"))
async def cb_dr(c: CallbackQuery):
    jid = int(c.data.split(":")[1])
    w = await c.message.answer("DRM वाले छाँट रहा हूँ…")
    async with aiohttp.ClientSession() as s:
        rows = q("SELECT id,url FROM items WHERE job=?", jid).fetchall()
        keep = 0
        for iid, url in rows:
            try:
                cid, vid = cp.ids(url)
                d = await with_token(s, lambda t: cp.item(s, t, cid, vid))
                if d and (d.get("webdrm_links") or d.get("encrypted_links")):
                    keep += 1
                else:
                    q("DELETE FROM items WHERE id=?", iid)
            except Exception:
                keep += 1
    q("UPDATE jobs SET total=? WHERE id=?", keep, jid)
    await w.edit_text(f"{keep} DRM आइटम बचे")

@dp.message(Command("limit"))
async def c_lm(m: Message):
    p = (m.text or "").split(maxsplit=1)
    setcfg("limit", p[1] if len(p) > 1 else "0")
    await m.answer(f"सीमा: {cfg('limit', '0')}")

@dp.message(Command("order"))
async def c_od(m: Message):
    r = q("SELECT id FROM jobs ORDER BY id DESC").fetchone()
    if not r:
        return
    desc = "desc" in (m.text or "")
    rows = q(f"SELECT id FROM items WHERE job=? ORDER BY id {'DESC' if desc else 'ASC'}",
             r[0]).fetchall()
    for i, (iid,) in enumerate(rows, 1):
        q("UPDATE items SET idx=? WHERE id=?", i, iid)
    await m.answer("क्रम बदला")

@dp.message(Command("skip"))
async def c_sk(m: Message):
    r = q("SELECT id FROM items WHERE status='working' LIMIT 1").fetchone()
    if not r:
        return await m.answer("कुछ चल नहीं रहा")
    q("UPDATE items SET status='skip' WHERE id=?", r[0])
    await m.answer("छोड़ा")

@dp.message(Command("pause"))
async def c_pa(m: Message):
    q("UPDATE jobs SET status='paused' WHERE status='running'")
    await m.answer("रुका")

@dp.message(Command("resume"))
async def c_rs(m: Message):
    r = q("SELECT id FROM jobs WHERE status IN ('paused','stopped') ORDER BY id DESC").fetchone()
    if not r:
        return await m.answer("कुछ रुका नहीं")
    q("UPDATE jobs SET status='running' WHERE id=?", r[0])
    s = await m.answer("फिर चालू…")
    smsg[r[0]] = (s.chat.id, s.message_id)
    asyncio.create_task(run_job(r[0]))

@dp.message(Command("export"))
async def c_ex(m: Message):
    r = q("SELECT id FROM jobs ORDER BY id DESC").fetchone()
    if not r:
        return await m.answer("जॉब नहीं")
    rows = q("SELECT idx,title,url,status,err FROM items WHERE job=? ORDER BY idx", r[0]).fetchall()
    data = [{"n": a, "t": b, "u": c, "s": d, "e": e} for a, b, c, d, e in rows]
    await m.answer_document(BufferedInputFile(
        json.dumps(data, ensure_ascii=False, indent=1).encode(), f"job_{r[0]}.json"))

@dp.message(Command("verify"))
async def c_vf(m: Message):
    r = q("SELECT id FROM jobs ORDER BY id DESC").fetchone()
    if not r:
        return await m.answer("जॉब नहीं")
    t = q("SELECT COUNT(*) FROM items WHERE job=?", r[0]).fetchone()[0]
    d = q("SELECT COUNT(*) FROM items WHERE job=? AND status='done'", r[0]).fetchone()[0]
    f = q("SELECT COUNT(*) FROM items WHERE job=? AND status='fail'", r[0]).fetchone()[0]
    s = q("SELECT COUNT(*) FROM items WHERE job=? AND status='skip'", r[0]).fetchone()[0]
    await m.answer(f"कुल {t}\n✅ {d}\n❌ {f}\n⏭ {s}\nबाकी {t - d - f - s}")

@dp.message(Command("reset"))
async def c_rst(m: Message):
    q("DELETE FROM items"); q("DELETE FROM jobs"); smsg.clear()
    await m.answer("साफ")

@dp.callback_query(F.data.startswith("go:"))
async def cb_go(c: CallbackQuery):
    jid = int(c.data.split(":")[1])
    smsg[jid] = (c.message.chat.id, c.message.message_id)
    asyncio.create_task(run_job(jid))

@dp.message(Command("go"))
async def c_go(m: Message):
    r = q("SELECT id FROM jobs WHERE status='ready' ORDER BY id DESC").fetchone()
    if not r:
        return await m.answer("तैयार जॉब नहीं")
    s = await m.answer("चालू…")
    smsg[r[0]] = (s.chat.id, s.message_id)
    asyncio.create_task(run_job(r[0]))

@dp.message(Command("stop"))
async def c_sp(m: Message):
    q("UPDATE jobs SET status='stopped' WHERE status IN ('running','paused')")
    await m.answer("रुका")

@dp.message(Command("status"))
async def c_st(m: Message):
    r = q("SELECT id FROM jobs ORDER BY id DESC").fetchone()
    if not r:
        return await m.answer("जॉब नहीं")
    s = await m.answer("…")
    smsg[r[0]] = (s.chat.id, s.message_id)
    await status(r[0])

@dp.message(Command("stats"))
async def c_sx(m: Message):
    t = q("SELECT COUNT(*) FROM items").fetchone()[0]
    d = q("SELECT COUNT(*) FROM items WHERE status='done'").fetchone()[0]
    f = q("SELECT COUNT(*) FROM items WHERE status='fail'").fetchone()[0]
    await m.answer(f"कुल {t}\nपूरा {d}\nफेल {f}\nडिस्क {free_gb():.1f} GB")

@dp.message(Command("errors"))
async def c_er(m: Message):
    r = q("SELECT id FROM jobs ORDER BY id DESC").fetchone()
    if not r:
        return await m.answer("जॉब नहीं")
    rows = q("SELECT idx,title,err FROM items WHERE job=? AND status='fail' LIMIT 20", r[0]).fetchall()
    if not rows:
        return await m.answer("कोई फेल नहीं")
    await m.answer("\n\n".join(
        f"<b>{i}. {html.escape(t)[:50]}</b>\n<code>{html.escape(e or '')[:110]}</code>"
        for i, t, e in rows), parse_mode=ParseMode.HTML)

@dp.message(Command("jobs"))
async def c_jb(m: Message):
    rows = q("SELECT id,status,done,total,fail FROM jobs ORDER BY id DESC LIMIT 10").fetchall()
    await m.answer("\n".join(f"#{i} {s} {d}/{t} फेल{f_}" for i, s, d, t, f_ in rows) or "कोई नहीं")

@dp.message(Command("clean"))
async def c_cl(m: Message):
    n = 0
    for p in WORKDIR.glob("*"):
        if p.is_file() and p.name not in ("in.txt", "thumb.jpg", "cookies.txt", "keys.json"):
            p.unlink(); n += 1
    shutil.rmtree("/tmp/tmpdl", ignore_errors=True)
    await m.answer(f"{n} हटाईं")

@dp.message(Command("index"))
async def c_ix(m: Message):
    r = q("SELECT id FROM jobs ORDER BY id DESC").fetchone()
    if not r:
        return
    for i, (iid,) in enumerate(q("SELECT id FROM items WHERE job=? ORDER BY id", r[0]).fetchall(), 1):
        q("UPDATE items SET idx=? WHERE id=?", i, iid)
    await m.answer("1 से दोबारा")

async def ping(_):
    return web.Response(text="ok")

COMMANDS = [
    ("start", "panel"), ("login", "email|pass"), ("channel", "@channel"),
    ("sync", "poora course"), ("test", "video_id"), ("preview", "caption dekho"),
    ("go", "shuru"), ("pause", "roko"), ("resume", "chalao"), ("stop", "band"),
    ("skip", "chhodo"), ("status", "live"), ("errors", "fail list"),
    ("verify", "gin lo"), ("export", "json"), ("stats", "count"),
    ("jobs", "job list"), ("quality", "480|720|1080"), ("brand", "@handle"),
    ("course", "course name"), ("thumb", "photo bhejo"), ("limit", "n"),
    ("order", "asc|desc"), ("clean", "temp saaf"), ("index", "renumber"),
    ("reset", "sab saaf"),
]

async def main():
    global BOT
    if os.getenv("WVD_B64"):
        Path(WVD).write_bytes(base64.b64decode(os.environ["WVD_B64"]))
    app = web.Application()
    app.router.add_get("/", ping)
    app.router.add_get("/ping", ping)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    BOT = Bot(BOT_TOKEN, session=AiohttpSession(api=TelegramAPIServer.from_base(LOCAL_API)),
              default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        await BOT.set_my_commands([BotCommand(command=c, description=d) for c, d in COMMANDS])
    except Exception:
        pass
    await BOT.delete_webhook(drop_pending_updates=True)
    while True:
        try:
            await dp.start_polling(BOT)
        except Exception:
            await asyncio.sleep(5)

if __name__ == "__main__":
    asyncio.run(main())
