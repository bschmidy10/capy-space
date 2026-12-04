#![cfg(windows)]
// All clipboard and foreground observations are fixture values. Codecs operate only on memory.
use capy_clipboard::{formats::{Block,Consent,Format,WindowsFormat as W,PRIVACY_FLAGS},image::Raster,
    selected::{self,Source},transfer::{self,Fault,Item,Publisher,Request}, watch::{self,Foreground,Policy,Reader},Kind};
use capy_db::{Connection,Step,Value};
use serde_json::json;
use std::cell::{Cell,RefCell};

#[derive(Default)]
struct Port {open:bool,blocks:Vec<(W,Vec<u8>)>,opens:usize,empties:usize,puts:usize,fail:Option<usize>,stolen:bool}
impl Publisher for Port{
    type Allocation=Block;
    fn allocate(&self,b:Block)->transfer::Result<Block>{Ok(b)}
    fn open(&mut self)->bool{self.opens+=1;self.open=true;true}
    fn empty(&mut self)->bool{assert!(self.open);self.empties+=1;self.blocks.clear();true}
    fn put(&mut self,b:&mut Block)->bool{
        self.puts+=1;assert!(self.open);if self.fail==Some(self.puts){return false;}
        self.blocks.push((std::mem::replace(&mut b.format,W::Standard(0)),std::mem::take(&mut b.bytes)));true
    }
    fn close(&mut self)->bool{assert!(self.open);self.open=false;true}
    fn owner_matches(&self)->bool{!self.stolen}
    fn sequence(&self)->u32{91}
    fn retire(&mut self){assert!(!self.open);}
}
struct Input{formats:Vec<(Format,Vec<u8>)>,calls:RefCell<Vec<Format>>,permission:bool,open:bool}
impl Reader for Input{
    fn open(&mut self)->bool{self.open=true;true}
    fn close(&mut self)->bool{self.open=false;true}
    fn permission(&self)->transfer::Result<()>{assert!(self.open);if self.permission{Ok(())}else{Err(Fault::Denied)}}
    fn offered(&self,f:Format)->transfer::Result<bool>{Ok(self.formats.iter().any(|(k,_)|*k==f))}
    fn bytes(&self,f:Format,max:usize)->transfer::Result<Vec<u8>>{
        assert!(self.open);self.calls.borrow_mut().push(f);
        let v=&self.formats.iter().find(|(k,_)|*k==f).unwrap().1;
        assert!(v.len()<=max);Ok(v.clone())
    }
}
fn text(s:&str)->Item{Item{kind:Kind::Text,label:s.into(),payload:None}}
fn wide(s:&str)->Vec<u8>{s.encode_utf16().chain([0]).flat_map(u16::to_le_bytes).collect()}
fn input(formats:Vec<(Format,Vec<u8>)>)->Input{Input{formats,calls:RefCell::default(),permission:true,open:false}}
fn consent()->Consent{Consent{text:true,media:true,images:true}}
fn fg()->Foreground{Foreground{hwnd:15,pid:87,tid:3,birth:100,exe:r"C:\fixture\Slate.exe".into(),title:"Notebook".into()}}

