# -*- coding: utf-8 -*-
"""备份引擎：真正执行复制，支持 UNC 网络路径、增量比对、取消、逐文件进度。"""
import os
import shutil
import threading
import time
from datetime import datetime


def norm_path(p):
    """规范化路径，统一去掉尾部斜杠；UNC 保留 \\\\host\\share 形式。"""
    if not p:
        return ""
    p = os.path.expandvars(os.path.expanduser(str(p).strip().strip('"')))
    p = p.rstrip("\\/")
    if not p:
        return ""
    # Windows 盘符大写
    if len(p) >= 2 and p[1] == ":":
        p = p[0].upper() + p[1:]
    return p


def long_path(p):
    """Windows 长路径支持（>260 字符）。非 Windows 原样返回。"""
    if os.name != "nt" or not p:
        return p
    if p.startswith("\\\\?\\"):
        return p
    if p.startswith("\\\\"):            # UNC: \\host\share\...
        return "\\\\?\\UNC\\" + p[2:]
    return "\\\\?\\" + p


def path_exists(p):
    return os.path.exists(long_path(p))


def friendly_bytes(n):
    try:
        n = float(n)
    except Exception:
        return str(n)
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if n < 1024:
            if unit == "B":
                return "%d B" % int(n)
            return "%.1f %s" % (n, unit)
        n /= 1024
    return "%.1f PB" % n


def friendly_duration(sec):
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return "%d小时%d分%d秒" % (h, m, s)
    if m:
        return "%d分%d秒" % (m, s)
    return "%d秒" % s


class BackupCancelled(Exception):
    pass


