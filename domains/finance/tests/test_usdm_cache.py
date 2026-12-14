import sqlite3
from contextlib import closing

import pytest

from ordivon_capital.markets import usdm_prints as prints
from ordivon_capital.markets import usdm_tape as tape


@pytest.mark.parametrize(
    "name,writer", [("tape.sqlite", tape.writer), ("prints.sqlite", prints._open)]
)
def test_cache_filename_cannot_redirect_writes(tmp_path, name, writer):
    other = tmp_path / "other.sqlite"
    (tmp_path / name).symlink_to(other)
    with pytest.raises(ValueError, match="CACHE_PATH"):
        with closing(writer(tmp_path)):
            pass
    assert not other.exists()


@pytest.mark.parametrize("access", ["TAPE_READ", "TAPE_UPDATE", "PRINTS_READ"])
def test_noncreating_access_never_bootstraps_a_missing_db(tmp_path, access):
    from ordivon_capital.markets.usdm_cache import Cache

    with pytest.raises(sqlite3.OperationalError):
        with closing(Cache[access].connect(tmp_path)):
            pass
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "create,reader,writer,name,timeout",
    [
        ("TAPE_CREATE", "TAPE_READ", "TAPE_UPDATE", "tape.sqlite", (5, 3, 4)),
        ("PRINTS_CREATE", "PRINTS_READ", "PRINTS_WORKER", "prints.sqlite", (2, 2, 3)),
    ],
)
def test_cache_uri_modes_and_lock_timeouts(tmp_path, create, reader, writer, name, timeout):
    from ordivon_capital.markets.usdm_cache import Cache

    root = tmp_path / "市场 %2f ?mode=ro#fragment"
    root.mkdir()
    with closing(Cache[create].connect(root)) as db, db:
        assert db.execute("PRAGMA busy_timeout").fetchone() == (timeout[0] * 1000,)
        db.execute("CREATE TABLE sample (n INTEGER)")
    assert list(root.iterdir()) == [root / name]
    with closing(Cache[writer].connect(root)) as db, db:
        assert db.execute("PRAGMA busy_timeout").fetchone() == (timeout[2] * 1000,)
        db.execute("INSERT INTO sample VALUES (7)")
    with closing(Cache[reader].connect(root)) as db:
        assert db.execute("PRAGMA busy_timeout").fetchone() == (timeout[1] * 1000,)
        assert db.execute("SELECT * FROM sample").fetchall() == [(7,)]
        with pytest.raises(sqlite3.OperationalError):
            db.execute("DELETE FROM sample")
