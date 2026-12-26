import os
import sys
import re
import time
import atexit
import faulthandler
import shutil
from pathlib import Path
from dataclasses import dataclass
from datetime import timedelta
from collections import deque

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import yt_dlp
from yt_dlp.utils import DateRange, DownloadCancelled

from PySide6.QtCore import (
    Qt, QObject, QThread, Signal, Slot, QSettings, QMimeData,
    qInstallMessageHandler, QTimer, QPointF, QRect, QTemporaryDir
)
from PySide6.QtGui import QAction, QKeySequence, QPalette, QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLineEdit,
    QPushButton, QLabel, QTableWidget, QTableWidgetItem, QHeaderView, QFileDialog,
    QMessageBox, QProgressBar, QPlainTextEdit, QCheckBox, QComboBox, QScrollArea,
    QSizePolicy, QStackedWidget, QStyledItemDelegate
)

# -------------------- Crash/Qt logs --------------------
# exe(onefile)에서는 __file__이 종료 시 삭제되는 임시 폴더이므로 로그는 별도 폴더에 저장
if getattr(sys, "frozen", False):
    APP_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or str(Path.home()), "GampaDownloader")
    os.makedirs(APP_DIR, exist_ok=True)
else:
    APP_DIR = BASE_DIR
CRASH_LOG_PATH = os.path.join(APP_DIR, "crash.log")
QT_LOG_PATH = os.path.join(APP_DIR, "qt.log")


