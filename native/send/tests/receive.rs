use capy_send::names::{name_key,safe_name};
use capy_send::offer::{address,digest_hex,file_specs,parse_offer,port,Invalid,MAX_FILE};
use capy_send::session::{Peer,Session};
use capy_send::transfer::{Stream,TransferError as E};
use serde_json::json;
use sha2::{Sha256,Digest};
use std::collections::BTreeMap;
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64,Ordering};
use std::time::{Duration,Instant};

#[test]
fn address_ports_and_windows_names() {
    for ip in ["127.0.0.1","127.1.0.0","10.0.0.1","172.16.0.1","172.31.255.255","192.168.0.0"] {
        assert_eq!(address(ip).unwrap().to_string(),ip);
    }
    for ip in ["::1","localhost","0.0.0.0","169.254.1.1","172.32.0.0","127.00.0.1"] {
        assert!(address(ip).is_err());
    }
    assert_eq!(port("00001"),Ok(1));assert_eq!(port("65535"),Ok(65535));
    for p in ["000000","65536","0","+1","๑"," 53"] {assert!(port(p).is_err());}
    for name in ["../a","A:B","file.",".part","CONIN$.txt","Lpt².log","COM9 .doc","a\u{200d}b",
                 "a\u{e000}","a\u{378}","A\\b",""] {assert!(!safe_name(name),"{name:?}");}
    for (a,b) in [("Straße","STRASSE"),("Crème","Cre\u{300}me"),("각","각"),
                  ("α\u{301}\u{327}","α\u{327}\u{301}"),("ﬂood","flood")] {
        assert_eq!(name_key(a).unwrap(),name_key(b).unwrap());
    }
    assert!(safe_name(&"é".repeat(100)));
    assert!(!safe_name(&"é".repeat(101)));
}

#[test]
fn strict_offer_limits_collisions_and_optional_digest() {
    let body=json!({"info":{"protocol":"https","alias":"Fixture","version":"2.٢","fingerprint":"ignored"},
        "files":{"a":{"id":"a","fileName":"É.txt","size":0,"sha256":null}}});
    let parsed=parse_offer(&serde_json::to_vec(&body).unwrap(), |_| false).unwrap();
    assert_eq!(parsed.alias,"Fixture");assert_eq!(parsed.files["a"].sha256(),None);
    let mut files=body["files"].clone();
    assert!(matches!(file_specs(&files, |s|s=="É.txt"),Err(Invalid::Name)));
    files["b"]=json!({"id":"b","size":1,"fileName":"E\u{301}.TXT"});
    assert!(matches!(file_specs(&files, |_|false),Err(Invalid::Duplicate)));
    files["b"]["fileName"]=json!("second");
    files["b"]["size"]=json!(MAX_FILE);files["a"]["size"]=json!(1);
    assert!(matches!(file_specs(&files, |_|false),Err(Invalid::Size)));
    files["b"]["size"]=json!(true);
    assert!(matches!(file_specs(&files, |_|false),Err(Invalid::Size)));
    let mut many=serde_json::Map::new();
    for i in 0..33 {
        many.insert(i.to_string(),json!({"id":i.to_string(),"size":0,"fileName":i.to_string()}));
    }
    assert!(matches!(file_specs(&many.into(), |_|false),Err(Invalid::Count)));
    let escaped=br#"{"info":{"alias":"one","\u0061lias":"two"},"files":{}}"#;
    assert!(matches!(parse_offer(escaped, |_|false),Err(Invalid::Json)));
    assert!(digest_hex(&"AB".repeat(32)).is_ok());assert!(digest_hex(&"+0".repeat(32)).is_err());
}

