//! Host-owned inputs. On success return a single owned serialized result; the paired
//! destructor frees that exact allocation and no second SQLite read is required.
use super::*;
use std::{panic::catch_unwind,path::Path,ptr,slice,str};
struct Answer(Box<[u8]>);
unsafe fn input<'a>(p:*const u8,n:usize,max:usize)->Option<&'a str> {
    if p.is_null() || n>max {return None;}
    str::from_utf8(slice::from_raw_parts(p,n)).ok()
}
fn answer(f:impl FnOnce()->Option<Value>+std::panic::UnwindSafe)->*mut Answer {
    catch_unwind(||{let bytes=serde_json::to_vec(&f()?).ok()?;
        Some(Box::into_raw(Box::new(Answer(bytes.into_boxed_slice()))))}).ok().flatten().unwrap_or(ptr::null_mut())
}
#[no_mangle]
unsafe extern "C" fn capy_scorefeed_read_v1(dir:*const u8,n:usize,query:u32,day:*const u8,now:f64)->*mut Answer {
    answer(||{
        let path=Path::new(input(dir,n,131072)?);
        let mode=match query {0=>Query::Status,1=>Query::Games,_=>return None};
        if !now.is_finite(){return None;}
        read(path,mode,Day::parse(input(day,10,10)?)?,now,||true).ok()
    })
}
#[no_mangle]
unsafe extern "C" fn capy_scorefeed_observe_v1(body:*const u8,n:usize)->*mut Answer {
    answer(||{
        let mut data:Value=serde_json::from_str(input(body,n,2*1024*1024)?).ok()?;
        let league=League::parse(data["league"].as_str()?)?;
        let now=data["now"].as_i64()?;
        let previous=data["previous"].take();
        let games=data["games"].as_array_mut()?;
        if games.len()>100 || !previous.is_object(){return None;}
        for g in games.iter_mut(){
            let id=g["id"].as_str()?;
            let old=&previous[id];observe(g,old,league,now);
        }
        Some(data["games"].take())
    })
}
#[no_mangle]
unsafe extern "C" fn capy_scorefeed_bytes_v1(p:*const Answer,n:*mut usize)->*const u8 {
    if p.is_null() || n.is_null(){return ptr::null();}
    let bytes=&(*p).0;
    *n=bytes.len();bytes.as_ptr()
}
#[no_mangle]
unsafe extern "C" fn capy_scorefeed_free_v1(p:*mut Answer){if !p.is_null(){drop(Box::from_raw(p));}}
