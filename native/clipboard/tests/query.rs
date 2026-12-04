use capy_clipboard::query::{self, Connection, Error, Manager};

fn fixture() -> Connection {
    let c = Connection::memory().unwrap();
    c.execute_batch("CREATE TABLE clips(id INTEGER PRIMARY KEY,ts REAL,app TEXT,title TEXT,text TEXT,
        pinned INTEGER,pin_order INTEGER,kind TEXT,pin_key TEXT,lookup TEXT);
        CREATE TABLE clip_aliases(id INTEGER PRIMARY KEY,clip_id INTEGER);
        CREATE TABLE clip_payloads(id INTEGER PRIMARY KEY,protected BLOB);
        INSERT INTO clips VALUES
            (1,1,'A','source','Quarterly Budget Review',1,1,'text','a','a quarterly budget review'),
            (2,5,NULL,NULL,'qbr',0,NULL,'text',NULL,'qbr'),
            (3,9,'A',NULL,'Quick brown rabbit',0,NULL,'text',NULL,'a quick brown rabbit'),
            (4,4,'A',NULL,'Sample image',0,NULL,'image',NULL,'sample image');
        INSERT INTO clip_aliases VALUES(45,4);
        INSERT INTO clip_payloads VALUES(4,x'0001');").unwrap();
    c
}

fn args(fields:&[(&str,&str)]) -> Result<Manager,Error> {
    Manager::parse(&fields.iter().map(|(k,v)|(k.to_string(),v.to_string())).collect::<Vec<_>>())
}

#[test]
fn pinned_and_exact_precede_fuzzy_and_offset_applies_once() {
    let c=fixture();
    let a=query::page(&c,&args(&[("q","qbr"),("limit","2")]).unwrap()).unwrap();
    assert_eq!(a["items"][0]["id"],1);
    assert_eq!(a["items"][1]["id"],2);
    assert_eq!(a["more"],true);
    let b=query::page(&c,&args(&[("q","qbr"),("limit","2"),("offset","2")]).unwrap()).unwrap();
    assert_eq!(b["items"][0]["id"],3);
    assert_eq!(b["more"],false);
}

#[test]
fn original_unicode_14_keys_and_literal_wildcards() {
    let c=fixture();
    let mut insert=c.prepare("INSERT INTO clips VALUES(11,1,NULL,NULL,'test',0,NULL,'text',NULL,?)").unwrap();
    // Combining-class reordering + composition, full fold, compatibility forms, Hangul and emoji.
    insert.bind_text(1,"\u{1e09} strasse ffi 가 \u{1f9ab} %_\\").unwrap();
    insert.step().unwrap();
    for q in ["C\u{301}\u{327}", "Straße","\u{fb03}","ＦＦＩ","\u{1100}\u{1161}","🦫", "%_\\"] {
        let page=query::page(&c,&args(&[("q",q)]).unwrap()).unwrap();
        assert_eq!(page["items"][0]["id"],11,"{q}");
    }
    for invalid in ["%", "_"] {
        let page=query::page(&c,&args(&[("q",invalid)]).unwrap()).unwrap();
        assert_eq!(page["items"].as_array().unwrap().len(),1);
    }
}

#[test]
fn bounded_arguments_and_alias_image_only() {
    for f in [vec![("id","0")],vec![("id","9223372036854775808")],vec![("offset","10001")],
        vec![("limit","201")],vec![("q","x"),("q","x")],vec![("source","external")],vec![("q","a\0b")]] {
        assert!(args(&f).is_err());
    }
    let c=fixture();
    let page=query::page(&c,&args(&[("id","45"),("q","missing")]).unwrap()).unwrap();
    assert_eq!(page["items"][0]["id"],4);
    assert_eq!(query::protected_image(&c,45).unwrap(),vec![0,1]);
    assert!(matches!(query::protected_image(&c,2),Err(Error::Missing)));
    for b in [vec![],vec![0;33],Vec::from(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR\xff\xff\xff\xff\x00\x00\x00\x02xxxxxxxxxxxxx")] {
        assert!(query::check_png(&b).is_err());
    }
}
