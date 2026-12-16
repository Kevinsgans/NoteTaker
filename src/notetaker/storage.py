import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import cv2

from .models import Metadata
from .telemetry import event, sha256_file
from .vision import fingerprint, warp


def sync_dir(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def durable_write(path, data):
    with open(path, "xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def encode(image):
    ok, encoded = cv2.imencode(".png", image)
    if not ok:
        raise OSError("image encoding failed")
    return encoded.tobytes()


def rotate_pixels(image, degrees):
    if degrees == 0:
        return image
    return cv2.rotate(
        image,
        {
            90: cv2.ROTATE_90_CLOCKWISE,
            180: cv2.ROTATE_180,
            270: cv2.ROTATE_90_COUNTERCLOCKWISE,
        }[degrees],
    )


def thumbnail_bytes(image):
    h, w = image.shape[:2]
    scale = min(1, 320 / max(h, w))
    small = cv2.resize(image, (max(1, round(w * scale)), max(1, round(h * scale))))
    ok, data = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 80])
    if not ok:
        raise OSError("Thumbnail encoding failed")
    return data.tobytes()


def fts_query(query):
    # Treat user text as literal tokens, never as FTS operators.
    return " OR ".join('"' + word + '"' for word in re.findall(r"\w+", query, re.UNICODE)[:32])


class RequestConflict(ValueError):
    pass


