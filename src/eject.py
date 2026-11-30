# -*- coding: utf-8 -*-
"""安全弹出本地备份盘。

静默弹出：卸载卷 -> 解除介质锁定 -> 弹出介质。
失败兜底：调用系统「安全删除硬件」窗口让用户手动点。
安全保护：拒绝系统盘、拒绝 UNC 网络路径、拒绝非本地盘符。
"""
import ctypes
import os
import re
import subprocess
from ctypes import wintypes

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

FSCTL_DISMOUNT_VOLUME = 0x00090020
IOCTL_STORAGE_EJECT_MEDIA = 0x002D4808
IOCTL_STORAGE_MEDIA_REMOVAL = 0x002D4804


class PREVENT_MEDIA_REMOVAL(ctypes.Structure):
    _fields_ = [("PreventMediaRemoval", wintypes.BOOLEAN)]


def drive_from_path(path):
    """从路径提取盘符 'E:'；UNC 或无效路径返回 None。"""
    if not path:
        return None
    p = str(path).strip().strip('"')
    if p.startswith("\\\\"):
        return None
    m = re.match(r"^([A-Za-z]):", p)
    return (m.group(1).upper() + ":") if m else None


def is_system_drive(drive):
    """判断是否为系统盘（禁止弹出）。"""
    if not drive:
        return False
    try:
        system = os.environ.get("SystemDrive", "C:").upper().rstrip("\\")
        return drive.upper() == system.upper()
    except Exception:
        return drive.upper() == "C:"


def _open_volume(drive):
    path = "\\\\.\\" + drive
    h = kernel32.CreateFileW(
        path, GENERIC_READ | GENERIC_WRITE,
        FILE_SHARE_READ | FILE_SHARE_WRITE,
        None, OPEN_EXISTING, 0, None)
    return h


def _device_io_control(handle, code, in_buf=None, in_size=0):
    out = wintypes.DWORD()
    ptr = None
    if in_buf is not None:
        ptr = ctypes.byref(in_buf)
    ok = kernel32.DeviceIoControl(
        handle, code, ptr, in_size, None, 0, ctypes.byref(out), None)
    return bool(ok), ctypes.get_last_error()


def eject(drive):
    """静默安全弹出盘符。

    返回 (ok, message)。失败时 message 为中文原因，调用方可决定是否兜底弹窗。
    """
    if not drive or not re.match(r"^[A-Za-z]:$", drive or ""):
        return False, "目标路径不是本地磁盘盘符，无法弹出"
    drive = drive.upper()
    if is_system_drive(drive):
        return False, "这是系统盘，禁止弹出"
    if not os.path.exists(drive + os.sep):
        return False, "盘符 %s 当前不存在，可能已拔出" % drive

    handle = _open_volume(drive)
    if handle == INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        return False, "无法打开磁盘 %s（错误码 %d），可能正被其他程序占用" % (drive, err)
    try:
        # 1) 卸载卷，刷新所有缓存
        ok, err = _device_io_control(handle, FSCTL_DISMOUNT_VOLUME)
        if not ok:
            if err == 32:  # ERROR_SHARING_VIOLATION
                return False, "磁盘正被占用（如资源管理器打开着该盘），请关闭后重试"
            return False, "卸载卷失败（错误码 %d）" % err

        # 2) 解除介质移除保护
        unlock = PREVENT_MEDIA_REMOVAL(False)
        ok, err = _device_io_control(
            handle, IOCTL_STORAGE_MEDIA_REMOVAL, unlock, ctypes.sizeof(unlock))
        if not ok:
            return False, "解除磁盘锁定失败（错误码 %d）" % err

        # 3) 弹出介质
        ok, err = _device_io_control(handle, IOCTL_STORAGE_EJECT_MEDIA)
        if not ok:
            if err == 1:  # ERROR_INVALID_FUNCTION
                return False, "该磁盘不支持程序弹出，请用系统托盘的安全删除硬件"
            return False, "弹出失败（错误码 %d）" % err
        return True, "磁盘 %s 已安全弹出，现在可以拔盘了" % drive
    finally:
        kernel32.CloseHandle(handle)


def open_system_eject_dialog():
    """兜底：打开系统自带的「安全删除硬件」窗口。"""
    try:
        subprocess.Popen(
            ["rundll32.exe", "shell32.dll,Control_RunDLL", "hotplug.dll"],
            shell=False)
        return True
    except Exception:
        return False
