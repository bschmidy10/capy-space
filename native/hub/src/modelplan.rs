//! Resolve the existing Capy model and power preferences without changing either.
use super::{installed_file, Installed};
use serde_json::Value;
use std::{io, path::{Path, PathBuf}};

fn invalid() -> io::Error { io::Error::other("unsupported local model settings") }

#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) enum Plan {
    Cpu { threads: usize, speculative: bool },
    Genie { power: String, spec: String, keepalive: u32 },
}

impl Plan {
    pub(super) fn cpu() -> Self {
        let cpus = std::thread::available_parallelism().map(usize::from).unwrap_or(4);
        Self::Cpu { threads: cpus.saturating_sub(2).max(2), speculative: false }
    }
    pub(super) fn attribution(&self) -> (&'static str, &'static str, Value) {
        match self {
            Self::Cpu { threads, speculative } =>
                ("llamacpp", "CPU", serde_json::json!({"--threads":threads,"-ngl":0,"--spec-type":if *speculative {"ngram-simple"} else {"none"}})),
            Self::Genie { power, spec, keepalive } =>
                ("geniex", "NPU", serde_json::json!({"--power-mode":power,"--spec-type":spec,"--keepalive":keepalive,"--vit-compute":"CPU"})),
        }
    }
}

const POWER: &[&str] = &["burst","sustained_high_performance","high_performance","balanced",
                          "low_balanced","high_power_saver","power_saver","low_power_saver"];

fn text<'a>(v:&'a Value, key:&str, default:&'a str) -> io::Result<&'a str> {
    v.get(key).map_or(Ok(default), |v| v.as_str().ok_or_else(invalid))
}
fn boolean(v:&Value, key:&str, default:bool) -> io::Result<bool> {
    v.get(key).map_or(Ok(default), |v| v.as_bool().ok_or_else(invalid))
}
fn number(v:&Value, key:&str, default:u32) -> io::Result<u32> {
    v.get(key).map_or(Ok(default), |v| v.as_u64().and_then(|n| n.try_into().ok()).ok_or_else(invalid))
}

#[derive(Clone, Copy)]
pub(super) struct Supply { ac:bool, percent:Option<u8> }
fn supply() -> Supply {
    #[repr(C)]
    #[derive(Default)]
    struct Status { ac:u8, flag:u8, percent:u8, saver:u8, life:u32, full:u32 }
    #[link(name="kernel32")] extern "system" { fn GetSystemPowerStatus(status:*mut Status)->i32; }
    let mut s = Status::default();
    let ok = unsafe { GetSystemPowerStatus(&mut s) } != 0;
    Supply { ac: !ok || s.ac != 0 || matches!(s.flag,128|255), percent:(ok && s.percent<=100).then_some(s.percent) }
}

pub(super) fn genie_path() -> io::Result<PathBuf> {
    #[link(name="shell32",kind="raw-dylib")] extern "system" { fn SHGetFolderPathW(hwnd:usize, folder:i32, token:usize, flags:u32, out:*mut u16)->i32; }
    let mut path=[0u16;260];
    if unsafe { SHGetFolderPathW(0, 0x1c, 0, 0, path.as_mut_ptr()) } != 0 {return Err(invalid());}
    let end=path.iter().position(|&v|v==0).ok_or_else(invalid)?;
    use std::{ffi::OsString,os::windows::ffi::OsStringExt};
    Ok(PathBuf::from(OsString::from_wide(&path[..end])).join("GenieX CLI/geniex.exe"))
}

fn snapdragon() -> bool {
    use std::sync::OnceLock;
    static FOUND:OnceLock<bool>=OnceLock::new();
    *FOUND.get_or_init(|| {
        #[link(name="advapi32",kind="raw-dylib")] extern "system" {
            fn RegGetValueW(key:isize, sub:*const u16, name:*const u16, flags:u32, ty:*mut u32, data:*mut u16, size:*mut u32)->i32;
        }
        let wide=|s:&str| s.encode_utf16().chain(Some(0)).collect::<Vec<_>>();
        let sub=wide(r"HARDWARE\DESCRIPTION\System\CentralProcessor\0");
        let name=wide("ProcessorNameString");
        let mut buf=[0u16;512];
        let mut size=1024;
        if unsafe {RegGetValueW(-2147483646,sub.as_ptr(),name.as_ptr(),2,std::ptr::null_mut(),buf.as_mut_ptr(),&mut size)} != 0 { return false; }
        let cpu=String::from_utf16_lossy(&buf).to_ascii_lowercase();
        cpu.contains("snapdragon") || cpu.contains("hexagon")
    })
}

pub(super) fn artifacts() -> io::Result<(PathBuf,PathBuf)> {
    let cache=std::env::home_dir().ok_or_else(invalid)?.join(".cache/geniex/models/local/capy-chat-vl");
    Ok((cache.join(capy_model::ARTIFACT),cache.join("capy-chat-mmproj-Q8_0.gguf")))
}

