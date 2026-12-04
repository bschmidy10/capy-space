//! Read-only manager queries. The caller binds the database and revalidates its grant before publication.
use crate::{fold, MAX_PNG};
pub use capy_db::Connection;
use capy_db::{Statement, Step, Value};
use serde_json::{json, Value as Json};

#[derive(Debug)]
pub enum Error { Arguments, Database, InvalidRow, TooLarge, Missing }
impl From<capy_db::Error> for Error {
    fn from(_: capy_db::Error) -> Self { Self::Database }
}

pub fn number(s:&str, lo:i64, hi:i64) -> Result<i64,Error> {
    if s.is_empty() || s.len()>19 || !s.bytes().all(|b| b.is_ascii_digit()) { return Err(Error::Arguments); }
    s.parse().ok().filter(|v| (lo..=hi).contains(v)).ok_or(Error::Arguments)
}
pub struct Manager {
    query:String,
    limit:i64,
    offset:i64,
    id:Option<i64>,
}

impl Manager {
    pub fn parse(args:&[(String,String)]) -> Result<Self,Error> {
        let mut result = Self { query:String::new(), limit:50, offset:0,id:None };
        let mut seen = std::collections::HashSet::new();
        for (k,v) in args {
            if !seen.insert(k.as_str()) { return Err(Error::Arguments); }
            match k.as_str() {
                "q" if v.chars().count()<=300 && !v.contains('\0') => result.query=fold::key(v.trim_matches(fold::whitespace)),
                "limit" => result.limit=number(v,1,200)?,
                "offset" => result.offset=number(v,0,10_000)?,
                "id" => result.id=Some(number(v,1,i64::MAX)?),
                _ => return Err(Error::Arguments),
            }
        }
        Ok(result)
    }
}

const ORDER:&str = " ORDER BY pinned DESC,pin_order,ts DESC,id DESC";
const ID:&str = "coalesce((SELECT clip_id FROM clip_aliases WHERE id=?1),?1)";
// Guard before sqlite3_column_text copies an anomalously large legacy field.
const FIELDS:&str = "id,ts,app,text,pinned,kind,pin_key,
    (coalesce(length(cast(app AS blob)),0)<=65536 AND length(cast(text AS blob))<=4194304
     AND kind IN ('text','files','image','rich') AND coalesce(length(cast(pin_key AS blob)),0)<=1)";
const MAX_PAGE:usize = 16*1024*1024;

fn text(q:&Statement<'_>,index:i32, nullable:bool) -> Result<Json,Error> {
    match q.column(index)? {
        Value::Text(s) => Ok(s.into()), Value::Null if nullable => Ok(Json::Null),
        _ => Err(Error::InvalidRow),
    }
}
fn integer(q:&Statement<'_>,i:i32) -> Result<i64,Error> {
    if let Value::Integer(n) = q.column(i)? { Ok(n) } else {Err(Error::InvalidRow)}
}
fn timestamp(q:&Statement<'_>) -> Result<Json,Error> {
    match q.column(1)? {
        Value::Integer(i) => Ok(i.into()), Value::Real(f) if f.is_finite() => Ok(f.into()),
        _ => Err(Error::InvalidRow)
    }
}

pub fn page(c:&Connection, args:&Manager) -> Result<Json,Error> {
    let select = format!("SELECT {FIELDS} FROM clips");
    let mut params = Vec::new();
    let mut sql;
    if let Some(id) = args.id {
        sql = format!("{select} WHERE id={ID}");
        params.push(Value::Integer(id));
    } else {
        if args.query.is_empty() {
            sql = format!("{select}{ORDER}");
        } else {
            let exact = "instr(lookup,?1)>0";
            let fuzzy = r"lookup LIKE ?2 ESCAPE '\'";
            let mut pattern = String::new();
            if (2..=40).contains(&args.query.chars().count()) {
                for ch in args.query.chars().filter(|c| !fold::whitespace(*c)) {
                    pattern.push('%');
                    if matches!(ch,'\\'|'%'|'_') { pattern.push('\\'); }
                    pattern.push(ch);
                }
            }
            let mut pins = format!("{select} WHERE pinned=1 AND ({exact}");
            if !pattern.is_empty() { pins.push_str(" OR "); pins.push_str(fuzzy); }
            pins.push_str(") ORDER BY pin_order,id");
            sql = format!("SELECT * FROM ({pins}) UNION ALL SELECT * FROM ({select} WHERE pinned=0 AND {exact} ORDER BY ts DESC,id DESC)");
            params.push(Value::Text(args.query.clone()));
            if !pattern.is_empty() {
                pattern.push('%');
                params.push(Value::Text(pattern));
                sql.push_str(&format!(" UNION ALL SELECT * FROM ({select} WHERE pinned=0 AND {fuzzy} AND instr(lookup,?1)=0 ORDER BY ts DESC,id DESC)"));
            }
        }
        sql.push_str(" LIMIT ? OFFSET ?");
        params.extend([Value::Integer(args.limit+1),Value::Integer(args.offset)]);
    }
    let mut q = c.prepare(&sql)?;
    for (i,v) in params.iter().enumerate() { q.bind(i as i32+1,v)?; }
    let mut items = Vec::new();
    let mut size = 0;
    let mut more = false;
    while q.step()? == Step::Row {
        if items.len() == args.limit as usize { more=true; break; }
        if integer(&q,7)?!=1 {return Err(Error::TooLarge);}
        let app=text(&q,2,true)?;
        let body=text(&q,3,false)?;
        size += app.as_str().unwrap_or("").len()+body.as_str().unwrap().len();
        if size>MAX_PAGE { return Err(Error::TooLarge); }
        items.push(json!({"id":integer(&q,0)?, "ts":timestamp(&q)?, "app":app, "text":body,
            "pinned":integer(&q,4)?!=0,"kind":text(&q,5,false)?,"pin_key":text(&q,6,true)?}));
    }
    Ok(json!({"items":items,"more":more}))
}