#[test]
fn publication_markers_precede_data_and_failed_sets_are_cleared(){
    let item=text("Caf\u{e9} \u{1f34a}");
    let mut p=Port::default();
    assert_eq!(transfer::publish(&mut p,&item,false,||true),Ok(91));
    for (i,(name,value)) in PRIVACY_FLAGS.into_iter().enumerate(){assert_eq!(p.blocks[i],(W::Registered(name),value.to_le_bytes().to_vec()));}
    assert_eq!(p.blocks[4],(W::Standard(13),wide(&item.label)));
    for i in 1..=5 {
        let mut p=Port{fail:Some(i),..Port::default()};
        assert!(transfer::publish(&mut p,&item,false,||true).is_err());
        assert_eq!((p.empties,p.open,p.blocks.len()),(2,false,0));
    }
    let mut p=Port{stolen:true,..Port::default()};
    assert_eq!(transfer::publish(&mut p,&item,true,||true),Err(Fault::Changed));
}
#[test]
fn cancellation_before_open_inside_open_and_mid_publication(){
    for (deadline,opens,empties) in [(1,0,0),(3,1,0),(6,1,2)]{
        let calls=Cell::new(0);let mut p=Port::default();
        let result=transfer::publish(&mut p,&text("opal"),true,||{calls.set(calls.get()+1);calls.get()<deadline});
        assert_eq!(result,Err(Fault::Changed));assert_eq!((p.opens,p.empties,p.open),(opens,empties,false));assert!(p.blocks.is_empty());
    }
}
#[test]
fn excluded_markers_and_companion_secrets_prevent_media_reads(){
    for (excluded,ignore,history) in [(true,false,None),(false,true,None),(false,false,Some(&[0,0,0,0][..])),(false,false,Some(&[1][..]))]{
        assert!(watch::marker(excluded,ignore,history).is_err());
    }
    let mut p=input(vec![(Format::UnicodeText,wide("password = fictitious")),(Format::Png,vec![7])]);
    p.permission=false;
    assert_eq!(watch::snapshot(&mut p,consent(),||true),Err(Fault::Denied));
    assert!(p.calls.borrow().is_empty());
    p.permission=true;
    assert_eq!(watch::snapshot(&mut p,consent(),||true),Err(Fault::Denied));
    assert_eq!(*p.calls.borrow(),vec![Format::UnicodeText]);
    let mut p=input(vec![(Format::UnicodeText,wide("sample"))]);
    let mut disabled=consent();disabled.text=false;disabled.media=false;disabled.images=false;
    assert_eq!(watch::snapshot(&mut p,disabled,||true),Err(Fault::Denied));assert!(p.calls.borrow().is_empty());
    let n=Cell::new(0);
    assert_eq!(watch::snapshot(&mut p,consent(),||{n.set(n.get()+1);n.get()<5}),Err(Fault::Changed));
    assert!(!p.open);
}
#[test]
fn png_dib_fallback_alpha_and_inert_html(){
    let raster=Raster{width:2,height:1,bgra:vec![8,42,66,255,0,0,0,0]};
    let png=raster.png().unwrap();
    let mut p=input(vec![(Format::Png,b"invalid".to_vec()),(Format::MimePng,png.clone())]);
    let item=watch::snapshot(&mut p,consent(),||true).unwrap();
    assert_eq!(*p.calls.borrow(),vec![Format::Png,Format::MimePng]);
    assert_eq!((item.kind,item.label.as_str()),(Kind::Image,"Image \u{b7} 2 \u{d7} 1"));
    let blocks=item.blocks(false).unwrap();assert_eq!(blocks[4].format,W::Registered("PNG"));assert_eq!(blocks[5].format,W::Standard(8));
    let dib=capy_clipboard::image::decode(Format::Dib,&blocks[5].bytes).unwrap();
    assert_eq!(dib.bgra,[8,42,66,255,255,255,255,255]);
    assert_eq!(item.blocks(true).unwrap()[4].format,W::Standard(13));
    for (html,kind) in [("<b>Ink</b>",Kind::Rich),("<b style=\"color:red\">Ink</b>",Kind::Text)]{
        let mut p=input(vec![(Format::Html,capy_clipboard::html::windows_html(html.as_bytes())),(Format::UnicodeText,wide("Ink"))]);
        let item=watch::snapshot(&mut p,consent(),||true).unwrap();
        assert_eq!(item.kind,kind);
        if kind==Kind::Rich{assert_eq!(item.blocks(false).unwrap()[4].format,W::Registered("HTML Format"));}
    }
}
#[test]
fn source_owner_policy_and_skip_sequences(){
    let f=fg();let default=Policy::parse(&json!({}),&json!({})).unwrap();assert!(default.admits(&f));
    assert!(!default.consent().images);
    assert!(!watch::owner_is_source(&f,(0,f.pid)));assert!(!watch::owner_is_source(&f,(f.hwnd,200)));
    for (cfg,state) in [(json!({"exclude_processes":["SLATE.EXE"]}),json!({})),(json!({"exclude_title_keywords":["note"]}),json!({})),
        (json!({"clipboard_history":false}),json!({})),(json!({}),json!({"paused":true}))] {
        assert!(!Policy::parse(&cfg,&state).unwrap().admits(&f));
    }
    assert!(Policy::parse(&json!({"clipboard_images":1}),&json!({})).is_err());
    let mut browser=f.clone();browser.exe="msedge.exe".into();assert!(!default.admits(&browser));
    let mut s=watch::SkipNext::default();assert!(s.arm(0).is_err());s.arm(21).unwrap();
    for n in [21,21,22,22]{assert!(s.consume(n));}
    assert!(!s.consume(23));s.arm(u32::MAX).unwrap();assert!(s.consume(1));assert!(!s.consume(2));
}

