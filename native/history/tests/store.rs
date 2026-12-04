#![cfg(windows)]
use capy_db::Connection;
use capy_history::store::{AccessError, HistoryStore};
use std::{fs, path::PathBuf, time::{SystemTime, UNIX_EPOCH}};

struct Profile(PathBuf);
impl Drop for Profile {
    fn drop(&mut self) { fs::remove_dir_all(&self.0).unwrap(); }
}

fn fixture() -> Profile {
    let nonce = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
    let path = std::env::temp_dir().join(format!("capy-history-space-{}-{nonce}", std::process::id()));
    fs::create_dir(&path).unwrap();
    Profile(path)
}

#[test]
fn native_search_fuses_only_the_host_supplied_embedding_space() {
    let profile = fixture();
    let store = HistoryStore::new(profile.0.clone());
    assert_eq!(store.search("fixture", None, None, &||false), Err(AccessError::Locked));
    let db = Connection::open(&profile.0.join("myrecall.db"), false).unwrap();
    db.execute_batch("CREATE TABLE frames(id INTEGER PRIMARY KEY,ts REAL,app,title,text,emb);
        CREATE VIRTUAL TABLE frames_fts USING fts5(text,title,app,content='frames',content_rowid='id');
        INSERT INTO frames VALUES
        (1,2,'app','First','blue canoe',x'0000803f0000000000000000'),
        (2,3,'app','Second','another page',x'0000803f0000000000000000'),
        (3,4,'app','Third','blue canoe',zeroblob(3072));
        INSERT INTO frames_fts(frames_fts) VALUES('rebuild');").unwrap();
    drop(db);
    let hits = store.search("canoe", None, Some(&[1.,0.,0.]), &||true).unwrap();
    assert_eq!(hits[0]["id"], 1);
    assert_eq!(hits[0]["match"], "both");
    assert!(hits.as_array().unwrap().iter().any(|r|r["id"]==2 && r["match"]=="meaning"));
    assert!(hits.as_array().unwrap().iter().any(|r|r["id"]==3 && r["match"]=="keyword"));
    let filtered = store.search("canoe", Some(3.5), Some(&[1.,0.,0.]), &||true).unwrap();
    assert_eq!(filtered.as_array().unwrap().len(),1);
    assert_eq!(filtered[0]["id"],3);
}


#[test]
fn stats_preserve_empty_bounds_fractional_timestamps_and_pending_count() {
    use serde_json::json;

    let profile = fixture();
    let store = HistoryStore::new(profile.0.clone());
    let path = profile.0.join("myrecall.db");
    assert_eq!(store.stats(&|| false), Err(AccessError::Locked));
    assert!(!path.exists());

    let db = Connection::open(&path, false).unwrap();
    db.execute_batch("PRAGMA journal_mode=WAL; CREATE TABLE frames(ts REAL, emb BLOB)").unwrap();
    assert_eq!(store.stats(&|| true).unwrap(), json!({
        "frames": 0, "oldest": null, "newest": null, "pending_embeddings": 0
    }));
    db.execute_batch("INSERT INTO frames VALUES(12.125,NULL),(11.375,x'0102'),(12.125,NULL)").unwrap();
    assert_eq!(store.stats(&|| true).unwrap(), json!({
        "frames": 3, "oldest": 11.375, "newest": 12.125, "pending_embeddings": 2
    }));
    let remaining = std::cell::Cell::new(2_u32);
    let expires = || {
        let checks = remaining.get();
        remaining.set(checks.saturating_sub(1));
        checks != 0
    };
    assert_eq!(store.stats(&expires), Err(AccessError::Locked));
}