class BackupEngine:
    def __init__(self, source, target, cfg, progress_cb=None, cancel_event=None):
        self.source = norm_path(source)
        self.target = norm_path(target)
        self.cfg = cfg
        self.progress_cb = progress_cb or (lambda info: None)
        self.cancel_event = cancel_event or threading.Event()
        self.files_total = 0
        self.files_copied = 0
        self.files_skipped = 0
        self.files_failed = 0
        self.bytes_copied = 0
        self.current_file = ""
        self.errors = []
        self.seen_rel = set()
        self.start_dt = None
        self.end_dt = None

    def _emit(self, phase=""):
        self.progress_cb({
            "phase": phase,
            "total": self.files_total,
            "copied": self.files_copied,
            "skipped": self.files_skipped,
            "failed": self.files_failed,
            "bytes": self.bytes_copied,
            "current": self.current_file,
        })

    def _check_cancel(self):
        if self.cancel_event.is_set():
            raise BackupCancelled()

    def _should_copy(self, src_file, dst_file):
        if not path_exists(dst_file):
            return True, "新文件"
        mode = self.cfg.get("compare_mode", "mtime_size")
        if mode == "always":
            return True, "强制覆盖"
        try:
            s = os.stat(long_path(src_file))
            d = os.stat(long_path(dst_file))
        except OSError:
            return True, "无法读取属性"
        if s.st_size != d.st_size:
            return True, "大小不同"
        if mode == "size":
            return False, "大小相同"
        if abs(s.st_mtime - d.st_mtime) > 2:
            return True, "时间不同"
        return False, "无变化"

    def run(self):
        self.start_dt = datetime.now()
        result = {
            "start_time": self.start_dt.strftime("%Y-%m-%d %H:%M:%S"),
            "source": self.source,
            "target": self.target,
            "mode": self.cfg.get("compare_mode", "mtime_size"),
            "status": "failed",
            "message": "",
        }
        try:
            self._validate()
            self._emit("扫描文件")
            file_list = self._scan()
            self.files_total = len(file_list)
            self._emit("开始备份")

            for src_file, dst_file, rel in file_list:
                self._check_cancel()
                self.current_file = rel
                try:
                    need, why = self._should_copy(src_file, dst_file)
                    if need:
                        os.makedirs(long_path(os.path.dirname(dst_file)), exist_ok=True)
                        tmp = dst_file + ".__miao_tmp"
                        shutil.copy2(long_path(src_file), long_path(tmp))
                        # 简单完整性校验：大小一致
                        if os.path.getsize(long_path(tmp)) != os.path.getsize(long_path(src_file)):
                            raise IOError("复制后大小不一致")
                        os.replace(long_path(tmp), long_path(dst_file))
                        self.files_copied += 1
                        self.bytes_copied += os.path.getsize(long_path(src_file))
                    else:
                        self.files_skipped += 1
                except BackupCancelled:
                    raise
                except Exception as e:
                    self.files_failed += 1
                    self.errors.append("%s: %s" % (rel, e))
                self._emit("备份中")

            if self.cfg.get("delete_extra", False) and not self.cancel_event.is_set():
                self._emit("清理多余文件")
                self._delete_extra()

            self.end_dt = datetime.now()
            if self.files_failed == 0:
                result["status"] = "success"
                result["message"] = "备份完成"
            elif self.files_copied + self.files_skipped > 0:
                result["status"] = "partial"
                result["message"] = "部分文件失败（%d 个）" % self.files_failed
            else:
                result["status"] = "failed"
                result["message"] = "备份失败，请检查错误"
            if self.errors:
                result["message"] += "；" + "；".join(self.errors[:3])

        except BackupCancelled:
            self.end_dt = datetime.now()
            result["status"] = "cancelled"
            result["message"] = "用户取消备份"
        except Exception as e:
            self.end_dt = datetime.now()
            result["status"] = "failed"
            result["message"] = "备份出错：%s" % e

        duration = (self.end_dt or datetime.now()) - self.start_dt
        result.update({
            "end_time": self.end_dt.strftime("%Y-%m-%d %H:%M:%S") if self.end_dt else "",
            "duration_sec": round(duration.total_seconds(), 2),
            "files_total": self.files_total,
            "files_copied": self.files_copied,
            "files_skipped": self.files_skipped,
            "files_failed": self.files_failed,
            "bytes_copied": self.bytes_copied,
        })
        self.current_file = ""
        self._emit("完成")
        return result

    def _validate(self):
        if not self.source or not self.target:
            raise ValueError("请先在设置里填写源路径和目标路径")
        if not path_exists(self.source):
            raise ValueError("源路径不存在或无法访问：%s" % self.source)
        if norm_path(self.source) == norm_path(self.target):
            raise ValueError("源路径和目标路径不能相同")
        # 目标必须是源的子目录以外——防止把自己复制进自己
        try:
            s = long_path(self.source).rstrip("\\/") + os.sep
            t = long_path(self.target).rstrip("\\/") + os.sep
            if t.startswith(s):
                raise ValueError("目标路径不能位于源路径内部，否则会无限复制")
        except ValueError:
            raise
        if not path_exists(self.target):
            os.makedirs(long_path(self.target), exist_ok=True)

    def _scan(self):
        exclude = set(x.lower() for x in self.cfg.get("exclude_dirs", []))
        result = []
        src_root = long_path(self.source)
        for root, dirs, files in os.walk(src_root, topdown=True):
            self._check_cancel()
            dirs[:] = [d for d in dirs if d.lower() not in exclude]
            for name in files:
                self._check_cancel()
                src_file = os.path.join(root, name)
                try:
                    rel = os.path.relpath(src_file, src_root)
                except ValueError:
                    continue
                dst_file = os.path.join(long_path(self.target), rel)
                self.seen_rel.add(rel)
                result.append((src_file, dst_file, rel))
        return result

    def _delete_extra(self):
        """删除目标里源已不存在的文件（默认关闭，避免误删）。"""
        dst_root = long_path(self.target)
        src_root = long_path(self.source)
        for root, dirs, files in os.walk(dst_root, topdown=True):
            self._check_cancel()
            for name in files:
                dst_file = os.path.join(root, name)
                try:
                    rel = os.path.relpath(dst_file, dst_root)
                except ValueError:
                    continue
                if rel not in self.seen_rel:
                    try:
                        os.remove(dst_file)
                    except Exception as e:
                        self.errors.append("删除多余文件失败 %s: %s" % (rel, e))
