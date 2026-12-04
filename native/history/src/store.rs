//! Read-only History APIs for a trusted host. Paths and grants are supplied by the host, never by HTTP.
use crate::{visit, Error, Operation, Request};
use capy_db::{Connection, Step, Value as Cell};
use capy_storage::dpapi::Profile;
use serde_json::{json,Value};
use std::{collections::HashMap, path::{Path, PathBuf}};

#[path="pin.rs"]
mod pin;
use pin::Pinned;

#[derive(Debug,Clone,Copy,PartialEq,Eq)]
pub enum AccessError { Locked, Missing, Changed, Invalid, Unavailable }
type Result<T> = std::result::Result<T,AccessError>;
type Current<'a> = &'a dyn Fn() -> bool;

fn check(current: Current<'_>) -> Result<()> {
    if current() { Ok(()) } else { Err(AccessError::Locked) }
}
impl From<capy_db::Error> for AccessError {
    fn from(_:capy_db::Error)->Self { Self::Unavailable }
}
impl From<Error> for AccessError {
    fn from(e:Error)->Self {match e {Error::Cancelled=>Self::Locked, Error::Input=>Self::Invalid, Error::Database=>Self::Unavailable}}
}

struct Snapshot { db:Connection, _pins:Vec<Pinned> }

fn rows(db:&Connection, op:Operation,args:Vec<Value>,current:Current<'_>)->Result<Vec<Vec<Value>>> {
    check(current)?;
    let mut out=Vec::new();
    visit(db,Request {op,args},|row,_| {
        if out.len()%128==0 && !current() {return Err(Error::Cancelled);}
        out.push(row);
        Ok(())
    })?;
    check(current)?;
    Ok(out)
}

fn object(names:&[&str],row:Vec<Value>)->Value {
    Value::Object(names.iter().map(|k|k.to_string()).zip(row).collect())
}

/// Keep a verified local directory or ordinary file and all its parents in place.
/// Used by the recorder while creating encrypted files and publishing a History row.
pub struct LocalPathPin(pin::Pinned);

impl LocalPathPin {
    pub fn open(path: &Path, directory: bool) -> std::result::Result<Self, AccessError> {
        pin::Pinned::open(path, directory, false).map(Self)
    }
    pub fn path(&self) -> &Path { &self.0.path }
}

pub struct HistoryStore { data:PathBuf }
impl HistoryStore {
    /// Use the installed or disposable data directory chosen by the host.
    pub fn new(data:PathBuf)->Self { Self {data} }

    fn snapshot(&self,current:Current<'_>)->Result<Snapshot> {
        check(current)?;
        let main=Pinned::open(&self.data.join("myrecall.db"),false,false)?;
        let path=main.path.clone();
        let mut pins=vec![main];
        for side in ["myrecall.db-wal","myrecall.db-shm","myrecall.db-journal"] {
            match Pinned::open(&self.data.join(side),false,false) {
                Ok(p)=>pins.push(p), Err(AccessError::Missing)=>(),Err(e)=>return Err(e)
            }
        }
        check(current)?;
        let db=Connection::open(&path,true)?;
        db.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA query_only=ON; BEGIN")?;
        Ok(Snapshot{db,_pins:pins})
    }

    /// Counts and time bounds from one read snapshot. An empty store has null time bounds.
    pub fn stats(&self, current: &dyn Fn() -> bool) -> std::result::Result<Value, AccessError> {
        let snapshot = self.snapshot(current)?;
        let row = rows(&snapshot.db, Operation::Stats, Vec::new(), current)?
            .pop()
            .ok_or(AccessError::Unavailable)?;
        Ok(object(&["frames", "oldest", "newest", "pending_embeddings"], row))
    }

