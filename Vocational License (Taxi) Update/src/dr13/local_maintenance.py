"""One-off repair of experimental recheck numbering after local restoration."""
import sqlite3


def normalize_recheck_ids(database):
    """Renumber rechecks in existing order, preserving every result and claim link.

    recheck_id is a local primary key, not referenced by another application
    table. The caller backs up the database and retains the returned ID map.
    """
    with sqlite3.connect(database,timeout=30) as db:
        db.execute('BEGIN IMMEDIATE')
        ids=[row[0] for row in db.execute('SELECT recheck_id FROM rechecks ORDER BY recheck_id')]
        mapping={old:new for new,old in enumerate(ids,1)}
        if all(old==new for old,new in mapping.items()):
            return mapping
        if any(old<=0 for old in ids):
            raise ValueError('Unexpected nonpositive recheck ID; no changes made')
        for old,new in mapping.items():
            db.execute('UPDATE rechecks SET recheck_id=? WHERE recheck_id=?',(-new,old))
        db.execute('UPDATE rechecks SET recheck_id=-recheck_id')
        db.execute("UPDATE sqlite_sequence SET seq=? WHERE name='rechecks'",(len(ids),))
        return mapping