fn select(cfg:&Value, power:&Value, battery:Supply, qualcomm:bool, cpu_ready:bool) -> io::Result<Plan> {
    if !cfg.is_object() || !power.is_object() || !boolean(cfg,"llm_autostart",true)?
        || text(cfg,"llm_model",capy_model::MODEL)? != capy_model::MODEL
        || !matches!(text(cfg,"llm_url","http://127.0.0.1:18181/v1")?,
                     "http://127.0.0.1:18181/v1"|"http://localhost:18181/v1"|"http://127.0.0.1:18181/v1/"|"http://localhost:18181/v1/") {return Err(invalid());}
    let want = text(cfg,"llm_backend","auto")?;
    if !matches!(want,"auto"|"geniex"|"llamacpp") {return Err(invalid());}
    let mut mode = text(power,"mode","windows")?;
    if !matches!(mode,"windows"|"custom"|"performance"|"balanced"|"efficiency"|"saver") {return Err(invalid());}
    if !battery.ac && !matches!(mode,"windows"|"custom") && boolean(power,"step_down",true)? {
        if let Some(p) = battery.percent {
            if u32::from(p)<=number(power,"step_critical",15)? {mode="saver";}
            else if mode!="saver" && u32::from(p)<=number(power,"step_low",40)? {mode="efficiency";}
        }
    }
    let fast = boolean(cfg,"llm_fast_cpu",true)? && cpu_ready;
    let auto_cpu = fast && ((battery.ac && !matches!(mode,"efficiency"|"saver")) || mode=="performance");
    if want=="llamacpp" || want=="auto" && (!qualcomm || auto_cpu) {
        let Plan::Cpu {threads,..}=Plan::cpu() else {unreachable!()};
        return Ok(Plan::Cpu {threads,speculative:boolean(cfg,"llamacpp_spec",false)?});
    }
    if !qualcomm {return Err(invalid());}
    let clock=match mode {
        "custom"=>text(&power["custom"],"npu","burst")?,
        "saver" if !battery.ac=>"power_saver",
        "efficiency" if !battery.ac=>"balanced",
        _=>"burst",
    };
    let spec=text(cfg,"llm_spec","ngram-simple")?;
    if !POWER.contains(&clock) || !matches!(spec,"none"|"ngram-simple"|"ngram-map-k"|"ngram-map-k4v"|"ngram-mod"|"ngram-cache") {return Err(invalid());}
    let keepalive=if let Some(decimal)=cfg.get("llm_keepalive").and_then(Value::as_str) {
        if !decimal.bytes().all(|b|b.is_ascii_digit()) {return Err(invalid());}
        decimal.parse().map_err(|_|invalid())?
    } else {number(cfg,"llm_keepalive",14400)?};
    Ok(Plan::Genie {power:clock.into(),spec:spec.into(),keepalive})
}

fn managed_port_in_table(table:&[u8]) -> io::Result<bool> {
    let count=u32::from_ne_bytes(table.get(..4).ok_or_else(invalid)?.try_into().unwrap()) as usize;
    let rows=table.get(4..4+count.checked_mul(20).ok_or_else(invalid)?).ok_or_else(invalid)?;
    Ok(rows.chunks_exact(20).any(|row| {
        let port=u16::from_be_bytes([row[8],row[9]]);
        port==18181 && (row[4]==127 || row[4..8]==[0;4])
    }))
}

// Read only IPv4 listeners, without opening the production socket or querying user processes.
fn managed_port_occupied() -> io::Result<bool> {
    #[link(name="iphlpapi",kind="raw-dylib")] extern "system" {
        fn GetExtendedTcpTable(table:*mut u8,size:*mut u32,sort:i32,family:u32,class:u32,reserved:u32)->u32;
    }
    let mut buf=Vec::new();
    let mut size=0;
    for _ in 0..4 {
        let data=if buf.is_empty(){std::ptr::null_mut()} else {buf.as_mut_ptr()};
        match unsafe {GetExtendedTcpTable(data,&mut size,0,2,0,0)} {
            0=>return managed_port_in_table(buf.get(..size as usize).ok_or_else(invalid)?),
            122 if (4..=4*1024*1024).contains(&size)=>buf.resize(size as usize,0),
            _=>break,
        }
    }
    Err(io::Error::other("could not verify local model availability"))
}

pub(super) fn available_for_genie() -> io::Result<()> {
    if managed_port_occupied()? {return Err(io::ErrorKind::ResourceBusy.into());}
    Ok(())
}

