//! Scoped statements and transactions over the native SQLite C ABI.
//! Windows uses the operating system SQLite library. Storage owners choose
//! approved local paths and validate their current grant before publication.
use std::{ffi::{c_char, c_int, c_void, CString}, fmt, marker::PhantomData, ops::Deref,
          path::Path, ptr::{self, NonNull}, rc::Rc};

type Raw = *mut c_void;

#[cfg_attr(windows, link(name = "winsqlite3", kind = "raw-dylib"))]
#[cfg_attr(not(windows), link(name = "sqlite3"))]
extern "C" {
    fn sqlite3_open_v2(path: *const c_char, db: *mut Raw, flags: c_int, vfs: *const c_char) -> c_int;
    fn sqlite3_close_v2(db: Raw) -> c_int;
    fn sqlite3_busy_timeout(db: Raw, ms: c_int) -> c_int;
    fn sqlite3_exec(db: Raw, sql: *const c_char, callback: Raw, context: Raw, error: *mut *mut c_char) -> c_int;
    fn sqlite3_prepare_v2(db: Raw, sql: *const c_char, size: c_int, stmt: *mut Raw, tail: *mut *const c_char) -> c_int;
    fn sqlite3_finalize(stmt: Raw) -> c_int;
    fn sqlite3_step(stmt: Raw) -> c_int;
    fn sqlite3_reset(stmt: Raw) -> c_int;
    fn sqlite3_clear_bindings(stmt: Raw) -> c_int;
    fn sqlite3_bind_null(stmt: Raw, i: c_int) -> c_int;
    fn sqlite3_bind_int64(stmt: Raw, i: c_int, value: i64) -> c_int;
    fn sqlite3_bind_double(stmt: Raw, i: c_int, value: f64) -> c_int;
    fn sqlite3_bind_text(stmt: Raw, i: c_int, value: *const c_char, len: c_int, destructor: Raw) -> c_int;
    fn sqlite3_bind_blob(stmt: Raw, i: c_int, value: *const c_void, len: c_int, destructor: Raw) -> c_int;
    fn sqlite3_column_count(stmt: Raw) -> c_int;
    fn sqlite3_column_type(stmt: Raw, i: c_int) -> c_int;
    fn sqlite3_column_int64(stmt: Raw, i: c_int) -> i64;
    fn sqlite3_column_double(stmt: Raw, i: c_int) -> f64;
    fn sqlite3_column_text(stmt: Raw, i: c_int) -> *const u8;
    fn sqlite3_column_blob(stmt: Raw, i: c_int) -> *const c_void;
    fn sqlite3_column_bytes(stmt: Raw, i: c_int) -> c_int;
    fn sqlite3_last_insert_rowid(db: Raw) -> i64;
    fn sqlite3_changes64(db: Raw) -> i64;
}

#[derive(Debug, Clone, Copy)]
pub struct Error { pub code: i32, operation: &'static str }
impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "SQLite {} failed (code {})", self.operation, self.code)
    }
}
impl std::error::Error for Error {}
pub type Result<T> = std::result::Result<T, Error>;

