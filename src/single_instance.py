# -*- coding: utf-8 -*-
"""单实例锁：确保同一个用户会话里只运行一个喵备份管家、只有一个托盘图标。

原理：Windows 命名互斥体。第一个实例创建成功后一直持有句柄；
第二个实例创建时发现同名互斥体已存在（ERROR_ALREADY_EXISTS），
就把已有窗口恢复显示并置前，然后自己安静退出。

互斥体由系统持有，进程无论正常退出还是崩溃，句柄都会被释放，
不会出现"程序关了却再也打不开"的死锁。
"""
import ctypes
from ctypes import wintypes

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)

ERROR_ALREADY_EXISTS = 183
SW_RESTORE = 9
SW_SHOW = 5

# 每会话一个实例即可；用固定名字保证跨exe路径也能识别（桌面旧exe与新exe算同一个）
MUTEX_NAME = "Local\\MiaoBackupManager_SingleInstance"
WINDOW_TITLE_KEY = "喵备份管家"

# 必须持有一个全局引用，防止互斥体句柄被 Python GC 关闭
_mutex_handle = None


def acquire():
    """尝试获取单实例锁。

    返回 True：本进程是第一个实例，可以正常启动。
    返回 False：已有实例在运行，已尝试激活其窗口，本进程应退出。
    """
    global _mutex_handle
    handle = kernel32.CreateMutexW(None, True, MUTEX_NAME)
    if not handle:
        # 创建失败（极罕见）时放行，避免软件完全打不开
        return True
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        _activate_existing_window()
        return False
    _mutex_handle = handle
    return True


def release():
    """释放互斥体（供更新重启前调用，让新实例能顺利拿到锁）。"""
    global _mutex_handle
    if _mutex_handle:
        try:
            kernel32.CloseHandle(_mutex_handle)
        except Exception:
            pass
        _mutex_handle = None


def _activate_existing_window():
    """找到已运行实例的窗口，恢复显示并置前（含最小化到托盘的情况）。"""
    found = []

    EnumWindowsProc = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, lparam):
        length = user32.GetWindowTextLengthW(hwnd)
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value or ""
            if WINDOW_TITLE_KEY in title:
                found.append((hwnd, title))
                return False  # 找到就停止枚举
        return True

    try:
        user32.EnumWindows(EnumWindowsProc(cb), 0)
    except Exception:
        pass

    if not found:
        return False
    hwnd, _title = found[0]
    try:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        else:
            user32.ShowWindow(hwnd, SW_SHOW)
        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
    except Exception:
        pass
    return True