pub fn protected_image(c:&Connection,id:i64) -> Result<Vec<u8>,Error> {
    if id<=0 { return Err(Error::Arguments); }
    let mut q=c.prepare(&format!("SELECT CASE WHEN length(p.protected) BETWEEN 1 AND ?2 THEN p.protected END
        FROM clips c JOIN clip_payloads p ON p.id=c.id WHERE c.id={ID} AND c.kind='image'"))?;
    q.bind_i64(1,id)?;
    q.bind_i64(2,(MAX_PNG+65536) as i64)?;
    if q.step()?!=Step::Row {return Err(Error::Missing);}
    match q.column(0)? {Value::Blob(b)=>Ok(b), _=>Err(Error::TooLarge)}
}

pub fn check_png(b:&[u8]) -> Result<(),Error> {
    if b.len()>MAX_PNG {return Err(Error::TooLarge);}
    if b.len()<33 || !b.starts_with(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR") ||
        !crate::valid_image_dimensions(u32::from_be_bytes(b[16..20].try_into().unwrap()),
                                      u32::from_be_bytes(b[20..24].try_into().unwrap())) {
        return Err(Error::InvalidRow);
    }
    Ok(())
}

/// The legacy text-only listing. Keyword queries rank FTS hits without invoking an embedding engine.
pub fn list(c:&Connection, raw:&str) -> Result<Json,Error> {
    if raw.chars().count()>300 || raw.contains('\0') {return Err(Error::Arguments);}
    let term = raw.trim_matches(fold::whitespace);
    const COLS:&str = "c.id,c.ts,c.app,c.title,c.text,(coalesce(length(cast(c.app AS blob)),0)<=65536
        AND coalesce(length(cast(c.title AS blob)),0)<=65536 AND length(cast(c.text AS blob))<=4194304)";
    let sql=if term.is_empty() {
        format!("SELECT {COLS} FROM clips c WHERE kind='text' ORDER BY c.ts DESC,c.id DESC LIMIT 60")
    } else {
        format!("SELECT {COLS} FROM clips_fts JOIN clips c ON c.id=clips_fts.rowid
            WHERE clips_fts MATCH ? AND c.kind='text' ORDER BY bm25(clips_fts),c.id LIMIT 30")
    };
    let mut q=c.prepare(&sql)?;
    if !term.is_empty() {
        let words=term.split(|ch:char| !(ch=='_' || ch.is_alphanumeric())).filter(|s| !s.is_empty())
            .map(|s|format!("\"{s}\"")).collect::<Vec<_>>().join(" OR ");
        if words.is_empty() {return Ok(json!([]));}
        q.bind_text(1,&words)?;
    }
    let mut items=Vec::new();
    let mut size=0;
    while q.step()?==Step::Row {
        if integer(&q,5)?!=1 {return Err(Error::TooLarge);}
        let app=text(&q,2,true)?;
        let title=text(&q,3,true)?;
        let body=text(&q,4,false)?;
        size+=app.as_str().unwrap_or("").len()+title.as_str().unwrap_or("").len()+body.as_str().unwrap().len();
        if size>MAX_PAGE {return Err(Error::TooLarge);}
        items.push(json!({"id":integer(&q,0)?,"ts":timestamp(&q)?,"app":app,"title":title,"text":body}));
    }
    Ok(Json::Array(items))
}
