"""(#E-250 구역 E) 글 속 파일 사이트 링크를 받아 임시 폴더에 둔다. 표준 라이브러리만.

받는 곳: gigafile.nu, 줄임 주소 xgf.nu(→ gigafile.nu). 그 밖(gofile.io 등)은 받지 않고 부른 쪽이 메모 채널로 보낸다
(gofile은 자동 받기를 막으려고 토큰을 숨겨 두어 뚫지 않는다). 다른 호스트로 넘어가면 그 자리에서 멈춘다.
"""
import hashlib
import http.cookiejar
import os
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request

FETCH_HOSTS = ("gigafile.nu", "xgf.nu")          # 저절로 받는 곳
FILE_HOSTS = FETCH_HOSTS + ("gofile.io",)        # 파일 링크로 보는 곳(못 받으면 메모 채널로)
MAX_FILE = 500 << 20
MAX_TOTAL = 2 << 30
MAX_FILES = 40
MAX_LINKS = 20
MIN_FREE = 3 << 30
MAX_SECONDS = 30 * 60
BLOCKED = {"exe", "scr", "bat", "cmd", "com", "msi", "apk", "js", "jse", "vbs", "wsf", "lnk", "ps1", "hta", "jar", "dll", "reg", "url"}
FILE_ID = re.compile(r"download\(\s*'(\d{4}-[0-9a-zA-Z]{20,80})'")
URL_RE = re.compile(r"(?i)(?<![a-z0-9.\-])(?:https?://)?(?:[a-z0-9-]+\.)*(?:gigafile\.nu|xgf\.nu|gofile\.io)/[A-Za-z0-9_\-./?=&%]+")


def new_budget():
    return {"bytes": MAX_TOTAL, "files": MAX_FILES, "until": time.monotonic() + MAX_SECONDS}


def digest(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class FetchError(Exception):
    """받지 못함. 글은 짧은 까닭만(주소는 안 넣음 — 공개 로그에 남을 수 있음)."""


def host_in(url, hosts):
    u = urllib.parse.urlsplit(url)
    h = (u.hostname or "").lower()
    return u.scheme == "https" and u.port in (None, 443) and not u.username and any(h == x or h.endswith("." + x) for x in hosts)


def file_links(texts):
    """글·설명글·글자에 걸린 주소에서 파일 사이트 링크만, 나온 차례대로 한 번씩."""
    out = []
    for t in texts:
        for m in URL_RE.finditer(t or ""):
            u = re.sub(r"(?i)^(?:https?://)?", "https://", m.group(0)).rstrip(".")
            if host_in(u, FILE_HOSTS) and u not in out:
                out.append(u)
    return out


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if newurl.lower().startswith("http://"):
            newurl = "https://" + newurl[7:]
        if not host_in(newurl, FETCH_HOSTS):
            raise FetchError("다른 사이트로 넘어감")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener():
    o = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Redirect(), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    o.addheaders = [("User-Agent", "Mozilla/5.0")]
    return o


def safe_name(header, fallback):
    """Content-Disposition → 폴더를 벗어날 수 없는 파일 이름."""
    m = re.search(r"filename\*\s*=\s*UTF-8''([^;]+)", header or "", re.I)
    if m:
        name = urllib.parse.unquote(m.group(1).strip().strip('"'), errors="replace")
    else:
        m = re.search(r'filename\s*=\s*"?([^";]+)', header or "", re.I)
        name = m.group(1) if m else fallback
        try:
            name = name.encode("latin-1").decode("utf-8")     # 머리글은 latin-1로 읽힘
        except UnicodeError:
            pass
    name = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|\u200e\u200f\u202a-\u202e\u2066-\u2069]', "_", name).strip(" .")
    stem, ext = os.path.splitext(name)
    ext = ext.encode()[:20].decode("utf-8", "ignore")
    return (stem.encode()[:180].decode("utf-8", "ignore") + ext) or fallback


def fetch(url, folder, budget=None):
    """링크 하나의 파일을 모두 folder에 받고 [경로]를 돌려줌. 하나라도 못 받으면 FetchError(받던 것은 부른 쪽이 폴더째 지움)."""
    if not host_in(url, FETCH_HOSTS):
        raise FetchError("저절로 받지 않는 사이트")
    budget = budget if budget is not None else new_budget()

    def in_time():
        if time.monotonic() > budget["until"]:
            raise FetchError("시간이 너무 걸림")

    in_time()
    op = _opener()
    try:
        with op.open(url, timeout=40) as r:
            page_url = r.geturl()
            page = b""
            while len(page) < 1 << 20 and (b := r.read1(64 << 10)):
                in_time()
                page += b
            html = page.decode("utf-8", "replace")
        if not host_in(page_url, ("gigafile.nu",)):
            raise FetchError("파일 화면이 아님")
        if re.search(r'<input[^<>]{0,300}id="dlkey"(?![^<>]{0,300}disabled)', html):
            raise FetchError("비밀번호가 걸림")
        ids = list(dict.fromkeys(FILE_ID.findall(html)))
        if not ids:
            raise FetchError("파일이 없거나 기한이 지남")
        out = []
        for fid in ids:
            in_time()
            budget["files"] -= 1
            if budget["files"] < 0:
                raise FetchError("파일이 너무 많음")
            if shutil.disk_usage(folder).free < MIN_FREE:
                raise FetchError("서버 빈자리가 모자람")
            q = urllib.parse.urljoin(page_url, "/download.php?" + urllib.parse.urlencode({"file": fid}))
            with op.open(q, timeout=60) as r:
                disp = r.headers.get("Content-Disposition") or ""
                if "attachment" not in disp.lower():
                    raise FetchError("파일 대신 화면이 옴")
                size = int(r.headers.get("Content-Length") or 0)
                if size > min(MAX_FILE, budget["bytes"]):
                    raise FetchError("파일이 너무 큼")
                name = safe_name(disp, fid + ".bin")
                if name.rsplit(".", 1)[-1].lower() in BLOCKED:
                    raise FetchError("실행 파일이라 안 받음")
                sub = os.path.join(folder, "%03d" % len(os.listdir(folder)))
                os.mkdir(sub)
                path, got = os.path.join(sub, name), 0
                with open(path, "wb") as f:
                    while True:
                        b = r.read1(256 << 10)
                        if not b:
                            break
                        got += len(b)
                        if got > min(MAX_FILE, budget["bytes"]):
                            raise FetchError("파일이 너무 큼")
                        in_time()
                        f.write(b)
                if not got or (size and got != size):
                    raise FetchError("받다가 끊김")
                budget["bytes"] -= got
                out.append(path)
        return out
    except FetchError:
        raise
    except urllib.error.HTTPError as e:
        raise FetchError("HTTP %d" % e.code) from None
    except (OSError, ValueError, EOFError) as e:
        raise FetchError("연결 오류 " + type(e).__name__) from None
    except Exception as e:                       # http.client.IncompleteRead 등 — 전달기를 멈추지 않음
        raise FetchError("오류 " + type(e).__name__) from None