pub(super) fn verify_descriptor(path:&Path) -> io::Result<()> {
    installed_file(path)?;
    let raw=super::super::installed::read_bounded(path,64*1024)?;
    let cfg: Value=serde_json::from_slice(&raw)?;
    if cfg["ModelType"]!="vlm" || cfg["PluginId"]!="llama_cpp"
        || cfg["ModelFile"]["Q4_0"]["Name"]!=capy_model::ARTIFACT || cfg["ModelFile"]["Q4_0"]["Downloaded"]!=true
        || cfg["MMProjFile"]["Name"]!="capy-chat-mmproj-Q8_0.gguf" || cfg["MMProjFile"]["Downloaded"]!=true
        || cfg["TokenizerFile"]["Name"]!="" || !cfg["ExtraFiles"].as_array().is_some_and(Vec::is_empty) {
        return Err(invalid());
    }
    Ok(())
}

pub(super) fn for_host(host:&Installed) -> io::Result<Plan> {
    use super::super::installed::read_bounded;
    let read = |p:&Path| -> io::Result<Value> {
        let bytes=read_bounded(p,1024*1024)?;
        Ok(serde_json::from_slice(bytes.strip_prefix(&[0xef,0xbb,0xbf]).unwrap_or(&bytes))?)
    };
    let cfg=read(&host.root().join("config.json"))?;
    let power=match read(&host.root().join("data/power_modes.json")) {
        Err(e) if e.kind()==io::ErrorKind::NotFound=>serde_json::json!({}), other=>other?,
    };
    let genie=genie_path()?;
    let (model,projector)=artifacts()?;
    for (key,expected) in [("geniex_exe",&genie),("llm_gguf",&model),("llm_mmproj",&projector)] {
        if let Some(value)=cfg.get(key).filter(|v|!v.is_null()) {
            let p=value.as_str().ok_or_else(invalid)?;
            if !p.is_empty() && Path::new(p)!=expected {return Err(invalid());}
        }
    }
    if cfg.get("llama_gpu_dirs").is_some_and(|d| !d.is_null() && !d.as_array().is_some_and(Vec::is_empty)) {
        return Err(invalid()); // no implicit substitution for a requested GPU backend
    }
    let plan=select(&cfg,&power,supply(),snapdragon() && installed_file(&genie).is_ok(),
           installed_file(&host.root().join("bin/llama-server.exe")).is_ok() && installed_file(&model).is_ok())?;
    if matches!(plan,Plan::Genie{..}) { available_for_genie()?; }
    Ok(plan)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn reserved_listener_is_detected_without_connecting() {
        let mut table=vec![0;24];
        table[..4].copy_from_slice(&1u32.to_ne_bytes());
        table[8]=127;
        table[12..14].copy_from_slice(&18181u16.to_be_bytes());
        assert!(managed_port_in_table(&table).unwrap());
        table[8]=192;
        assert!(!managed_port_in_table(&table).unwrap());
        assert!(managed_port_in_table(&table[..12]).is_err());
    }

    #[test]
    fn agrees_with_python_policy_vectors() {
        let rows:Vec<Value>=serde_json::from_str(include_str!("../../model/fixtures/backend-policy.json")).unwrap();
        for r in rows {
            let supply=Supply{ac:r["ac"].as_bool().unwrap(),percent:r["percent"].as_u64().map(|v|v as u8)};
            let p=select(&r["config"],&r["power"],supply,r["qualcomm"].as_bool().unwrap(),r["cpu_ready"].as_bool().unwrap()).unwrap();
            let (backend,_,settings)=p.attribution();
            assert_eq!(backend,r["backend"].as_str().unwrap(),"{}",r["name"]);
            if backend=="geniex" {
                assert_eq!(settings["--power-mode"],r["clock"]);
                assert_eq!(settings["--spec-type"],r["config"].get("llm_spec").cloned().unwrap_or(json!("ngram-simple")));
                assert_eq!(settings["--keepalive"],r["config"].get("llm_keepalive").cloned().unwrap_or(json!(14400)));
            }
        }
    }

    #[test]
    fn rejects_untrusted_or_unsupported_settings() {
        let supply=Supply{ac:false,percent:Some(80)};
        for cfg in [json!({"llm_backend":"lmstudio"}),json!({"llm_model":"remote/alternative"}),
                    json!({"llm_url":"https://example.invalid/v1"}),json!({"llm_url":"http://127.0.0.1:1234/v1"}),
                    json!({"llm_autostart":false}),json!({"llm_spec":"draft-model"}),json!({"llm_keepalive":-1})] {
            assert!(select(&cfg,&json!({}),supply,true,true).is_err());
        }
        assert_eq!(select(&json!({"llm_backend":"geniex","llm_keepalive":"90"}),&json!({}),supply,true,true).unwrap().attribution().2["--keepalive"],90);
        assert!(select(&json!({"llm_backend":"geniex"}),&json!({}),supply,false,true).is_err());
        assert!(select(&json!({}),&json!({"mode":"custom","custom":{"npu":"high --host"}}),supply,true,true).is_err());
    }
}
