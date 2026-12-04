use capy_clipboard::manager::{apply, parse, Command, Error};
use capy_db::{Connection, Step, Value};
use std::cell::Cell;

#[test]
fn strict_authorized_command_shape() {
    for body in [b"{}".as_slice(),br#"{"confirm":"delete"}"#,br#"{"confirm":"DELETE","keep_pinned":1}"#,
                 br#"{"confirm":"NO","confirm":"DELETE"}"#,br#"{"confirm":"DELETE","extra":null}"#,b"[]"] {
        assert_eq!(parse("/api/clips/clear",body),Err(Error::Invalid));
    }
    assert_eq!(parse("/api/clips/clear",br#"{"confirm":"DELETE"}"#),Ok(Command::Clear{keep_pinned:false}));
    assert_eq!(parse("/api/clips/clear",br#"{"keep_pinned":true,"confirm":"DELETE"}"#),Ok(Command::Clear{keep_pinned:true}));
    for body in [b"".as_slice(),b"[]",br#"{"id":3}"#] {
        assert_eq!(parse("/api/clips/3/delete",body),Err(Error::Invalid));
    }
}

#[test]
fn replacement_grant_after_mutation_rolls_back_every_table() {
    let mut db=Connection::memory().unwrap();
    db.execute_batch("PRAGMA trusted_schema=OFF;
        CREATE TABLE clips(id INTEGER PRIMARY KEY,pinned INTEGER,text TEXT,app TEXT,kind TEXT);
        CREATE TABLE clip_aliases(id INTEGER PRIMARY KEY,clip_id INTEGER);
        CREATE TABLE clip_payloads(id INTEGER PRIMARY KEY,protected BLOB);
        CREATE VIRTUAL TABLE clips_fts USING fts5(text,app,content='clips',content_rowid='id');
        CREATE TRIGGER clip_alias_delete AFTER DELETE ON clips BEGIN DELETE FROM clip_aliases WHERE clip_id=old.id; END;
        CREATE TRIGGER clip_payload_delete AFTER DELETE ON clips BEGIN DELETE FROM clip_payloads WHERE id=old.id; END;
        CREATE TRIGGER clips_ad AFTER DELETE ON clips WHEN old.kind='text' BEGIN
            INSERT INTO clips_fts(clips_fts,rowid,text,app) VALUES('delete',old.id,old.text,old.app); END;
        CREATE TRIGGER clips_ai AFTER INSERT ON clips WHEN new.kind='text' BEGIN
            INSERT INTO clips_fts(rowid,text,app) VALUES(new.id,new.text,new.app); END;
        CREATE TRIGGER clips_au AFTER UPDATE OF app,text ON clips WHEN old.kind='text'
            AND (new.app IS NOT old.app OR new.text IS NOT old.text) BEGIN
            INSERT INTO clips_fts(clips_fts,rowid,text,app) VALUES('delete',old.id,old.text,old.app);
            INSERT INTO clips_fts(rowid,text,app) VALUES(new.id,new.text,new.app); END;
        INSERT INTO clips VALUES(2,0,'opal','Ink','text');
        INSERT INTO clip_aliases VALUES(40,2);
        INSERT INTO clip_payloads VALUES(2,x'1234');").unwrap();
    let count=Cell::new(0);
    let result=apply(&mut db,Command::Delete(40),||{
        count.set(count.get()+1);
        let captured = if count.get()<3 { [1;16] } else { [2;16] };
        captured == [1;16]
    });
    assert_eq!(result,Err(Error::Locked));
    assert_eq!(count.get(),3);
    for sql in ["SELECT count(*) FROM clips","SELECT count(*) FROM clip_aliases",
                "SELECT count(*) FROM clip_payloads","SELECT count(*) FROM clips_fts WHERE clips_fts MATCH 'opal'"] {
        let mut q=db.prepare(sql).unwrap();
        assert_eq!(q.step().unwrap(),Step::Row);
        assert_eq!(q.column(0).unwrap(),Value::Integer(1));
    }
}
