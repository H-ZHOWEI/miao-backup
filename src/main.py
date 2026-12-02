# -*- coding: utf-8 -*-
"""喵备份管家 - 主界面：提醒 + 真正备份 + 历史记录 + 台式机查看。"""
import os
import queue
import sys
import threading
import time
import tkinter as tk
from datetime import datetime, timedelta
from tkinter import filedialog, messagebox, ttk

# 保证打包后能 import 同目录模块
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config as cfgmod
import eject as ejectmod
import history as histmod
import autostart
import single_instance
import updater
from backup import BackupEngine, friendly_bytes, friendly_duration, path_exists, norm_path
from config import APP_NAME, VERSION, app_dir, load_config, save_config

try:
    import pystray
    from PIL import Image, ImageDraw
    HAS_TRAY = True
except Exception:
    HAS_TRAY = False


WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def due_key(cfg, last_success):
    """计算当前周期的提醒标识；返回 None 表示未到期或已完成。"""
    sch = cfg.get("schedule", {})
    if not sch.get("enabled", True):
        return None
    now = datetime.now()
    try:
        hh, mm = [int(x) for x in sch.get("time", "20:00").split(":")]
    except Exception:
        hh, mm = 20, 0
    typ = sch.get("type", "weekly")
    if typ == "daily":
        due = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        key = now.strftime("%Y-%m-%d")
    elif typ == "monthly":
        day = int(sch.get("day", 1))
        try:
            due = now.replace(day=day, hour=hh, minute=mm, second=0, microsecond=0)
        except ValueError:
            return None
        key = now.strftime("%Y-%m")
    else:
        wd = int(sch.get("weekday", 5))
        monday = (now - timedelta(days=now.weekday())).replace(
            hour=hh, minute=mm, second=0, microsecond=0)
        due = monday + timedelta(days=wd)
        key = due.strftime("%Y-W%W")
    if now < due:
        return None
    if last_success:
        try:
            last = datetime.strptime(last_success["start_time"], "%Y-%m-%d %H:%M:%S")
            if last >= due:
                return None
        except Exception:
            pass
    return key


def next_backup_text(cfg, last_success):
    sch = cfg.get("schedule", {})
    if not sch.get("enabled", True):
        return "已关闭定时提醒"
    try:
        hh, mm = [int(x) for x in sch.get("time", "20:00").split(":")]
    except Exception:
        hh, mm = 20, 0
    now = datetime.now()
    typ = sch.get("type", "weekly")
    if typ == "daily":
        nxt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        desc = "每天 %02d:%02d" % (hh, mm)
    elif typ == "monthly":
        day = int(sch.get("day", 1))
        year, month = now.year, now.month
        try:
            nxt = datetime(year, month, day, hh, mm)
            if nxt <= now:
                month += 1
                if month > 12:
                    month, year = 1, year + 1
                nxt = datetime(year, month, day, hh, mm)
        except ValueError:
            return "日期设置无效"
        desc = "每月 %d 号 %02d:%02d" % (day, hh, mm)
    else:
        wd = int(sch.get("weekday", 5))
        monday = (now - timedelta(days=now.weekday())).replace(hour=hh, minute=mm, second=0, microsecond=0)
        nxt = monday + timedelta(days=wd)
        if nxt <= now:
            nxt += timedelta(days=7)
        desc = "每%s %02d:%02d" % (WEEKDAYS[wd] if 0 <= wd < 7 else "周一", hh, mm)
    delta = nxt - now
    days = delta.days
    hours = delta.seconds // 3600
    mins = (delta.seconds % 3600) // 60
    return "%s（约 %d天%d小时%d分后）" % (desc, days, hours, mins)


