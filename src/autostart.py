# -*- coding: utf-8 -*-
"""开机自启动：写当前用户注册表 Run 键，无需管理员权限。

勾选即生效；程序每次启动时还会自动把注册表与配置对齐，
exe 被移动/改名后重新保存一次设置即可修复自启动路径。
"""
import os
import sys

try:
    import winreg
except ImportError:  # 非 Windows 环境（开发/测试）兜底
    winreg = None

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "喵备份管家"


def _command():
    """注册表里要写的启动命令。打包 exe 用 exe 自身路径；未打包（开发）返回 None。"""
    if not getattr(sys, "frozen", False):
        return None
    exe = os.path.abspath(sys.executable)
    return '"%s"' % exe


def is_enabled():
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as k:
            val, _t = winreg.QueryValueEx(k, VALUE_NAME)
            return bool(val)
    except OSError:
        return False


def enable():
    cmd = _command()
    if cmd is None:
        return False, "当前为开发环境，未打包 exe，无法注册自启动。"
    if winreg is None:
        return False, "非 Windows 系统不支持自启动。"
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.SetValueEx(k, VALUE_NAME, 0, winreg.REG_SZ, cmd)
        return True, ""
    except OSError as e:
        return False, "写入注册表失败：%s" % e


def disable():
    if winreg is None:
        return True, ""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, VALUE_NAME)
        return True, ""
    except FileNotFoundError:
        return True, ""  # 本来就没有，视为成功
    except OSError as e:
        return False, "删除注册表项失败：%s" % e


def sync(enabled):
    """把注册表状态同步为 enabled。返回 (成功, 错误信息)。"""
    return enable() if enabled else disable()
