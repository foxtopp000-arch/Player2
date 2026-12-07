# -*- coding: utf-8 -*-
"""Ядро MediaVault: пути, база тегов (SQLite), поиск, миниатюры видео. Сетевого кода нет."""
import os
import sqlite3
import subprocess
import sys
from collections import namedtuple
from pathlib import Path

# ---------- пути (всё лежит рядом с программой -> портативно) ----------
if os.environ.get("MEDIAVAULT_HOME"):
    BASE = Path(os.environ["MEDIAVAULT_HOME"])
elif getattr(sys, "frozen", False):
    BASE = Path(sys.executable).parent
else:
    BASE = Path(__file__).resolve().parent
LIB = BASE / "library"          # сюда кладёшь фото и видео
DATA = BASE / "data"            # база тегов и кэш миниатюр
THUMBS = DATA / "thumbs"
for _d in (LIB, THUMBS):
    _d.mkdir(parents=True, exist_ok=True)

PAGE_SIZE = 50
THUMB = 240
IMG_EXT = {".jpg", ".jpeg", ".jfif", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
VID_EXT = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".wmv", ".m4v", ".flv", ".mpg", ".mpeg", ".ts"}
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)

Item = namedtuple("Item", "id path kind mtime size")


# ---------- ffmpeg (только для миниатюр видео) ----------
def find_ffmpeg():
    for name in ("ffmpeg.exe", "ffmpeg"):
        p = BASE / name
        if p.exists():
            return str(p)
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    import shutil
    return shutil.which("ffmpeg")


FFMPEG = find_ffmpeg()