def _setup_faulthandler():
    fp = open(CRASH_LOG_PATH, "a", encoding="utf-8")
    faulthandler.enable(fp)
    fp.write(f"\n=== session start {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
    fp.flush()

    def _on_exit():
        try:
            fp.write(f"=== atexit {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
            fp.flush()
        except Exception:
            pass

    atexit.register(_on_exit)
    return fp


def _setup_qt_message_log():
    fp = open(QT_LOG_PATH, "a", encoding="utf-8")
    fp.write(f"\n=== qt session start {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
    fp.flush()

    def handler(_mode, _context, message):
        try:
            fp.write(message + "\n")
            fp.flush()
        except Exception:
            pass

    qInstallMessageHandler(handler)
    return fp


# -------------------- Utilities --------------------
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
URL_RE = re.compile(r"https?://[^\s]+")
TAB_SUFFIXES = ("videos", "streams", "live", "shorts", "featured", "playlists")


def strip_ansi(s: str) -> str:
    return ANSI_RE.sub("", s or "")


def hms(seconds: int) -> str:
    if seconds < 0:
        seconds = 0
    return str(timedelta(seconds=int(seconds)))


def app_base_path() -> str:
    if hasattr(sys, "_MEIPASS"):
        return sys._MEIPASS
    return os.path.dirname(os.path.abspath(__file__))


def ffmpeg_location() -> str | None:
    base = app_base_path()
    ffmpeg = os.path.join(base, "ffmpeg.exe")
    ffprobe = os.path.join(base, "ffprobe.exe")
    if os.path.exists(ffmpeg) and os.path.exists(ffprobe):
        return base
    return None


def extract_urls_from_text(text: str) -> list[str]:
    urls = URL_RE.findall(text or "")
    return [u.strip().strip(")>]}.,") for u in urls]


def normalize_url(url: str) -> str:
    return (url or "").strip()


def normalize_channel_to_videos(url: str) -> str:
    """
    채널 메인 URL(@handle, /channel/, /c/, /user/)이면 videos 탭으로 유도.
    """
    u = normalize_url(url)
    if not u:
        return u
    base = u.rstrip("/")
    if any(base.endswith("/" + t) for t in TAB_SUFFIXES):
        return u
    if ("youtube.com/@" in base) or ("/channel/" in base) or ("/c/" in base) or ("/user/" in base):
        return base + "/videos"
    return u


def looks_like_tab_entry(e: dict) -> bool:
    if not isinstance(e, dict):
        return False
    u = (e.get("url") or e.get("webpage_url") or "").lower()
    if not u:
        return False
    return any(u.rstrip("/").endswith("/" + t) for t in TAB_SUFFIXES)


def safe_date_yyyymmdd(s: str) -> str:
    """
    yt-dlp dateafter/datebefore 옵션용으로 YYYYMMDD만 반환(유효하지 않으면 "").
    """
    t = (s or "").strip()
    if not t:
        return ""
    t = t.replace("-", "").replace("/", "").replace(".", "")
    if len(t) != 8 or not t.isdigit():
        return ""
    return t


def detect_js_runtimes() -> dict[str, dict]:
    """
    yt-dlp --js-runtimes RUNTIME[:PATH] 개념에 맞춰
    {runtime: {"path": "..."} } 형태로 반환.
    """
    candidates = [
        ("deno", ["deno"]),
        ("node", ["node", "nodejs"]),
        ("quickjs", ["qjs", "quickjs"]),
        ("bun", ["bun"]),
    ]

    out: dict[str, dict] = {}
    bundled_deno = os.path.join(app_base_path(), "deno.exe")
    for runtime, exes in candidates:
        found_path = None
        if runtime == "deno" and os.path.exists(bundled_deno):
            out[runtime] = {"path": bundled_deno}
            continue
        for exe in exes:
            p = shutil.which(exe)
            if p:
                found_path = p
                break
        if found_path:
            out[runtime] = {"path": found_path}
    return out


# -------------------- Themes --------------------
THEMES = {
    "dark": {
        "ground": "#20272B", "surface": "#2A3338", "raised": "#354046", "line": "#435057",
        "text": "#E8EEF0", "muted": "#A3B1B8", "accent": "#5CC2B0", "on_accent": "#10231F",
        "accent_hover": "#76D0C0", "fail": "#F58E78", "fail_hover": "#FFA491",
    },
    "light": {
        "ground": "#E8EDEE", "surface": "#FFFFFF", "raised": "#F1F5F5", "line": "#BECACC",
        "text": "#1B2629", "muted": "#566669", "accent": "#0E7568", "on_accent": "#FFFFFF",
        "accent_hover": "#0A6358", "fail": "#B93A22", "fail_hover": "#9C2E19",
    },
}


def build_palette(c: dict) -> QPalette:
    p = QPalette()
    for role, key in (
        (QPalette.Window, "ground"), (QPalette.WindowText, "text"),
        (QPalette.Base, "surface"), (QPalette.AlternateBase, "raised"),
        (QPalette.Text, "text"), (QPalette.Button, "raised"),
        (QPalette.ButtonText, "text"), (QPalette.Highlight, "accent"),
        (QPalette.HighlightedText, "on_accent"), (QPalette.PlaceholderText, "muted"),
        (QPalette.ToolTipBase, "raised"), (QPalette.ToolTipText, "text"),
    ):
        p.setColor(role, QColor(c[key]))
    return p


def draw_theme_icons(c: dict, folder: str, name: str) -> dict[str, str]:
    """QSS는 이미지 파일만 받으므로 체크 표시와 화살표를 테마 색으로 그려 저장한다."""
    shapes = {
        "check": ("on_accent", [(3.5, 8.5), (6.5, 11.5), (12.5, 4.5)]),
        "arrow": ("muted", [(4, 6), (8, 10), (12, 6)]),
    }
    out = {}
    for shape, (color, points) in shapes.items():
        path = f"{folder}/{name}_{shape}.png"
        for scale, target in ((1, path), (2, path.replace(".png", "@2x.png"))):
            pm = QPixmap(16 * scale, 16 * scale)
            pm.fill(Qt.transparent)
            painter = QPainter(pm)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.scale(scale, scale)
            painter.setPen(QPen(QColor(c[color]), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPolyline([QPointF(x, y) for x, y in points])
            painter.end()
            pm.save(target)
        out[shape] = path
    return out


QSS_TEMPLATE = """
QWidget { font-family: "Segoe UI Variable Text", "Malgun Gothic", "Segoe UI"; font-size: 13px; color: @text; }
QMainWindow, QMenuBar { background: @ground; }
QLabel, QCheckBox { background: transparent; }
QLabel#Subtle { color: @muted; }
QLabel#Section { font-size: 14px; font-weight: 600; }
QLabel#Title { font-size: 18px; font-weight: 600; }
QLabel#Status { font-size: 14px; font-weight: 600; }
QLabel#Empty { color: @muted; font-size: 15px; background: @surface; border-radius: 8px; }

QMenuBar::item { padding: 6px 10px; background: transparent; }
QMenuBar::item:selected { background: @raised; }
QMenu { background: @surface; border: 1px solid @line; padding: 4px; }
QMenu::item { padding: 7px 28px; }
QMenu::item:selected { background: @accent; color: @on_accent; }

QLineEdit, QComboBox {
    background: @surface; border: 1px solid @line; border-radius: 5px;
    padding: 0 10px; min-height: 32px;
    selection-background-color: @accent; selection-color: @on_accent;
}
QLineEdit#Url { min-height: 42px; font-size: 15px; padding: 0 14px; border-radius: 6px; }
QLineEdit:focus, QComboBox:focus { border: 2px solid @accent; padding: 0 9px; }
QLineEdit#Url:focus { padding: 0 13px; }
QLineEdit:disabled, QComboBox:disabled { background: @ground; color: @muted; }
QComboBox::drop-down { border: 0; width: 28px; }
QComboBox::down-arrow { image: url("@arrow"); width: 16px; height: 16px; }
QComboBox QAbstractItemView {
    background: @surface; border: 1px solid @line; outline: 0;
    selection-background-color: @accent; selection-color: @on_accent;
}

QCheckBox { spacing: 9px; min-height: 26px; }
QCheckBox::indicator, QTableView::indicator {
    width: 16px; height: 16px; border: 1px solid @muted; border-radius: 4px; background: @surface;
}
QCheckBox::indicator:checked, QTableView::indicator:checked {
    border-color: @accent; background: @accent; image: url("@check");
}
QCheckBox:focus { color: @accent; }

QPushButton {
    background: @raised; border: 1px solid @line; border-radius: 5px;
    padding: 0 14px; min-height: 32px;
}
QPushButton:hover { border-color: @muted; }
QPushButton:pressed { background: @line; }
QPushButton:focus { border: 2px solid @accent; padding: 0 13px; }
QPushButton:disabled { background: @ground; color: @muted; }
QPushButton#Quiet { background: transparent; border-color: transparent; color: @muted; }
QPushButton#Quiet:hover { background: @raised; color: @text; }
QPushButton#Quiet:focus { border-color: @accent; }
QPushButton#Add { min-height: 42px; padding: 0 22px; border-radius: 6px; }
QPushButton#Start, QPushButton#Stop {
    min-height: 46px; min-width: 150px; border: 0; border-radius: 6px; font-size: 15px; font-weight: 600;
}
QPushButton#Start { background: @accent; color: @on_accent; }
QPushButton#Start:hover { background: @accent_hover; }
QPushButton#Start:disabled { background: @raised; color: @muted; }
QPushButton#Stop { background: @fail; color: @on_accent; }
QPushButton#Stop:hover { background: @fail_hover; }
QPushButton#Start:focus, QPushButton#Stop:focus { border: 2px solid @text; }

QTableWidget { background: @surface; border: 0; border-radius: 8px; outline: 0; }
QTableWidget::item { border-bottom: 1px solid @ground; padding: 0 8px; }
QTableWidget::item:selected { background: transparent; color: @text; }
QPlainTextEdit { background: @surface; border: 0; border-radius: 8px; padding: 8px; color: @muted; }

QScrollArea, QWidget#Options { background: transparent; border: 0; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: @line; border-radius: 5px; min-height: 32px; }
QScrollBar::handle:vertical:hover { background: @muted; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

QProgressBar { background: @raised; border: 0; border-radius: 3px; max-height: 6px; }
QProgressBar::chunk { background: @accent; border-radius: 3px; }
QMessageBox, QDialog { background: @ground; }
"""


def build_qss(c: dict, icons: dict[str, str]) -> str:
    values = {**c, **icons}
    return re.sub(r"@(\w+)", lambda m: values[m.group(1)], QSS_TEMPLATE)


class QuietComboBox(QComboBox):
    """옵션 패널을 휠로 넘길 때 값이 바뀌지 않게 한다."""

    def wheelEvent(self, event):
        event.ignore()


class QueueRowDelegate(QStyledItemDelegate):
    """받고 있는 영상의 행 전체를 진행률만큼 채운다."""

    def __init__(self, table):
        super().__init__(table)
        self.row = -1
        self.percent = 0
        self.color = QColor()

    def set_progress(self, row: int, percent: int):
        self.row = row
        self.percent = percent
        self.parent().viewport().update()

    def paint(self, painter, option, index):
        if index.row() == self.row and self.percent > 0:
            filled = QRect(option.rect)
            filled.setLeft(0)
            filled.setWidth(self.parent().viewport().width() * self.percent // 100)
            color = QColor(self.color)
            color.setAlpha(70)
            painter.fillRect(filled.intersected(option.rect), color)
        super().paint(painter, option, index)


# -------------------- Data --------------------
@dataclass
class QueueItem:
    url: str
    title: str = ""
    status: str = "대기"


class YdlLogger:
    """yt-dlp 메시지 수집. ignoreerrors=True면 예외가 나지 않으므로 오류를 여기서 잡는다."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.errors: list[str] = []
        self.skipped = False

    def debug(self, msg: str):
        if "upload date is not in range" in msg:
            self.skipped = True

    def info(self, msg: str):
        pass

    def warning(self, msg: str):
        pass

    def error(self, msg: str):
        self.errors.append(strip_ansi(msg).strip())


# -------------------- Expand worker (persistent thread) --------------------
class ExpandWorker(QObject):
    log = Signal(str)
    count = Signal(int)
    finished_one = Signal(int, bool, str, list)  # generation, ok, msg, list[QueueItem]
    idle = Signal()
    request = Signal(int, str)  # generation, url

    set_cookie_opts = Signal(object)  # dict
    set_js_runtimes = Signal(object)  # dict[str, dict] | None

    def __init__(self):
        super().__init__()
        # stop()마다 증가. 이전 세대의 요청/결과는 취소된 것으로 보고 버린다.
        self.generation = 0
        self._queue = deque()
        self._working = False

        self.cookie_opts = {}
        self.js_runtimes = None

        self.set_cookie_opts.connect(self._on_set_cookie_opts)
        self.set_js_runtimes.connect(self._on_set_js_runtimes)
        self.request.connect(self.enqueue)

    @Slot(object)
    def _on_set_cookie_opts(self, cookie_opts):
        self.cookie_opts = cookie_opts or {}

    @Slot(object)
    def _on_set_js_runtimes(self, runtimes):
        self.js_runtimes = runtimes

    def stop(self):
        self.generation += 1

    @Slot(int, str)
    def enqueue(self, gen: int, url: str):
        url = normalize_url(url)
        if not url:
            return
        self._queue.append((gen, url))
        if not self._working:
            self._working = True
            QTimer.singleShot(0, self._process_next)

    @Slot()
    def _process_next(self):
        if not self._queue:
            self._working = False
            self.idle.emit()
            return

        gen, url = self._queue.popleft()
        if gen == self.generation:
            self._expand(gen, url)
        QTimer.singleShot(0, self._process_next)

    def _extract_flat(self, url: str, logger: YdlLogger):
        ydl_opts = {
            "quiet": True,
            "ignoreerrors": True,
            "extract_flat": "in_playlist",
            "skip_download": True,
            "logger": logger,
        }

        ydl_opts.update(self.cookie_opts)
        if self.js_runtimes:
            ydl_opts["js_runtimes"] = self.js_runtimes

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            return ydl.extract_info(url, download=False)

    def _expand(self, gen: int, url: str):
        logger = YdlLogger()
        self.count.emit(0)
        self.log.emit(f"확장 시작: {url}")

        try:
            info = self._extract_flat(url, logger)
        except Exception as e:
            self.finished_one.emit(gen, False, f"분석 실패: {e}", [])
            return

        if not info:
            detail = f" ({logger.errors[-1]})" if logger.errors else ""
            self.finished_one.emit(gen, False, f"정보를 가져오지 못했습니다.{detail}", [])
            return

        entries = []
        if isinstance(info, dict) and info.get("entries"):
            entries = [e for e in info["entries"] if e]

        if entries and all(looks_like_tab_entry(e) for e in entries):
            self.log.emit("탭 엔트리만 감지됨 → /videos로 재시도")
            retry_url = normalize_channel_to_videos(url)
            if retry_url != url:
                try:
                    info2 = self._extract_flat(retry_url, logger)
                    if isinstance(info2, dict) and info2.get("entries"):
                        entries2 = [e for e in info2["entries"] if e]
                        if entries2 and not all(looks_like_tab_entry(e) for e in entries2):
                            entries = entries2
                            self.log.emit(f"재시도 성공: {retry_url}")
                        else:
                            self.log.emit("videos 재시도에서도 탭/빈 결과 → 원래 결과 유지")
                except Exception as e:
                    self.log.emit(f"videos 재시도 실패: {e}")

        collected: list[QueueItem] = []
        if entries:
            n = 0
            for e in entries:
                if gen != self.generation:
                    return

                u = e.get("url") or e.get("webpage_url") or ""
                t = e.get("title") or ""
                if u:
                    collected.append(QueueItem(url=u, title=t or u, status="대기"))
                    n += 1
                    if (n % 200) == 0:
                        self.count.emit(n)

            self.count.emit(n)
            self.finished_one.emit(gen, True, f"추가 완료({n}개)", collected)
            return

        title = info.get("title") if isinstance(info, dict) else None
        title = title or url
        collected.append(QueueItem(url=url, title=title, status="대기"))
        self.count.emit(1)
        self.finished_one.emit(gen, True, "추가 완료(1개)", collected)


# -------------------- Download worker --------------------
class DownloadWorker(QObject):
    log = Signal(str)
    current_title = Signal(str)
    file_progress = Signal(int)
    total_progress = Signal(int)
    file_eta = Signal(str)
    total_eta = Signal(str)
    item_status = Signal(int, str)  # items 인덱스, 상태
    finished = Signal(bool, str)

    def __init__(
        self,
        items: list[QueueItem],
        save_folder: str,
        keep_thumb: bool,
        keep_sub: bool,
        log_path: str | None,
        fmt: str,
        format_sort: list[str] | None,
        cookie_opts: dict,
        js_runtimes: dict[str, dict] | None,
        filter_opts: dict
    ):
        super().__init__()
        self.items = items
        self.save_folder = save_folder
        self.keep_thumb = keep_thumb
        self.keep_sub = keep_sub
        self.log_path = log_path
        self.fmt = fmt
        self.format_sort = format_sort
        self.cookie_opts = cookie_opts
        self.js_runtimes = js_runtimes
        self.filter_opts = filter_opts

        self._stop = False
        self._start = 0.0
        self._total = 0
        self._done = 0

    def stop(self):
        self._stop = True

    @Slot()
    def run(self):
        if not self.items:
            self.finished.emit(False, "대기열이 비어있습니다.")
            return

        self._start = time.time()
        self._total = len(self.items)
        self._done = 0

        outtmpl = os.path.join(self.save_folder, "%(title)s.%(ext)s")
        ffloc = ffmpeg_location()

        fail_count = 0
        last_error = ""
        logger = YdlLogger()

        def hook(d: dict):
            if self._stop:
                raise DownloadCancelled("사용자 중지")
            st = d.get("status")
            if st == "downloading":
                percent = None
                p_str = strip_ansi(d.get("_percent_str", "")).replace("%", "").strip()
                if p_str:
                    try:
                        percent = int(float(p_str))
                    except Exception:
                        percent = None

                if percent is None:
                    total = d.get("total_bytes") or d.get("total_bytes_estimate")
                    downloaded = d.get("downloaded_bytes")
                    if total and downloaded is not None:
                        try:
                            percent = int((downloaded / total) * 100)
                        except Exception:
                            percent = 0
                    else:
                        percent = 0

                eta = d.get("eta")
                if eta is None:
                    eta_str = strip_ansi(d.get("_eta_str", "--:--")).strip()
                else:
                    eta_str = hms(int(eta))

                self.file_progress.emit(max(0, min(100, percent)))
                self.file_eta.emit(eta_str)

                elapsed = time.time() - self._start
                if self._done > 0:
                    avg = elapsed / self._done
                    rem = self._total - self._done
                    self.total_eta.emit(hms(int(avg * rem)))
                else:
                    self.total_eta.emit("계산 중...")
            elif st == "finished":
                self.log.emit("병합 중...")

        ydl_opts = {
            "format": self.fmt,
            "merge_output_format": "mkv",
            "outtmpl": outtmpl,
            "ignoreerrors": True,
            "quiet": True,
            "no_warnings": True,
            "logger": logger,
            "progress_hooks": [hook],
            "writethumbnail": bool(self.keep_thumb),
            "writesubtitles": bool(self.keep_sub),
        }

        if self.format_sort:
            ydl_opts["format_sort"] = self.format_sort

        ydl_opts.update(self.cookie_opts)

        if self.js_runtimes:
            ydl_opts["js_runtimes"] = self.js_runtimes

        if self.filter_opts:
            ydl_opts.update(self.filter_opts)

        if ffloc:
            ydl_opts["ffmpeg_location"] = ffloc

        f = None
        try:
            if self.log_path:
                os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
                f = open(self.log_path, "a", encoding="utf-8")
                f.write(f"\n--- Session {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
                f.write(f"format={self.fmt}\n")
                if self.format_sort:
                    f.write(f"format_sort={self.format_sort}\n")
                if self.cookie_opts:
                    f.write(f"cookies={self.cookie_opts}\n")
                if self.js_runtimes:
                    f.write(f"js_runtimes={self.js_runtimes}\n")
                if self.filter_opts:
                    f.write(f"filter_opts={self.filter_opts}\n")

            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                for idx, item in enumerate(self.items):
                    if self._stop:
                        self.finished.emit(False, "사용자 중지")
                        return

                    title = item.title or item.url
                    self.current_title.emit(title)

                    msg = f"[{idx + 1}/{self._total}] {title}"
                    self.log.emit(msg)
                    if f:
                        f.write(msg + "\n")

                    self.file_progress.emit(0)
                    self.file_eta.emit("--:--")

                    self.item_status.emit(idx, "다운로드 중")
                    logger.reset()

                    try:
                        ydl.download([item.url])
                    except DownloadCancelled:
                        self.item_status.emit(idx, "중지됨")
                        self.finished.emit(False, "사용자 중지")
                        return
                    except Exception as e:
                        logger.error(str(e) or type(e).__name__)

                    if logger.errors:
                        fail_count += 1
                        last_error = logger.errors[-1]
                        self.item_status.emit(idx, "실패")
                        emsg = f"실패: {title} ({last_error})"
                        self.log.emit(emsg)
                        if f:
                            f.write(emsg + "\n")
                    elif logger.skipped:
                        self.item_status.emit(idx, "건너뜀")
                        self.log.emit(f"건너뜀(날짜 필터): {title}")
                    else:
                        self.item_status.emit(idx, "완료")

                    self._done += 1
                    self.total_progress.emit(int((self._done / self._total) * 100))

            if fail_count:
                self.finished.emit(
                    False, f"{self._total}개 중 {fail_count}개 다운로드 실패 / 마지막 오류: {last_error}")
            else:
                self.file_progress.emit(100)
                self.total_progress.emit(100)
                self.total_eta.emit("00:00:00")
                self.finished.emit(True, "완료")

        except Exception as e:
            # finished가 나가지 않으면 UI가 '다운로드 중'에 멈춘다
            self.finished.emit(False, f"다운로드 오류: {e}")

        finally:
            if f:
                f.close()


COOKIE_FILE_CHOICE = "cookies.txt 파일"


# -------------------- Main Window --------------------
class MainWindow(QMainWindow):
    ORG = "LocalLab"
    APP = "YTQueueUltimateFullPlusTabs"

    def __init__(self):
        super().__init__()
        self.setWindowTitle("YouTube Downloader")
        self.resize(1180, 780)
        self.setMinimumSize(860, 560)
        self.setAcceptDrops(True)

        self.settings = QSettings(self.ORG, self.APP)

        default_download_folder = str(Path.home() / "Downloads")
        self.save_folder = self.settings.value("save_folder", default_download_folder, str)

        self.theme_mode = self.settings.value("theme_mode", "dark", str)
        self.keep_thumb = self.settings.value("keep_thumb", False, bool)
        self.keep_sub = self.settings.value("keep_sub", False, bool)
        self.log_to_file = self.settings.value("log_to_file", False, bool)
        self.force_best = self.settings.value("force_best", True, bool)
        self.max_quality = self.settings.value("max_quality", "1080p", str)

        # 기본은 OFF
        self.use_cookies = self.settings.value("use_cookies", False, bool)
        self.cookie_browser = self.settings.value("cookie_browser", "firefox", str)
        self.cookie_file = self.settings.value("cookie_file", "", str)

        self.filter_exclude_shorts = self.settings.value("filter_exclude_shorts", False, bool)
        self.filter_date_after = self.settings.value("filter_date_after", "", str)
        self.filter_date_before = self.settings.value("filter_date_before", "", str)
        self.filter_include_kw = self.settings.value("filter_include_kw", "", str)
        self.filter_exclude_kw = self.settings.value("filter_exclude_kw", "", str)

        self.codec_pref = self.settings.value("codec_pref", "auto", str)

        self.js_runtimes = detect_js_runtimes()

        self.show_log = self.settings.value("show_log", False, bool)
        self._icon_dir = QTemporaryDir()

        self.queue: list[QueueItem] = []
        self.url_set: set[str] = set()

        self._pending_count = 0
        self._expanding_collected_count = 0

        # 확장 요청 URL 추적(확장 실패 시 재시도용)
        self._pending_urls = deque()
        self._expand_retry_once: set[str] = set()

        self.worker_thread: QThread | None = None
        self.worker: DownloadWorker | None = None

        # 다운로드 재시도(쿠키 ON)용
        self._last_download_plan: dict | None = None
        self._retry_with_cookies_requested = False
        self._last_fail_message = ""

        self._build_ui()
        self._build_menu()

        self.apply_theme(self.theme_mode)
        self.on_toggle_best(None)

        # persistent expand thread
        self.expand_thread = QThread(self)
        self.expand_worker = ExpandWorker()
        self.expand_worker.moveToThread(self.expand_thread)
        self.expand_thread.start()

        self.expand_worker.log.connect(self.append_log)
        self.expand_worker.count.connect(self.on_expand_count)
        self.expand_worker.finished_one.connect(self.on_expand_finished_one)
        self.expand_worker.idle.connect(self.on_expand_idle)

        # 현재 설정(쿠키/JS 런타임)을 ExpandWorker에도 전달
        self.expand_worker.set_cookie_opts.emit(self.build_cookie_opts())
        self.expand_worker.set_js_runtimes.emit(self.build_js_runtimes())

        self.refresh_state()
        self.append_log("프로그램을 시작했습니다.")

        if self.js_runtimes:
            self.append_log(f"JS runtimes enabled: {list(self.js_runtimes.keys())}")
        else:
            self.append_log("WARNING: JS runtime not found (deno/node/quickjs/bun). YouTube downloads may fail.")
            QMessageBox.warning(
                self,
                "JS 런타임 필요",
                "YouTube 다운로드는 JS 런타임(Deno 권장, 또는 Node/Bun/QuickJS)이 필요할 수 있습니다.\n"
                "현재 PATH에서 런타임을 찾지 못했습니다.\n\n"
                "예) deno 설치 후 다시 실행하세요."
            )

    # ----- Safe shutdown -----
    def closeEvent(self, event):
        try:
            if self.worker:
                self.worker.stop()
        except Exception:
            pass

        try:
            if self.worker_thread and self.worker_thread.isRunning():
                self.worker_thread.quit()
                self.worker_thread.wait(5000)
        except Exception:
            pass

        try:
            if self.expand_worker:
                self.expand_worker.stop()
            if self.expand_thread and self.expand_thread.isRunning():
                self.expand_thread.quit()
                self.expand_thread.wait(5000)
        except Exception:
            pass

        super().closeEvent(event)

    # ----- Drag & Drop -----
    def dragEnterEvent(self, event):
        md: QMimeData = event.mimeData()
        if md.hasText():
            event.acceptProposedAction()

    def dropEvent(self, event):
        text = event.mimeData().text()
        urls = extract_urls_from_text(text)
        if urls:
            self.add_urls_as_queue(urls)

    # ----- UI -----
    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        main = QVBoxLayout(root)
        main.setContentsMargins(20, 12, 20, 18)
        main.setSpacing(16)

        # --- 주소 입력 ---
        self.url_input = QLineEdit()
        self.url_input.setObjectName("Url")
        self.url_input.setPlaceholderText("영상, 채널, 재생목록 주소 붙여 넣기")
        self.url_input.returnPressed.connect(self.on_add_clicked)
        self.btn_add = QPushButton("대기열 추가")
        self.btn_add.setObjectName("Add")
        self.btn_add.clicked.connect(self.on_add_clicked)

        row_url = QHBoxLayout()
        row_url.setSpacing(10)
        row_url.addWidget(self.url_input, 1)
        row_url.addWidget(self.btn_add)
        main.addLayout(row_url)

        body = QHBoxLayout()
        body.setSpacing(24)
        body.addLayout(self._build_queue(), 1)
        body.addWidget(self._build_options())
        main.addLayout(body, 1)
        main.addLayout(self._build_transport())

    def _build_queue(self) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setSpacing(8)

        self.lbl_count = QLabel("대기열")
        self.lbl_count.setObjectName("Title")
        self.btn_remove = QPushButton("선택 삭제")
        self.btn_remove.setObjectName("Quiet")
        self.btn_remove.clicked.connect(self.on_remove_checked)
        self.btn_clear = QPushButton("모두 비우기")
        self.btn_clear.setObjectName("Quiet")
        self.btn_clear.clicked.connect(self.on_clear)
        head = QHBoxLayout()
        head.addWidget(self.lbl_count)
        head.addStretch(1)
        head.addWidget(self.btn_remove)
        head.addWidget(self.btn_clear)
        col.addLayout(head)

        self.table = QTableWidget(0, 3)
        self.table.horizontalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 40)
        self.table.setColumnWidth(2, 110)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.row_delegate = QueueRowDelegate(self.table)
        self.table.setItemDelegate(self.row_delegate)

        empty = QLabel("받을 영상이 없습니다.\n위에 주소를 붙여 넣거나 링크를 이 창으로 끌어다 놓으세요.")
        empty.setObjectName("Empty")
        empty.setAlignment(Qt.AlignCenter)

        self.queue_stack = QStackedWidget()
        self.queue_stack.addWidget(empty)
        self.queue_stack.addWidget(self.table)
        col.addWidget(self.queue_stack, 3)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(20000)
        self.log.setVisible(self.show_log)
        col.addWidget(self.log, 1)
        return col

    def _build_options(self) -> QScrollArea:
        panel = QWidget()
        panel.setObjectName("Options")
        col = QVBoxLayout(panel)
        col.setContentsMargins(0, 4, 12, 0)
        col.setSpacing(6)

        def section(title: str):
            if col.count():
                col.addSpacing(16)
            lbl = QLabel(title)
            lbl.setObjectName("Section")
            col.addWidget(lbl)

        def field(label: str, widget: QWidget):
            row = QHBoxLayout()
            lbl = QLabel(label)
            lbl.setObjectName("Subtle")
            lbl.setFixedWidth(88)
            lbl.setBuddy(widget)
            row.addWidget(lbl)
            row.addWidget(widget, 1)
            col.addLayout(row)

        def check(text: str, value: bool, handler) -> QCheckBox:
            box = QCheckBox(text)
            box.setChecked(bool(value))
            box.stateChanged.connect(handler)
            col.addWidget(box)
            return box

        section("저장 폴더")
        self.lbl_folder = QLabel()
        self.lbl_folder.setObjectName("Subtle")
        self.btn_pick = QPushButton("폴더 변경")
        self.btn_pick.clicked.connect(self.on_pick_folder)
        col.addWidget(self.lbl_folder)
        col.addWidget(self.btn_pick)

        section("화질")
        self.chk_best = check("항상 최고 화질로 받기", self.force_best, self.on_toggle_best)
        self.cmb_quality = QuietComboBox()
        self.cmb_quality.addItems(["4320p(8k)", "2160p(4K)", "1440p", "1080p", "720p", "480p", "360p", "240p", "144p"])
        self.set_quality_combo(self.max_quality)
        self.cmb_quality.currentTextChanged.connect(self.on_quality_changed)
        field("최대 해상도", self.cmb_quality)
        self.cmb_codec = QuietComboBox()
        self.cmb_codec.addItems([
            "자동",
            "H.264 + AAC (MP4 선호)",
            "VP9 + Opus (WebM 선호)",
            "AV1 우선 (가능하면 AV1)",
        ])
        self.set_codec_combo(self.codec_pref)
        self.cmb_codec.currentTextChanged.connect(self.on_codec_changed)
        field("코덱", self.cmb_codec)

        section("함께 저장")
        self.chk_thumb = check("썸네일", self.keep_thumb, self.on_toggle_thumb)
        self.chk_sub = check("자막", self.keep_sub, self.on_toggle_sub)
        self.chk_logfile = check("로그 파일", self.log_to_file, self.on_toggle_logfile)

        section("로그인이 필요한 영상")
        self.chk_cookies = check("쿠키 사용", self.use_cookies, self.on_toggle_cookies)
        self.cmb_browser = QuietComboBox()
        self.cmb_browser.addItems(["firefox", "chrome", "edge", COOKIE_FILE_CHOICE])
        idx = self.cmb_browser.findText(self.cookie_browser)
        if idx >= 0:
            self.cmb_browser.setCurrentIndex(idx)
        self.cmb_browser.currentTextChanged.connect(self.on_cookie_browser_changed)
        field("가져올 곳", self.cmb_browser)
        self.btn_cookie_file = QPushButton()
        self.btn_cookie_file.clicked.connect(self.on_pick_cookie_file)
        self._sync_cookie_file_button()
        field("쿠키 파일", self.btn_cookie_file)
        hint = QLabel("Chrome과 Edge는 Windows 보안 정책 때문에 실패할 수 있습니다. Firefox나 cookies.txt를 권장합니다.")
        hint.setObjectName("Subtle")
        hint.setWordWrap(True)
        col.addWidget(hint)

        section("골라 받기")
        self.chk_ex_shorts = check("Shorts 제외", self.filter_exclude_shorts, self.on_filter_changed)

        def filter_input(label: str, value: str, placeholder: str) -> QLineEdit:
            edit = QLineEdit(value)
            edit.setPlaceholderText(placeholder)
            edit.textChanged.connect(self.on_filter_changed)
            field(label, edit)
            return edit

        self.in_date_after = filter_input("시작 날짜", self.filter_date_after, "2025-01-01")
        self.in_date_before = filter_input("끝 날짜", self.filter_date_before, "2025-12-31")
        self.in_kw_in = filter_input("제목에 포함", self.filter_include_kw, "예: 강의")
        self.in_kw_out = filter_input("제목에서 제외", self.filter_exclude_kw, "예: 예고편")
        col.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidget(panel)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFixedWidth(330)
        scroll.viewport().setAutoFillBackground(False)
        panel.setAutoFillBackground(False)
        return scroll

    def _build_transport(self) -> QHBoxLayout:
        self.lbl_status = QLabel("준비됨")
        self.lbl_status.setObjectName("Status")
        self.lbl_now = QLabel()
        self.lbl_now.setObjectName("Subtle")
        # 긴 제목이 창 너비를 밀어내지 않게 한다
        self.lbl_now.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.lbl_file_eta = QLabel()
        self.lbl_file_eta.setObjectName("Subtle")
        self.lbl_total_eta = QLabel()
        self.lbl_total_eta.setObjectName("Subtle")
        self.pb_total = QProgressBar()
        self.pb_total.setRange(0, 100)
        self.pb_total.setTextVisible(False)

        line = QHBoxLayout()
        line.setSpacing(16)
        line.addWidget(self.lbl_status)
        line.addWidget(self.lbl_now, 1)
        line.addWidget(self.lbl_file_eta)
        line.addWidget(self.lbl_total_eta)
        info = QVBoxLayout()
        info.setSpacing(8)
        info.addLayout(line)
        info.addWidget(self.pb_total)

        self.btn_log = QPushButton("로그")
        self.btn_log.setObjectName("Quiet")
        self.btn_log.setCheckable(True)
        self.btn_log.setChecked(self.show_log)
        self.btn_log.toggled.connect(self.on_toggle_log)

        # 시작과 중지는 같은 자리에서 바뀐다
        self.btn_start = QPushButton("다운로드 시작")
        self.btn_start.setObjectName("Start")
        self.btn_start.clicked.connect(self.on_start)
        self.btn_stop = QPushButton("중지")
        self.btn_stop.setObjectName("Stop")
        self.btn_stop.clicked.connect(self.on_stop)
        self.btn_stop.hide()

        bar = QHBoxLayout()
        bar.setSpacing(16)
        bar.addLayout(info, 1)
        bar.addWidget(self.btn_log)
        bar.addWidget(self.btn_start)
        bar.addWidget(self.btn_stop)
        return bar

    def on_toggle_log(self, on: bool):
        self.show_log = on
        self.settings.setValue("show_log", on)
        self.log.setVisible(on)

    def _build_menu(self):
        def add(menu, text, handler, *keys):
            act = QAction(text, self)
            act.setShortcuts([QKeySequence(k) for k in keys])
            act.triggered.connect(handler)
            menu.addAction(act)
            return act

        m_file = self.menuBar().addMenu("파일")
        add(m_file, "대기열 저장(TXT)...", self.on_save_queue_txt, "Ctrl+S")
        add(m_file, "대기열 불러오기(TXT)...", self.on_load_queue_txt, "Ctrl+L")
        add(m_file, "로그 저장(TXT)...", self.on_save_log)
        m_file.addSeparator()
        add(m_file, "종료", self.close, "Ctrl+Q")

        m_queue = self.menuBar().addMenu("대기열")
        add(m_queue, "추가", self.on_add_clicked, "Ctrl+N")
        self.act_start = add(m_queue, "시작", self.on_start, "Ctrl+Return", "Ctrl+Enter")
        self.act_stop = add(m_queue, "멈추기", self.on_stop, "Ctrl+D")

        m_view = self.menuBar().addMenu("보기")
        self.act_theme_auto = add(m_view, "Windows 설정 따르기", lambda: self.set_theme("auto"))
        self.act_theme_dark = add(m_view, "어둡게", lambda: self.set_theme("dark"))
        self.act_theme_light = add(m_view, "밝게", lambda: self.set_theme("light"))
        for act in (self.act_theme_auto, self.act_theme_dark, self.act_theme_light):
            act.setCheckable(True)
        m_view.addSeparator()
        add(m_view, "테마 전환", self.toggle_theme_quick, "Ctrl+T")

        self._sync_theme_actions()

    # Theme
    def apply_theme(self, mode: str):
        app = QApplication.instance()
        mode = (mode or "dark").lower()
        if mode not in ("auto", "dark", "light"):
            mode = "dark"

        # 창 제목 표시줄도 함께 바뀐다
        hints = app.styleHints()
        if mode == "auto":
            hints.unsetColorScheme()
            name = "dark" if hints.colorScheme() == Qt.ColorScheme.Dark else "light"
        else:
            hints.setColorScheme(Qt.ColorScheme.Dark if mode == "dark" else Qt.ColorScheme.Light)
            name = mode

        self.colors = THEMES[name]
        app.setPalette(build_palette(self.colors))
        icons = draw_theme_icons(self.colors, self._icon_dir.path(), name)
        self.setStyleSheet(build_qss(self.colors, icons))
        self.row_delegate.color = QColor(self.colors["accent"])
        for row in range(self.table.rowCount()):
            self._paint_status(row)

        self.theme_mode = mode
        self._sync_theme_actions()

    def set_theme(self, mode: str):
        self.apply_theme(mode)
        self.settings.setValue("theme_mode", self.theme_mode)

    def toggle_theme_quick(self):
        nxt = {"auto": "dark", "dark": "light", "light": "auto"}[self.theme_mode]
        self.set_theme(nxt)

    def _sync_theme_actions(self):
        self.act_theme_auto.setChecked(self.theme_mode == "auto")
        self.act_theme_dark.setChecked(self.theme_mode == "dark")
        self.act_theme_light.setChecked(self.theme_mode == "light")

    # Options
    def on_toggle_best(self, _):
        self.force_best = self.chk_best.isChecked()
        self.settings.setValue("force_best", self.force_best)
        self.cmb_quality.setEnabled(not self.force_best)

    def quality_to_height(self, text: str) -> int:
        t = (text or "").lower()
        if "4320" in t or "8k" in t:
            return 4320
        if "2160" in t or "4k" in t:
            return 2160
        for n in [1440, 1080, 720, 480, 360, 240, 144]:
            if str(n) in t:
                return n
        return 1080

    def set_quality_combo(self, saved: str):
        saved = (saved or "1080p").lower()
        mapping = {
            "4320p": "4320p(8k)",
            "4k": "2160p(4K)",
            "2160p": "2160p(4K)",
            "1440p": "1440p",
            "1080p": "1080p",
            "720p": "720p",
            "480p": "480p",
            "360p": "360p",
            "240p": "240p",
            "144p": "144p",
        }
        want = mapping.get(saved, "1080p")
        idx = self.cmb_quality.findText(want)
        if idx >= 0:
            self.cmb_quality.setCurrentIndex(idx)

    def on_quality_changed(self, text: str):
        h = self.quality_to_height(text)
        self.max_quality = f"{h}p"
        self.settings.setValue("max_quality", self.max_quality)

    def on_toggle_thumb(self, _):
        self.keep_thumb = self.chk_thumb.isChecked()
        self.settings.setValue("keep_thumb", self.keep_thumb)

    def on_toggle_sub(self, _):
        self.keep_sub = self.chk_sub.isChecked()
        self.settings.setValue("keep_sub", self.keep_sub)

    def on_toggle_logfile(self, _):
        self.log_to_file = self.chk_logfile.isChecked()
        self.settings.setValue("log_to_file", self.log_to_file)

    # Cookies
    def on_toggle_cookies(self, _):
        self.use_cookies = self.chk_cookies.isChecked()
        self.settings.setValue("use_cookies", self.use_cookies)
        self.expand_worker.set_cookie_opts.emit(self.build_cookie_opts())

    def on_cookie_browser_changed(self, text: str):
        self.cookie_browser = text or "firefox"
        self.settings.setValue("cookie_browser", self.cookie_browser)
        self._sync_cookie_file_button()
        self.expand_worker.set_cookie_opts.emit(self.build_cookie_opts())

    def _sync_cookie_file_button(self):
        self.btn_cookie_file.setText(os.path.basename(self.cookie_file) or "파일 선택...")
        self.btn_cookie_file.setToolTip(self.cookie_file)
        self.btn_cookie_file.setEnabled(self.cookie_browser == COOKIE_FILE_CHOICE)

    def on_pick_cookie_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "cookies.txt 선택(Netscape 형식)", self.cookie_file, "cookies.txt (*.txt)")
        if not path:
            return
        self.cookie_file = path
        self.settings.setValue("cookie_file", path)
        self._sync_cookie_file_button()
        self.expand_worker.set_cookie_opts.emit(self.build_cookie_opts())

    # Filters
    def on_filter_changed(self, _=None):
        self.filter_exclude_shorts = self.chk_ex_shorts.isChecked()
        self.filter_date_after = self.in_date_after.text().strip()
        self.filter_date_before = self.in_date_before.text().strip()
        self.filter_include_kw = self.in_kw_in.text().strip()
        self.filter_exclude_kw = self.in_kw_out.text().strip()

        self.settings.setValue("filter_exclude_shorts", self.filter_exclude_shorts)
        self.settings.setValue("filter_date_after", self.filter_date_after)
        self.settings.setValue("filter_date_before", self.filter_date_before)
        self.settings.setValue("filter_include_kw", self.filter_include_kw)
        self.settings.setValue("filter_exclude_kw", self.filter_exclude_kw)

    # Codec preference
    def set_codec_combo(self, saved: str):
        saved = (saved or "auto").lower()
        mapping = {
            "auto": "자동",
            "h264": "H.264 + AAC (MP4 선호)",
            "vp9": "VP9 + Opus (WebM 선호)",
            "av1": "AV1 우선 (가능하면 AV1)",
        }
        want = mapping.get(saved, "자동")
        idx = self.cmb_codec.findText(want)
        if idx >= 0:
            self.cmb_codec.setCurrentIndex(idx)

    def on_codec_changed(self, _text: str):
        t = self.cmb_codec.currentText()
        if t.startswith("H.264"):
            self.codec_pref = "h264"
        elif t.startswith("VP9"):
            self.codec_pref = "vp9"
        elif t.startswith("AV1"):
            self.codec_pref = "av1"
        else:
            self.codec_pref = "auto"
        self.settings.setValue("codec_pref", self.codec_pref)

    # Helpers
    def append_log(self, s: str):
        self.log.appendPlainText(s)
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def set_status(self, s: str):
        self.lbl_status.setText(s)

    def render_table_all(self):
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(self.queue))
            for row, it in enumerate(self.queue):
                it0 = QTableWidgetItem()
                it0.setFlags(it0.flags() | Qt.ItemIsUserCheckable)
                it0.setCheckState(Qt.Checked)
                self.table.setItem(row, 0, it0)
                title = QTableWidgetItem(it.title or it.url)
                title.setToolTip(title.text())
                self.table.setItem(row, 1, title)
                status = QTableWidgetItem(it.status or "대기")
                status.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(row, 2, status)
                self._paint_status(row)
        finally:
            self.table.setUpdatesEnabled(True)
            self.table.viewport().update()

    def _paint_status(self, row: int):
        cell = self.table.item(row, 2)
        if cell:
            key = {"실패": "fail", "완료": "accent", "다운로드 중": "text"}.get(cell.text(), "muted")
            cell.setForeground(QColor(self.colors[key]))

    def refresh_state(self):
        expanding = self._pending_count > 0
        downloading = self.worker is not None
        working = expanding or downloading
        can_start = (len(self.queue) > 0) and bool(self.save_folder) and (not working)

        self.btn_start.setEnabled(can_start)
        self.btn_stop.setEnabled(working)
        self.btn_start.setVisible(not working)
        self.btn_stop.setVisible(working)
        self.act_start.setEnabled(can_start)
        self.act_stop.setEnabled(working)

        self.btn_add.setEnabled(not working)
        self.btn_remove.setEnabled(not working)
        self.btn_clear.setEnabled(not working)
        self.btn_pick.setEnabled(not working)
        self.url_input.setEnabled(not working)

        folder = os.path.normpath(self.save_folder) if self.save_folder else "폴더를 선택하세요"
        self.lbl_folder.setText(self.lbl_folder.fontMetrics().elidedText(folder, Qt.ElideMiddle, 300))
        self.lbl_folder.setToolTip(folder)

        self.lbl_count.setText(f"대기열 {len(self.queue)}개" if self.queue else "대기열")
        self.queue_stack.setCurrentIndex(1 if self.queue else 0)

        if expanding:
            self.set_status(f"목록 불러오는 중, {self._expanding_collected_count}개 찾음")
        elif downloading:
            self.set_status("다운로드 중")
        else:
            self.set_status("준비됨")

    def _looks_like_cookie_issue(self, msg: str) -> bool:
        # 단어 단위로 비교("age"가 "webpage"에 걸리지 않도록)
        return bool(re.search(
            r"\b(sign in|log ?in|cookies?|403|forbidden|bot|age|members[- ]only|private|premium|join)\b",
            (msg or "").lower()))

    # Expand API
    def add_urls_as_queue(self, urls: list[str]):
        urls = [normalize_url(u) for u in urls if normalize_url(u)]
        if not urls:
            return

        fixed = [normalize_channel_to_videos(u) for u in urls]
        self._pending_count += len(fixed)
        self.append_log(f"입력됨: {len(fixed)}개 (pending={self._pending_count})")

        for u in fixed:
            self._pending_urls.append(u)
            self.expand_worker.request.emit(self.expand_worker.generation, u)

        self.refresh_state()

    @Slot(int)
    def on_expand_count(self, n: int):
        self._expanding_collected_count = n
        self.refresh_state()

    @Slot(int, bool, str, list)
    def on_expand_finished_one(self, gen: int, ok: bool, msg: str, collected: list):
        if gen != self.expand_worker.generation:
            return  # 중지된 요청의 늦은 결과

        self.append_log(msg)

        src_url = self._pending_urls.popleft() if self._pending_urls else ""

        self._pending_count = max(0, self._pending_count - 1)
        self._expanding_collected_count = 0

        # 확장 실패 시 쿠키 ON 재시도 제안(한 URL당 1회만)
        if (not ok) and (not self.use_cookies) and src_url and (src_url not in self._expand_retry_once):
            if self._looks_like_cookie_issue(msg) or ("정보를 가져오지 못했습니다" in (msg or "")):
                ret = QMessageBox.question(
                    self,
                    "분석 실패",
                    "URL 분석(확장)에 실패했습니다.\n\n"
                    "로그인이 필요한 영상(멤버십/연령 제한/비공개) 또는 인증이 필요한 경우\n"
                    "쿠키를 켜면 해결될 수 있습니다.\n\n"
                    "쿠키를 켜고 다시 시도할까요?",
                    QMessageBox.Yes | QMessageBox.No
                )
                if ret == QMessageBox.Yes:
                    self._expand_retry_once.add(src_url)

                    # 쿠키 ON + ExpandWorker 갱신
                    self.chk_cookies.setChecked(True)

                    # 동일 URL 재확장
                    self._pending_count += 1
                    self._pending_urls.appendleft(src_url)
                    self.expand_worker.request.emit(gen, src_url)
                    self.append_log(f"재시도 예약(쿠키 ON): {src_url}")
                    self.refresh_state()
                    return

        added = 0
        for it in collected:
            u = normalize_url(getattr(it, "url", "") or "")
            t = getattr(it, "title", "") or u
            if not u or u in self.url_set:
                continue
            self.url_set.add(u)
            self.queue.append(QueueItem(url=u, title=t, status="대기"))
            added += 1

        if added:
            self.append_log(f"확장 반영: +{added}개 (총 {len(self.queue)}개)")

        self.refresh_state()

    @Slot()
    def on_expand_idle(self):
        if self._pending_count == 0:
            self.append_log("확장 idle: 테이블 일괄 렌더링")
            self.render_table_all()
            self.refresh_state()

    # Actions
    def on_pick_folder(self):
        folder = QFileDialog.getExistingDirectory(
            self,
            "저장 폴더 선택",
            self.save_folder or os.path.expanduser("~")
        )
        if folder:
            self.save_folder = folder
            self.settings.setValue("save_folder", folder)
            self.refresh_state()

    def on_add_clicked(self):
        url = normalize_url(self.url_input.text())
        if not url:
            QMessageBox.information(self, "안내", "URL을 입력하세요.")
            return
        self.url_input.clear()
        self.add_urls_as_queue([url])

    def on_remove_checked(self):
        rows = []
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            if it and it.checkState() == Qt.Checked:
                rows.append(r)

        if not rows:
            QMessageBox.information(self, "안내", "체크된 항목이 없습니다.")
            return

        for r in reversed(rows):
            if 0 <= r < len(self.queue):
                self.url_set.discard(self.queue[r].url)
                self.queue.pop(r)

        self.append_log(f"삭제됨: {len(rows)}개")
        self.render_table_all()
        self.refresh_state()

    def on_clear(self):
        self.table.setRowCount(0)
        self.queue.clear()
        self.url_set.clear()
        self._pending_urls.clear()
        self.append_log("대기열 초기화")
        self.refresh_state()

    def build_format_string(self) -> str:
        if self.force_best:
            return "bestvideo+bestaudio/best"
        h = self.quality_to_height(self.max_quality)
        return f"bestvideo[height<={h}]+bestaudio/best[height<={h}]"

    def build_format_sort(self) -> list[str] | None:
        if self.codec_pref == "h264":
            return ["vcodec:h264", "res", "acodec:m4a"]
        if self.codec_pref == "vp9":
            return ["vcodec:vp9", "res", "acodec:opus"]
        if self.codec_pref == "av1":
            return ["vcodec:av01", "res", "acodec"]
        return None

    def build_cookie_opts(self) -> dict:
        if not self.use_cookies:
            return {}
        if self.cookie_browser == COOKIE_FILE_CHOICE:
            if os.path.isfile(self.cookie_file):
                return {"cookiefile": self.cookie_file}
            self.append_log("쿠키 경고: cookies.txt 파일이 선택되지 않았거나 없습니다. 쿠키 없이 진행합니다.")
            return {}
        return {"cookiesfrombrowser": (self.cookie_browser, None, None, None)}

    def build_js_runtimes(self) -> dict[str, dict] | None:
        return self.js_runtimes or None

    def build_filter_opts(self) -> dict:
        opts = {}
        da = safe_date_yyyymmdd(self.filter_date_after)
        db = safe_date_yyyymmdd(self.filter_date_before)

        if self.filter_date_after and not da:
            self.append_log("필터 경고: dateafter 형식이 잘못됨(YYYYMMDD/ YYYY-MM-DD)")
        if self.filter_date_before and not db:
            self.append_log("필터 경고: datebefore 형식이 잘못됨(YYYYMMDD/ YYYY-MM-DD)")

        # dateafter/datebefore는 CLI 전용 이름이고, API 옵션은 daterange
        if da or db:
            try:
                opts["daterange"] = DateRange(da or None, db or None)
            except ValueError as e:
                self.append_log(f"필터 경고: 날짜 범위가 잘못되어 무시합니다({e})")
        return opts

    def _start_download_with_plan(self, plan: dict, force_cookies: bool = False, is_retry: bool = False):
        if self.worker is not None:
            QMessageBox.information(self, "안내", "이미 다운로드 중입니다.")
            return

        cookies = plan["cookies"]
        if force_cookies:
            cookies = self.build_cookie_opts()

        if is_retry:
            self.append_log("재시도: 쿠키 ON으로 다시 시도합니다.")

        self.pb_total.setValue(0)

        self._active_plan = plan
        self.worker_thread = QThread(self)
        self.worker = DownloadWorker(
            items=plan["items"],
            save_folder=plan["save_folder"],
            keep_thumb=plan["keep_thumb"],
            keep_sub=plan["keep_sub"],
            log_path=plan["log_path"],
            fmt=plan["fmt"],
            format_sort=plan["fmt_sort"],
            cookie_opts=cookies,
            js_runtimes=plan["js_runtimes"],
            filter_opts=plan["filter_opts"],
        )

        self.worker.moveToThread(self.worker_thread)
        self.worker_thread.started.connect(self.worker.run)

        self.worker.log.connect(self.append_log)
        # lambda로 연결하면 워커 스레드에서 실행되어 GUI를 건드리므로 슬롯 메서드를 쓴다
        self.worker.current_title.connect(self.on_current_title)
        self.worker.item_status.connect(self.on_item_status)
        self.worker.file_progress.connect(self.on_file_progress)
        self.worker.total_progress.connect(self.pb_total.setValue)
        self.worker.file_eta.connect(self.on_file_eta)
        self.worker.total_eta.connect(self.on_total_eta)

        self.worker.finished.connect(self.on_download_finished)
        self.worker.finished.connect(self.worker_thread.quit)

        self.worker_thread.finished.connect(self.worker.deleteLater)
        self.worker_thread.finished.connect(self.worker_thread.deleteLater)
        self.worker_thread.finished.connect(self.on_thread_finished_cleanup)

        self.worker_thread.start()
        self.refresh_state()

    @Slot(str)
    def on_current_title(self, title: str):
        self.lbl_now.setText(title)

    @Slot(str)
    def on_file_eta(self, eta: str):
        self.lbl_file_eta.setText(f"이 영상 {eta}")

    @Slot(str)
    def on_total_eta(self, eta: str):
        self.lbl_total_eta.setText(f"전체 {eta}")

    @Slot(int)
    def on_file_progress(self, percent: int):
        self.row_delegate.set_progress(self.row_delegate.row, percent)

    @Slot(int, str)
    def on_item_status(self, idx: int, status: str):
        item = self._active_plan["items"][idx]
        item.status = status  # 대기열과 같은 객체
        for row, qi in enumerate(self.queue):
            if qi is item:
                cell = self.table.item(row, 2)
                if cell:
                    cell.setText(status)
                    self._paint_status(row)
                self.row_delegate.set_progress(row if status == "다운로드 중" else -1, 0)
                break

    def on_start(self):
        if not self.save_folder:
            QMessageBox.information(self, "안내", "저장 폴더를 먼저 선택하세요.")
            return

        if self._pending_count > 0:
            QMessageBox.information(self, "안내", "현재 채널/재생목록 펼치는 중입니다. 끝난 뒤 시작하세요.")
            return

        idxs = []
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            if it and it.checkState() == Qt.Checked:
                idxs.append(r)

        if not idxs:
            QMessageBox.information(self, "안내", "체크된 항목이 없습니다.")
            return

        items = []
        for i in idxs:
            qi = self.queue[i]
            if self.filter_exclude_shorts and "/shorts/" in (qi.url or "").lower():
                continue
            if self.filter_include_kw and self.filter_include_kw.lower() not in (qi.title or "").lower():
                continue
            if self.filter_exclude_kw and self.filter_exclude_kw.lower() in (qi.title or "").lower():
                continue
            items.append(qi)

        if not items:
            QMessageBox.information(self, "안내", "필터 결과 다운로드할 항목이 없습니다.")
            return

        log_path = None
        if self.log_to_file:
            log_dir = os.path.join(self.save_folder, "_logs")
            log_path = os.path.join(log_dir, "yt_queue_log.txt")

        fmt = self.build_format_string()
        fmt_sort = self.build_format_sort()

        cookies = self.build_cookie_opts()
        js_runtimes = self.build_js_runtimes()
        filter_opts = self.build_filter_opts()

        self.append_log(f"선택된 포맷: {fmt}")
        if fmt_sort:
            self.append_log(f"코덱 선호(format_sort): {fmt_sort}")
        self.append_log(f"쿠키 사용: {'ON' if cookies else 'OFF'}")
        if js_runtimes:
            self.append_log(f"JS runtimes: {list(js_runtimes.keys())}")
        if filter_opts:
            self.append_log(f"다운로드 필터: {filter_opts}")

        plan = {
            "items": items,
            "save_folder": self.save_folder,
            "keep_thumb": self.keep_thumb,
            "keep_sub": self.keep_sub,
            "log_path": log_path,
            "fmt": fmt,
            "fmt_sort": fmt_sort,
            "cookies": cookies,
            "js_runtimes": js_runtimes,
            "filter_opts": filter_opts,
        }

        self._last_download_plan = plan
        self._retry_with_cookies_requested = False
        self._last_fail_message = ""

        self._start_download_with_plan(plan, force_cookies=False, is_retry=False)

    def on_stop(self):
        try:
            self.expand_worker.stop()
        except Exception:
            pass

        self._pending_count = 0
        self._expanding_collected_count = 0
        self._pending_urls.clear()

        try:
            if self.worker:
                self.worker.stop()
        except Exception:
            pass

        self.append_log("중지 요청됨(확장/다운로드)")
        self.refresh_state()

    @Slot(bool, str)
    def on_download_finished(self, ok: bool, msg: str):
        self.refresh_state()
        self.append_log(f"결과: {msg}")

        if ok:
            QMessageBox.information(self, "완료", "다운로드가 완료되었습니다.")
            return

        if self.worker and self.worker._stop:
            return

        if (not self.use_cookies) and self._last_download_plan and self._looks_like_cookie_issue(msg):
            ret = QMessageBox.question(
                self,
                "다운로드 실패",
                "다운로드에 실패했습니다.\n\n"
                "로그인이 필요한 영상이거나(연령 제한/비공개/봇 의심 등)\n"
                "YouTube가 인증을 요구하는 경우 쿠키를 켜면 해결될 수 있습니다.\n\n"
                "쿠키를 켜고 다시 시도할까요?",
                QMessageBox.Yes | QMessageBox.No
            )
            if ret == QMessageBox.Yes:
                self._retry_with_cookies_requested = True
                self._last_fail_message = msg

                # 쿠키 ON + ExpandWorker 갱신까지 자동 반영
                self.chk_cookies.setChecked(True)

                self.append_log("사용자 선택: 쿠키 ON → 실패한 항목 재시도")
                # 대화상자가 떠 있는 동안 스레드 정리가 이미 끝났을 수 있다
                if self.worker is None:
                    self._start_cookie_retry()
                return

        QMessageBox.warning(self, "완료", msg)

    @Slot()
    def on_thread_finished_cleanup(self):
        self.worker = None
        self.worker_thread = None
        self.row_delegate.set_progress(-1, 0)
        for lbl in (self.lbl_now, self.lbl_file_eta, self.lbl_total_eta):
            lbl.clear()
        self.refresh_state()

        if self._retry_with_cookies_requested and self._last_download_plan:
            QTimer.singleShot(0, self._start_cookie_retry)

    def _start_cookie_retry(self):
        self._retry_with_cookies_requested = False
        plan = dict(self._last_download_plan)
        plan["items"] = [it for it in plan["items"] if it.status == "실패"] or plan["items"]
        self._start_download_with_plan(plan, force_cookies=True, is_retry=True)

    def on_save_queue_txt(self):
        path, _ = QFileDialog.getSaveFileName(self, "대기열 저장(TXT)", "", "Text (*.txt)")
        if not path:
            return
        with open(path, "w", encoding="utf-8") as f:
            for it in self.queue:
                f.write(it.url + "\n")
        self.append_log(f"대기열 TXT 저장됨: {path}")

    def on_load_queue_txt(self):
        path, _ = QFileDialog.getOpenFileName(self, "대기열 불러오기(TXT)", "", "Text (*.txt)")
        if not path:
            return

        try:
            with open(path, "r", encoding="utf-8") as f:
                text = f.read()
        except Exception as e:
            QMessageBox.warning(self, "오류", f"불러오기 실패: {e}")
            return

        urls = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            found = extract_urls_from_text(line)
            if found:
                urls.extend(found)
            else:
                if line.startswith("http"):
                    urls.append(line)

        if not urls:
            QMessageBox.information(self, "안내", "TXT에서 URL을 찾지 못했습니다.")
            return

        self.add_urls_as_queue(urls)

    def on_save_log(self):
        path, _ = QFileDialog.getSaveFileName(self, "로그 저장", "", "Text (*.txt)")
        if not path:
            return
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.log.toPlainText())
        self.append_log(f"로그 저장됨: {path}")


def main():
    crash_fp = _setup_faulthandler()
    qt_fp = _setup_qt_message_log()

    app = QApplication(sys.argv)
    app.setStyle("Fusion")

    win = MainWindow()
    win.apply_theme(win.theme_mode)
    win.show()

    try:
        code = app.exec()
    finally:
        try:
            qt_fp.write(f"=== qt session end {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
            qt_fp.flush()
            qt_fp.close()
        except Exception:
            pass

        try:
            crash_fp.write(f"=== session end {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
            crash_fp.flush()
            crash_fp.close()
        except Exception:
            pass

    sys.exit(code)


if __name__ == "__main__":
    main()