fn error(operation: &'static str, code: i32) -> Error { Error { code, operation } }
fn check(operation: &'static str, code: i32) -> Result<()> {
    if code == 0 { Ok(()) } else { Err(error(operation, code)) }
}
fn cstr(value: &str) -> Result<CString> { CString::new(value).map_err(|_| error("input", 21)) }

#[derive(Debug, Clone, PartialEq)]
pub enum Value { Null, Integer(i64), Real(f64), Text(String), Blob(Vec<u8>) }
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Step { Row, Done }

pub struct Connection { db: NonNull<c_void>, _thread: PhantomData<Rc<()>> }

impl Connection {
    pub fn memory() -> Result<Self> { Self::connect(":memory:", 2 | 4) }

    /// Open a normal local file, creating it only when read_only is false.
    pub fn open(path: &Path, read_only: bool) -> Result<Self> {
        if !path.is_absolute() || path.components().any(|p| matches!(p, std::path::Component::ParentDir)) {
            return Err(error("path", 21));
        }
        #[cfg(windows)]
        if !matches!(path.components().next(), Some(std::path::Component::Prefix(p))
                     if matches!(p.kind(), std::path::Prefix::Disk(_))) {
            return Err(error("path", 21));
        }
        Self::connect(path.to_str().ok_or(error("path",21))?, if read_only { 1 } else { 2 | 4 })
    }

    fn connect(name: &str, flags: i32) -> Result<Self> {
        let name = cstr(name)?;
        let mut db = ptr::null_mut();
        let rc = unsafe { sqlite3_open_v2(name.as_ptr(), &mut db, flags, ptr::null()) };
        let db = NonNull::new(db).ok_or(error("open", if rc == 0 { 7 } else { rc }))?;
        let conn = Self { db, _thread: PhantomData };
        check("open", rc)?;
        check("busy timeout", unsafe { sqlite3_busy_timeout(db.as_ptr(), 2000) })?;
        Ok(conn)
    }

    /// Execute application-provided schema and transaction SQL. Bind data in a statement.
    pub fn execute_batch(&self, sql: &str) -> Result<()> {
        let sql = cstr(sql)?;
        check("execute", unsafe { sqlite3_exec(self.db.as_ptr(), sql.as_ptr(), ptr::null_mut(), ptr::null_mut(), ptr::null_mut()) })
    }

    pub fn prepare(&self, sql: &str) -> Result<Statement<'_>> {
        let sql = cstr(sql)?;
        let mut stmt = ptr::null_mut();
        let mut tail = ptr::null();
        check("prepare", unsafe { sqlite3_prepare_v2(self.db.as_ptr(), sql.as_ptr(), -1, &mut stmt, &mut tail) })?;
        let stmt = Statement { raw: NonNull::new(stmt).ok_or(error("empty statement",21))?, row: false, _owner: self };
        if !tail.is_null() && !unsafe { std::ffi::CStr::from_ptr(tail) }.to_bytes().iter().all(u8::is_ascii_whitespace) {
            return Err(error("multiple statements", 21));
        }
        Ok(stmt)
    }

    pub fn begin_immediate(&mut self) -> Result<Transaction<'_>> {
        self.execute_batch("BEGIN IMMEDIATE")?;
        Ok(Transaction { db: self, active: true })
    }
    pub fn changes(&self) -> i64 { unsafe { sqlite3_changes64(self.db.as_ptr()) } }
    pub fn last_insert_rowid(&self) -> i64 { unsafe { sqlite3_last_insert_rowid(self.db.as_ptr()) } }
}

impl Drop for Connection { fn drop(&mut self) { unsafe { sqlite3_close_v2(self.db.as_ptr()); } } }

pub struct Transaction<'a> { db: &'a mut Connection, active: bool }
impl Deref for Transaction<'_> { type Target = Connection; fn deref(&self) -> &Connection { self.db } }
impl Transaction<'_> {
    pub fn commit(mut self) -> Result<()> {
        self.db.execute_batch("COMMIT")?;
        self.active = false;
        Ok(())
    }
}
impl Drop for Transaction<'_> {
    fn drop(&mut self) { if self.active { let _ = self.db.execute_batch("ROLLBACK"); } }
}

pub struct Statement<'a> { raw: NonNull<c_void>, row: bool, _owner: &'a Connection }
impl Drop for Statement<'_> { fn drop(&mut self) { unsafe { sqlite3_finalize(self.raw.as_ptr()); } } }