def make_tray_image():
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((4, 4, 60, 60), fill=(30, 110, 190, 255))
    d.arc((14, 14, 50, 50), start=40, end=320, fill=(255, 255, 255, 255), width=6)
    d.polygon([(48, 18), (54, 28), (42, 28)], fill=(255, 255, 255, 255))
    d.ellipse((26, 26, 38, 38), fill=(255, 255, 255, 255))
    return img


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.db = histmod.HistoryDB(cfgmod.DB_PATH)
        self.q = queue.Queue()
        self.cancel_event = threading.Event()
        self.backup_thread = None
        self.running = False
        self.tray_icon = None
        self.update_info = None
        self.hit_source = None
        self.snooze_until = None

        # 启动时把注册表自启动项与配置对齐（exe 被移动/改名后路径自动修复）
        try:
            autostart.sync(bool(self.cfg.get("auto_start", False)))
        except Exception:
            pass

        root.title("%s  v%s" % (APP_NAME, VERSION))
        root.geometry("980x680")
        root.minsize(880, 600)
        self._build_style()
        self._build_ui()
        self._refresh_all()
        self._start_workers()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------- 样式 ----------
    def _build_style(self):
        s = ttk.Style()
        try:
            s.theme_use("clam")
        except Exception:
            pass
        s.configure("TNotebook.Tab", padding=(16, 8), font=("Microsoft YaHei UI", 10))
        s.configure("Title.TLabel", font=("Microsoft YaHei UI", 18, "bold"))
        s.configure("Sub.TLabel", font=("Microsoft YaHei UI", 10), foreground="#666666")
        s.configure("Card.TLabelframe.Label", font=("Microsoft YaHei UI", 11, "bold"))
        s.configure("Big.TButton", font=("Microsoft YaHei UI", 11, "bold"), padding=(18, 10))
        s.configure("OK.TLabel", foreground="#1a7f37", font=("Microsoft YaHei UI", 10, "bold"))
        s.configure("Bad.TLabel", foreground="#c0392b", font=("Microsoft YaHei UI", 10, "bold"))

    # ---------- 界面 ----------
    def _build_ui(self):
        head = ttk.Frame(self.root, padding=(14, 10))
        head.pack(fill="x")
        ttk.Label(head, text=APP_NAME, style="Title.TLabel").pack(side="left")
        ttk.Label(head, text="  备份提醒 · 真实执行 · 历史可查", style="Sub.TLabel").pack(side="left", pady=(8, 0))
        self.version_lbl = ttk.Label(head, text="v%s" % VERSION, style="Sub.TLabel")
        self.version_lbl.pack(side="right", padx=(6, 0), pady=(8, 0))
        ttk.Button(head, text="检查更新", command=self._manual_check_update, width=12).pack(side="right", pady=(4, 0))

        self.banner = ttk.Frame(self.root, padding=(14, 0))
        self.banner.pack(fill="x")
        self.banner_lbl = ttk.Label(self.banner, text="", wraplength=900, style="Sub.TLabel")
        self.banner_lbl.pack(side="left", fill="x", expand=True)
        self.banner_btns = ttk.Frame(self.banner)
        self.banner_btns.pack(side="right")
        self.banner.pack_forget()

        self.nb = ttk.Notebook(self.root)
        self.nb.pack(fill="both", expand=True, padx=12, pady=(6, 12))

        self.tab_overview = ttk.Frame(self.nb, padding=16)
        self.tab_run = ttk.Frame(self.nb, padding=16)
        self.tab_history = ttk.Frame(self.nb, padding=16)
        self.tab_settings = ttk.Frame(self.nb, padding=16)
        self.nb.add(self.tab_overview, text="概览")
        self.nb.add(self.tab_run, text="立即备份")
        self.nb.add(self.tab_history, text="历史记录")
        self.nb.add(self.tab_settings, text="设置")

        self._build_overview()
        self._build_run()
        self._build_history()
        self._build_settings()

    def _build_overview(self):
        f = self.tab_overview
        ttk.Label(f, text="备份状态一览", style="Title.TLabel").pack(anchor="w", pady=(0, 14))

        card = ttk.LabelFrame(f, text="  最近一次备份  ", style="Card.TLabelframe", padding=16)
        card.pack(fill="x", pady=(0, 12))
        self.last_status = ttk.Label(card, text="尚无备份记录", style="Sub.TLabel")
        self.last_status.pack(anchor="w")
        self.last_detail = ttk.Label(card, text="设置好路径后，点「立即备份」开始第一次保护。", style="Sub.TLabel")
        self.last_detail.pack(anchor="w", pady=(6, 0))

        grid = ttk.Frame(f)
        grid.pack(fill="x", pady=(0, 12))
        self.stat_labels = {}
        for i, (key, title) in enumerate([("ok", "成功备份次数"), ("copied", "累计复制文件"),
                                          ("bytes", "累计备份数据量"), ("next", "下次备份")]):
            cell = ttk.LabelFrame(grid, text="  " + title + "  ", padding=12)
            cell.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0))
            grid.columnconfigure(i, weight=1)
            lbl = ttk.Label(cell, text="-", font=("Microsoft YaHei UI", 12, "bold"))
            lbl.pack(anchor="w")
            self.stat_labels[key] = lbl

        box = ttk.LabelFrame(f, text="  快捷操作  ", padding=16)
        box.pack(fill="x")
        ttk.Button(box, text="立即开始备份", style="Big.TButton", command=self._goto_run).pack(side="left")
        ttk.Button(box, text="查看历史记录", command=lambda: self.nb.select(2)).pack(side="left", padx=10)
        ttk.Button(box, text="打开设置", command=lambda: self.nb.select(3)).pack(side="left")

        drive_box = ttk.LabelFrame(f, text="  冷备份盘  ", padding=16)
        drive_box.pack(fill="x", pady=(12, 0))
        self.eject_lbl_overview = ttk.Label(drive_box, text="目标盘符：未设置", style="Sub.TLabel")
        self.eject_lbl_overview.pack(anchor="w")
        self.eject_btn_overview = ttk.Button(
            drive_box, text="安全弹出备份盘", command=self._eject_drive)
        self.eject_btn_overview.pack(anchor="w", pady=(8, 0))

        ttk.Label(f, text="备份完成后点「安全弹出备份盘」，看到提示后再拔盘；平时拔下离线存放。",
                  style="Sub.TLabel").pack(anchor="w", pady=(16, 0))

    def _build_run(self):
        f = self.tab_run
        ttk.Label(f, text="立即备份", style="Title.TLabel").pack(anchor="w", pady=(0, 14))

        paths = ttk.LabelFrame(f, text="  备份路径  ", padding=14)
        paths.pack(fill="x", pady=(0, 12))
        self.run_src = ttk.Label(paths, text="源路径：未设置", style="Sub.TLabel")
        self.run_src.pack(anchor="w")
        self.run_dst = ttk.Label(paths, text="目标路径：未设置", style="Sub.TLabel")
        self.run_dst.pack(anchor="w", pady=(4, 0))

        prog = ttk.LabelFrame(f, text="  备份进度  ", padding=14)
        prog.pack(fill="x", pady=(0, 12))
        self.progress = ttk.Progressbar(prog, mode="determinate", maximum=100)
        self.progress.pack(fill="x")
        self.prog_text = ttk.Label(prog, text="未开始", style="Sub.TLabel")
        self.prog_text.pack(anchor="w", pady=(8, 0))
        self.current_file = ttk.Label(prog, text="", style="Sub.TLabel")
        self.current_file.pack(anchor="w", pady=(2, 0))

        btns = ttk.Frame(f)
        btns.pack(fill="x", pady=(0, 12))
        self.start_btn = ttk.Button(btns, text="开始备份", style="Big.TButton", command=self._start_backup)
        self.start_btn.pack(side="left")
        self.cancel_btn = ttk.Button(btns, text="取消备份", command=self._cancel_backup, state="disabled")
        self.cancel_btn.pack(side="left", padx=10)
        self.eject_btn_run = ttk.Button(btns, text="安全弹出备份盘", command=self._eject_drive)
        self.eject_btn_run.pack(side="left", padx=10)

        logf = ttk.LabelFrame(f, text="  本次结果  ", padding=10)
        logf.pack(fill="both", expand=True)
        self.result_text = tk.Text(logf, height=10, wrap="word", font=("Consolas", 10))
        self.result_text.pack(fill="both", expand=True)
        self.result_text.configure(state="disabled")

    def _build_history(self):
        f = self.tab_history
        top = ttk.Frame(f)
        top.pack(fill="x", pady=(0, 10))
        ttk.Label(top, text="备份历史记录", style="Title.TLabel").pack(side="left")
        ttk.Button(top, text="刷新", command=self._refresh_history).pack(side="right")
        ttk.Button(top, text="导出 CSV", command=self._export_csv).pack(side="right", padx=6)
        ttk.Button(top, text="删除选中", command=self._delete_selected).pack(side="right", padx=6)

        cols = ("id", "start", "duration", "status", "copied", "skipped", "failed", "bytes")
        self.tree = ttk.Treeview(f, columns=cols, show="headings", height=18)
        heads = {"id": "编号", "start": "开始时间", "duration": "用时", "status": "结果",
                 "copied": "复制", "skipped": "跳过", "failed": "失败", "bytes": "数据量"}
        widths = {"id": 60, "start": 170, "duration": 110, "status": 90,
                  "copied": 80, "skipped": 80, "failed": 70, "bytes": 110}
        for c in cols:
            self.tree.heading(c, text=heads[c])
            self.tree.column(c, width=widths[c], anchor="center")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", self._show_history_detail)
        sb = ttk.Scrollbar(f, orient="vertical", command=self.tree.yview)
        sb.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=sb.set)

    def _build_settings(self):
        f = self.tab_settings
        canvas = ttk.Frame(f)
        canvas.pack(fill="both", expand=True)

        def titled(label):
            lf = ttk.LabelFrame(canvas, text="  " + label + "  ", padding=12)
            lf.pack(fill="x", pady=(0, 12))
            return lf

        p = titled("备份路径（源路径填 NAS 网络地址，目标路径填台式机备份盘）")
        self.src_var = tk.StringVar()
        self.dst_var = tk.StringVar()
        ttk.Label(p, text="源路径（NAS）").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(p, textvariable=self.src_var, width=64).grid(row=0, column=1, sticky="w", padx=8)
        ttk.Button(p, text="浏览", command=lambda: self._browse(self.src_var, "选择 NAS 源文件夹")).grid(row=0, column=2)
        ttk.Label(p, text="目标路径（备份盘）").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(p, textvariable=self.dst_var, width=64).grid(row=1, column=1, sticky="w", padx=8)
        ttk.Button(p, text="浏览", command=lambda: self._browse(self.dst_var, "选择备份盘目标文件夹")).grid(row=1, column=2)
        ttk.Label(p, text="例：源 \\\\192.168.1.50\\照片\\手机备份   目标 E:\\照片冷备份",
                  style="Sub.TLabel").grid(row=2, column=1, sticky="w", padx=8, pady=(2, 0))

        s = titled("提醒计划")
        self.sch_enabled = tk.BooleanVar()
        ttk.Checkbutton(s, text="开启定时提醒", variable=self.sch_enabled).grid(row=0, column=0, sticky="w")
        self.sch_type = tk.StringVar()
        ttk.Label(s, text="频率").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Combobox(s, textvariable=self.sch_type, values=["weekly", "daily", "monthly"],
                     state="readonly", width=12).grid(row=1, column=1, sticky="w", padx=8)
        self.sch_weekday = tk.StringVar()
        ttk.Label(s, text="星期").grid(row=1, column=2, sticky="w")
        ttk.Combobox(s, textvariable=self.sch_weekday, values=WEEKDAYS, state="readonly", width=8).grid(row=1, column=3, sticky="w", padx=6)
        self.sch_day = tk.StringVar()
        ttk.Label(s, text="每月几号").grid(row=1, column=4, sticky="w")
        ttk.Spinbox(s, textvariable=self.sch_day, from_=1, to=28, width=6).grid(row=1, column=5, sticky="w", padx=6)
        self.sch_time = tk.StringVar()
        ttk.Label(s, text="时间").grid(row=1, column=6, sticky="w")
        ttk.Entry(s, textvariable=self.sch_time, width=10).grid(row=1, column=7, sticky="w", padx=6)

        r = titled("提醒方式")
        self.rem_enabled = tk.BooleanVar()
        self.rem_popup = tk.BooleanVar()
        self.rem_sound = tk.BooleanVar()
        self.rem_snooze = tk.StringVar()
        ttk.Checkbutton(r, text="到期弹窗提醒", variable=self.rem_enabled).grid(row=0, column=0, sticky="w")
        ttk.Checkbutton(r, text="显示系统通知", variable=self.rem_popup).grid(row=0, column=1, sticky="w", padx=16)
        ttk.Checkbutton(r, text="提示音", variable=self.rem_sound).grid(row=0, column=2, sticky="w")
        ttk.Label(r, text="稍后提醒分钟数").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Spinbox(r, textvariable=self.rem_snooze, from_=1, to=120, width=8).grid(row=1, column=1, sticky="w", padx=8)

        o = titled("备份选项")
        self.cmp_mode = tk.StringVar()
        self.del_extra = tk.BooleanVar()
        self.auto_run = tk.BooleanVar()
        self.hide_close = tk.BooleanVar()
        self.auto_start = tk.BooleanVar()
        ttk.Label(o, text="比对方式").grid(row=0, column=0, sticky="w")
        ttk.Combobox(o, textvariable=self.cmp_mode, values=["mtime_size", "size", "always"],
                     state="readonly", width=14).grid(row=0, column=1, sticky="w", padx=8)
        ttk.Checkbutton(o, text="删除目标中源已不存在的文件（谨慎开启）", variable=self.del_extra).grid(row=1, column=0, columnspan=3, sticky="w", pady=4)
        ttk.Checkbutton(o, text="到期时自动开始备份（不勾则只提醒）", variable=self.auto_run).grid(row=2, column=0, columnspan=3, sticky="w")
        ttk.Checkbutton(o, text="关闭窗口时最小化到托盘（推荐常驻）", variable=self.hide_close).grid(row=3, column=0, columnspan=3, sticky="w")
        ttk.Checkbutton(o, text="开机自动启动（勾选并保存后生效，启动后在托盘后台运行）", variable=self.auto_start).grid(row=4, column=0, columnspan=3, sticky="w")

        u = titled("更新设置（发布到 GitHub 后填写 version.json 地址）")
        self.upd_enabled = tk.BooleanVar()
        self.upd_check = tk.BooleanVar()
        self.upd_urls = tk.Text(u, height=3, width=70)
        ttk.Checkbutton(u, text="启用检查更新", variable=self.upd_enabled).grid(row=0, column=0, sticky="w")
        ttk.Checkbutton(u, text="启动时静默检查", variable=self.upd_check).grid(row=0, column=1, sticky="w", padx=16)
        ttk.Label(u, text="清单地址（每行一个）").grid(row=1, column=0, sticky="nw", pady=4)
        self.upd_urls.grid(row=1, column=1, columnspan=2, sticky="w")

        ttk.Button(canvas, text="保存设置", style="Big.TButton", command=self._save_settings).pack(pady=(4, 0))
        ttk.Label(canvas, text="配置文件保存在 exe 同目录 config.json，建议也备份一份。",
                  style="Sub.TLabel").pack(pady=(8, 0))

    # ---------- 数据刷新 ----------
    def _refresh_all(self):
        self._refresh_settings_ui()
        self._refresh_overview()
        self._refresh_history()
        self.run_src.configure(text="源路径：%s" % (self.cfg.get("source_path") or "未设置"))
        self.run_dst.configure(text="目标路径：%s" % (self.cfg.get("target_path") or "未设置"))
        self._refresh_eject_ui()

    def _refresh_eject_ui(self):
        """根据目标路径刷新弹出按钮的显示与可用状态。"""
        dst = self.cfg.get("target_path", "")
        drive = ejectmod.drive_from_path(dst)
        if drive and not ejectmod.is_system_drive(drive):
            label = "安全弹出备份盘（%s）" % drive
            tip = "目标盘符：%s" % drive
            enable = True
        elif drive and ejectmod.is_system_drive(drive):
            label = "安全弹出备份盘"
            tip = "目标盘符：%s（系统盘，不可弹出）" % drive
            enable = False
        elif dst.startswith("\\\\"):
            label = "安全弹出备份盘"
            tip = "目标为网络路径，无需/无法弹出本地盘"
            enable = False
        else:
            label = "安全弹出备份盘"
            tip = "目标盘符：未设置本地盘符"
            enable = False
        state = "normal" if (enable and not self.running) else "disabled"
        self.eject_btn_run.configure(text=label, state=state)
        self.eject_btn_overview.configure(text=label, state=state)
        self.eject_lbl_overview.configure(text=tip)

    def _refresh_settings_ui(self):
        c = self.cfg
        self.src_var.set(c.get("source_path", ""))
        self.dst_var.set(c.get("target_path", ""))
        s = c.get("schedule", {})
        self.sch_enabled.set(bool(s.get("enabled", True)))
        self.sch_type.set(s.get("type", "weekly"))
        self.sch_weekday.set(WEEKDAYS[int(s.get("weekday", 5))] if 0 <= int(s.get("weekday", 5)) < 7 else "周六")
        self.sch_day.set(str(s.get("day", 1)))
        self.sch_time.set(s.get("time", "20:00"))
        r = c.get("reminder", {})
        self.rem_enabled.set(bool(r.get("enabled", True)))
        self.rem_popup.set(bool(r.get("popup", True)))
        self.rem_sound.set(bool(r.get("sound", True)))
        self.rem_snooze.set(str(r.get("snooze_minutes", 10)))
        self.cmp_mode.set(c.get("compare_mode", "mtime_size"))
        self.del_extra.set(bool(c.get("delete_extra", False)))
        self.auto_run.set(bool(c.get("auto_run_on_due", False)))
        self.hide_close.set(bool(c.get("hide_on_close", True)))
        self.auto_start.set(bool(c.get("auto_start", False)))
        u = c.get("update", {})
        self.upd_enabled.set(bool(u.get("enabled", True)))
        self.upd_check.set(bool(u.get("check_on_start", True)))
        self.upd_urls.delete("1.0", "end")
        self.upd_urls.insert("1.0", "\n".join(u.get("manifest_urls", [])))

    def _refresh_overview(self):
        last = self.db.last_success()
        if last:
            self.last_status.configure(text="✅ 上次备份成功  ·  %s" % last["start_time"], style="OK.TLabel")
            self.last_detail.configure(
                text="用时 %s  ·  复制 %d 个 / 跳过 %d 个 / 失败 %d 个  ·  数据量 %s" % (
                    friendly_duration(last["duration_sec"]), last["files_copied"],
                    last["files_skipped"], last["files_failed"], friendly_bytes(last["bytes_copied"])))
        else:
            self.last_status.configure(text="⚠ 尚无备份记录", style="Bad.TLabel")
            self.last_detail.configure(text="设置好路径后，点「立即备份」开始第一次保护。")
        st = self.db.stats()
        self.stat_labels["ok"].configure(text=str(st["ok"]))
        self.stat_labels["copied"].configure(text=str(st["copied"]))
        self.stat_labels["bytes"].configure(text=friendly_bytes(st["bytes"]))
        self.stat_labels["next"].configure(text=next_backup_text(self.cfg, last))

    def _refresh_history(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        for r in self.db.list():
            status = r["status"]
            tag = "ok" if status in ("success", "partial") else ("bad" if status == "failed" else "warn")
            self.tree.insert("", "end", iid=str(r["id"]), values=(
                r["id"], r["start_time"], friendly_duration(r["duration_sec"]),
                {"success": "成功", "partial": "部分成功", "failed": "失败", "cancelled": "已取消"}.get(status, status),
                r["files_copied"], r["files_skipped"], r["files_failed"], friendly_bytes(r["bytes_copied"]),
            ), tags=(tag,))
        self.tree.tag_configure("ok", foreground="#1a7f37")
        self.tree.tag_configure("bad", foreground="#c0392b")
        self.tree.tag_configure("warn", foreground="#b8860b")

    # ---------- 设置 ----------
    def _browse(self, var, title):
        p = filedialog.askdirectory(title=title)
        if p:
            var.set(p)

    def _save_settings(self):
        c = self.cfg
        c["source_path"] = norm_path(self.src_var.get())
        c["target_path"] = norm_path(self.dst_var.get())
        c["schedule"] = {
            "enabled": self.sch_enabled.get(),
            "type": self.sch_type.get(),
            "weekday": max(0, WEEKDAYS.index(self.sch_weekday.get())) if self.sch_weekday.get() in WEEKDAYS else 5,
            "day": int(self.sch_day.get()) if self.sch_day.get().isdigit() else 1,
            "time": self.sch_time.get() or "20:00",
        }
        c["reminder"] = {
            "enabled": self.rem_enabled.get(),
            "popup": self.rem_popup.get(),
            "sound": self.rem_sound.get(),
            "snooze_minutes": int(self.rem_snooze.get()) if self.rem_snooze.get().isdigit() else 10,
        }
        c["compare_mode"] = self.cmp_mode.get()
        c["delete_extra"] = self.del_extra.get()
        c["auto_run_on_due"] = self.auto_run.get()
        c["hide_on_close"] = self.hide_close.get()
        c["auto_start"] = self.auto_start.get()
        ok, err = autostart.sync(c["auto_start"])  # 勾选保存后立即写注册表
        if not ok:
            messagebox.showwarning(APP_NAME, "开机自启动设置失败：\n%s" % err, parent=self.root)
        urls = [x.strip() for x in self.upd_urls.get("1.0", "end").splitlines() if x.strip()]
        c["update"]["enabled"] = self.upd_enabled.get()
        c["update"]["check_on_start"] = self.upd_check.get()
        c["update"]["manifest_urls"] = urls
        save_config(c)
        self._refresh_all()
        messagebox.showinfo(APP_NAME, "设置已保存。", parent=self.root)

    # ---------- 备份 ----------
    def _goto_run(self):
        self.nb.select(1)

    def _start_backup(self, auto=False):
        if self.running:
            return
        src = self.cfg.get("source_path", "")
        dst = self.cfg.get("target_path", "")
        if not src or not dst:
            messagebox.showwarning(APP_NAME, "请先到「设置」填写源路径和目标路径。", parent=self.root)
            self.nb.select(3)
            return
        if not path_exists(src):
            if not messagebox.askyesno(APP_NAME,
                    "源路径当前无法访问：\n%s\n\n可能是 NAS 未开机或网络路径未连通。仍要继续吗？" % src,
                    parent=self.root):
                return
        self.running = True
        self.cancel_event.clear()
        self.start_btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self.eject_btn_run.configure(state="disabled")
        self.eject_btn_overview.configure(state="disabled")
        self.progress.configure(value=0)
        self.prog_text.configure(text="准备中…")
        self.current_file.configure(text="")
        self._set_result("开始时间：%s\n源：%s\n目标：%s\n\n" % (
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"), src, dst))
        eng = BackupEngine(src, dst, self.cfg, progress_cb=lambda i: self.q.put(("progress", i)),
                           cancel_event=self.cancel_event)

        def worker():
            res = eng.run()
            self.q.put(("done", res))

        self.backup_thread = threading.Thread(target=worker, daemon=True)
        self.backup_thread.start()

    def _cancel_backup(self):
        if self.running:
            self.cancel_event.set()
            self.prog_text.configure(text="正在取消…")

    def _eject_drive(self):
        """安全弹出冷备份盘：静默弹出，失败时兜底打开系统窗口。"""
        if self.running:
            messagebox.showwarning(APP_NAME, "备份正在进行中，不能弹出备份盘。", parent=self.root)
            return
        dst = self.cfg.get("target_path", "")
        drive = ejectmod.drive_from_path(dst)
        if not drive:
            messagebox.showwarning(
                APP_NAME,
                "目标路径不是本地盘符，无法弹出：\n%s\n\n"
                "请把冷备份盘插到台式机，并在「设置 → 目标路径」里填它的盘符（如 E:\\冷备份）。" % (dst or "未设置"),
                parent=self.root)
            return
        ok, msg = ejectmod.eject(drive)
        if ok:
            self._notify(APP_NAME, msg)
            messagebox.showinfo(APP_NAME, msg, parent=self.root)
        else:
            if messagebox.askyesno(
                    APP_NAME,
                    "%s\n\n是否打开系统自带的「安全删除硬件」窗口，手动弹出？" % msg,
                    parent=self.root):
                if ejectmod.open_system_eject_dialog():
                    self._notify(APP_NAME, "已打开系统弹出窗口，请手动选择备份盘弹出。")
                else:
                    messagebox.showerror(APP_NAME, "无法打开系统窗口，请到屏幕右下角托盘手动安全删除硬件。",
                                         parent=self.root)

    def _on_progress(self, info):
        phase = info.get("phase", "")
        self.prog_text.configure(text="%s  ·  复制 %s / 跳过 %s / 失败 %s  ·  %s" % (
            phase, info.get("copied", 0), info.get("skipped", 0),
            info.get("failed", 0), friendly_bytes(info.get("bytes", 0))))
        self.current_file.configure(text=("当前：" + info["current"]) if info.get("current") else "")

    def _on_backup_done(self, res):
        self.running = False
        self.start_btn.configure(state="normal")
        self.cancel_btn.configure(state="disabled")
        self._refresh_eject_ui()
        self.progress.configure(value=100)
        self.current_file.configure(text="")
        self.db.add(res)
        self.cfg["last_notified_key"] = ""
        save_config(self.cfg)
        lines = [
            "结束时间：%s" % res["end_time"],
            "用时：%s" % friendly_duration(res["duration_sec"]),
            "结果：%s" % {"success": "成功", "partial": "部分成功", "failed": "失败", "cancelled": "已取消"}.get(res["status"]),
            "复制 %d 个 / 跳过 %d 个 / 失败 %d 个" % (res["files_copied"], res["files_skipped"], res["files_failed"]),
            "数据量：%s" % friendly_bytes(res["bytes_copied"]),
            "说明：%s" % res.get("message", ""),
        ]
        self._set_result("\n".join(lines))
        self._refresh_overview()
        self._refresh_history()
        if res["status"] in ("success", "partial"):
            self._notify("备份完成", "%s 备份完成，用时 %s，复制 %d 个文件。" % (
                APP_NAME, friendly_duration(res["duration_sec"]), res["files_copied"]))
        else:
            self._notify("备份未成功", res.get("message", "请查看结果"))

    def _set_result(self, text):
        self.result_text.configure(state="normal")
        self.result_text.delete("1.0", "end")
        self.result_text.insert("end", text)
        self.result_text.configure(state="disabled")

    # ---------- 历史操作 ----------
    def _show_history_detail(self, event=None):
        sel = self.tree.selection()
        if not sel:
            return
        r = self.db.get(int(sel[0]))
        if not r:
            return
        text = "\n".join("%s：%s" % (k, v) for k, v in r.items())
        win = tk.Toplevel(self.root)
        win.title("备份详情 #%s" % r["id"])
        win.geometry("620x420")
        t = tk.Text(win, wrap="word", font=("Consolas", 10))
        t.pack(fill="both", expand=True, padx=12, pady=12)
        t.insert("end", text)
        t.configure(state="disabled")

    def _delete_selected(self):
        sel = self.tree.selection()
        if not sel:
            return
        if not messagebox.askyesno(APP_NAME, "确定删除选中的 %d 条记录？" % len(sel), parent=self.root):
            return
        for i in sel:
            self.db.delete(int(i))
        self._refresh_history()
        self._refresh_overview()

    def _export_csv(self):
        p = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV 文件", "*.csv")],
                                         initialfile="备份历史.csv")
        if not p:
            return
        n = self.db.export_csv(p)
        messagebox.showinfo(APP_NAME, "已导出 %d 条记录。" % n, parent=self.root)

    # ---------- 提醒 ----------
    def _start_workers(self):
        def checker():
            while True:
                try:
                    key = due_key(self.cfg, self.db.last_success())
                    now = datetime.now()
                    snoozed = self.snooze_until and now < self.snooze_until
                    if key and key != self.cfg.get("last_notified_key") and not snoozed:
                        self.cfg["last_notified_key"] = key
                        save_config(self.cfg)
                        if self.cfg.get("auto_run_on_due"):
                            self.q.put(("autorun", None))
                        else:
                            self.q.put(("remind", key))
                except Exception:
                    pass
                time.sleep(30)

        threading.Thread(target=checker, daemon=True).start()

        if HAS_TRAY:
            def tray_worker():
                menu = pystray.Menu(
                    pystray.MenuItem("显示主界面", lambda: self.q.put(("show", None)), default=True),
                    pystray.MenuItem("立即备份", lambda: self.q.put(("autorun", None))),
                    pystray.MenuItem("安全弹出备份盘", lambda: self.q.put(("eject", None))),
                    pystray.Menu.SEPARATOR,
                    pystray.MenuItem("退出程序", lambda: self.q.put(("quit", None))),
                )
                self.tray_icon = pystray.Icon(APP_NAME, make_tray_image(), APP_NAME, menu)
                self.tray_icon.run()

            threading.Thread(target=tray_worker, daemon=True).start()

        if self.cfg.get("update", {}).get("enabled") and self.cfg.get("update", {}).get("check_on_start"):
            threading.Thread(target=self._silent_check_update, daemon=True).start()

        self.root.after(250, self._poll_queue)

    def _poll_queue(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "progress":
                    self._on_progress(payload)
                elif kind == "done":
                    self._on_backup_done(payload)
                elif kind == "remind":
                    self._show_reminder(payload)
                elif kind == "autorun":
                    self.root.deiconify()
                    self.nb.select(1)
                    self._start_backup(auto=True)
                elif kind == "show":
                    self.root.deiconify()
                    self.root.lift()
                elif kind == "eject":
                    self.root.deiconify()
                    self.nb.select(0)
                    self._eject_drive()
                elif kind == "quit":
                    self._quit()
                elif kind == "update_found":
                    self._show_update_banner(payload)
                elif kind == "update_installed":
                    self._on_update_installed()
                elif kind == "update_log":
                    self._set_result(str(payload))
                elif kind == "update_fail":
                    self._show_update_fail(payload)
        except queue.Empty:
            pass
        self.root.after(250, self._poll_queue)

    def _show_reminder(self, key):
        r = self.cfg.get("reminder", {})
        if not r.get("enabled", True):
            return
        title = "该备份照片了"
        msg = "上次备份已经过了一个周期。插上备份盘，点「立即备份」即可。"
        self._notify(title, msg)
        if r.get("sound", True):
            try:
                self.root.bell()
            except Exception:
                pass
        if r.get("popup", True):
            win = tk.Toplevel(self.root)
            win.title(APP_NAME + " - 备份提醒")
            win.geometry("420x210")
            win.attributes("-topmost", True)
            ttk.Label(win, text="🔔 该备份照片了", font=("Microsoft YaHei UI", 14, "bold")).pack(pady=(20, 8))
            ttk.Label(win, text="把冷备份盘插到台式机，然后开始备份。", wraplength=380,
                      font=("Microsoft YaHei UI", 10)).pack()
            btns = ttk.Frame(win)
            btns.pack(pady=20)
            ttk.Button(btns, text="立即备份", style="Big.TButton",
                       command=lambda: (win.destroy(), self.root.deiconify(), self.nb.select(1), self._start_backup(True))).pack(side="left", padx=6)
            ttk.Button(btns, text="稍后提醒",
                       command=lambda: (self._set_snooze(), win.destroy())).pack(side="left", padx=6)
            ttk.Button(btns, text="关闭", command=win.destroy).pack(side="left", padx=6)

    def _set_snooze(self):
        mins = int(self.cfg.get("reminder", {}).get("snooze_minutes", 10))
        self.snooze_until = datetime.now() + timedelta(minutes=mins)
        self.cfg["last_notified_key"] = ""
        save_config(self.cfg)

    def _notify(self, title, msg):
        if self.tray_icon and HAS_TRAY:
            try:
                self.tray_icon.notify(msg, title)
            except Exception:
                pass

    # ---------- 更新 ----------
    def _silent_check_update(self):
        info, source = updater.check_updates(self.cfg)
        if info and info.get("version") != self.cfg.get("update", {}).get("skip_version"):
            self.q.put(("update_found", {"info": info, "source": source}))

    def _manual_check_update(self):
        def worker():
            info, source = updater.check_updates(self.cfg)
            if info:
                self.q.put(("update_found", {"info": info, "source": source}))
            else:
                if not updater._manifest_urls(self.cfg):
                    messagebox.showinfo(APP_NAME, "尚未配置更新地址。\n发布到 GitHub 后，在「设置 → 更新设置」填入 version.json 地址即可。", parent=self.root)
                else:
                    messagebox.showinfo(APP_NAME, "已是最新版本（或未探测到更新）。", parent=self.root)
        threading.Thread(target=worker, daemon=True).start()

    def _show_update_banner(self, payload):
        info, source = payload["info"], payload.get("source")
        self.update_info = info
        self.banner.pack(fill="x", after=self.root.winfo_children()[0])
        self.banner_lbl.configure(text="发现新版本 v%s（当前 v%s，来源：%s）  %s" % (
            info.get("version"), VERSION, source or "未知",
            info.get("notes", "").replace("\n", " ")[:120]))
        for w in self.banner_btns.winfo_children():
            w.destroy()
        ttk.Button(self.banner_btns, text="立即更新", command=self._do_update).pack(side="left", padx=4)
        ttk.Button(self.banner_btns, text="跳过此版本",
                   command=lambda: (self._skip_version(), self.banner.pack_forget())).pack(side="left", padx=4)
        ttk.Button(self.banner_btns, text="稍后再说", command=self.banner.pack_forget).pack(side="left", padx=4)

    def _skip_version(self):
        if self.update_info:
            self.cfg["update"]["skip_version"] = self.update_info.get("version", "")
            save_config(self.cfg)

    def _do_update(self):
        if not self.update_info:
            return
        if not messagebox.askyesno(APP_NAME, "下载并安装新版本？安装完成后会询问是否重启。", parent=self.root):
            return
        d = updater.Downloader(self.update_info, self.cfg)

        def worker():
            try:
                self.q.put(("update_log", "正在下载新版本…"))
                tmp = d.download()
                self.q.put(("update_log", "校验通过，正在安装…"))
                ok, msg = updater.install_update(tmp)
                if ok:
                    self.q.put(("update_installed", None))
                else:
                    messagebox.showerror(APP_NAME, "更新失败：%s\n程序仍可继续使用。" % msg, parent=self.root)
            except Exception as e:
                reason = updater.friendly_error(e)
                self.q.put(("update_fail", reason))
            finally:
                d.cleanup()

        threading.Thread(target=worker, daemon=True).start()

    def _show_update_fail(self, reason):
        """非模态显示更新失败原因，带重试按钮，不打断使用。"""
        self.banner_lbl.configure(text="更新失败：%s 程序仍可正常使用。" % reason)
        for w in self.banner_btns.winfo_children():
            w.destroy()
        ttk.Button(self.banner_btns, text="重试更新", command=self._do_update).pack(side="left", padx=4)
        ttk.Button(self.banner_btns, text="关闭", command=self.banner.pack_forget).pack(side="left", padx=4)
        self.banner.pack(fill="x", after=self.root.winfo_children()[0])

    def _on_update_installed(self):
        if messagebox.askyesno(APP_NAME, "新版本已安装。是否立即重启？\n选「否」可稍后手动关闭再打开。"):
            updater.restart_app(on_before_exit=self._stop_tray_only)

    def _stop_tray_only(self):
        """重启前先停掉旧托盘图标，避免与新实例的托盘短暂重叠。"""
        try:
            if self.tray_icon:
                self.tray_icon.stop()
                self.tray_icon = None
        except Exception:
            pass

    # ---------- 窗口 ----------
    def _on_close(self):
        if self.cfg.get("hide_on_close", True) and HAS_TRAY:
            self.root.withdraw()
            self._notify(APP_NAME, "程序已最小化到托盘，到时间仍会提醒备份。")
        else:
            self._quit()

    def _quit(self):
        try:
            if self.tray_icon:
                self.tray_icon.stop()
        except Exception:
            pass
        self.root.destroy()


def main():
    # 单实例检查必须在创建任何窗口/托盘之前，杜绝多开与重复托盘图标
    if not single_instance.acquire():
        return
    root = tk.Tk()
    app = App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
