//! Read and publish exactly one selected clip. The caller pins the database and supplies original authority.
use crate::{fold, manager, query::Error, storage, transfer::{self, Fault, Item, Publisher, Request}, writer, Kind};
use capy_db::{Connection, Step, Value};

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Identity { pub canonical:i64, pub kind:Kind, digest:[u8;32] }

pub fn identify(db:&Connection, requested:i64)->Result<Identity,Error>{
    if requested<=0{return Err(Error::Arguments);}
    let mut q=db.prepare("SELECT id,kind,CASE WHEN length(digest)=32 THEN digest END FROM clips
        WHERE id=coalesce((SELECT clip_id FROM clip_aliases WHERE id=?1),?1)")?;
    q.bind_i64(1,requested)?;
    if q.step()?!=Step::Row{return Err(Error::Missing);}
    let (Value::Integer(canonical),Value::Text(k),Value::Blob(raw))=(q.column(0)?,q.column(1)?,q.column(2)?)else{return Err(Error::InvalidRow)};
    let kind=match k.as_str(){"text"=>Kind::Text,"rich"=>Kind::Rich,"files"=>Kind::Files,"image"=>Kind::Image,_=>return Err(Error::InvalidRow)};
    Ok(Identity{canonical,kind,digest:raw.try_into().map_err(|_|Error::InvalidRow)?})
}

fn label(db:&Connection,id:i64,limit:usize)->Result<String,Error>{
    let mut q=db.prepare("SELECT substr(text,1,?2) FROM clips WHERE id=?1")?;
    q.bind_i64(1,id)?;q.bind_i64(2,limit as i64+1)?;
    if q.step()?!=Step::Row{return Err(Error::Missing);}
    match q.column(0)?{Value::Text(s) if s.chars().count()<=limit=>Ok(s),Value::Text(_)=>Err(Error::TooLarge),_=>Err(Error::InvalidRow)}
}
fn envelope(db:&Connection,id:i64,max:usize)->Result<Vec<u8>,Error>{
    let mut q=db.prepare("SELECT CASE WHEN length(protected) BETWEEN 1 AND ?2 THEN protected END FROM clip_payloads WHERE id=?1")?;
    q.bind_i64(1,id)?;q.bind_i64(2,(max+65536) as i64)?;
    if q.step()?!=Step::Row{return Err(Error::Missing);}
    match q.column(0)?{Value::Blob(v)=>Ok(v),_=>Err(Error::TooLarge)}
}

pub enum Source {Text(String), Png(Vec<u8>)}
/// Caller holds a read transaction until this returns. Only images access a protected payload.
pub fn source(db:&Connection,key:&Identity,unprotect:impl FnOnce(&[u8])->Result<Vec<u8>,Error>)->Result<Source,Error>{
    if key.kind!=Kind::Image{
        let s=label(db,key.canonical,16_000)?;
        if key.kind==Kind::Files && s.lines().any(|line|line.contains(['/', '\\', ':'])||line==".."||line=="."){return Err(Error::InvalidRow);}
        if !transfer::allowed_text(&s){return Err(Error::InvalidRow);}
        return Ok(Source::Text(s));
    }
    let bytes=unprotect(&envelope(db,key.canonical,crate::MAX_PNG)?)?;
    if bytes.len()>crate::MAX_PNG{return Err(Error::TooLarge);}
    let tag=label(db,key.canonical,128)?;
    if crate::storage_digest(key.kind,&tag,&bytes)!=Some(key.digest){return Err(Error::InvalidRow);}
    let raster=crate::image::decode(crate::formats::Format::Png,&bytes).map_err(|_|Error::InvalidRow)?;
    if !raster.matches_label(&tag){return Err(Error::InvalidRow);}
    Ok(Source::Png(raster.model_png().map_err(|_|Error::InvalidRow)?))
}

#[derive(Debug)]
pub enum CopyError{Store(Error),Transfer(Fault)}
impl From<Error> for CopyError{fn from(e:Error)->Self{Self::Store(e)}}
impl From<capy_db::Error> for CopyError{fn from(_:capy_db::Error)->Self{Self::Store(Error::Database)}}
impl From<Fault> for CopyError{fn from(e:Fault)->Self{Self::Transfer(e)}}
fn check(current:&impl Fn()->bool)->Result<(),Fault>{if current(){Ok(())}else{Err(Fault::Changed)}}

pub fn copy(db:&mut Connection,cmd:Request,port:&mut impl Publisher,ts:f64,
    current:impl Fn()->bool, unprotect:impl FnOnce(&[u8])->Result<Vec<u8>,Error>)->Result<u32,CopyError>{
    check(&current)?;
    let (id,plain,answer)=match cmd {
        Request::Copy(id,plain)=>(id,plain,None),
        Request::CopyResult(id,s)=>(id,true,Some(s)),
        Request::Skip=>return Err(Error::Arguments.into()),
    };
    let tx=db.begin_immediate()?;
    check(&current)?;
    manager::verify_schema(&tx).map_err(|_|Error::Database)?;
    let key=identify(&tx,id)?;
    let touch=answer.is_none();
    let item=if let Some(s)=answer{
        if key.kind!=Kind::Text{return Err(Error::Arguments.into());}
        Item{kind:Kind::Text,label:s,payload:None}
    }else{
        let text=label(&tx,key.canonical,crate::MAX_TEXT)?;
        let payload=if key.kind==Kind::Text{None}else{
            let max=if key.kind==Kind::Image{crate::MAX_PNG}else{crate::MAX_PAYLOAD};
            let raw=envelope(&tx,key.canonical,max)?;
            check(&current)?;
            let bytes=unprotect(&raw)?;
            if bytes.len()>max{return Err(Error::TooLarge.into());}
            Some(bytes)
        };
        if crate::storage_digest(key.kind,&text,payload.as_deref().unwrap_or_default())!=Some(key.digest){return Err(Error::InvalidRow.into());}
        Item{kind:key.kind,label:text,payload}
    };
    if touch{
        let mut q=tx.prepare("UPDATE clips SET ts=?1 WHERE id=?2")?;
        q.bind_f64(1,ts)?;q.bind_i64(2,key.canonical)?;
        if q.step()?!=Step::Done || tx.changes()!=1{return Err(Error::Database.into());}
    }
    tx.execute_batch("PRAGMA busy_timeout=0")?;
    let sequence=transfer::publish(port,&item,plain,&current)?;
    check(&current)?;
    tx.commit()?;
    Ok(sequence)
}

pub fn retain(db:&mut Connection,item:&Item,app:&str,title:&str,ts:f64,current:impl Fn()->bool,
    protect:impl Fn(&[u8])->Result<Vec<u8>,writer::Error>)->Result<i64,CopyError>{
    check(&current)?;
    let record=storage::prepare(item.kind,&item.label,item.payload.as_deref(),Some(title),true,transfer::allowed_text).map_err(|_|Fault::Denied)?;
    let lookup=fold::key(&format!("{app}\n{}",record.text));
    let b=writer::Bindings{ts,app:Some(app),title:record.title,text:&record.text,kind:item.kind,digest:&record.digest,
        lookup:&lookup,max_rows:crate::retention::MAX_UNPINNED as i64,max_bytes:crate::retention::MAX_UNPINNED_BYTES as i64};
    db.execute_batch("PRAGMA main.secure_delete=ON")?;
    let tx=db.begin_immediate()?;
    check(&current)?;
    manager::verify_schema(&tx).map_err(|_|Error::Database)?;
    let result=writer::record_in_transaction(&tx,&b,||{
        if !current(){return Err(writer::Error::Protection);}
        protect(record.payload.ok_or(writer::Error::Protection)?)
    }).map_err(|_|Error::Database)?;
    if result.checkpoint{tx.execute_batch("INSERT INTO clips_fts(clips_fts) VALUES('optimize')")?;}
    tx.execute_batch("PRAGMA busy_timeout=0")?;
    check(&current)?;
    tx.commit()?;
    // Retry a previously busy writer checkpoint on the next authorized write.
    manager::checkpoint(db);
    Ok(result.id)
}
