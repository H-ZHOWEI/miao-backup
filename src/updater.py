# -*- coding: utf-8 -*-
"""版本更新：清单并发探测、非模态横幅、分段下载、SHA256 校验、程序内替换。

发布形态：exe 放仓库 dist/，根目录 version.json 清单，不建 Release。
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

import single_instance

from config import app_dir, APP_NAME

VERSION = "1.3.0"
MIRRORS = [
    "{url}?_t={ts}",
    "https://ghproxy.net/{raw}",
    "https://gh-proxy.com/{raw}",
    "https://github.com/raw/{path}",
]


def _ua():
    return {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MiaoBackup/%s" % VERSION}


def _get(url, timeout=10):
    req = urllib.request.Request(url, headers=_ua())
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def version_tuple(v):
    try:
        return tuple(int(x) for x in str(v).strip().lstrip("v").split("."))
    except Exception:
        return (0,)


def compare_version(a, b):
    ta, tb = version_tuple(a), version_tuple(b)
    n = max(len(ta), len(tb))
    ta += (0,) * (n - len(ta))
    tb += (0,) * (n - len(tb))
    return (ta > tb) - (ta < tb)


def _manifest_urls(cfg):
    urls = list(cfg.get("update", {}).get("manifest_urls", []) or [])
    return [u.strip() for u in urls if u.strip()]


def check_updates(cfg, local_version=VERSION, timeout=8):
    """并发请求所有镜像，按版本号取最高。返回 (info, hit_source)。"""
    urls = _manifest_urls(cfg)
    if not urls:
        return None, None
    results = []

    def fetch(u):
        stamp = str(int(time.time() * 1000))
        candidates = [u + ("&" if "?" in u else "?") + "_t=" + stamp]
        if "raw.githubusercontent.com" in u:
            path = u.split("raw.githubusercontent.com/", 1)[1]
            path = "/".join(path.split("/")[2:])
            raw = u
            candidates += [
                "https://ghproxy.net/" + raw + "?_t=" + stamp,
                "https://gh-proxy.com/" + raw + "?_t=" + stamp,
            ]
        for c in candidates:
            try:
                data = _get(c, timeout=timeout)
                if not data or not data.lstrip().startswith(b"{"):
                    continue
                obj = json.loads(data.decode("utf-8", "ignore"))
                if "version" in obj:
                    obj["_source"] = c
                    return obj
            except Exception:
                continue
        return None

    with ThreadPoolExecutor(max_workers=max(1, len(urls))) as ex:
        futs = [ex.submit(fetch, u) for u in urls]
        for f in as_completed(futs):
            r = f.result()
            if r:
                results.append(r)

    if not results:
        return None, None
    best = max(results, key=lambda x: version_tuple(x.get("version")))
    if compare_version(best.get("version"), local_version) <= 0:
        return None, best.get("_source")
    return best, best.get("_source")


class Downloader:
    def __init__(self, info, cfg, progress_cb=None, log_cb=None):
        self.info = info
        self.cfg = cfg
        self.progress_cb = progress_cb or (lambda p, msg: None)
        self.log_cb = log_cb or (lambda msg: None)
        self.cancel = threading.Event()
        self.tmp_path = os.path.join(app_dir(), "_miao_update_tmp.bin")

    def _candidate_urls(self):
        url = self.info.get("download_url", "")
        out = []
        # API 直链优先（无 raw CDN 缓存问题，支持 Range），再试镜像
        if "api.github.com" in url:
            out.append(url)
            raw = url.replace("api.github.com/repos/", "raw.githubusercontent.com/").replace("/contents/", "/main/")
            out.append(raw + "?_t=" + str(int(time.time())))
            out.append("https://ghproxy.net/" + raw)
            out.append("https://gh-proxy.com/" + raw)
        else:
            out.append(url + ("&" if "?" in url else "?") + "_t=" + str(int(time.time())))
            if "github.com" in url:
                raw = url.replace("github.com", "raw.githubusercontent.com").replace("/releases/download/", "/")
                out += [
                    "https://ghproxy.net/" + url,
                    "https://gh-proxy.com/" + url,
                    raw,
                ]
        return out

    def _range_probe(self, url):
        try:
            req = urllib.request.Request(url, headers=dict(_ua(), Range="bytes=0-0"))
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status == 206
        except Exception:
            return False

    def _download_segment(self, url, start, end, idx, results):
        tries = 0
        while tries < 3 and not self.cancel.is_set():
            tries += 1
            try:
                req = urllib.request.Request(
                    url, headers=dict(_ua(), Range="bytes=%d-%d" % (start, end))
                )
                with urllib.request.urlopen(req, timeout=60) as r:
                    data = r.read()
                if len(data) != end - start + 1:
                    raise IOError("分段长度不符")
                with open(self.tmp_path + ".part%d" % idx, "wb") as f:
                    f.write(data)
                results[idx] = True
                self.progress_cb(None, "分段 %d 完成" % (idx + 1))
                return
            except Exception as e:
                self.log_cb("分段 %d 第 %d 次失败：%s" % (idx + 1, tries, e))
                time.sleep(1)
        results[idx] = False

    def download(self):
        size = int(self.info.get("size") or 0)
        urls = self._candidate_urls()
        base = ""
        for u in urls:
            if self._range_probe(u):
                base = u
                break
        if not base:
            base = urls[0]

        segs = 5
        if size > 0 and self._range_probe(base):
            chunk = size // segs
            ranges = []
            for i in range(segs):
                s = i * chunk
                e = size - 1 if i == segs - 1 else (i + 1) * chunk - 1
                ranges.append((s, e))
            results = [False] * segs
            with ThreadPoolExecutor(max_workers=segs) as ex:
                futs = [ex.submit(self._download_segment, base, s, e, i, results)
                        for i, (s, e) in enumerate(ranges)]
                for f in as_completed(futs):
                    f.result()
            if not all(results):
                raise IOError("部分分段下载失败")
            with open(self.tmp_path, "wb") as out:
                for i in range(segs):
                    with open(self.tmp_path + ".part%d" % i, "rb") as pf:
                        out.write(pf.read())
                    try:
                        os.remove(self.tmp_path + ".part%d" % i)
                    except Exception:
                        pass
        else:
            self.log_cb("服务器不支持分段，改用单线程下载")
            data = b""
            for u in urls:
                try:
                    data = _get(u, timeout=120)
                    break
                except Exception as e:
                    self.log_cb("下载失败，切换镜像：%s" % e)
            if not data:
                raise IOError("所有镜像下载失败")
            with open(self.tmp_path, "wb") as f:
                f.write(data)

        # 三重校验
        with open(self.tmp_path, "rb") as f:
            head = f.read(2)
        if head != b"MZ":
            raise IOError("下载文件不是有效的 Windows 程序")
        actual = os.path.getsize(self.tmp_path)
        if size and actual != size:
            raise IOError("文件大小不符：期望 %d，实际 %d" % (size, actual))
        expect_sha = (self.info.get("sha256") or "").strip().lower()
        if expect_sha:
            h = hashlib.sha256()
            with open(self.tmp_path, "rb") as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    h.update(block)
            if h.hexdigest().lower() != expect_sha:
                raise IOError("SHA256 校验失败")
        return self.tmp_path

    def cleanup(self):
        for p in [self.tmp_path] + [self.tmp_path + ".part%d" % i for i in range(5)]:
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass


def install_update(tmp_path):
    """程序内替换 exe：重命名旧 exe 为 .bak，写入新文件，校验 MZ。失败还原。"""
    if getattr(sys, "frozen", False):
        exe = sys.executable
    else:
        raise RuntimeError("开发模式不执行安装")
    backup = exe + ".bak"
    try:
        if os.path.exists(backup):
            os.remove(backup)
        os.rename(exe, backup)
        shutil.copy2(tmp_path, exe)
        with open(exe, "rb") as f:
            if f.read(2) != b"MZ":
                raise IOError("新文件校验失败")
        # 备用副本放隔壁，便于双击
        beside = os.path.join(app_dir(), "%s_新版.exe" % APP_NAME)
        shutil.copy2(tmp_path, beside)
        return True, backup
    except Exception as e:
        try:
            if os.path.exists(backup) and not os.path.exists(exe):
                os.rename(backup, exe)
        except Exception:
            pass
        return False, str(e)


def restart_app(on_before_exit=None):
    """PyInstaller 单文件重启：清理环境变量 + 先释放单实例锁，避免新进程被当多开挡掉。

    on_before_exit: 可选回调，用于让主界面先停掉托盘图标再退出。
    """
    exe = sys.executable
    env = dict(os.environ)
    for k in ["_MEIPASS2", "_PYI_APPLICATION_HOME_DIR", "_PYI_ARCHIVE_FILE"]:
        env.pop(k, None)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    # 关键：先释放单实例锁，否则新进程会因互斥体已存在而把自己关掉
    single_instance.release()
    try:
        subprocess.Popen([exe], env=env, cwd=app_dir())
    except Exception:
        return
    if on_before_exit:
        try:
            on_before_exit()
        except Exception:
            pass
    threading.Timer(3.0, lambda: os._exit(0)).start()
