use super::{Event, Reply, Task};
use std::{collections::HashMap, panic::{catch_unwind, AssertUnwindSafe}, sync::{LazyLock, Mutex}, sync::atomic::{AtomicU64, Ordering}};

type Gate = extern "C" fn() -> i32;
type Sink = extern "C" fn(*const u8, usize) -> i32;
struct Owned { gate: Gate, task: Task }
static TASKS: LazyLock<Mutex<HashMap<u64, Owned>>> = LazyLock::new(|| Mutex::new(HashMap::new()));
static NEXT: AtomicU64 = AtomicU64::new(1);

#[no_mangle]
pub extern "C" fn capy_transcript_open_v1(caption: u32, sources: u32, gate: Option<Gate>) -> u64 {
    catch_unwind(|| {
        let Some(gate) = gate else { return 0 };
        if caption > 1 || gate() != 1 { return 0; }
        let Ok(task) = Task::new(caption==1,sources) else { return 0; };
        let Ok(mut rows)=TASKS.lock() else {return 0;};
        if rows.len()>=16 {return 0;}
        let id=NEXT.fetch_add(1,Ordering::Relaxed);
        rows.insert(id,Owned{gate,task}); id
    }).unwrap_or(0)
}

#[no_mangle]
pub extern "C" fn capy_transcript_close_v1(id:u64) {
    if let Ok(mut rows)=TASKS.lock() {rows.remove(&id);}
}

/// The host serializes apply/close for one handle and keeps the gate alive until close.
/// Both callbacks are synchronous. Do not retain either borrowed byte buffer.
#[no_mangle]
pub unsafe extern "C" fn capy_transcript_apply_v1(id:u64, data:*const u8, len:usize, sink:Option<Sink>) -> i32 {
    let code = catch_unwind(AssertUnwindSafe(|| -> Result<(),i32> {
        let gate=TASKS.lock().map_err(|_|-1)?.get(&id).ok_or(-2)?.gate;
        if gate()!=1 {return Err(-2);}
        let sink=sink.ok_or(-1)?;
        if data.is_null() || len==0 || len>128*1024 {return Err(-1);}
        let input=unsafe {std::slice::from_raw_parts(data,len)};
        let command:Event=serde_json::from_slice(input).map_err(|_|-1)?;
        let payload={
            let mut all=TASKS.lock().map_err(|_|-1)?;
            let owned=all.get_mut(&id).ok_or(-2)?;
            match owned.task.apply(command).map_err(|_|-1)? {
                Reply::Encrypted(bytes)=>bytes,
                Reply::Json(value)=>serde_json::to_vec(&value).map_err(|_|-1)?,
            }
        };
        if gate()!=1 {return Err(-2);}
        if sink(payload.as_ptr(),payload.len())!=1 {return Err(-3);}
        Ok(())
    })).unwrap_or(Err(-1));
    if let Err(code)=code {capy_transcript_close_v1(id);return code;}
    0
}