    pub fn timeline(&self,before:f64,before_id:Option<i64>,limit:i64,current:Current<'_>)->Result<Value> {
        if !before.is_finite() || before_id.is_some_and(|id|id<0) {return Err(AccessError::Invalid);}
        let s=self.snapshot(current)?;
        let data=rows(&s.db,Operation::Timeline,vec![json!(before),json!(before_id),json!(limit)],current)?;
        Ok(Value::Array(data.into_iter().map(|r|object(&["id","ts","app","title"],r)).collect()))
    }
    pub fn detail(&self,id:i64,current:Current<'_>)->Result<Value> {
        let s=self.snapshot(current)?;
        let row=rows(&s.db,Operation::Detail,vec![id.into()],current)?.pop().ok_or(AccessError::Missing)?;
        Ok(object(&["id","ts","app","title","text","width","height","prev","next"],row))
    }
    pub fn selected(&self,id:i64,text_limit:Option<u32>,current:Current<'_>)->Result<Value> {
        let s=self.snapshot(current)?;
        let row=rows(&s.db,Operation::Selected,vec![id.into(),json!(text_limit)],current)?.pop().ok_or(AccessError::Missing)?;
        Ok(object(&["ts","path","text"],row))
    }
    fn identity(&self,id:i64,current:Current<'_>)->Result<(f64,String)> {
        let s=self.snapshot(current)?;
        let row=rows(&s.db,Operation::Identity,vec![id.into()],current)?.pop().ok_or(AccessError::Missing)?;
        Ok((row[0].as_f64().ok_or(AccessError::Changed)?,row[1].as_str().ok_or(AccessError::Changed)?.to_owned()))
    }
    pub fn image(&self,id:i64,thumbnail:bool,stamp:Option<f64>,current:Current<'_>)->Result<Vec<u8>> {
        let identity=self.identity(id,current)?;
        if stamp.is_some_and(|s|s!=identity.0) || !identity.1.split(['\\','/']).all(pin::component) {
            return Err(AccessError::Changed);
        }
        let suffix=if thumbnail {"_t.bin"} else {".bin"};
        let path=self.data.join("frames").join(format!("{}{suffix}",identity.1));
        let sealed=Pinned::open(&path,false,true)?.read(128*1024*1024)?;
        check(current)?;
        let pixels=Profile::History.unprotect(&sealed).map_err(|_|AccessError::Unavailable)?;
        match self.identity(id, current) {
            Ok(live) if live == identity => {}
            Ok(_) | Err(AccessError::Missing) => return Err(AccessError::Changed),
            Err(error) => return Err(error),
        }
        check(current)?;
        Ok(pixels)
    }
    pub fn rewind(&self,current:Current<'_>)->Result<Value> {
        let s=self.snapshot(current)?;
        let frames=rows(&s.db,Operation::Rewind,vec![],current)?;
        let clips=clip_markers(&s.db,current)?;
        drop(s);
        let meetings=meeting_markers(&self.data.join("meetings"),current)?;
        check(current)?;
        Ok(json!({"frames":frames,"clips":clips,"meetings":meetings}))
    }

    /// Optional query embedding must come from the host's verified active index/model pair.
    pub fn search(&self,q:&str,since:Option<f64>,vector:Option<&[f32]>,current:Current<'_>)->Result<Value> {
        check(current)?;
        if q.trim().is_empty() {return Ok(json!([]));}
        if since.is_some_and(|s|!s.is_finite()) {return Err(AccessError::Invalid);}
        let since = since.filter(|time| *time != 0.0);
        let s=self.snapshot(current)?;
        let words:Vec<String>=q.split(|ch:char|!ch.is_alphanumeric() && ch!='_')
            .filter(|t|!t.is_empty()).map(|t|format!("\"{t}\"")).collect();
        let mut scores=HashMap::new();
        let mut snippets=HashMap::new();
        let mut order=Vec::new();
        if !words.is_empty() {
            for join in [" AND "," OR "] {
                for row in rows(&s.db,Operation::Matches,vec![words.join(join).into(),json!(since)],current)? {
                    let id=row[0].as_i64().ok_or(AccessError::Unavailable)?;
                    if let std::collections::hash_map::Entry::Vacant(e)=snippets.entry(id) {
                        e.insert(row[1].as_str().unwrap_or("").to_owned());
                        scores.insert(id,1.0/(60+order.len()) as f64);
                        order.push(id);
                    }
                }
                if order.len()>=10 {break;}
            }
        }
        let mut semantic=Vec::new();
        if let Some(query)=vector {
            if !query.is_empty() && query.iter().all(|v|v.is_finite()) {
                let mut best:Vec<(i64,f64)>=Vec::new();
                let mut n=0usize;
                visit(&s.db,Request{op:Operation::Vectors,args:vec![json!(query.len()*4)]},|r,blob|{
                    if n%128==0 && !current() {return Err(Error::Cancelled);}
                    n+=1;
                    let (mut dot,mut norm)=(0.0,0.0);
                    for (x,bytes) in query.iter().zip(blob.chunks_exact(4)) {
                        let y=f32::from_le_bytes(bytes.try_into().unwrap()) as f64;
                        dot+=*x as f64*y; norm+=y*y;
                    }
                    if norm>1.00001 {dot/=norm.sqrt();}
                    if dot.is_finite() && dot>0.45 {
                        let pos=best.partition_point(|(_,v)|*v>=dot);
                        if pos<150 {
                            best.insert(pos,(r[0].as_i64().ok_or(Error::Database)?,dot));
                            best.truncate(150);
                        }
                    }
                    Ok(())
                })?;
                let mut ids:Vec<i64>=best.iter().map(|r|r.0).collect();
                if let Some(since)=since {
                    let times=rows(&s.db,Operation::Timestamps,vec![json!(ids).to_string().into()],current)?;
                    let times:HashMap<_,_>=times.iter().filter_map(|r|Some((r[0].as_i64()?,r[1].as_f64()?))).collect();
                    ids.retain(|id|times.get(id).is_some_and(|t|*t>=since));
                }
                ids.truncate(100); semantic=ids;
            }
        }
        for (rank,&id) in semantic.iter().enumerate() {
            if !scores.contains_key(&id) {order.push(id);}
            *scores.entry(id).or_insert(0.0)+=1.0/(60+rank) as f64;
        }
        order.sort_by(|a,b|scores[b].total_cmp(&scores[a]));
        order.truncate(40);
        let meta=rows(&s.db,Operation::SearchMeta,vec![json!(order).to_string().into()],current)?;
        let mut meta:HashMap<_,_>=meta.into_iter().filter_map(|r|Some((r[0].as_i64()?,r))).collect();
        let mut out=Vec::new();
        for id in order {
            let Some(row)=meta.remove(&id) else {continue};
            let snippet=snippets.get(&id).filter(|s|!s.is_empty()).cloned()
                .unwrap_or_else(||row[4].as_str().unwrap_or("").chars().take(220).collect());
            let kind=if snippets.contains_key(&id) {if semantic.contains(&id) {"both"} else {"keyword"}} else {"meaning"};
            out.push(json!({"id":id,"ts":row[1],"app":row[2],"title":row[3],"snippet":snippet,
                "score":(scores[&id]*100000.0).round()/100000.0,"match":kind}));
        }
        check(current)?;
        Ok(Value::Array(out))
    }
}

