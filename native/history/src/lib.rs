//! Read-only operations on the host-selected screen History database.
use capy_db::{Connection, Step, Value as Cell};
use serde::Deserialize;
use serde_json::Value;
use std::path::Path;

mod ffi;
#[cfg(windows)]
pub mod store;

#[derive(Deserialize, Clone, Copy, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum Operation {
    Timeline, Detail, Selected, Identity, Rewind, Stats,
    Matches, MatchesFiltered, Filtered, FilterMeta, SearchMeta, Timestamps, Evidence, HasVectors, Vectors, LastBefore, Day, TimeSpent,
}

struct Query {
    sql: &'static str,
    arguments: usize,
    columns: usize,
}

impl Operation {
    fn query(self) -> Query {
        use Operation::*;
        let (sql, arguments, columns) = match self {
            Timeline => ("SELECT id,ts,app,title FROM frames WHERE ts<=?1 AND (ts<?1 OR id<?2)
                ORDER BY ts DESC,id DESC LIMIT min(200,max(0,?3))", 3, 4),
            Detail => ("SELECT f.id,f.ts,f.app,f.title,f.text,f.width,f.height,
                (SELECT id FROM frames WHERE ts<f.ts ORDER BY ts DESC,id DESC LIMIT 1),
                (SELECT id FROM frames WHERE ts>f.ts ORDER BY ts,id LIMIT 1)
                FROM frames f WHERE f.id=?", 1, 9),
            Selected => ("SELECT ts,path,CASE WHEN ?2 IS NULL THEN text ELSE substr(text,1,?2) END
                FROM frames WHERE id=?1", 2, 3),
            Identity => ("SELECT ts,path FROM frames WHERE id=?", 1, 2),
            Rewind => ("SELECT id,ts,app FROM frames ORDER BY ts,id", 0, 3),
            Stats => ("SELECT (SELECT count(*) FROM frames),(SELECT min(ts) FROM frames),
                (SELECT max(ts) FROM frames),(SELECT count(*) FROM frames WHERE emb IS NULL)", 0, 4),
            Matches => ("SELECT f.id,snippet(frames_fts,0,'[[',']]',' … ',18) FROM frames_fts
                JOIN frames f ON f.id=frames_fts.rowid WHERE frames_fts MATCH ?1
                AND (?2 IS NULL OR f.ts>=?2) ORDER BY bm25(frames_fts,1.0,2.0,0.5) LIMIT 100", 2, 2),
            MatchesFiltered => ("SELECT f.id,snippet(frames_fts,0,'[[',']]',' … ',18) FROM frames_fts
                JOIN frames f ON f.id=frames_fts.rowid WHERE frames_fts MATCH ?1
                AND (?2 IS NULL OR f.ts>=?2) AND (?3 IS NULL OR f.ts<?3) AND (?4 IS NULL OR f.app=?4 COLLATE NOCASE)
                AND (?5 IS NULL OR f.site=?5 OR f.site LIKE '%.'||?5) ORDER BY bm25(frames_fts,1.0,2.0,0.5) LIMIT 100", 5, 2),
            Filtered => ("SELECT id,ts,app,title FROM frames WHERE ts<?1 AND (?2 IS NULL OR ts>=?2)
                AND (?3 IS NULL OR app=?3 COLLATE NOCASE) AND (?4 IS NULL OR site=?4 OR site LIKE '%.'||?4)
                ORDER BY ts DESC,id DESC LIMIT min(200,max(0,?5))", 5, 4),
            FilterMeta => ("SELECT id,ts,app,site FROM frames WHERE id IN (SELECT value FROM json_each(?))", 1, 4),
            SearchMeta => ("SELECT id,ts,app,title,substr(text,1,400) FROM frames
                WHERE id IN (SELECT value FROM json_each(?))", 1, 5),
            Timestamps => ("SELECT id,ts FROM frames WHERE id IN (SELECT value FROM json_each(?))", 1, 2),
            Evidence => ("SELECT id,ts,app,title,text FROM frames WHERE id IN (SELECT value FROM json_each(?))", 1, 5),
            HasVectors => ("SELECT EXISTS(SELECT 1 FROM frames WHERE typeof(emb)='blob'
                AND length(emb)>0 AND length(emb)%4=0)", 0, 1),
            Vectors => ("SELECT id,emb FROM frames WHERE typeof(emb)='blob' AND length(emb)=? ORDER BY id", 1, 1),
            LastBefore => ("SELECT max(ts) FROM frames WHERE ts<?", 1, 1),
            Day => ("SELECT app,title,ts FROM frames WHERE ts>=? AND ts<? ORDER BY ts,id", 2, 3),
            TimeSpent => ("SELECT app,site,ts FROM frames WHERE ts>=? AND ts<? ORDER BY ts,id", 2, 3),
        };
        Query { sql, arguments, columns }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request { op: Operation, args: Vec<Value> }

#[derive(Debug)]
enum Error { Input, Database, Cancelled }
impl From<capy_db::Error> for Error {
    fn from(_: capy_db::Error) -> Self { Self::Database }
}

fn scalar(cell: Cell) -> Result<Value, Error> {
    Ok(match cell {
        Cell::Null => Value::Null,
        Cell::Integer(i) => i.into(),
        Cell::Real(n) => serde_json::Number::from_f64(n).ok_or(Error::Database)?.into(),
        Cell::Text(text) => text.into(),
        Cell::Blob(_) => return Err(Error::Database),
    })
}

// Each callback receives complete rows and the corresponding contiguous float32 blobs for Vectors.
// One SQLite statement pins one read snapshot even when WAL writers commit between callbacks.
fn visit(db: &Connection, request: Request, mut visit_row: impl FnMut(Vec<Value>, Vec<u8>) -> Result<(),Error>) -> Result<(), Error> {
    let query = request.op.query();
    if request.args.len() != query.arguments { return Err(Error::Input); }
    let vector_bytes = if request.op == Operation::Vectors {
        let size = request.args[0].as_i64().ok_or(Error::Input)?;
        if size <= 0 || size > i32::MAX.into() || size % 4 != 0 { return Err(Error::Input); }
        Some(size as usize)
    } else {
        None
    };
    let mut stmt = db.prepare(query.sql)?;
    for (i, arg) in request.args.iter().enumerate() {
        let i = i as i32 + 1;
        match arg {
            Value::Null => stmt.bind_null(i)?,
            Value::String(text) => stmt.bind_text(i, text)?,
            Value::Number(n) if n.is_i64() => stmt.bind_i64(i, n.as_i64().ok_or(Error::Input)?)?,
            Value::Number(n) if n.is_f64() => stmt.bind_f64(i, n.as_f64().ok_or(Error::Input)?)?,
            _ => return Err(Error::Input),
        }
    }
    while stmt.step()? == Step::Row {
        let row = (0..query.columns).map(|i| scalar(stmt.column(i as i32)?)).collect::<Result<_, _>>()?;
        let blob = if let Some(size) = vector_bytes {
            match stmt.column(1)? {
                Cell::Blob(blob) if blob.len() == size => blob,
                _ => return Err(Error::Database),
            }
        } else { Vec::new() };
        visit_row(row,blob)?;
    }
    Ok(())
}

fn read(db: &Connection, request: Request, mut emit: impl FnMut(&[u8], &[u8]) -> bool) -> Result<(), Error> {
    let mut batch = Vec::new();
    let mut embeddings = Vec::new();
    let mut count = 0;
    visit(db,request,|row,blob| {
        embeddings.extend(blob);
        batch.push(if count == 0 { b'[' } else { b',' });
        serde_json::to_writer(&mut batch, &row).map_err(|_| Error::Database)?;
        count += 1;
        if count == 128 || batch.len() + embeddings.len() >= 512 * 1024 {
            batch.push(b']');
            if !emit(&batch, &embeddings) { return Err(Error::Cancelled); }
            batch.clear();
            embeddings.clear();
            count = 0;
        }
        Ok(())
    })?;
    if count != 0 {
        batch.push(b']');
        if !emit(&batch, &embeddings) { return Err(Error::Cancelled); }
    }
    Ok(())
}

fn read_file(path: &Path, request: &[u8], emit: impl FnMut(&[u8], &[u8]) -> bool) -> Result<(), Error> {
    let request = serde_json::from_slice(request).map_err(|_| Error::Input)?;
    let db = Connection::open(path, true)?;
    db.execute_batch("PRAGMA query_only=ON; PRAGMA trusted_schema=OFF")?;
    read(&db, request, emit)
}


#[cfg(test)]
mod tests;
