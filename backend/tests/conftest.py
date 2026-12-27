import pytest

from app import config, db, worker
from tests import make_pdfs as mk


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A fresh database with one user, and a helper that ingests a PDF as the worker would."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    if getattr(db._local, "conn", None):
        db._local.conn.close()
    db._local.conn = None
    db.init()
    with db.write() as c:
        c.execute("INSERT INTO users VALUES(1,'a@example.com','x',0)")

    def ingest(make, doc_id="d1"):
        path = worker.file_path(1, doc_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        make(path)
        with db.write() as c:
            c.execute("INSERT INTO documents(id,user_id,name,size,sha,status,created) VALUES(?,1,'x.pdf',1,?, 'queued',0)", (doc_id, doc_id))
        worker.process(doc_id, 1, None)
        return doc_id

    yield ingest
    db._local.conn.close()
    db._local.conn = None