impl Statement<'_> {
    pub fn bind(&mut self, index: i32, value: &Value) -> Result<()> {
        match value {
            Value::Null => self.bind_null(index), Value::Integer(n) => self.bind_i64(index,*n),
            Value::Real(n) => self.bind_f64(index,*n), Value::Text(s) => self.bind_text(index,s),
            Value::Blob(b) => self.bind_blob(index,b),
        }
    }
    pub fn bind_null(&mut self,i:i32) -> Result<()> { check("bind",unsafe { sqlite3_bind_null(self.raw.as_ptr(), i) }) }
    pub fn bind_i64(&mut self,i:i32,n:i64) -> Result<()> { check("bind",unsafe { sqlite3_bind_int64(self.raw.as_ptr(), i, n) }) }
    pub fn bind_f64(&mut self,i:i32,n:f64) -> Result<()> { check("bind",unsafe { sqlite3_bind_double(self.raw.as_ptr(), i, n) }) }
    pub fn bind_text(&mut self, i:i32, s:&str) -> Result<()> {
        let n = i32::try_from(s.len()).map_err(|_| error("text length",18))?;
        // SQLITE_TRANSIENT makes SQLite copy the caller's data before returning.
        check("bind", unsafe { sqlite3_bind_text(self.raw.as_ptr(),i,s.as_ptr().cast(),n,usize::MAX as Raw) })
    }
    pub fn bind_blob(&mut self, i:i32, bytes:&[u8]) -> Result<()> {
        let n = i32::try_from(bytes.len()).map_err(|_| error("blob length",18))?;
        check("bind", unsafe { sqlite3_bind_blob(self.raw.as_ptr(),i,bytes.as_ptr().cast(),n,usize::MAX as Raw) })
    }
    pub fn reset(&mut self) -> Result<()> {
        self.row = false;
        let rc = unsafe { sqlite3_reset(self.raw.as_ptr()) };
        check("clear bindings",unsafe { sqlite3_clear_bindings(self.raw.as_ptr()) })?;
        check("reset",rc)
    }
    pub fn step(&mut self) -> Result<Step> {
        let rc = unsafe { sqlite3_step(self.raw.as_ptr()) };
        self.row = rc == 100;
        match rc { 100 => Ok(Step::Row), 101 => Ok(Step::Done), _ => Err(error("step",rc)) }
    }
    pub fn column(&self, i:i32) -> Result<Value> {
        let stmt = self.raw.as_ptr();
        if !self.row || i < 0 || i >= unsafe { sqlite3_column_count(stmt) } { return Err(error("column",25)); }
        unsafe {
            match sqlite3_column_type(stmt,i) {
                1 => Ok(Value::Integer(sqlite3_column_int64(stmt,i))),
                2 => Ok(Value::Real(sqlite3_column_double(stmt,i))),
                kind @ (3 | 4) => {
                    let data: *const u8 = if kind == 3 { sqlite3_column_text(stmt,i) } else { sqlite3_column_blob(stmt,i).cast() };
                    let size = sqlite3_column_bytes(stmt,i);
                    if size < 0 || (data.is_null() && (size != 0 || kind == 3)) { return Err(error("read column",7)); }
                    let bytes = if size == 0 { &[] } else { std::slice::from_raw_parts(data,size as usize) };
                    if kind == 4 { Ok(Value::Blob(bytes.to_vec())) }
                    else { Ok(Value::Text(std::str::from_utf8(bytes).map_err(|_| error("UTF-8",20))?.to_owned())) }
                },
                5 => Ok(Value::Null), _ => Err(error("column type",20)),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn binding_lifetimes_types_and_rollback() -> Result<()> {
        let mut db = Connection::memory()?;
        db.execute_batch("CREATE TABLE items(id INTEGER PRIMARY KEY, label, pixels)")?;
        {
            let tx = db.begin_immediate()?;
            let mut add = tx.prepare("INSERT INTO items(label,pixels) VALUES(?,?)")?;
            add.bind_text(1, "a\0b")?; add.bind_blob(2, &[0,255])?;
            assert_eq!(add.step()?, Step::Done);
            assert_eq!(tx.last_insert_rowid(), 1);
            assert_eq!(tx.changes(),1);
            drop(add);tx.commit()?;
        }
        { let tx = db.begin_immediate()?; tx.execute_batch("DELETE FROM items")?; }
        let mut row=db.prepare("SELECT label,pixels,?,? FROM items")?;
        row.bind_blob(1,&[])?;row.bind_null(2)?;
        assert_eq!(row.step()?, Step::Row);
        assert_eq!(row.column(0)?, Value::Text("a\0b".into()));
        assert_eq!(row.column(1)?, Value::Blob(vec![0,255]));
        assert_eq!(row.column(2)?, Value::Blob(vec![]));
        assert_eq!(row.column(3)?, Value::Null);
        assert!(row.column(4).is_err());
        assert_eq!(row.step()?, Step::Done);
        assert!(row.column(0).is_err());
        row.reset()?;assert_eq!(row.step()?, Step::Row);assert_eq!(row.column(2)?,Value::Null);
        assert!(db.prepare("SELECT 1; SELECT 2").is_err());
        Ok(())
    }
    #[test]
    fn system_engine_supports_capys_trigram_search() -> Result<()> {
        let db=Connection::memory()?;
        db.execute_batch("CREATE VIRTUAL TABLE items USING fts5(name, tokenize='trigram'); INSERT INTO items VALUES('blue canoe')")?;
        let mut row=db.prepare("SELECT name FROM items WHERE items MATCH ?")?;
        row.bind_text(1,"canoe")?; assert_eq!(row.step()?,Step::Row);
        assert_eq!(row.column(0)?,Value::Text("blue canoe".into()));
        Ok(())
    }
}