fn clip_markers(db:&Connection,current:Current<'_>)->Result<Vec<Value>> {
    let mut list=db.prepare("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('clips','clip_aliases')")?;
    let (mut clips,mut aliases)=(false,false);
    while list.step()?==Step::Row {
        if let Cell::Text(name)=list.column(0)? {clips|=name=="clips";aliases|=name=="clip_aliases";}
    }
    if !clips {return Ok(Vec::new());}
    let sql=if aliases {"SELECT id,ts,app FROM clip_aliases UNION ALL SELECT id,ts,app FROM clips c
        WHERE NOT EXISTS(SELECT 1 FROM clip_aliases a WHERE a.clip_id=c.id AND a.ts=c.ts AND a.app IS c.app) ORDER BY ts,id"}
        else {"SELECT id,ts,app FROM clips ORDER BY ts,id"};
    let mut stmt=db.prepare(sql)?;
    let mut out=Vec::new();
    while stmt.step()?==Step::Row {
        if out.len()%128==0 {check(current)?;}
        let ts=crate::scalar(stmt.column(1)?)?.as_f64().ok_or(AccessError::Unavailable)?;
        let rounded=format!("{ts:.1}").parse::<f64>().map_err(|_|AccessError::Unavailable)?;
        out.push(json!([crate::scalar(stmt.column(0)?)?,rounded,crate::scalar(stmt.column(2)?)?]));
    }
    Ok(out)
}

fn meeting_markers(dir:&Path,current:Current<'_>)->Result<Vec<Value>> {
    let _dir=match Pinned::open(dir,true,false) {Ok(p)=>p, Err(AccessError::Missing)=>return Ok(vec![]), Err(e)=>return Err(e)};
    let mut out=Vec::new();
    for entry in dir.read_dir().map_err(|_|AccessError::Unavailable)? {
        check(current)?;
        let path=entry.map_err(|_|AccessError::Unavailable)?.path();
        if path.extension().and_then(|e|e.to_str())!=Some("mtg") {continue;}
        let bytes=match Pinned::open(&path,false,true).and_then(|p|p.read(128*1024*1024)) { Ok(b)=>b,Err(_)=>continue };
        check(current)?;
        let Ok(raw)=Profile::History.unprotect(&bytes) else {continue};
        let Ok(m)=serde_json::from_slice::<Value>(&raw) else {continue};
        let (Some(id),Some(start))=(m["id"].as_str(),m["started"].as_f64()) else {continue};
        let title=m["title"].as_str().filter(|s|!s.is_empty()).unwrap_or("Meeting");
        out.push((start,json!({"id":id,"start":start,"end":start+m["duration"].as_f64().unwrap_or(0.0),"title":title})));
    }
    out.sort_by(|a,b|b.0.total_cmp(&a.0));
    Ok(out.into_iter().map(|(_,row)|row).collect())
}