#[test]
fn exact_stream_and_digest_are_single_use() {
    let expected=Sha256::digest(b"sample").into();
    let mut s=Stream::new(6,Some(expected)).unwrap();
    for part in [b"s".as_slice(),b"am",b"ple"] {s.update(part).unwrap();}
    assert_eq!(s.finish(),Ok(()));assert_eq!(s.finish(),Err(E::Invalid));
    let mut s=Stream::new(0,None).unwrap();
    assert_eq!(s.update(b"x"),Err(E::Invalid));assert_eq!(s.finish(),Err(E::Invalid));
    let mut s=Stream::new(6,Some(expected)).unwrap();
    s.update(b"sampl").unwrap();assert_eq!(s.finish(),Err(E::Invalid));
    let mut s=Stream::new(6,Some(expected)).unwrap();
    s.update(b"Sample").unwrap();assert_eq!(s.finish(),Err(E::Digest));
    assert!(Stream::new(MAX_FILE+1,None).is_err());
}

struct Inbox(PathBuf);
impl Inbox {
    fn new()->Self {
        static SERIAL:AtomicU64=AtomicU64::new(0);
        let root=std::env::temp_dir();
        loop {
            let path=root.join(format!("capy-send-test-{}-{}",std::process::id(),SERIAL.fetch_add(1,Ordering::Relaxed)));
            match fs::create_dir(&path) {
                Ok(())=>return Self(path),Err(e) if e.kind()==std::io::ErrorKind::AlreadyExists=>continue,Err(e)=>panic!("{e}"),
            }
        }
    }
}
impl Drop for Inbox {
    fn drop(&mut self) {
        for entry in fs::read_dir(&self.0).unwrap() {fs::remove_file(entry.unwrap().path()).unwrap();}
        fs::remove_dir(&self.0).unwrap();
    }
}

const SPACE:capy_send::offer::InboxUsage=capy_send::offer::InboxUsage{bytes:0,count:0,free:u64::MAX};

fn offer(inbox:&Inbox,now:Instant)->(Session,Peer,BTreeMap<String,String>) {
    let fingerprint=format!("{:x}",Sha256::digest(b"synthetic leaf A"));
    let peer=Peer::from_tls_der("127.0.0.1",b"synthetic leaf A").unwrap();
    assert!(peer==Peer::from_tls_fingerprint("127.0.0.1",&fingerprint).unwrap());
    let specs=json!({"f":{"id":"f","fileName":"Crème.txt","size":3,"sha256":format!("{:x}",Sha256::digest(b"abc"))},
                     "g":{"id":"g","fileName":"empty.txt","size":0}});
    let session=Session::new(peer.clone(),"sid".into(),file_specs(&specs, |_|false).unwrap(),inbox.0.clone(),now).unwrap();
    (session,peer,BTreeMap::from([("f".into(),"token-f".into()),("g".into(),"token-g".into())]))
}

#[test]
fn consent_binds_certificate_source_file_state_and_deadline() {
    let inbox=Inbox::new();let now=Instant::now();let (mut s,peer,tokens)=offer(&inbox,now);
    let other=Peer::from_tls_der("127.0.0.1",b"synthetic leaf B").unwrap();
    let moved=Peer::from_tls_der("127.0.0.2",b"synthetic leaf A").unwrap();
    assert!(s.begin(&peer,"sid","f","token-f",now).is_err());
    assert_eq!(s.accept("bad",&tokens,now,SPACE),Err(E::Conflict));
    let (mut stale,_,_)=offer(&inbox,now);
    assert_eq!(stale.accept("sid",&tokens,now+Duration::from_secs(90),SPACE),Err(E::Conflict));
    assert_eq!(stale.accept("sid",&tokens,now,SPACE),Err(E::Conflict));
    s.accept("sid",&tokens,now,SPACE).unwrap();
    for (p,id,tok) in [(&other,"sid","token-f"),(&moved,"sid","token-f"),(&peer,"other","token-f"),(&peer,"sid","token-g")] {
        assert!(s.begin(p,id,"f",tok,now).is_err());
    }
    assert_eq!(s.cancel(&other,"sid",now),Err(E::Denied));
    let mut pending=s.begin(&peer,"sid","f","token-f",now).unwrap();
    assert!(s.begin(&peer,"sid","f","token-f",now).is_err());
    assert_eq!(s.chunk(&mut pending,b"a",now+Duration::from_secs(120)),Err(E::Conflict));
    assert!(s.finish(pending,now+Duration::from_secs(121)).is_err());
    assert_eq!(fs::read_dir(&inbox.0).unwrap().count(),0);
}

