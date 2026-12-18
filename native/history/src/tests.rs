use super::*;
use serde_json::json;

fn database() -> Connection {
    let db = Connection::memory().unwrap();
    db.execute_batch("
        CREATE TABLE frames(id INTEGER PRIMARY KEY, ts REAL, text, title, app, path, width, height, emb);
        CREATE INDEX frames_ts ON frames(ts);
        CREATE VIRTUAL TABLE frames_fts USING fts5(text,title,app, content='frames',content_rowid='id',
            tokenize='unicode61 remove_diacritics 2');
        INSERT INTO frames VALUES
            (8,4.125,'déjà blue canoe','one','Sketch','sample/a',7,6,zeroblob(3072)),
            (9,4.125,'canoe only','two','Fixture','sample/b',7,6,x'01'),
            (10,8.25,NULL,'blue','Fixture','old/c',NULL,NULL,NULL);
        INSERT INTO frames_fts(frames_fts) VALUES('rebuild');").unwrap();
    db
}

fn query(db: &Connection, op: Operation, args: Value) -> Vec<Value> {
    let mut rows = Vec::new();
    read(db, Request { op, args: args.as_array().unwrap().clone() }, |raw, _| {
        rows.extend(serde_json::from_slice::<Vec<Value>>(raw).unwrap());
        true
    }).unwrap();
    rows
}

#[test]
fn chronological_cursor_and_selected_row_preserve_capture_precision() {
    let db = database();
    assert_eq!(query(&db, Operation::Timeline, json!([8.25,null,1])), [json!([9,4.125,"Fixture","two"])]);
    assert_eq!(query(&db, Operation::Timeline, json!([4.125,9,1])), [json!([8,4.125,"Sketch","one"])]);
    assert_eq!(query(&db, Operation::Identity, json!([8])), [json!([4.125,"sample/a"])]);
    assert_eq!(query(&db, Operation::Selected, json!([8,4])), [json!([4.125,"sample/a","déjà"])]);
    assert!(query(&db, Operation::Selected, json!([100,null])).is_empty());
    assert_eq!(query(&db, Operation::Detail, json!([10]))[0],
               json!([10,8.25,"Fixture","blue",null,null,null,9,null]));
}

#[test]
fn unicode_fts_highlights_and_old_incompatible_vectors() {
    let db = database();
    let hits = query(&db, Operation::Matches, json!(["\"deja\" AND \"canoe\"",null]));
    assert_eq!(hits, [json!([8,"[[déjà]] blue [[canoe]]"])]);
    assert!(query(&db, Operation::Matches, json!(["\"canoe\"",5])).is_empty());
    assert_eq!(query(&db, Operation::Timestamps, json!(["[8,10]"])), [json!([8,4.125]),json!([10,8.25])]);
    assert_eq!(query(&db, Operation::Stats, json!([])), [json!([3,4.125,8.25,1])]);
    read(&db, Request { op: Operation::Vectors,args: vec![json!(3072)] }, |raw, blob| {
        assert_eq!(raw, b"[[8]]");
        assert_eq!(blob, &[0;3072]);
        true
    }).unwrap();
}

#[test]
fn bounded_batches_and_callback_cancellation() {
    let db = database();
    db.execute_batch("WITH RECURSIVE s(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM s WHERE i<400)
        INSERT INTO frames(id,ts) SELECT 100+i,0 FROM s").unwrap();
    let mut count = 0;
    let result = read(&db, Request { op: Operation::Rewind,args: vec![] }, |rows, _| {
        count += serde_json::from_slice::<Vec<Value>>(rows).unwrap().len();
        false
    });
    assert!(matches!(result, Err(Error::Cancelled)));
    assert_eq!(count, 128);
    assert!(serde_json::from_str::<Request>(r#"{"op":"execute","args":["DELETE FROM frames"]}"#).is_err());
}


#[test]
fn filters_by_app_website_and_date_range() {
    let db = database();
    db.execute_batch("ALTER TABLE frames ADD COLUMN site TEXT;
        UPDATE frames SET site='docs.github.com' WHERE id=8; UPDATE frames SET site='github.community' WHERE id=9;").unwrap();
    let canoe = |args: Value| query(&db, Operation::MatchesFiltered, args);
    assert_eq!(canoe(json!(["\"canoe\"",null,null,null,"github.com"])), [json!([8,"déjà blue [[canoe]]"])]);
    assert_eq!(canoe(json!(["\"canoe\"",null,null,"fixture",null])), [json!([9,"[[canoe]] only"])]);
    assert!(canoe(json!(["\"canoe\"",null,4.125,null,null])).is_empty());
    assert_eq!(canoe(json!(["\"canoe\"",4.0,4.2,null,null])).len(), 2);
    assert_eq!(query(&db, Operation::Filtered, json!([100.0,null,"FIXTURE",null,10])),
               [json!([10,8.25,"Fixture","blue"]), json!([9,4.125,"Fixture","two"])]);
    assert_eq!(query(&db, Operation::Filtered, json!([8.25,4.0,null,null,10])).len(), 2);
    assert_eq!(query(&db, Operation::Filtered, json!([100.0,null,null,"github.com",10])), [json!([8,4.125,"Sketch","one"])]);
    assert_eq!(query(&db, Operation::FilterMeta, json!(["[9]"])), [json!([9,4.125,"Fixture","github.community"])]);
}
