# -*- coding: utf-8 -*-
"""MediaVault — офлайн-галерея фото и видео с тегами (стиль booru). Без интернета."""
import math
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path

from vaultdb import DATA, DB, LIB, PAGE_SIZE, THUMB, THUMBS, make_video_thumb

from PySide6.QtCore import QObject, QPoint, QRunnable, QSize, QStringListModel, Qt, QThreadPool, QUrl, Signal
from PySide6.QtGui import (QColor, QIcon, QImage, QImageReader, QKeySequence, QMovie, QPainter,
                           QPixmap, QPolygon, QShortcut)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QCompleter, QHBoxLayout, QLabel,
                               QLineEdit, QListView, QListWidget, QListWidgetItem, QMainWindow, QMenu,
                               QPushButton, QSizePolicy, QSlider, QSpinBox, QSplitter, QStackedWidget,
                               QVBoxLayout, QWidget)

UR = Qt.ItemDataRole.UserRole
KEEP = Qt.AspectRatioMode.KeepAspectRatio
SMOOTH = Qt.TransformationMode.SmoothTransformation

STYLE = """
QWidget { background:#1b1d23; color:#e6e6e6; font-size:13px; }
QLineEdit, QComboBox, QSpinBox { background:#262a33; border:1px solid #3a3f4b; border-radius:6px; padding:5px 8px; }
QLineEdit:focus { border:1px solid #5b7cff; }
QPushButton { background:#2f3542; border:none; border-radius:6px; padding:6px 14px; }
QPushButton:hover { background:#3b4252; }
QPushButton:disabled { color:#666; }
QListWidget { background:#15171c; border:none; outline:0; }
QListWidget::item:selected { background:#34498f; border-radius:6px; }
QListWidget::item:hover { background:#232733; border-radius:6px; }
QSplitter::handle { background:#101216; width:2px; }
QStatusBar { background:#15171c; }
QMenu { background:#262a33; border:1px solid #3a3f4b; } QMenu::item:selected { background:#34498f; }
"""


def log_exception(t, v, tb):
    """Если программа упала — подробности попадут в data/error.log."""
    text = "".join(traceback.format_exception(t, v, tb))
    try:
        with open(DATA / "error.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S\n") + text + "\n")
    except Exception:
        pass
    try:
        sys.__excepthook__(t, v, tb)
    except Exception:
        pass


sys.excepthook = log_exception


# ---------------------------------------------------------------- миниатюры
def thumb_path(it):
    return THUMBS / f"{it.id}_{it.size}_{it.mtime}.jpg"


def make_image_thumb(src, dst):
    r = QImageReader(str(src))
    r.setAutoTransform(True)
    try:
        fast = not bool(r.transformation())  # без EXIF-поворота можно декодировать сразу в малом размере
    except Exception:
        fast = False
    sz = r.size()
    if fast and sz.isValid():
        r.setScaledSize(sz.scaled(THUMB, THUMB, KEEP))
    img = r.read()
    if img.isNull():
        return False
    if max(img.width(), img.height()) > THUMB:
        img = img.scaled(THUMB, THUMB, KEEP, SMOOTH)
    if img.hasAlphaChannel():  # прозрачность -> белый фон
        bg = QImage(img.size(), QImage.Format.Format_RGB32)
        bg.fill(Qt.GlobalColor.white)
        p = QPainter(bg)
        p.drawImage(0, 0, img)
        p.end()
        img = bg
    return img.save(str(dst), "JPG", 85)


class ThumbSignals(QObject):
    done = Signal(int, str)


class ThumbJob(QRunnable):
    def __init__(self, it, dst, sig):
        super().__init__()
        self.it, self.dst, self.sig = it, dst, sig

    def run(self):
        src = LIB / self.it.path
        try:
            ok = make_video_thumb(src, self.dst) if self.it.kind == "video" else make_image_thumb(src, self.dst)
        except Exception:
            ok = False
        if not ok:  # не удалось — серая заглушка, чтобы не пытаться снова и снова
            g = QImage(THUMB, THUMB, QImage.Format.Format_RGB32)
            g.fill(QColor("#2a2d36"))
            g.save(str(self.dst), "JPG")
        self.sig.done.emit(self.it.id, str(self.dst))


