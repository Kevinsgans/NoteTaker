import multiprocessing as mp
import os

import pytest

from notetaker.models import Metadata
from notetaker.storage import SQLiteRepository


def test_duplicate_event_and_similar_page_not_discarded(tmp_path, page_image):
    repo = SQLiteRepository(tmp_path)
    page = repo.save(page_image, page_image, "Math", {}, event_id="same")
    assert repo.save(page_image, page_image, "Math", {}, event_id="same")["id"] == page["id"]
    second = repo.save(page_image, page_image, "Math", {})
    assert second["id"] != page["id"]
    assert second["duplicate_of"] == page["id"]
    assert len(repo.search()) == 2


def test_late_model_does_not_overwrite_user_edits(tmp_path, page_image):
    repo = SQLiteRepository(tmp_path)
    page = repo.save(page_image, page_image, "Math", {})
    job = repo.claim()
    repo.edit(page["id"], "", [], "My eigenvector notes", "Math")
    assert repo.finish(job, Metadata(title="Incorrect title", tags=["wrong"]))
    result = repo.get(page["id"])
    assert result["effective_title"] == ""
    assert result["effective_tags"] == []
    assert result["proposed_title"] == "Incorrect title"
    assert repo.search("eigenvector")[0]["id"] == page["id"]
    assert repo.search("wrong") == []


def test_failure_retains_page_and_retry(tmp_path, page_image):
    repo = SQLiteRepository(tmp_path)
    page = repo.save(page_image, page_image, "Math", {})
    repo.finish(repo.claim(), error="timeout")
    assert len(repo.search()) == 1
    assert repo.get(page["id"])["inference_status"] == "failed"
    repo.retry(page["id"])
    assert repo.claim()["page_id"] == page["id"]


def test_recrop_invalidates_running_job_and_preserves_original(tmp_path, page_image):
    repo = SQLiteRepository(tmp_path)
    page = repo.save(page_image, page_image, "Math", {})
    before = (tmp_path / page["original"]).read_bytes()
    old_job = repo.claim()
    updated = repo.recrop(page["id"], [[120, 40], [690, 40], [690, 560], [120, 560]])
    assert not repo.finish(old_job, Metadata(title="stale"))
    assert repo.get(page["id"])["proposed_title"] == ""
    assert updated["corrected"] != page["corrected"]
    assert (tmp_path / page["original"]).read_bytes() == before
    assert repo.claim()["generation"] == 1


def crash_save(root, image, stage):
    repo = SQLiteRepository(root)

    def fault(current):
        if current == stage:
            os._exit(77)

    repo.save(image, image, "Math", {}, fault=fault)


@pytest.mark.parametrize(
    "stage,expected",
    [
        ("original.png", 0),
        ("corrected.png", 0),
        ("manifest", 1),
        ("rename", 1),
        ("transaction", 1),
        ("commit", 1),
    ],
)
def test_killed_save_recovery(tmp_path, page_image, stage, expected):
    process = mp.get_context("spawn").Process(target=crash_save, args=(tmp_path, page_image, stage))
    process.start()
    process.join(10)
    assert process.exitcode == 77
    repo = SQLiteRepository(tmp_path)
    repo.recover()
    assert len(repo.search()) == expected
    repo.recover()
    assert len(repo.search()) == expected


def test_corrupt_orphan_rejected(tmp_path, page_image):
    repo = SQLiteRepository(tmp_path)

    def fail(stage):
        if stage == "rename":
            raise RuntimeError("interrupted")

    with pytest.raises(RuntimeError):
        repo.save(page_image, page_image, "Math", {}, fault=fail)
    path = next((tmp_path / "pages").glob("*/original.png"))
    path.write_bytes(b"corrupt")
    assert repo.recover()["incomplete"]
    assert repo.search() == []


