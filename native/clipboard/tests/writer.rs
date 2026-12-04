use capy_clipboard::{storage_digest, writer::{record_in_transaction, remove_in_transaction, Bindings, Error, Removal}, Kind};
use capy_db::{Connection, Step, Value};

fn fixture() -> Connection {
    let c = Connection::memory().unwrap();
    c.execute_batch("PRAGMA secure_delete=ON;
        CREATE TABLE clips(id INTEGER PRIMARY KEY,ts REAL,app TEXT,title TEXT,text TEXT,emb BLOB,
            kind TEXT,digest BLOB NOT NULL UNIQUE,lookup TEXT,pinned INTEGER DEFAULT 0,
            legacy INTEGER DEFAULT 0,cost INTEGER DEFAULT 5);
        CREATE TABLE clip_aliases(id INTEGER PRIMARY KEY,clip_id INTEGER);
        CREATE TABLE clip_payloads(id INTEGER PRIMARY KEY,protected BLOB NOT NULL);
        CREATE TRIGGER cleanup AFTER DELETE ON clips BEGIN
            DELETE FROM clip_aliases WHERE clip_id=old.id;
            DELETE FROM clip_payloads WHERE id=old.id;
        END;").unwrap();
    c
}

fn bindings(kind: Kind, digest: &[u8; 32]) -> Bindings<'_> {
    Bindings { ts: 7., app: Some("Paper"), title: Some("Test title"), text: "Fixture", kind,
        digest, lookup: "paper\nfixture", max_rows: 1000, max_bytes: 4096 }
}

fn scalar(c: &Connection, sql: &str) -> Value {
    let mut q = c.prepare(sql).unwrap();
    assert_eq!(q.step().unwrap(), Step::Row);
    q.column(0).unwrap()
}

#[test]
fn image_dedup_title_alias_and_transaction_rollback() {
    let mut c = fixture();
    let digest = storage_digest(Kind::Image, "Fixture", b"sample").unwrap();
    let b = bindings(Kind::Image, &digest);
    {
        let tx = c.begin_immediate().unwrap();
        assert!(matches!(record_in_transaction(&tx, &b, || Err(Error::Protection)), Err(Error::Protection)));
    }
    assert_eq!(scalar(&c, "SELECT count(*) FROM clips"), Value::Integer(0));
    let tx = c.begin_immediate().unwrap();
    let first = record_in_transaction(&tx, &b, || Ok(b"fixture-envelope".to_vec())).unwrap();
    let again = record_in_transaction(&tx, &b, || panic!("duplicate re-encrypted")).unwrap();
    assert_eq!(first.id, again.id);
    assert!(!again.checkpoint);
    tx.commit().unwrap();
    assert_eq!(scalar(&c, "SELECT title FROM clips"), Value::Null);
    assert_eq!(scalar(&c, "SELECT protected FROM clip_payloads"), Value::Blob(b"fixture-envelope".to_vec()));
    c.execute_batch("INSERT INTO clip_aliases SELECT 99,id FROM clips").unwrap();
    let tx = c.begin_immediate().unwrap();
    assert_eq!(remove_in_transaction(&tx, Removal::One(99)).unwrap(), 1);
    assert_eq!(remove_in_transaction(&tx, Removal::One(99)).unwrap(), 0);
    tx.commit().unwrap();
    for table in ["clips", "clip_payloads", "clip_aliases"] {
        assert_eq!(scalar(&c, &format!("SELECT count(*) FROM {table}")), Value::Integer(0));
    }
}

#[test]
fn pins_legacy_envelope_cost_and_expiry() {
    let mut c = fixture();
    let tx = c.begin_immediate().unwrap();
    for (i, kind) in [Kind::Text,Kind::Text,Kind::Image,Kind::Text].into_iter().enumerate() {
        let id = [i as u8;32];
        let mut b = bindings(kind,&id);
        b.ts = i as f64;
        b.max_bytes = 12;
        let r = record_in_transaction(&tx, &b, || Ok(vec![1;7])).unwrap();
        match i {
            0 => tx.execute_batch("UPDATE clips SET pinned=1 WHERE id=1").unwrap(),
            1 => tx.execute_batch("UPDATE clips SET legacy=1 WHERE id=2").unwrap(),
            3 => assert!(r.checkpoint),
            _ => assert!(!r.checkpoint),
        }
    }
    assert_eq!(scalar(&tx, "SELECT count(*) FROM clip_payloads"), Value::Integer(0));
    assert_eq!(remove_in_transaction(&tx,Removal::Expire(2.)).unwrap(),1);
    assert_eq!(remove_in_transaction(&tx,Removal::Clear{keep_pinned:true}).unwrap(),1);
    assert_eq!(remove_in_transaction(&tx,Removal::Clear{keep_pinned:false}).unwrap(),1);
    tx.commit().unwrap();
}

#[test]
fn insecure_owner_rejected_before_any_mutation() {
    let mut c = fixture();
    c.execute_batch("PRAGMA secure_delete=OFF").unwrap();
    let tx = c.begin_immediate().unwrap();
    let digest = [0;32];
    assert!(matches!(record_in_transaction(&tx,&bindings(Kind::Image,&digest),|| panic!("unexpected protect")),
                     Err(Error::SecureDeletionRequired)));
    assert!(matches!(remove_in_transaction(&tx,Removal::Clear{keep_pinned:false}),Err(Error::SecureDeletionRequired)));
}
