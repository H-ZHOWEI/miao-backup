# -*- coding: utf-8 -*-
"""配置读写与默认值。配置文件与 exe 放在同一目录，方便用户备份。"""
import json
import os
import sys

APP_NAME = "喵备份管家"
VERSION = "1.4.0"

# 更新清单模板：发布到 GitHub 后，把 raw 地址填进 update.manifest_urls
UPDATE_REPO = "H-ZHOWEI/miao-backup"


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


CONFIG_PATH = os.path.join(app_dir(), "config.json")
DB_PATH = os.path.join(app_dir(), "backup_history.db")

DEFAULT_CONFIG = {
    "source_path": "",
    "target_path": "",
    "schedule": {
        "enabled": True,
        "type": "weekly",       # daily | weekly | monthly
        "weekday": 5,           # 0=周一 ... 6=周日
        "day": 1,               # 每月几号
        "time": "20:00",
    },
    "reminder": {
        "enabled": True,
        "snooze_minutes": 10,
        "popup": True,
        "sound": True,
    },
    "compare_mode": "mtime_size",   # mtime_size | size | always
    "delete_extra": False,
    "exclude_dirs": ["$RECYCLE.BIN", "System Volume Information", "@eaDir", ".git"],
    "auto_run_on_due": False,
    "auto_start": False,   # 开机自启动（写当前用户注册表 Run 键）
    "hide_on_close": True,
    "history_retention_days": 365,
    "update": {
        "enabled": True,
        "check_on_start": True,
        "manifest_urls": [],
        "skip_version": "",
    },
    "last_notified_key": "",
}


def _deep_merge(base, override):
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # deep copy
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = _deep_merge(cfg, json.load(f))
        except Exception:
            pass
    if UPDATE_REPO and not cfg["update"]["manifest_urls"]:
        # API 直链优先：raw.githubusercontent.com 边缘节点会缓存旧清单，
        # 导致新版本发布后长时间读不到；API 接口始终返回仓库最新内容。
        cfg["update"]["manifest_urls"] = [
            "https://api.github.com/repos/%s/contents/version.json" % UPDATE_REPO,
            "https://raw.githubusercontent.com/%s/main/version.json" % UPDATE_REPO,
        ]
    return cfg


def save_config(cfg):
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


def config_exists():
    return os.path.exists(CONFIG_PATH)