def add_play_badge(pix):
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    r = max(14, pix.width() // 9)
    cx, cy = r + 6, pix.height() - r - 6
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(0, 0, 0, 170))
    p.drawEllipse(QPoint(cx, cy), r, r)
    p.setBrush(Qt.GlobalColor.white)
    p.drawPolygon(QPolygon([QPoint(cx - r // 3, cy - r // 2), QPoint(cx - r // 3, cy + r // 2),
                            QPoint(cx + r // 2, cy)]))
    p.end()


# ---------------------------------------------------------------- подсказки тегов
class TagCompleter(QCompleter):
    """Подсказывает теги для последнего слова в строке."""

    def __init__(self, model, parent):
        super().__init__(model, parent)
        self.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.setFilterMode(Qt.MatchFlag.MatchContains)
        self.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.setMaxVisibleItems(10)

    def splitPath(self, path):
        last = path.rpartition(" ")[2].lstrip("#-")
        return [last if last else "\x00"]  # пустое слово -> ничего не показываем

    def pathFromIndex(self, index):
        done = super().pathFromIndex(index)
        head, _, last = self.widget().text().rpartition(" ")
        return (head + " " if head else "") + ("-" if last.startswith("-") else "") + done + " "


# ---------------------------------------------------------------- просмотрщик
class ImageLabel(QLabel):
    def __init__(self):
        super().__init__()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(1, 1)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.src = None

    def set_image(self, pix):
        self.src = pix
        self.refit()

    def refit(self):
        if self.src is not None:
            self.setPixmap(self.src.scaled(self.size(), KEEP, SMOOTH))

    def resizeEvent(self, e):
        self.refit()


class ClickableVideo(QVideoWidget):
    clicked = Signal()

    def mousePressEvent(self, e):
        self.clicked.emit()


def fmt_ms(ms):
    s = max(0, ms) // 1000
    return f"{s // 60}:{s % 60:02d}"


class Viewer(QWidget):
    tagsChanged = Signal()
    closed = Signal(int)

    def __init__(self, db, tag_model):
        super().__init__(None, Qt.WindowType.Window)
        self.db, self.items, self.i, self.movie = db, [], 0, None
        self.setWindowTitle("MediaVault — просмотр")
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.resize(1250, 850)

        self.img = ImageLabel()
        self.video = ClickableVideo()
        self.video.setStyleSheet("background:#000;")
        self.video.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.video.clicked.connect(self.toggle)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.img)
        self.stack.addWidget(self.video)

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.7)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video)
        self.player.setLoops(QMediaPlayer.Loops.Infinite)
        self.player.positionChanged.connect(self.on_pos)
        self.player.durationChanged.connect(self.on_dur)
        self.player.errorOccurred.connect(self.on_error)

        # панель управления видео
        self.controls = QWidget()
        cl = QHBoxLayout(self.controls)
        cl.setContentsMargins(10, 4, 10, 0)
        self.play_btn = QPushButton("⏯")
        self.play_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.play_btn.clicked.connect(self.toggle)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.slider.sliderMoved.connect(self.player.setPosition)
        self.time_lbl = QLabel("0:00 / 0:00")
        self.vol = QSlider(Qt.Orientation.Horizontal)
        self.vol.setFixedWidth(90)
        self.vol.setRange(0, 100)
        self.vol.setValue(70)
        self.vol.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.vol.valueChanged.connect(lambda v: self.audio.setVolume(v / 100))
        for w in (self.play_btn, self.slider, self.time_lbl, QLabel("🔊"), self.vol):
            cl.addWidget(w, 1 if w is self.slider else 0)

        # теги и подпись
        self.tags_lbl = QLabel()
        self.tags_lbl.setWordWrap(True)
        self.info = QLabel()
        self.tag_edit = QLineEdit()
        self.tag_edit.setPlaceholderText("T — добавить теги (Enter). Минус убирает: -cat")
        self.tag_edit.setCompleter(TagCompleter(tag_model, self.tag_edit))
        self.tag_edit.returnPressed.connect(self.submit_tags)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(10, 0, 10, 0)
        bottom.addWidget(self.info, 1)
        bottom.addWidget(self.tag_edit, 1)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 8)
        lay.addWidget(self.stack, 1)
        lay.addWidget(self.controls)
        tl = QHBoxLayout()
        tl.setContentsMargins(10, 0, 10, 0)
        tl.addWidget(self.tags_lbl)
        lay.addLayout(tl)
        lay.addLayout(bottom)

    # --- открыть / закрыть
    def start(self, items, i):
        self.items = items
        self.show()
        self.raise_()
        self.activateWindow()
        self.load(i)
        self.setFocus()

    def stop_media(self):
        self.player.stop()
        self.player.setSource(QUrl())
        if self.movie is not None:
            self.movie.stop()
            self.movie = None

    def closeEvent(self, e):
        self.stop_media()
        self.closed.emit(self.i)
        super().closeEvent(e)

    # --- показ файла
    def cur_path(self):
        return LIB / self.items[self.i].path

    def load(self, i):
        self.i = i % len(self.items)
        it, path = self.items[self.i], self.cur_path()
        self.stop_media()
        self.info.setText(f"{self.i + 1} / {len(self.items)}   {path.name}")
        if it.kind == "video":
            self.controls.show()
            self.stack.setCurrentWidget(self.video)
            self.player.setSource(QUrl.fromLocalFile(str(path)))
            self.player.play()
        else:
            self.controls.hide()
            self.stack.setCurrentWidget(self.img)
            if path.suffix.lower() == ".gif":
                self.img.src = None
                self.movie = QMovie(str(path))
                self.movie.jumpToFrame(0)
                self.movie_size = self.movie.currentImage().size()
                self.img.setMovie(self.movie)
                self.fit_movie()
                self.movie.start()
            else:
                r = QImageReader(str(path))
                r.setAutoTransform(True)
                im = r.read()
                if im.isNull():
                    self.img.src = None
                    self.img.setText("Не удалось открыть файл")
                else:
                    self.img.set_image(QPixmap.fromImage(im))
        self.refresh_tags()

    def fit_movie(self):
        if self.movie is not None and self.movie_size.isValid() and not self.movie_size.isEmpty():
            self.movie.setScaledSize(self.movie_size.scaled(self.img.size(), KEEP))

    def resizeEvent(self, e):
        self.fit_movie()
        super().resizeEvent(e)

    def step(self, d):
        if self.items:
            self.load(self.i + d)

    # --- видео
    def toggle(self):
        if self.items[self.i].kind != "video":
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def on_pos(self, pos):
        if not self.slider.isSliderDown():
            self.slider.setValue(pos)
        self.time_lbl.setText(f"{fmt_ms(pos)} / {fmt_ms(self.player.duration())}")

    def on_dur(self, d):
        self.slider.setRange(0, d)

    def on_error(self, err, msg=""):
        self.info.setText("⚠ Встроенный плеер не смог открыть это видео — нажми O, чтобы открыть в обычном плеере")

    # --- теги
    def refresh_tags(self):
        names = [n for n, _ in self.db.tags_of([self.items[self.i].id])]
        self.tags_lbl.setText("Теги: " + (", ".join(names) if names else "—"))

    def submit_tags(self):
        self.db.apply([self.items[self.i].id], self.tag_edit.text())
        self.tag_edit.clear()
        self.refresh_tags()
        self.tagsChanged.emit()
        self.setFocus()

    # --- клавиши
    def keyPressEvent(self, e):
        k = e.key()
        K = Qt.Key
        if k in (K.Key_Right, K.Key_PageDown, K.Key_D):
            self.step(1)
        elif k in (K.Key_Left, K.Key_PageUp, K.Key_A):
            self.step(-1)
        elif k == K.Key_Space:
            self.toggle()
        elif k == K.Key_T:
            self.tag_edit.setFocus()
        elif k == K.Key_O:
            os.startfile(str(self.cur_path()))
        elif k == K.Key_F:
            self.showNormal() if self.isFullScreen() else self.showFullScreen()
        elif k == K.Key_Escape:
            if self.isFullScreen():
                self.showNormal()
            else:
                self.close()
        else:
            super().keyPressEvent(e)


# ---------------------------------------------------------------- главное окно
class Main(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("MediaVault")
        self.resize(1400, 860)
        self.db = DB()
        self.tag_model = QStringListModel(self)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(4)
        self.sig = ThumbSignals()
        self.sig.done.connect(self.on_thumb)
        pm = QPixmap(200, 200)
        pm.fill(QColor("#2a2d36"))
        self.placeholder = QIcon(pm)
        self.results, self.by_id, self.items, self.page = [], {}, {}, 0

        self.build_ui()
        self.viewer = Viewer(self.db, self.tag_model)
        self.viewer.tagsChanged.connect(self.tags_changed)
        self.viewer.closed.connect(self.on_viewer_closed)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self.search.setFocus)
        QShortcut(QKeySequence("Alt+Left"), self, activated=lambda: self.goto(self.page - 1))
        QShortcut(QKeySequence("Alt+Right"), self, activated=lambda: self.goto(self.page + 1))
        self.rescan()

    # --- интерфейс
    def build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        v = QVBoxLayout(root)
        v.setContentsMargins(8, 8, 8, 4)

        top = QHBoxLayout()
        v.addLayout(top)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск по тегам:  femboy cat  -dog     |     untagged — без тегов     |     fem* — маска")
        self.search.setClearButtonEnabled(True)
        self.search.setCompleter(TagCompleter(self.tag_model, self.search))
        self.search.returnPressed.connect(self.run_search)
        self.kind = QComboBox()
        for text, val in (("Всё", "all"), ("Фото", "image"), ("Видео", "video")):
            self.kind.addItem(text, val)
        self.sort = QComboBox()
        for text, val in (("Новые сверху", "new"), ("Старые сверху", "old"), ("По имени", "name"), ("Случайно", "rand")):
            self.sort.addItem(text, val)
        self.kind.currentIndexChanged.connect(self.run_search)
        self.sort.currentIndexChanged.connect(self.run_search)
        b_scan = QPushButton("⟳ Обновить")
        b_scan.clicked.connect(self.rescan)
        b_dir = QPushButton("📁 Папка library")
        b_dir.clicked.connect(lambda: os.startfile(str(LIB)))
        top.addWidget(self.search, 1)
        for w in (self.kind, self.sort, b_scan, b_dir):
            top.addWidget(w)

        split = QSplitter(Qt.Orientation.Horizontal)
        v.addWidget(split, 1)

        # слева: все теги
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.tag_filter = QLineEdit()
        self.tag_filter.setPlaceholderText("Фильтр списка тегов")
        self.tag_filter.textChanged.connect(self.apply_tag_filter)
        self.tag_list = QListWidget()
        self.tag_list.itemClicked.connect(self.on_tag_click)
        hint = QLabel("Клик — искать тег\nCtrl+клик — добавить к поиску")
        hint.setStyleSheet("color:#8a8f9c; font-size:11px;")
        ll.addWidget(self.tag_filter)
        ll.addWidget(self.tag_list, 1)
        ll.addWidget(hint)

        # центр: сетка + страницы
        mid = QWidget()
        ml = QVBoxLayout(mid)
        ml.setContentsMargins(0, 0, 0, 0)
        self.grid = QListWidget()
        self.grid.setViewMode(QListView.ViewMode.IconMode)
        self.grid.setIconSize(QSize(200, 200))
        self.grid.setGridSize(QSize(216, 216))
        self.grid.setResizeMode(QListView.ResizeMode.Adjust)
        self.grid.setMovement(QListView.Movement.Static)
        self.grid.setUniformItemSizes(True)
        self.grid.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.grid.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.grid.itemSelectionChanged.connect(self.on_select)
        self.grid.itemActivated.connect(self.open_viewer)
        self.grid.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self.grid_menu)
        ml.addWidget(self.grid, 1)

        pager = QHBoxLayout()
        ml.addLayout(pager)
        self.b_prev = QPushButton("◀ Назад")
        self.b_next = QPushButton("Вперёд ▶")
        self.b_prev.clicked.connect(lambda: self.goto(self.page - 1))
        self.b_next.clicked.connect(lambda: self.goto(self.page + 1))
        self.spin = QSpinBox()
        self.spin.setMinimum(1)
        self.spin.valueChanged.connect(lambda n: self.goto(n - 1))
        self.pages_lbl = QLabel("/ 1")
        self.total_lbl = QLabel()
        pager.addStretch(1)
        for w in (self.b_prev, QLabel("Страница"), self.spin, self.pages_lbl, self.b_next):
            pager.addWidget(w)
        pager.addStretch(1)
        pager.addWidget(self.total_lbl)

        # справа: теги выделенного
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        self.sel_lbl = QLabel("Выбрано: 0")
        self.sel_tags = QListWidget()
        self.tag_input = QLineEdit()
        self.tag_input.setPlaceholderText("Добавить теги, Enter")
        self.tag_input.setCompleter(TagCompleter(self.tag_model, self.tag_input))
        self.tag_input.returnPressed.connect(self.add_tags_to_selection)
        b_rm = QPushButton("Убрать выбранный тег")
        b_rm.clicked.connect(self.remove_selected_tag)
        hint2 = QLabel("Выдели файлы (Ctrl/Shift+клик,\nCtrl+A — всё на странице) и впиши теги.\nНесколько слов = несколько тегов,\nдля составных используй _ (blue_hair).\nДвойной клик / Enter — открыть.")
        hint2.setStyleSheet("color:#8a8f9c; font-size:11px;")
        for w in (self.sel_lbl, self.sel_tags, self.tag_input, b_rm, hint2):
            rl.addWidget(w, 1 if w is self.sel_tags else 0)

        for w in (left, mid, right):
            split.addWidget(w)
        split.setStretchFactor(1, 1)
        split.setSizes([240, 900, 260])

    # --- сканирование / поиск / страницы
    def rescan(self):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            added = self.db.scan()
        finally:
            QApplication.restoreOverrideCursor()
        self.refresh_tags()
        self.run_search()
        self.statusBar().showMessage(f"Папка просканирована, новых файлов: {added}", 6000)

    def run_search(self, *_):
        self.results = self.db.search(self.search.text(), self.kind.currentData(), self.sort.currentData())
        self.by_id = {r.id: r for r in self.results}
        self.page = 0
        self.show_page()

    def goto(self, p):
        self.page = p
        self.show_page()

    def make_icon(self, path, kind):
        pix = QPixmap(str(path))
        if pix.isNull():
            return self.placeholder
        if kind == "video":
            add_play_badge(pix)
        return QIcon(pix)

    def show_page(self):
        pages = max(1, math.ceil(len(self.results) / PAGE_SIZE))
        self.page = min(max(self.page, 0), pages - 1)
        self.grid.clear()
        self.items = {}
        for it in self.results[self.page * PAGE_SIZE:(self.page + 1) * PAGE_SIZE]:
            tp = thumb_path(it)
            have = tp.exists()
            li = QListWidgetItem(self.make_icon(tp, it.kind) if have else self.placeholder, "")
            li.setData(UR, it.id)
            li.setToolTip(f"{Path(it.path).name}\n{time.strftime('%d.%m.%Y %H:%M', time.localtime(it.mtime))}")
            self.grid.addItem(li)
            self.items[it.id] = li
            if not have:
                self.pool.start(ThumbJob(it, tp, self.sig))
        self.spin.blockSignals(True)
        self.spin.setMaximum(pages)
        self.spin.setValue(self.page + 1)
        self.spin.blockSignals(False)
        self.pages_lbl.setText(f"/ {pages}")
        self.b_prev.setEnabled(self.page > 0)
        self.b_next.setEnabled(self.page < pages - 1)
        self.total_lbl.setText(f"Найдено: {len(self.results)}")
        self.on_select()

    def on_thumb(self, fid, path):
        li, it = self.items.get(fid), self.by_id.get(fid)
        if li is not None and it is not None:
            li.setIcon(self.make_icon(Path(path), it.kind))

    # --- список всех тегов (слева)
    def refresh_tags(self):
        tags = self.db.all_tags()
        self.tag_model.setStringList([n for n, _ in tags])
        self.tag_list.clear()
        u = QListWidgetItem(f"⬚ Без тегов ({self.db.untagged_count()})")
        u.setData(UR, "untagged")
        self.tag_list.addItem(u)
        for name, c in tags:
            li = QListWidgetItem(f"{name}   ({c})")
            li.setData(UR, name)
            self.tag_list.addItem(li)
        self.apply_tag_filter()

    def apply_tag_filter(self, *_):
        q = self.tag_filter.text().strip().lower()
        for i in range(self.tag_list.count()):
            it = self.tag_list.item(i)
            it.setHidden(bool(q) and q not in it.data(UR))

    def on_tag_click(self, item):
        name = item.data(UR)
        if QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier:
            words = self.search.text().split()
            if name not in words:
                words.append(name)
            self.search.setText(" ".join(words))
        else:
            self.search.setText(name)
        self.run_search()

    # --- выделение и теги выбранных файлов (справа)
    def selected_ids(self):
        return [i.data(UR) for i in self.grid.selectedItems()]

    def on_select(self):
        ids = self.selected_ids()
        n = len(ids)
        self.sel_lbl.setText(f"Выбрано: {n}")
        self.sel_tags.clear()
        for name, c in self.db.tags_of(ids):
            li = QListWidgetItem(name if n == 1 else f"{name}   ({c}/{n})")
            li.setData(UR, name)
            self.sel_tags.addItem(li)
        self.tag_input.setEnabled(n > 0)

    def tags_changed(self):
        self.refresh_tags()
        self.on_select()

    def add_tags_to_selection(self):
        self.db.apply(self.selected_ids(), self.tag_input.text())
        self.tag_input.clear()
        self.tags_changed()

    def remove_selected_tag(self):
        cur = self.sel_tags.currentItem()
        if cur is not None:
            self.db.remove_tag(self.selected_ids(), cur.data(UR))
            self.tags_changed()

    # --- просмотр
    def open_viewer(self, item=None):
        if item is None:
            sel = self.grid.selectedItems()
            if not sel:
                return
            item = sel[0]
        fid = item.data(UR)
        idx = next((i for i, r in enumerate(self.results) if r.id == fid), None)
        if idx is not None:
            self.viewer.start(self.results, idx)

    def on_viewer_closed(self, idx):
        if not self.results:
            return
        idx = min(idx, len(self.results) - 1)
        page = idx // PAGE_SIZE
        if page != self.page:
            self.page = page
            self.show_page()
        li = self.items.get(self.results[idx].id)
        if li is not None:
            self.grid.clearSelection()
            li.setSelected(True)
            self.grid.setCurrentItem(li)
            self.grid.scrollToItem(li)

    def grid_menu(self, pos):
        item = self.grid.itemAt(pos)
        if item is None:
            return
        it = self.by_id.get(item.data(UR))
        path = str(LIB / it.path)
        m = QMenu(self)
        a_open = m.addAction("Открыть")
        a_ext = m.addAction("Открыть во внешней программе")
        a_dir = m.addAction("Показать в проводнике")
        act = m.exec(self.grid.mapToGlobal(pos))
        if act == a_open:
            self.open_viewer(item)
        elif act == a_ext:
            os.startfile(path)
        elif act == a_dir:
            subprocess.Popen(["explorer", "/select,", path.replace("/", "\\")])

    def closeEvent(self, e):
        self.viewer.close()
        self.pool.waitForDone(3000)
        self.db.c.close()
        super().closeEvent(e)


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    w = Main()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