class SQLiteRepository:
    def __init__(self, root, inference_enabled=True):
        self.root = Path(root)
        self.inference_enabled = inference_enabled
        self.root.mkdir(parents=True, exist_ok=True)
        for name in ("pages", "staging"):
            (self.root / name).mkdir(exist_ok=True)
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS pages (
                    id TEXT PRIMARY KEY, event_id TEXT UNIQUE NOT NULL, created TEXT NOT NULL,
                    course TEXT NOT NULL, original TEXT NOT NULL, corrected TEXT NOT NULL,
                    corners TEXT NOT NULL, fingerprint TEXT NOT NULL, duplicate_of TEXT,
                    title TEXT, tags TEXT, description TEXT NOT NULL DEFAULT '',
                    proposed_title TEXT NOT NULL DEFAULT '', proposed_tags TEXT NOT NULL DEFAULT '[]',
                    reviewed INTEGER NOT NULL DEFAULT 0, generation INTEGER NOT NULL DEFAULT 0,
                    metrics TEXT NOT NULL, inference_metrics TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    page_id TEXT PRIMARY KEY REFERENCES pages(id), generation INTEGER NOT NULL,
                    status TEXT NOT NULL, queued REAL NOT NULL, started REAL,
                    finished REAL, attempts INTEGER NOT NULL DEFAULT 0, error TEXT
                );
                CREATE TABLE IF NOT EXISTS inference_runs (
                    id TEXT PRIMARY KEY, page_id TEXT NOT NULL REFERENCES pages(id),
                    generation INTEGER NOT NULL, status TEXT NOT NULL, queued REAL NOT NULL,
                    started REAL, finished REAL, attempts INTEGER NOT NULL DEFAULT 0, error TEXT,
                    requested_model_id TEXT, model TEXT, metadata TEXT, metrics TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS inference_requests (
                    id TEXT PRIMARY KEY, page_id TEXT NOT NULL REFERENCES pages(id),
                    model_id TEXT NOT NULL, run_id TEXT NOT NULL REFERENCES inference_runs(id)
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS search_index USING fts5(
                    page_id UNINDEXED, title, tags, description, course,
                    tokenize='unicode61'
                );
            """)
            for name in ("source", "source_sha256", "thumbnail"):
                if name not in {r["name"] for r in db.execute("PRAGMA table_info(pages)")}:
                    db.execute(f"ALTER TABLE pages ADD COLUMN {name} TEXT")
            if "rotation" not in {r["name"] for r in db.execute("PRAGMA table_info(pages)")}:
                db.execute("ALTER TABLE pages ADD COLUMN rotation INTEGER NOT NULL DEFAULT 0")
            self._migrate_jobs(db)

    def _migrate_jobs(self, db):
        columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
        if "run_id" not in columns:
            db.execute("ALTER TABLE jobs ADD COLUMN run_id TEXT")
        if "claim_token" not in columns:
            db.execute("ALTER TABLE jobs ADD COLUMN claim_token TEXT")
        for row in db.execute("SELECT * FROM jobs WHERE run_id IS NULL").fetchall():
            run_id = str(uuid.uuid4())
            page = db.execute("SELECT * FROM pages WHERE id=?", (row["page_id"],)).fetchone()
            metadata = None
            if row["status"] == "completed":
                metadata = json.dumps(
                    {"title": page["proposed_title"], "tags": json.loads(page["proposed_tags"])}
                )
            db.execute(
                """INSERT INTO inference_runs
                   (id,page_id,generation,status,queued,started,finished,attempts,error,metadata,metrics)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_id,
                    row["page_id"],
                    row["generation"],
                    row["status"],
                    row["queued"],
                    row["started"],
                    row["finished"],
                    row["attempts"],
                    row["error"],
                    metadata,
                    page["inference_metrics"],
                ),
            )
            db.execute("UPDATE jobs SET run_id=? WHERE page_id=?", (run_id, row["page_id"]))

    def _new_run(self, db, page_id, generation, requested_model_id=None):
        queued = time.time()
        status = "queued" if self.inference_enabled else "disabled"
        previous = db.execute("SELECT run_id FROM jobs WHERE page_id=?", (page_id,)).fetchone()
        if previous and previous["run_id"]:
            db.execute(
                """UPDATE inference_runs SET status='superseded',finished=?,
                   error='Replaced by a newer page generation or inference run'
                   WHERE id=? AND status IN ('queued','running','disabled')""",
                (queued, previous["run_id"]),
            )
        run_id = str(uuid.uuid4())
        db.execute(
            """INSERT INTO inference_runs
               (id,page_id,generation,status,queued,requested_model_id) VALUES(?,?,?,?,?,?)""",
            (run_id, page_id, generation, status, queued, requested_model_id),
        )
        db.execute(
            """INSERT INTO jobs(page_id,generation,status,queued,run_id) VALUES(?,?,?,?,?)
               ON CONFLICT(page_id) DO UPDATE SET generation=excluded.generation,
               status=excluded.status,queued=excluded.queued,run_id=excluded.run_id,
               started=NULL,finished=NULL,attempts=0,error=NULL,claim_token=NULL""",
            (page_id, generation, status, queued, run_id),
        )
        return run_id

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.root / "notes.sqlite3", timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def _index(self, db, page_id):
        p = db.execute("SELECT * FROM pages WHERE id=?", (page_id,)).fetchone()
        db.execute("DELETE FROM search_index WHERE page_id=?", (page_id,))
        db.execute(
            "INSERT INTO search_index VALUES(?,?,?,?,?)",
            (
                page_id,
                p["title"] if p["title"] is not None else p["proposed_title"],
                " ".join(json.loads(p["tags"] if p["tags"] is not None else p["proposed_tags"])),
                p["description"],
                p["course"],
            ),
        )

    def _register(self, db, manifest):
        m = manifest
        db.execute(
            """INSERT OR IGNORE INTO pages
            (id,event_id,created,course,original,corrected,corners,fingerprint,duplicate_of,metrics)
            VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                m["id"],
                m["event_id"],
                m["created"],
                m["course"],
                m["original"],
                m["corrected"],
                json.dumps(m["corners"]),
                m["fingerprint"],
                m["duplicate_of"],
                json.dumps(m["metrics"]),
            ),
        )
        db.execute(
            "UPDATE pages SET source=?,source_sha256=?,thumbnail=? WHERE id=?",
            (m.get("source"), m.get("source_sha256"), m.get("thumbnail"), m["id"]),
        )
        exists = db.execute("SELECT id FROM pages WHERE event_id=?", (m["event_id"],)).fetchone()
        if exists["id"] != m["id"]:
            return exists["id"]
        if not db.execute("SELECT 1 FROM jobs WHERE page_id=?", (m["id"],)).fetchone():
            self._new_run(db, m["id"], 0)
        self._index(db, m["id"])
        return m["id"]

    def save(
        self,
        original,
        corrected,
        course,
        metrics,
        corners=None,
        event_id=None,
        fault=None,
        source=None,
    ):
        start = time.monotonic()
        event_id = event_id or str(uuid.uuid4())
        with self.connection() as db:
            previous = db.execute("SELECT id FROM pages WHERE event_id=?", (event_id,)).fetchone()
            if previous:
                return self.get(previous["id"])
            fp = fingerprint(corrected)
            duplicate = next(
                (
                    r["id"]
                    for r in db.execute(
                        "SELECT id,fingerprint FROM pages ORDER BY created DESC LIMIT 500"
                    )
                    if sum(a != b for a, b in zip(fp, r["fingerprint"])) <= 5
                ),
                None,
            )
        page_id = str(uuid.uuid4())
        relative = Path("pages") / page_id
        staging = self.root / "staging" / page_id
        staging.mkdir()
        manifest = {
            "id": page_id,
            "event_id": event_id,
            "created": datetime.now(timezone.utc).isoformat(),
            "course": course,
            "original": str(relative / "original.png"),
            "corrected": str(relative / "corrected.png"),
            "corners": corners or [],
            "fingerprint": fp,
            "duplicate_of": duplicate,
            "metrics": metrics.copy(),
            "checksums": {},
        }
        for name, image in (("original.png", original), ("corrected.png", corrected)):
            data = encode(image)
            durable_write(staging / name, data)
            manifest["checksums"][name] = hashlib.sha256(data).hexdigest()
            if fault:
                fault(name)
        if source is not None:
            with open(source, "rb") as src, open(staging / "source.bin", "xb") as dest:
                shutil.copyfileobj(src, dest, 1024 * 1024)
                dest.flush()
                os.fsync(dest.fileno())
            manifest["source"] = str(relative / "source.bin")
            manifest["source_sha256"] = sha256_file(staging / "source.bin")
            manifest["checksums"]["source.bin"] = manifest["source_sha256"]
            if fault:
                fault("source.bin")
        thumb = thumbnail_bytes(corrected)
        durable_write(staging / "thumbnail.jpg", thumb)
        manifest["thumbnail"] = str(relative / "thumbnail.jpg")
        manifest["checksums"]["thumbnail.jpg"] = hashlib.sha256(thumb).hexdigest()
        if fault:
            fault("thumbnail.jpg")
        durable_write(staging / "manifest.json", json.dumps(manifest).encode())
        sync_dir(staging)
        if fault:
            fault("manifest")
        os.rename(staging, self.root / relative)
        sync_dir(self.root / "pages")
        sync_dir(self.root / "staging")
        if fault:
            fault("rename")
        with self.connection() as db:
            registered = self._register(db, manifest)
            if fault:
                fault("transaction")
        if fault:
            fault("commit")
        elapsed = (time.monotonic() - start) * 1000
        metrics = {
            **metrics,
            "storage_ms": elapsed,
            "capture_to_save_ms": metrics.get("capture_ms", 0)
            + metrics.get("preprocess_ms", 0)
            + elapsed,
        }
        with self.connection() as db:
            db.execute("UPDATE pages SET metrics=? WHERE id=?", (json.dumps(metrics), registered))
        event("saved", page_id=registered, **metrics)
        return self.get(registered)

    def recover(self):
        recovered, incomplete = [], []
        for parent in ("staging", "pages"):
            for directory in (self.root / parent).iterdir():
                if not directory.is_dir():
                    continue
                with self.connection() as db:
                    if db.execute("SELECT 1 FROM pages WHERE id=?", (directory.name,)).fetchone():
                        continue
                try:
                    manifest = json.loads((directory / "manifest.json").read_text())
                    if (
                        manifest["id"] != directory.name
                        or str(uuid.UUID(directory.name)) != directory.name
                    ):
                        raise ValueError("invalid manifest identity")
                    for name in ("original.png", "corrected.png"):
                        if manifest[name.removesuffix(".png")] != str(
                            Path("pages") / directory.name / name
                        ):
                            raise ValueError("invalid manifest path")
                        if sha256_file(directory / name) != manifest["checksums"][name]:
                            raise ValueError("checksum mismatch")
                    for key, name in (("source", "source.bin"), ("thumbnail", "thumbnail.jpg")):
                        if manifest.get(key):
                            if manifest[key] != str(Path("pages") / directory.name / name):
                                raise ValueError("invalid supplemental path")
                            if sha256_file(directory / name) != manifest["checksums"][name]:
                                raise ValueError("supplemental checksum mismatch")
                    if parent == "staging":
                        os.rename(directory, self.root / "pages" / directory.name)
                        sync_dir(self.root / "pages")
                        sync_dir(self.root / "staging")
                    with self.connection() as db:
                        self._register(db, manifest)
                    recovered.append(directory.name)
                except (ValueError, KeyError, OSError):
                    incomplete.append(directory.name)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "UPDATE jobs SET status=CASE WHEN attempts<3 THEN 'queued' ELSE 'failed' END, "
                "error='Interrupted before completion',claim_token=NULL,"
                "finished=CASE WHEN attempts<3 THEN NULL ELSE ? END WHERE status='running'",
                (time.time(),),
            )
            db.execute(
                """UPDATE inference_runs SET
                   status=(SELECT status FROM jobs WHERE jobs.run_id=inference_runs.id),
                   error=(SELECT error FROM jobs WHERE jobs.run_id=inference_runs.id),
                   finished=(SELECT finished FROM jobs WHERE jobs.run_id=inference_runs.id)
                   WHERE id IN (SELECT run_id FROM jobs) AND status='running'"""
            )
        event("recovery", recovered=recovered, incomplete=incomplete)
        return {"recovered": recovered, "incomplete": incomplete}

    def get(self, page_id):
        with self.connection() as db:
            row = db.execute(
                """SELECT p.*,j.status AS inference_status,j.error AS inference_error,
                j.run_id AS inference_job_id
                FROM pages p JOIN jobs j ON j.page_id=p.id WHERE p.id=?""",
                (page_id,),
            ).fetchone()
        if row is None:
            raise KeyError(page_id)
        result = dict(row)
        for key in ("tags", "proposed_tags", "corners", "metrics", "inference_metrics"):
            if result[key] is not None:
                result[key] = json.loads(result[key])
        result["effective_title"] = (
            result["title"] if result["title"] is not None else result["proposed_title"]
        )
        result["effective_tags"] = (
            result["tags"] if result["tags"] is not None else result["proposed_tags"]
        )
        return result

    def search(self, query="", course=None, after=None, before=None, limit=100):
        terms = fts_query(query)
        where, args = [], []
        join = ""
        order = "p.created DESC"
        if query.strip() and not terms:
            return []
        if terms:
            join = "JOIN search_index ON search_index.page_id=p.id"
            where.append("search_index MATCH ?")
            args.append(terms)
            order = "bm25(search_index,0,4,3,1,1), p.created DESC"
        for clause, value in (
            ("p.course=?", course),
            ("substr(p.created,1,10)>=?", after),
            ("substr(p.created,1,10)<=?", before),
        ):
            if value:
                where.append(clause)
                args.append(value)
        sql = f"SELECT p.id FROM pages p {join}"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += f" ORDER BY {order} LIMIT ?"
        with self.connection() as db:
            ids = [r["id"] for r in db.execute(sql, (*args, min(limit, 1000)))]
        return [self.get(page_id) for page_id in ids]

    def edit(self, page_id, title, tags, description, course):
        self.get(page_id)
        meta = Metadata(title=title, tags=tags).checked()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "UPDATE pages SET title=?,tags=?,description=?,course=?,reviewed=1 WHERE id=?",
                (meta.title, json.dumps(meta.tags), description, course, page_id),
            )
            self._index(db, page_id)
        return self.get(page_id)

    def recrop(self, page_id, corners):
        page = self.get(page_id)
        image = cv2.imread(str(self.root / page["original"]))
        corrected = rotate_pixels(warp(image, corners), page["rotation"])
        return self._save_revision(page, corrected, corners, page["rotation"])

    def rotate(self, page_id, degrees):
        page = self.get(page_id)
        if degrees not in (0, 90, 180, 270):
            raise ValueError("Choose a quarter turn")
        if page["rotation"] == degrees:
            return page
        image = cv2.imread(str(self.root / page["corrected"]))
        if image is None:
            raise ValueError("Cannot read the saved scan")
        corrected = rotate_pixels(image, (degrees - page["rotation"]) % 360)
        return self._save_revision(page, corrected, page["corners"], degrees)

    def _save_revision(self, page, corrected, corners, degrees):
        page_id = page["id"]
        relative = Path("pages") / page_id / f"crop-{uuid.uuid4()}.png"
        durable_write(self.root / relative, encode(corrected))
        thumb = relative.with_suffix(".jpg")
        durable_write(self.root / thumb, thumbnail_bytes(corrected))
        sync_dir((self.root / relative).parent)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "UPDATE pages SET corrected=?,corners=?,thumbnail=?,rotation=?,generation=generation+1,"
                "proposed_title='',proposed_tags='[]',inference_metrics='{}' WHERE id=?",
                (str(relative), json.dumps(corners), str(thumb), degrees, page_id),
            )
            generation = db.execute(
                "SELECT generation FROM pages WHERE id=?", (page_id,)
            ).fetchone()[0]
            self._new_run(db, page_id, generation)
            self._index(db, page_id)
        return self.get(page_id)

    def claim(self, model=None):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM jobs WHERE status='queued' ORDER BY queued LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            now = time.time()
            run = db.execute(
                "SELECT requested_model_id FROM inference_runs WHERE id=?", (row["run_id"],)
            ).fetchone()
            if model and run["requested_model_id"] not in {None, model["id"]}:
                error = "Configured model changed before execution; submit a new request"
                db.execute(
                    "UPDATE jobs SET status='failed',finished=?,error=? WHERE page_id=?",
                    (now, error, row["page_id"]),
                )
                db.execute(
                    "UPDATE inference_runs SET status='failed',finished=?,error=? WHERE id=?",
                    (now, error, row["run_id"]),
                )
                return None
            claim_token = str(uuid.uuid4())
            db.execute(
                "UPDATE jobs SET status='running',started=?,attempts=attempts+1,"
                "finished=NULL,error=NULL,claim_token=? WHERE page_id=?",
                (now, claim_token, row["page_id"]),
            )
            db.execute(
                "UPDATE inference_runs SET status='running',started=?,attempts=attempts+1,"
                "finished=NULL,error=NULL,model=? WHERE id=?",
                (now, json.dumps(model) if model else None, row["run_id"]),
            )
            job = dict(row)
            job["claim_token"] = claim_token
            job["queue_ms"] = (now - row["queued"]) * 1000
            page = db.execute("SELECT * FROM pages WHERE id=?", (row["page_id"],)).fetchone()
            job["corrected"] = page["corrected"]
            job["course"] = page["course"]
            job["page_metrics"] = json.loads(page["metrics"])
            job["initial_run"] = (
                row["generation"] == 0
                and not db.execute(
                    "SELECT 1 FROM inference_runs WHERE page_id=? AND id<>? LIMIT 1",
                    (row["page_id"], row["run_id"]),
                ).fetchone()
            )
            return job

    def finish(self, job, metadata=None, metrics=None, error=None):
        finish_start = time.monotonic()
        if metadata is not None:
            metadata.checked()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM jobs WHERE page_id=?", (job["page_id"],)).fetchone()
            if (
                row["generation"] != job["generation"]
                or row["run_id"] != job["run_id"]
                or row["claim_token"] != job["claim_token"]
                or row["status"] != "running"
            ):
                return False
            finished = time.time()
            status = "failed" if error else "completed"
            db.execute(
                "UPDATE jobs SET status=?,finished=?,error=? WHERE page_id=?",
                (status, finished, error, job["page_id"]),
            )
            if metadata is not None:
                db.execute(
                    "UPDATE pages SET proposed_title=?,proposed_tags=? WHERE id=?",
                    (
                        metadata.title,
                        json.dumps(metadata.tags),
                        job["page_id"],
                    ),
                )
                self._index(db, job["page_id"])
            if metrics is None:
                metrics = {}
            finish_ms = (time.monotonic() - finish_start) * 1000
            for name in ("inference_to_index_ms", "capture_to_searchable_ms"):
                if name in metrics:
                    metrics[name] += finish_ms
            if metadata is not None:
                db.execute(
                    "UPDATE pages SET inference_metrics=? WHERE id=?",
                    (json.dumps(metrics), job["page_id"]),
                )
            db.execute(
                "UPDATE inference_runs SET status=?,finished=?,error=?,metadata=?,metrics=?,"
                "model=COALESCE(?,model) WHERE id=?",
                (
                    status,
                    finished,
                    error,
                    json.dumps(metadata.model_dump()) if metadata is not None else None,
                    json.dumps(metrics),
                    json.dumps(metrics["model"]) if metrics.get("model") else None,
                    job["run_id"],
                ),
            )
        return True

    def retry(self, page_id):
        self.get(page_id)
        if not self.inference_enabled:
            raise ValueError("Inference is disabled in configuration")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM jobs WHERE page_id=?", (page_id,)).fetchone()
            if row["status"] == "running":
                raise ValueError("Inference is already running")
            if row["status"] != "queued":
                self._new_run(db, page_id, row["generation"])
        return self.get(page_id)

    def get_job(self, run_id):
        with self.connection() as db:
            row = db.execute("SELECT * FROM inference_runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        result = dict(row)
        for name in ("model", "metadata", "metrics"):
            if result[name] is not None:
                result[name] = json.loads(result[name])
        return result

    def requested_job(self, request_id, page_id, model_id):
        with self.connection() as db:
            row = db.execute(
                "SELECT * FROM inference_requests WHERE id=?", (request_id,)
            ).fetchone()
        if row is None:
            return None
        if row["page_id"] != page_id or row["model_id"] != model_id:
            raise RequestConflict("request_id was already used for another page or model")
        return self.get_job(row["run_id"])

    def submit_inference(self, page_id, request_id, model_id):
        if not self.inference_enabled:
            raise ValueError("Inference is disabled in configuration")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT * FROM inference_requests WHERE id=?", (request_id,)
            ).fetchone()
            if previous:
                if previous["page_id"] != page_id or previous["model_id"] != model_id:
                    raise RequestConflict("request_id was already used for another page or model")
                run_id = previous["run_id"]
            else:
                row = db.execute("SELECT * FROM jobs WHERE page_id=?", (page_id,)).fetchone()
                if row is None:
                    raise KeyError(page_id)
                if row["status"] in {"queued", "running"}:
                    run_id = row["run_id"]
                    existing = db.execute(
                        "SELECT requested_model_id,model FROM inference_runs WHERE id=?", (run_id,)
                    ).fetchone()
                    actual = json.loads(existing["model"]) if existing["model"] else None
                    selected = existing["requested_model_id"] or (actual["id"] if actual else None)
                    if selected and selected != model_id:
                        raise RequestConflict("The active job is bound to another model")
                    db.execute(
                        "UPDATE inference_runs SET requested_model_id=? WHERE id=?",
                        (model_id, run_id),
                    )
                else:
                    run_id = self._new_run(db, page_id, row["generation"], model_id)
                db.execute(
                    "INSERT INTO inference_requests VALUES(?,?,?,?)",
                    (request_id, page_id, model_id, run_id),
                )
        event("inference_submitted", page_id=page_id, job_id=run_id, request_id=request_id)
        return self.get_job(run_id)
