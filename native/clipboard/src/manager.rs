//! Explicit manager commands on an already-bound database. The owner supplies the original grant check.
use crate::writer::{remove_in_transaction, Op, Removal};
use capy_db::{Connection, Step, Transaction, Value};
use serde::Deserialize;
use serde_json::{json, Value as Json};

#[derive(Debug, PartialEq)]
pub enum Error { Invalid, Missing, Locked, Storage }
impl From<capy_db::Error> for Error {
    fn from(_: capy_db::Error) -> Self { Self::Storage }
}
impl From<crate::writer::Error> for Error {
    fn from(_: crate::writer::Error) -> Self { Self::Storage }
}

#[derive(Debug, PartialEq)]
pub enum Command { Pin { id:i64, pinned:bool }, Delete(i64), Clear { keep_pinned:bool } }

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct PinBody { pinned: bool }
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ClearBody { confirm: String, #[serde(default)] keep_pinned: bool }
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Empty {}

pub fn route(path:&str) -> Option<(&str,Option<&str>)> {
    let suffix = path.strip_prefix("/api/clips/")?;
    if suffix == "clear" { return Some(("clear",None)); }
    let (id, action) = suffix.split_once('/')?;
    if id.is_empty() || !id.bytes().all(|b| b.is_ascii_digit()) || !matches!(action,"pin"|"delete") {
        return None;
    }
    Some((action,Some(id)))
}

pub fn parse(path:&str, body:&[u8]) -> Result<Command,Error> {
    if body.len()>4096 || body.iter().find(|b| !b.is_ascii_whitespace()) != Some(&b'{') {
        return Err(Error::Invalid);
    }
    let (action,id) = route(path).ok_or(Error::Invalid)?;
    let id = || crate::query::number(id.ok_or(Error::Invalid)?,1,i64::MAX).map_err(|_| Error::Invalid);
    match action {
        "pin" => {
            let b:PinBody = serde_json::from_slice(body).map_err(|_| Error::Invalid)?;
            Ok(Command::Pin { id:id()?, pinned:b.pinned })
        }
        "delete" => {
            serde_json::from_slice::<Empty>(body).map_err(|_| Error::Invalid)?;
            Ok(Command::Delete(id()?))
        }
        "clear" => {
            let b:ClearBody = serde_json::from_slice(body).map_err(|_| Error::Invalid)?;
            if b.confirm!="DELETE" {return Err(Error::Invalid);}
            Ok(Command::Clear { keep_pinned:b.keep_pinned })
        }
        _ => Err(Error::Invalid),
    }
}

fn key(value: Value) -> Result<Option<String>,Error> {
    match value { Value::Null => Ok(None), Value::Text(k) => Ok(Some(k)), _ => Err(Error::Storage) }
}

fn set_pin(tx:&Transaction<'_>, id:i64, pinned:bool) -> Result<(Option<String>,bool),Error> {
    let mut q = tx.prepare(Op::PinState.sql())?;
    q.bind_i64(1,id)?;
    if q.step()? != Step::Row { return Err(Error::Missing); }
    let Value::Integer(canonical) = q.column(0)? else {return Err(Error::Storage);};
    if q.column(1)? == Value::Integer(i64::from(pinned)) {
        return Ok((key(q.column(2)?)?,false));
    }
    drop(q);
    let mut update = tx.prepare(Op::SetPin.sql())?;
    update.bind_i64(1,i64::from(pinned))?;
    update.bind_i64(2,canonical)?;
    if update.step()? != Step::Row { return Err(Error::Storage); }
    let assigned = key(update.column(0)?)?;
    if update.step()? != Step::Done { return Err(Error::Storage); }
    drop(update);
    let removed = !pinned && remove_in_transaction(tx, Removal::Prune {
        max_rows:1000, max_bytes:64*1024*1024
    })? > 0;
    Ok((assigned,removed))
}

fn check(current: &impl Fn()->bool) -> Result<(),Error> {
    if current() {Ok(())} else {Err(Error::Locked)}
}

// Manager storage relies on these triggers for alias, payload and text-index erasure. Reject a
// partial migration or an unexpected write trigger before applying a destructive command.
pub(crate) fn verify_schema(tx:&Transaction<'_>) -> Result<(),Error> {
    const TRIGGERS: &[(&str,&str)] = &[
        ("clip_alias_delete","AFTER DELETE ON clips BEGIN DELETE FROM clip_aliases WHERE clip_id=old.id; END"),
        ("clip_payload_delete","AFTER DELETE ON clips BEGIN DELETE FROM clip_payloads WHERE id=old.id; END"),
        ("clips_ad","AFTER DELETE ON clips WHEN old.kind='text' BEGIN
            INSERT INTO clips_fts(clips_fts,rowid,text,app) VALUES('delete',old.id,old.text,old.app); END"),
        ("clips_ai","AFTER INSERT ON clips WHEN new.kind='text' BEGIN
            INSERT INTO clips_fts(rowid,text,app) VALUES(new.id,new.text,new.app); END"),
        ("clips_au","AFTER UPDATE OF app,text ON clips WHEN old.kind='text'
            AND (new.app IS NOT old.app OR new.text IS NOT old.text) BEGIN
            INSERT INTO clips_fts(clips_fts,rowid,text,app) VALUES('delete',old.id,old.text,old.app);
            INSERT INTO clips_fts(rowid,text,app) VALUES(new.id,new.text,new.app); END"),
    ];
    let mut q=tx.prepare("SELECT name,sql FROM main.sqlite_schema WHERE type='trigger' AND
        (tbl_name IN ('clips','clip_payloads','clip_aliases','clips_fts') OR tbl_name GLOB 'clips_fts_*')")?;
    let mut seen=0;
    while q.step()?==Step::Row {
        let (Value::Text(name),Value::Text(sql))=(q.column(0)?,q.column(1)?) else {return Err(Error::Storage);};
        let (_,body)=TRIGGERS.iter().find(|(n,_)| *n==name).ok_or(Error::Storage)?;
        let expected=format!("CREATE TRIGGER {name} {body}");
        if !sql.split_ascii_whitespace().eq(expected.split_ascii_whitespace()) {return Err(Error::Storage);}
        seen+=1;
    }
    if seen!=TRIGGERS.len() {return Err(Error::Storage);}
    Ok(())
}

/// Applies exactly one explicit command. Dropping the transaction rolls back both table
/// changes and FTS/alias/payload work on error or revocation, including after compaction.
pub fn apply(db:&mut Connection, command:Command, current:impl Fn()->bool) -> Result<Json,Error> {
    check(&current)?;
    db.execute_batch("PRAGMA main.secure_delete=ON")?;
    let tx = db.begin_immediate()?;
    check(&current)?;
    verify_schema(&tx)?;
    let (reply,erase) = match command {
        Command::Pin { id,pinned } => {
            let (letter,removed) = set_pin(&tx,id,pinned)?;
            (json!({"ok":true,"pinned":pinned,"pin_key":letter}),removed)
        }
        Command::Delete(id) => {
            if remove_in_transaction(&tx,Removal::One(id))? == 0 {return Err(Error::Missing);}
            (json!({"ok":true}),true)
        }
        Command::Clear {keep_pinned} => {
            let n = remove_in_transaction(&tx,Removal::Clear{keep_pinned})?;
            (json!({"deleted":n}),n!=0)
        }
    };
    if erase {
        // Preserve the installed FTS format, including older Python SQLite installations.
        // Optimize merges away delete keys in the same secure-deletion transaction.
        tx.execute_batch("INSERT INTO clips_fts(clips_fts) VALUES('optimize')")?;
    }
    // Do not wait for a rollback-journal reader between the grant check and COMMIT.
    tx.execute_batch("PRAGMA busy_timeout=0")?;
    check(&current)?;
    tx.commit()?;
    Ok(reply)
}

/// Called on this disposable writer connection after every successful explicit manager action.
/// A live reader can defer physical erasure. The next authorized action retries, even a no-op.
pub fn checkpoint(db:&Connection) -> bool {
    fn attempt(db:&Connection) -> Result<bool,Error> {
        let mut stmt = db.prepare("PRAGMA main.wal_checkpoint(TRUNCATE)")?;
        Ok(stmt.step()?==Step::Row && stmt.column(0)?==Value::Integer(0))
    }
    attempt(db).unwrap_or(false)
}