fn fixture()->Connection{
    let db=Connection::memory().unwrap();
    db.execute_batch("PRAGMA trusted_schema=OFF;
        CREATE TABLE clips(id INTEGER PRIMARY KEY,ts REAL,app TEXT,title TEXT,text TEXT,emb BLOB,
            kind TEXT,digest BLOB UNIQUE,lookup TEXT,pinned INTEGER DEFAULT 0,legacy INTEGER DEFAULT 0,cost INTEGER DEFAULT 1);
        CREATE TABLE clip_aliases(id INTEGER PRIMARY KEY,clip_id INTEGER);
        CREATE TABLE clip_payloads(id INTEGER PRIMARY KEY,protected BLOB);
        CREATE VIRTUAL TABLE clips_fts USING fts5(text,app,content='clips',content_rowid='id');
        CREATE TRIGGER clip_alias_delete AFTER DELETE ON clips BEGIN DELETE FROM clip_aliases WHERE clip_id=old.id; END;
        CREATE TRIGGER clip_payload_delete AFTER DELETE ON clips BEGIN DELETE FROM clip_payloads WHERE id=old.id; END;
        CREATE TRIGGER clips_ad AFTER DELETE ON clips WHEN old.kind='text' BEGIN
            INSERT INTO clips_fts(clips_fts,rowid,text,app) VALUES('delete',old.id,old.text,old.app); END;
        CREATE TRIGGER clips_ai AFTER INSERT ON clips WHEN new.kind='text' BEGIN
            INSERT INTO clips_fts(rowid,text,app) VALUES(new.id,new.text,new.app); END;
        CREATE TRIGGER clips_au AFTER UPDATE OF app,text ON clips WHEN old.kind='text'
            AND (new.app IS NOT old.app OR new.text IS NOT old.text) BEGIN
            INSERT INTO clips_fts(clips_fts,rowid,text,app) VALUES('delete',old.id,old.text,old.app);
            INSERT INTO clips_fts(rowid,text,app) VALUES(new.id,new.text,new.app); END;").unwrap();
    db
}
fn scalar(db:&Connection,sql:&str)->Value{let mut q=db.prepare(sql).unwrap();assert_eq!(q.step().unwrap(),Step::Row);q.column(0).unwrap()}
#[test]
fn capture_alias_copy_result_and_model_source_use_only_selected_item(){
    let mut db=fixture();
    let mut p=input(vec![(Format::UnicodeText,wide("inkstone"))]);
    let item=watch::snapshot(&mut p,consent(),||true).unwrap();
    assert_eq!(selected::retain(&mut db,&item,"Slate","Notebook",2.,||true,|_|panic!()).unwrap(),1);
    db.execute_batch("INSERT INTO clip_aliases VALUES(30,1)").unwrap();
    let k=selected::identify(&db,30).unwrap();
    assert_eq!(k.canonical,1);
    assert!(matches!(selected::source(&db,&k,|_|panic!()).unwrap(),Source::Text(s) if s=="inkstone"));
    let mut port=Port::default();
    assert_eq!(selected::copy(&mut db,transfer::parse("/api/clips/30/copy",b"{}").unwrap(),&mut port,4.,||true,|_|panic!()).unwrap(),91);
    assert_eq!(port.blocks.last().unwrap().1,wide("inkstone"));
    assert_eq!(selected::copy(&mut db,transfer::parse("/api/clips/30/copy-result",br#"{"text":"violet"}"#).unwrap(),&mut port,5.,||true,|_|panic!()).unwrap(),91);
    assert_eq!(port.blocks.last().unwrap().1,wide("violet"));
    assert_eq!(scalar(&db,"SELECT ts FROM clips"),Value::Real(4.));
    assert_eq!(scalar(&db,"SELECT count(*) FROM clips"),Value::Integer(1));
    let mut denied=Port{fail:Some(3),..Port::default()};
    assert!(selected::copy(&mut db,Request::Copy(30,false),&mut denied,9.,||true,|_|panic!()).is_err());
    assert_eq!(scalar(&db,"SELECT ts FROM clips"),Value::Real(4.));
    db.execute_batch("DELETE FROM clips WHERE id=1").unwrap();
    assert!(selected::identify(&db,30).is_err());
}
#[test]
fn file_attachment_uses_only_basenames_and_revoked_writes_roll_back(){
    let mut db=fixture();
    let files=Item{kind:Kind::Files,label:"orange.txt".into(),payload:Some(br#"["C:\\synthetic\\orange.txt"]"#.to_vec())};
    let n=Cell::new(0);
    assert!(selected::retain(&mut db,&files,"Slate","Unused",7.,||{n.set(n.get()+1);n.get()<4},|b|Ok(b.to_vec())).is_err());
    assert_eq!(scalar(&db,"SELECT count(*) FROM clips"),Value::Integer(0));
    let id=selected::retain(&mut db,&files,"Slate","Unused",7.,||true,|b|Ok(b.iter().map(|v|v^23).collect())).unwrap();
    let k=selected::identify(&db,id).unwrap();
    assert!(matches!(selected::source(&db,&k,|_|panic!("must never decrypt file list for model")).unwrap(),Source::Text(s) if s=="orange.txt"));
    let mut p=Port::default();
    assert!(selected::copy(&mut db,Request::CopyResult(id,"fixture".into()),&mut p,8.,||true,|_|panic!()).is_err());
    assert_eq!(p.opens,0);
    selected::copy(&mut db,Request::Copy(id,false),&mut p,8.,||true,|b|Ok(b.iter().map(|v|v^23).collect())).unwrap();
    assert_eq!(p.blocks[4].0,W::Standard(15));
    assert_eq!(p.blocks.last().unwrap().1,wide(r"C:\synthetic\orange.txt"));
    db.execute_batch("UPDATE clips SET text='C:/unexpected/path'").unwrap();
    assert!(selected::source(&db,&k,|_|panic!()).is_err());
}
#[test]
fn strict_copy_and_skip_contracts(){
    for (p,b) in [("/api/clips/0/copy","{}"),("/api/clips/1/copy","{\"plain\":1}"),("/api/clips/1/copy-result","[]"),
        ("/api/clips/skip-next","{\"sequence\":3}"),("/api/clips/1/copy","{\"plain\":false,\"plain\":true}")]{
        assert!(transfer::parse(p,b.as_bytes()).is_err());
    }
    assert!(matches!(transfer::parse("/api/clips/skip-next",b"{}").unwrap(),Request::Skip));
}
