//! One record/delete plan, with a driver for the connection that owns the secure write transaction.
use capy_db::{Connection, Step, Transaction, Value};

#[repr(u32)]
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Op {
    Find = 1, Refresh, Insert, Payload, OverBudget, Prune, Expire, Delete, ClearUnpinned, ClearAll, PinState, SetPin,
}

impl Op {
    pub fn from_id(id: u32) -> Option<Self> {
        const OPS: [Op; 12] = [Op::Find, Op::Refresh, Op::Insert, Op::Payload, Op::OverBudget,
            Op::Prune, Op::Expire, Op::Delete, Op::ClearUnpinned, Op::ClearAll, Op::PinState, Op::SetPin];
        OPS.get(id.checked_sub(1)? as usize).copied()
    }

    pub fn sql(self) -> &'static str {
        match self {
            Self::Find => "SELECT id, (app IS NOT ?1 OR title IS NOT ?2) FROM clips WHERE digest=?3",
            Self::Refresh => "UPDATE clips SET ts=?1,title=?2,lookup=?3,emb=CASE WHEN app IS ?4 THEN emb END,app=?4 WHERE id=?5 AND ts<=?1",
            Self::Insert => "INSERT INTO clips(ts,app,title,text,kind,digest,lookup) VALUES(?,?,?,?,?,?,?)",
            Self::Payload => "INSERT INTO clip_payloads(id,protected) VALUES(?,?)",
            Self::OverBudget => "SELECT count(*)>?1 OR coalesce(sum(c.cost+coalesce(length(p.protected),0)),0)>?2
                FROM clips c LEFT JOIN clip_payloads p ON p.id=c.id WHERE c.pinned=0 AND c.legacy=0",
            Self::Prune => "WITH usage AS (
                SELECT c.id, row_number() OVER recent AS n,
                       sum(c.cost+coalesce(length(p.protected),0)) OVER recent AS bytes
                FROM clips c LEFT JOIN clip_payloads p ON p.id=c.id WHERE c.pinned=0 AND c.legacy=0
                WINDOW recent AS (ORDER BY c.ts DESC,c.id DESC ROWS UNBOUNDED PRECEDING))
                DELETE FROM clips WHERE id IN (SELECT id FROM usage WHERE n>?1 OR bytes>?2)",
            Self::Expire => "DELETE FROM clips WHERE pinned=0 AND ts<?",
            Self::Delete => "DELETE FROM clips WHERE id=coalesce((SELECT clip_id FROM clip_aliases WHERE id=?1),?1)",
            Self::ClearUnpinned => "DELETE FROM clips WHERE pinned=0",
            Self::ClearAll => "DELETE FROM clips",
            Self::PinState => "SELECT id,pinned,pin_key FROM clips
                WHERE id=coalesce((SELECT clip_id FROM clip_aliases WHERE id=?1),?1)",
            Self::SetPin => "UPDATE clips SET pinned=?1, pin_key=CASE WHEN ?1 THEN
                (WITH RECURSIVE letters(n) AS (VALUES(97) UNION ALL SELECT n+1 FROM letters WHERE n<122)
                 SELECT char(n) FROM letters WHERE NOT EXISTS (SELECT 1 FROM clips WHERE pin_key=char(n))
                 ORDER BY n LIMIT 1) END,
                pin_order=CASE WHEN ?1 THEN (SELECT coalesce(max(pin_order),0)+1 FROM clips WHERE pinned=1) END
                WHERE id=?2 RETURNING pin_key",
        }
    }
}

#[repr(C)]
#[derive(Default)]
pub struct Reply {
    pub number: i64,
    pub found: u32,
    pub changed: u32,
}

#[must_use = "Request private erasure cleanup before committing when checkpoint is true."]
pub struct Outcome { pub id: i64, pub checkpoint: bool }

/// The host already holds BEGIN IMMEDIATE. No second connection can race lookup and insertion.
pub(crate) fn record<E>(
    media: bool, mut execute: impl FnMut(Op, i64) -> Result<Reply, E>,
) -> Result<Outcome, E> {
    let existing = execute(Op::Find, 0)?;
    let id = if existing.found != 0 {
        execute(Op::Refresh, existing.number)?;
        existing.number
    } else {
        let id = execute(Op::Insert, 0)?.number;
        if media { execute(Op::Payload, id)?; }
        id
    };
    // Most transactions are under both budgets. Avoid the sort/window in that case.
    let removed = execute(Op::OverBudget, 0)?.number != 0 && execute(Op::Prune, 0)?.number != 0;
    Ok(Outcome { id, checkpoint: existing.changed != 0 || removed })
}