#[test]
fn retry_atomic_no_replace_and_parallel_files() {
    let inbox=Inbox::new();let now=Instant::now();let (mut s,peer,tokens)=offer(&inbox,now);
    s.accept("sid",&tokens,now,SPACE).unwrap();
    let empty=s.begin(&peer,"sid","g","token-g",now).unwrap();
    for (bytes,code) in [(b"ab".as_slice(),E::Invalid),(b"xyz",E::Digest)] {
        let mut u=s.begin(&peer,"sid","f","token-f",now).unwrap();
        s.chunk(&mut u,bytes,now).unwrap();assert_eq!(s.finish(u,now),Err(code));
    }
    let dest=inbox.0.join("Crème.txt");
    let mut u=s.begin(&peer,"sid","f","token-f",now).unwrap();
    s.chunk(&mut u,b"abc",now).unwrap();fs::write(&dest,b"existing fixture").unwrap();
    assert_eq!(s.finish(u,now),Err(E::Conflict));assert_eq!(fs::read(&dest).unwrap(),b"existing fixture");
    fs::remove_file(&dest).unwrap();
    let mut u=s.begin(&peer,"sid","f","token-f",now).unwrap();
    s.chunk(&mut u,b"abc",now).unwrap();s.finish(u,now).unwrap();
    assert!(s.begin(&peer,"sid","f","token-f",now).is_err());s.finish(empty,now).unwrap();
    assert_eq!(fs::read(dest).unwrap(),b"abc");assert_eq!(fs::read_dir(&inbox.0).unwrap().count(),2);
}

#[test]
fn approval_checks_capacity_and_existing_targets() {
    use capy_send::offer::{FREE_RESERVE,MAX_INBOX,MAX_COUNT,InboxUsage};
    let inbox=Inbox::new();let now=Instant::now();let (mut s,_,tokens)=offer(&inbox,now);
    for usage in [InboxUsage{free:FREE_RESERVE+2,..SPACE},InboxUsage{bytes:MAX_INBOX-2,..SPACE},
                  InboxUsage{count:MAX_COUNT-1,..SPACE},InboxUsage{bytes:u64::MAX,..SPACE}] {
        assert_eq!(s.accept("sid",&tokens,now,usage),Err(E::Conflict));
    }
    let dest=inbox.0.join("Crème.txt");
    fs::write(&dest,b"existing fixture").unwrap();
    assert_eq!(s.accept("sid",&tokens,now,SPACE),Err(E::Conflict));
    assert_eq!(fs::read(&dest).unwrap(),b"existing fixture");
    fs::remove_file(dest).unwrap();
    s.accept("sid",&tokens,now,InboxUsage{bytes:MAX_INBOX-3,count:MAX_COUNT-2,free:FREE_RESERVE+3}).unwrap();
}

#[test]
fn withdrawn_ticket_cannot_publish_in_new_session() {
    let inbox=Inbox::new();let now=Instant::now();let (mut old,peer,t)=offer(&inbox,now);
    old.accept("sid",&t,now,SPACE).unwrap();
    let mut u=old.begin(&peer,"sid","f","token-f",now).unwrap();
    old.chunk(&mut u,b"abc",now).unwrap();old.cancel(&peer,"sid",now).unwrap();
    let (mut new,_,t)=offer(&inbox,now);new.accept("sid",&t,now,SPACE).unwrap();
    let _fresh=new.begin(&peer,"sid","f","token-f",now).unwrap();
    assert_eq!(new.finish(u,now),Err(E::Conflict));assert!(!inbox.0.join("Crème.txt").exists());
}