def make_video_thumb(src, dst):
    """Достаёт кадр из видео. True если получилось."""
    if not FFMPEG:
        return False
    vf = f"scale={THUMB}:{THUMB}:force_original_aspect_ratio=decrease"
    for ss in ("2", "0"):  # если видео короче 2 секунд — берём первый кадр
        cmd = [FFMPEG, "-y", "-loglevel", "error", "-ss", ss, "-i", str(src),
               "-frames:v", "1", "-vf", vf, "-q:v", "4", str(dst)]
        try:
            subprocess.run(cmd, timeout=40, creationflags=NOWIN, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
        if Path(dst).exists() and Path(dst).stat().st_size > 0:
            return True
    return False


# ---------- теги и поиск ----------
def clean_tag(s):
    return s.strip().lstrip("#-").lower()


def parse_query(text):
    """'femboy cat -dog untagged' -> (['femboy','cat'], ['dog'], True)"""
    inc, exc, untagged = [], [], False
    for tok in text.replace(",", " ").split():
        if tok.lower() == "untagged":
            untagged = True
            continue
        neg = tok.startswith("-")
        t = clean_tag(tok)
        if t:
            (exc if neg else inc).append(t)
    return inc, exc, untagged


def tag_cond(tag):
    if "*" in tag:  # маска: fem* -> femboy, female ...
        like = tag.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("*", "%")
        return "t.name LIKE ? ESCAPE '\\'", like
    return "t.name=?", tag


class DB:
    ORDER = {"new": "mtime DESC, id DESC", "old": "mtime ASC, id ASC",
             "name": "path COLLATE NOCASE", "rand": "RANDOM()"}

    def __init__(self, path=None):
        self.c = sqlite3.connect(str(path or DATA / "vault.db"))
        self.c.executescript("""
            CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY, path TEXT UNIQUE,
                                             kind TEXT, size INTEGER, mtime INTEGER);
            CREATE TABLE IF NOT EXISTS tags(id INTEGER PRIMARY KEY, name TEXT UNIQUE);
            CREATE TABLE IF NOT EXISTS file_tags(file_id INTEGER, tag_id INTEGER,
                                                 PRIMARY KEY(file_id, tag_id));
            CREATE INDEX IF NOT EXISTS ft_tag ON file_tags(tag_id);
        """)

    # --- сканирование папки library ---
    def scan(self):
        found = {}
        for root, dirs, files in os.walk(LIB):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for f in files:
                ext = os.path.splitext(f)[1].lower()
                kind = "image" if ext in IMG_EXT else "video" if ext in VID_EXT else None
                if not kind:
                    continue
                full = os.path.join(root, f)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                rel = os.path.relpath(full, LIB).replace("\\", "/")
                found[rel] = (kind, st.st_size, int(st.st_mtime))

        old = {p: (i, s, m) for i, p, s, m in self.c.execute("SELECT id,path,size,mtime FROM files")}
        gone = {}  # пропавшие файлы: вдруг их просто переместили в другую папку
        for p, (i, s, m) in old.items():
            if p not in found:
                gone.setdefault((s, m), []).append(i)

        new_rows = []
        for p, (k, s, m) in found.items():
            if p in old:
                if old[p][1:] != (s, m):
                    self.c.execute("UPDATE files SET size=?, mtime=? WHERE id=?", (s, m, old[p][0]))
            elif gone.get((s, m)):  # перемещённый файл сохраняет свои теги
                self.c.execute("UPDATE files SET path=? WHERE id=?", (p, gone[(s, m)].pop()))
            else:
                new_rows.append((p, k, s, m))
        self.c.executemany("INSERT INTO files(path,kind,size,mtime) VALUES(?,?,?,?)", new_rows)
        for ids in gone.values():
            for i in ids:
                self.c.execute("DELETE FROM file_tags WHERE file_id=?", (i,))
                self.c.execute("DELETE FROM files WHERE id=?", (i,))
        self.c.execute("DELETE FROM tags WHERE id NOT IN (SELECT DISTINCT tag_id FROM file_tags)")
        self.c.commit()
        return len(new_rows)

    # --- поиск ---
    def search(self, text, kind="all", sort="new"):
        inc, exc, untagged = parse_query(text)
        where, args = [], []
        if kind != "all":
            where.append("kind=?")
            args.append(kind)
        if untagged:
            where.append("id NOT IN (SELECT file_id FROM file_tags)")
        for neg, tags in ((False, inc), (True, exc)):
            for t in tags:
                cond, val = tag_cond(t)
                where.append(f"id {'NOT ' if neg else ''}IN (SELECT ft.file_id FROM file_tags ft "
                             f"JOIN tags t ON t.id=ft.tag_id WHERE {cond})")
                args.append(val)
        sql = "SELECT id,path,kind,mtime,size FROM files"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY " + self.ORDER.get(sort, self.ORDER["new"])
        return [Item(*r) for r in self.c.execute(sql, args)]

    # --- теги ---
    def all_tags(self):
        return self.c.execute("SELECT t.name, COUNT(*) c FROM tags t JOIN file_tags ft ON ft.tag_id=t.id "
                              "GROUP BY t.id ORDER BY c DESC, t.name").fetchall()

    def untagged_count(self):
        return self.c.execute("SELECT COUNT(*) FROM files WHERE id NOT IN "
                              "(SELECT file_id FROM file_tags)").fetchone()[0]

    def tags_of(self, ids):
        if not ids:
            return []
        q = ",".join("?" * len(ids))
        return self.c.execute("SELECT t.name, COUNT(*) FROM file_tags ft JOIN tags t ON t.id=ft.tag_id "
                              f"WHERE ft.file_id IN ({q}) GROUP BY t.id ORDER BY t.name", list(ids)).fetchall()

    def add_tags(self, ids, names):
        for n in names:
            self.c.execute("INSERT OR IGNORE INTO tags(name) VALUES(?)", (n,))
            tid = self.c.execute("SELECT id FROM tags WHERE name=?", (n,)).fetchone()[0]
            self.c.executemany("INSERT OR IGNORE INTO file_tags VALUES(?,?)", [(i, tid) for i in ids])
        self.c.commit()

    def remove_tag(self, ids, name):
        if not ids:
            return
        q = ",".join("?" * len(ids))
        self.c.execute(f"DELETE FROM file_tags WHERE tag_id=(SELECT id FROM tags WHERE name=?) "
                       f"AND file_id IN ({q})", [name, *ids])
        self.c.execute("DELETE FROM tags WHERE id NOT IN (SELECT DISTINCT tag_id FROM file_tags)")
        self.c.commit()

    def apply(self, ids, text):
        """'cat blue_hair -dog' -> добавить cat и blue_hair, убрать dog."""
        if not ids:
            return
        add = []
        for tok in text.replace(",", " ").split():
            t = clean_tag(tok)
            if not t:
                continue
            if tok.startswith("-"):
                self.remove_tag(ids, t)
            else:
                add.append(t)
        if add:
            self.add_tags(ids, add)