pub struct Bindings<'a> {
    pub ts: f64, pub app: Option<&'a str>, pub title: Option<&'a str>, pub text: &'a str,
    pub kind: crate::Kind, pub digest: &'a [u8; 32], pub lookup: &'a str,
    pub max_rows: i64, pub max_bytes: i64,
}

#[derive(Debug)]
pub enum Error { Db(capy_db::Error), SecureDeletionRequired, UnexpectedResult, Protection }

impl From<capy_db::Error> for Error {
    fn from(value: capy_db::Error) -> Self { Self::Db(value) }
}

fn integer(value: Value) -> Result<i64, Error> {
    if let Value::Integer(n) = value { Ok(n) } else { Err(Error::UnexpectedResult) }
}

fn secure(db: &Connection) -> Result<(), Error> {
    let mut q = db.prepare("PRAGMA main.secure_delete")?;
    if q.step()? == Step::Row && q.column(0)? == Value::Integer(1) { Ok(()) }
    else { Err(Error::SecureDeletionRequired) }
}

fn optional(stmt: &mut capy_db::Statement<'_>, i: i32, value: Option<&str>) -> capy_db::Result<()> {
    match value { Some(s) => stmt.bind_text(i, s), None => stmt.bind_null(i) }
}

/// Rust-owned capy-db transaction. The callback encrypts the original payload only after a new
/// row is inserted. The caller must roll back on error, compact FTS when required, and service
/// the post-commit WAL checkpoint using the database owner's policy.
pub fn record_in_transaction(
    tx: &Transaction<'_>, b: &Bindings<'_>, mut protect: impl FnMut() -> Result<Vec<u8>, Error>,
) -> Result<Outcome, Error> {
    secure(tx)?;
    let title = if b.kind == crate::Kind::Text { b.title } else { None };
    record(b.kind != crate::Kind::Text, |op, id| {
        let mut q = tx.prepare(op.sql())?;
        match op {
            Op::Find => {
                optional(&mut q,1,b.app)?;
                optional(&mut q,2,title)?;
                q.bind_blob(3,b.digest)?;
                if q.step()? == Step::Row {
                    return Ok(Reply { number: integer(q.column(0)?)?, found:1,
                        changed: u32::from(integer(q.column(1)?)? != 0) });
                }
                return Ok(Reply::default());
            }
            Op::Refresh => {
                q.bind_f64(1,b.ts)?;
                optional(&mut q,2,title)?;
                q.bind_text(3,b.lookup)?;
                optional(&mut q,4,b.app)?;
                q.bind_i64(5,id)?;
            }
            Op::Insert => {
                q.bind_f64(1,b.ts)?;
                optional(&mut q,2,b.app)?;
                optional(&mut q,3,title)?;
                q.bind_text(4,b.text)?;
                q.bind_text(5,b.kind.name())?;
                q.bind_blob(6,b.digest)?;
                q.bind_text(7,b.lookup)?;
            }
            Op::Payload => { q.bind_i64(1,id)?; q.bind_blob(2,&protect()?)?; }
            Op::OverBudget | Op::Prune => {
                q.bind_i64(1,b.max_rows)?;
                q.bind_i64(2,b.max_bytes)?;
                if op == Op::OverBudget {
                    if q.step()? != Step::Row { return Err(Error::UnexpectedResult); }
                    return Ok(Reply { number:integer(q.column(0)?)?, ..Reply::default() });
                }
            }
            _ => return Err(Error::UnexpectedResult),
        }
        if q.step()? != Step::Done { return Err(Error::UnexpectedResult); }
        let number = if op == Op::Insert { tx.last_insert_rowid() } else { tx.changes() };
        Ok(Reply {number, ..Reply::default()})
    })
}

pub enum Removal { Expire(f64), One(i64), Clear{keep_pinned:bool}, Prune{max_rows:i64,max_bytes:i64} }

/// As for record_in_transaction, cleanup is required when the returned deletion count is positive.
pub fn remove_in_transaction(tx: &Transaction<'_>, removal: Removal) -> Result<i64,Error> {
    secure(tx)?;
    let op = match removal {
        Removal::Expire(_) => Op::Expire, Removal::One(_) => Op::Delete,
        Removal::Clear{keep_pinned:true} => Op::ClearUnpinned,
        Removal::Clear{keep_pinned:false} => Op::ClearAll, Removal::Prune{..} => Op::Prune,
    };
    let mut q = tx.prepare(op.sql())?;
    match removal {
        Removal::Expire(ts) => q.bind_f64(1,ts)?,
        Removal::One(id) => q.bind_i64(1,id)?,
        Removal::Prune{max_rows,max_bytes} => {q.bind_i64(1,max_rows)?;q.bind_i64(2,max_bytes)?;}
        Removal::Clear{..} => {}
    }
    if q.step()? != Step::Done { return Err(Error::UnexpectedResult); }
    Ok(tx.changes())
}