def test_disk_full_does_not_acknowledge(tmp_path, page_image, monkeypatch):
    repo = SQLiteRepository(tmp_path)

    def full(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("notetaker.storage.durable_write", full)
    with pytest.raises(OSError):
        repo.save(page_image, page_image, "Math", {})
    assert repo.search() == []


def test_search_literals_filters_and_restart(tmp_path, page_image):
    repo = SQLiteRepository(tmp_path)
    page = repo.save(page_image, page_image, "Math", {})
    job = repo.claim()
    repo.finish(job, Metadata(title="Eigenvectors", tags=["linear algebra"]))
    assert repo.search("eigenvectors", course="Physics") == []
    assert repo.search('" OR * (') == []
    assert len(repo.search("eigenvectors", course="Math", after="2020-01-01")) == 1
    assert repo.search("eigenvectors", before="2000-01-01") == []
    repo.retry(page["id"])
    repo.claim()
    repo.recover()
    assert repo.get(page["id"])["inference_status"] == "queued"


def test_job_request_replay_and_conflict_survive_new_run(tmp_path, page_image):
    from notetaker.storage import RequestConflict

    repo = SQLiteRepository(tmp_path)
    page = repo.save(page_image, page_image, "Math", {})
    first = repo.submit_inference(page["id"], "request-one", "fake/model@v1")
    claimed = repo.claim()
    assert repo.finish(claimed, Metadata(title="First result"))
    second = repo.submit_inference(page["id"], "request-two", "fake/model@v1")
    assert second["id"] != first["id"]
    assert repo.submit_inference(page["id"], "request-one", "fake/model@v1")["id"] == first["id"]
    reopened = SQLiteRepository(tmp_path)
    assert reopened.get_job(first["id"])["metadata"]["title"] == "First result"
    with pytest.raises(RequestConflict):
        reopened.submit_inference(page["id"], "request-one", "other/model@v1")


def test_concurrent_requests_share_one_durable_run(tmp_path, page_image):
    from concurrent.futures import ThreadPoolExecutor

    repo = SQLiteRepository(tmp_path)
    page = repo.save(page_image, page_image, "Math", {})
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [
            pool.submit(repo.submit_inference, page["id"], "same-request", "fake/model@v1")
            for _ in range(6)
        ]
    assert len({future.result()["id"] for future in futures}) == 1
    with repo.connection() as db:
        assert db.execute("SELECT count(*) FROM inference_requests").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM inference_runs").fetchone()[0] == 1


def test_completed_run_and_prior_attempt_cannot_finish_again(tmp_path, page_image):
    repo = SQLiteRepository(tmp_path)
    page = repo.save(page_image, page_image, "Math", {})
    original = repo.claim()
    assert repo.finish(original, Metadata(title="First result"))
    repo.retry(page["id"])
    current = repo.claim()
    assert not repo.finish(original, Metadata(title="Late result"))
    repo.recover()
    replacement_attempt = repo.claim()
    assert replacement_attempt["run_id"] == current["run_id"]
    assert replacement_attempt["claim_token"] != current["claim_token"]
    assert not repo.finish(current, Metadata(title="Old attempt"))
    assert repo.finish(replacement_attempt, Metadata(title="Latest result"))
    assert repo.get_job(current["run_id"])["attempts"] == 2
    assert repo.get(page["id"])["proposed_title"] == "Latest result"


def test_recrop_supersedes_run_and_preserves_claimed_input(tmp_path, page_image):
    repo = SQLiteRepository(tmp_path)
    page = repo.save(page_image, page_image, "Math", {})
    claimed = repo.claim()
    new_page = repo.recrop(page["id"], [[120, 40], [690, 40], [690, 560], [120, 560]])
    assert repo.get_job(claimed["run_id"])["status"] == "superseded"
    assert new_page["inference_job_id"] != claimed["run_id"]
    assert claimed["corrected"] == page["corrected"]
    assert claimed["corrected"] != new_page["corrected"]
    assert not repo.finish(claimed, Metadata(title="Old crop"))


def test_requested_model_is_enforced_at_claim(tmp_path, page_image):
    repo = SQLiteRepository(tmp_path)
    page = repo.save(page_image, page_image, "Math", {})
    requested = repo.submit_inference(page["id"], "request", "fake/model@v1")
    assert repo.claim({"id": "fake/model@v2"}) is None
    assert repo.get_job(requested["id"])["status"] == "failed"
    assert repo.get_job(requested["id"])["attempts"] == 0
    assert repo.get_job(requested["id"])["model"] is None


def test_existing_database_migrates_without_losing_notes(tmp_path, page_image):
    repo = SQLiteRepository(tmp_path)
    page = repo.save(page_image, page_image, "Math", {})
    repo.finish(repo.claim(), Metadata(title="Existing metadata", tags=["algebra"]))
    with repo.connection() as db:
        db.executescript("""
            DROP TABLE inference_requests;
            DROP TABLE inference_runs;
            CREATE TABLE legacy_jobs (
                page_id TEXT PRIMARY KEY REFERENCES pages(id), generation INTEGER NOT NULL,
                status TEXT NOT NULL, queued REAL NOT NULL, started REAL,
                finished REAL, attempts INTEGER NOT NULL DEFAULT 0, error TEXT
            );
            INSERT INTO legacy_jobs SELECT page_id,generation,status,queued,started,finished,
                attempts,error FROM jobs;
            DROP TABLE jobs;
            ALTER TABLE legacy_jobs RENAME TO jobs;
        """)
    migrated = SQLiteRepository(tmp_path)
    restored = migrated.get(page["id"])
    history = migrated.get_job(restored["inference_job_id"])
    assert history["status"] == "completed"
    assert history["metadata"]["title"] == "Existing metadata"
    assert history["model"] is None
    assert migrated.search("algebra")[0]["id"] == page["id"]
    assert SQLiteRepository(tmp_path).get(page["id"])["inference_job_id"] == history["id"]
