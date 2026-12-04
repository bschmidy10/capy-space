use capy_clipboard::formats::*;
use capy_clipboard::{retention::{self, Row}, storage_digest, valid_image_dimensions, Kind, MAX_TEXT};

fn text_block(text: &str) -> Vec<u8> {
    text.encode_utf16().chain([0]).flat_map(u16::to_le_bytes).collect()
}

fn drop_block(paths: &[&str], wide: bool) -> Vec<u8> {
    let mut out = vec![0; 20];
    out[0] = 20;
    out[16] = u8::from(wide);
    let names = paths.join("\0") + "\0\0";
    if wide { out.extend(names.encode_utf16().flat_map(u16::to_le_bytes)); }
    else { out.extend(names.as_bytes()); }
    out
}

// Test double for the full app policy. Production callers must provide their actual screen.
fn permit(text: &str) -> bool { !text.contains("SYNTHETIC_PRIVATE") }
fn consent() -> Consent { Consent { text: true, media: true, images: true } }

fn from_block(fmt: Format, data: &[u8]) -> Result<Clip, Error> {
    capture(consent(), Markers::default(), &[fmt], |_,_| Ok(data.to_vec()), || true, permit)
}

fn hex(bytes: [u8; 32]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

#[test]
fn storage_hashes_match_python() {
    let block = "a".repeat(47);
    let vectors: &[(Kind, &str, &[u8], &str)] = &[
        (Kind::Text, "Résumé 🎨", b"", "12f235a8ce72352f035c074588584f0470d120c88ce974758eb10eddd0f4e0c7"),
        (Kind::Text, &block, b"", "0a8e8c140d91d71155b0a0a382d9822dc5307d5150635b22204299637b03592d"),
        (Kind::Rich, "Indigo", b"<b>Indigo</b>", "b638cca59330ee954f1eb462e4ad418ddeb78d21bc8210641fab1b24708366a6"),
        (Kind::Image, "Image", b"\x89PNG\r\n\x1a\nfixture", "1e6b17b1beb796fdc997c593f877c2c1cdbbfc707ad48b52b0e523de4c9da08b"),
    ];
    for &(k, text, payload, expected) in vectors {
        assert_eq!(hex(storage_digest(k,text,payload).unwrap()), expected);
    }
}

#[test]
fn files_round_trip_matches_python_bytes_and_privacy_flags() {
    let paths = [r"C:\fixture\Crème.txt", r"\\synthetic.invalid\fixture\notes.md"];
    let data = drop_block(&paths, true);
    let clip = from_block(Format::FileDrop, &data).unwrap();
    assert_eq!(clip.kind(), Kind::Files);
    assert_eq!(clip.storage_text(), "Crème.txt\nnotes.md");
    assert_eq!(clip.text(), paths.join("\n"));
    let payload = clip.payload().unwrap();
    assert_eq!(std::str::from_utf8(&payload).unwrap(), r#"["C:\\fixture\\Crème.txt", "\\\\synthetic.invalid\\fixture\\notes.md"]"#);
    assert_eq!(hex(storage_digest(clip.kind(), &clip.storage_text(), &payload).unwrap()),
               "32d6c560679fdfd711699d6415e53f26bd6488f0297290701a4bac1121256d1a");
    for plain in [false, true] {
        let blocks = clip.restore(plain,true,permit).unwrap();
        for (i,(name,value)) in PRIVACY_FLAGS.iter().enumerate() {
            assert_eq!(blocks[i].format, WindowsFormat::Registered(name));
            assert_eq!(blocks[i].bytes, value.to_le_bytes());
        }
        assert_eq!(blocks.len(), if plain { 5 } else { 6 });
        if !plain { assert_eq!(blocks[4].format,WindowsFormat::Standard(15));assert_eq!(blocks[4].bytes,data); }
        let text = blocks.last().unwrap();
        assert_eq!(text.format, WindowsFormat::Standard(13));
        assert_eq!(text.bytes, text_block(clip.text()));
    }
    assert!(matches!(clip.restore(false,false, |_| panic!("screened after denial")), Err(Error::Disabled)));
    assert!(matches!(clip.restore(false,true, |_| false),Err(Error::Sensitive)));
}

#[test]
fn rehydrate_legacy_payload_and_reject_unbound_labels() {
    let json = br#"["C:\\fixture\\Cr\u00e8me.txt","D:/Orange.txt"]"#;
    let text = "C:\\fixture\\Crème.txt\nD:/Orange.txt";
    let item = Clip::from_entry(Kind::Files,text,Some(json),true,permit).unwrap();
    assert_eq!(item.storage_text(),"Crème.txt\nOrange.txt");
    let native = item.restore(false,true,permit).unwrap();
    assert_eq!(native[4].bytes,drop_block(&[r"C:\fixture\Crème.txt","D:/Orange.txt"],true));
    for payload in [b"not JSON".as_slice(),br#"["relative"]"#,br#"{"files":[]}"#,b"[]"] {
        assert!(Clip::from_entry(Kind::Files,text,Some(payload),true,permit).is_err());
    }
    assert!(matches!(Clip::from_entry(Kind::Files,"Orange.txt",Some(json),true,permit),Err(Error::InvalidDrop)));
    assert!(matches!(Clip::from_entry(Kind::Files,"safe",Some(json),false, |_| panic!("screened")),Err(Error::Disabled)));
    assert!(matches!(Clip::from_entry(Kind::Text,"SYNTHETIC_PRIVATE",None,true,permit),Err(Error::Sensitive)));
    assert!(matches!(Clip::from_entry(Kind::Text,"safe",Some(b"extra"),true,permit),Err(Error::InvalidText)));
}

#[test]
fn unicode_requires_terminator_valid_units_and_screen() {
    let text = "🎨".repeat(MAX_TEXT / 2);
    let clip = from_block(Format::UnicodeText,&text_block(&text)).unwrap();
    assert_eq!(clip.storage_text(),text);
    assert!(clip.payload().is_none());
    for (raw,reason) in [
        (text_block(&(text + "x")), Error::TooLong),
        (vec![65,0], Error::TooLong), (vec![0,216,0,0], Error::InvalidText),
        (text_block("\u{1c} \t"), Error::InvalidText), (text_block("SYNTHETIC_PRIVATE"),Error::Sensitive),
    ] { assert_eq!(from_block(Format::UnicodeText,&raw).err(),Some(reason)); }
    let clip = from_block(Format::UnicodeText,&[65,0,0,0,3,4,5]).unwrap();
    assert_eq!(clip.text(),"A");
}

#[test]
fn hdrop_case_boundaries_and_ansi() {
    let legal = [r"D:/fixture/alpha.txt"];
    let ansi = from_block(Format::FileDrop,&drop_block(&legal,false)).unwrap();
    assert_eq!(ansi.text(),legal[0]);
    for path in ["relative",r"\\?\C:\xx",r"\\.\pipe\xx",r"C:\a\..\b",r"Z:\file:stream",r"\\only",r"C:\bad*"] {
        assert_eq!(from_block(Format::FileDrop,&drop_block(&[path],true)).err(),Some(Error::InvalidPath));
    }
    let mut truncated = drop_block(&legal,true);
    truncated.pop();
    assert_eq!(from_block(Format::FileDrop,&truncated).err(),Some(Error::InvalidDrop));
    let mut bad_offset = drop_block(&legal,true);
    bad_offset[0]=21;
    assert_eq!(from_block(Format::FileDrop,&bad_offset).err(),Some(Error::InvalidDrop));
    let mut padding = drop_block(&legal,false);
    padding.extend(b"hidden");
    assert_eq!(from_block(Format::FileDrop,&padding).err(),Some(Error::InvalidDrop));
    assert!(from_block(Format::FileDrop,&drop_block(&[legal[0];128],true)).is_ok());
    assert!(from_block(Format::FileDrop,&drop_block(&[legal[0];129],true)).is_err());
}

#[test]
fn legacy_and_independent_image_consent() {
    let media = Sinks {on_item:true, allow_media:true, ..Default::default()};
    assert!(media.delivery().image_to_item);
    assert!(!Sinks {allow_images:Some(false), ..media}.delivery().image_to_item);
    let dual = Sinks {on_image:true, allow_images:Some(false), ..media}.delivery();
    assert!(dual.image_to_item);
    assert!(!dual.image_to_image_sink);
    let isolated = Sinks {on_text:true, on_image:true, allow_images:Some(true), ..Default::default()}.delivery();
    assert!(isolated.image_to_image_sink && isolated.companion_to_text && isolated.consent.text);
    assert!(!isolated.image_to_item || isolated.consent.media);
    let disabled = Sinks {on_text:true, allow_text:Some(false), ..Default::default()}.delivery();
    assert!(!disabled.consent.text && !disabled.consent.media && !disabled.consent.images);
}

#[test]
fn capture_gates_before_sources_and_at_dispatch() {
    use Format::*;
    let denied = [
        (Markers{exclude_monitor:true,..Default::default()}, Error::Excluded),
        (Markers{viewer_ignore:true,..Default::default()}, Error::Excluded),
        (Markers{history:HistoryFlag::Unreadable,..Default::default()}, Error::UnreadablePermission),
        (Markers{history:HistoryFlag::Data(&[1,0,0]),..Default::default()}, Error::UnreadablePermission),
        (Markers{history:HistoryFlag::Data(&[0;4]),..Default::default()}, Error::Excluded),
        (Markers{history:HistoryFlag::Data(&[2,0,0,0]),..Default::default()}, Error::Excluded),
    ];
    for (markers, reason) in denied {
        let clip = capture(consent(),markers,&[UnicodeText], |_,_| panic!("read"), || true, |_| panic!("screen"));
        assert_eq!(clip.err(),Some(reason));
    }
    let allow = Markers{history:HistoryFlag::Data(&[1,0,0,0,99]),..Default::default()};
    assert_eq!(preferred(Consent::default(), allow, &[UnicodeText]),Err(Error::Disabled));
    assert_eq!(preferred(consent(),allow,&[Png,FileDrop]),Ok(FileDrop));
    assert_eq!(preferred(consent(),allow,&[MimeJpeg,Dib,Png,Html,UnicodeText]),Ok(Png));
    let images_only = Consent{images:true,..Default::default()};
    assert_eq!(preferred(images_only,allow,&[Png,FileDrop,UnicodeText]),Err(Error::NoFormat));
    assert_eq!(capture(consent(),allow,&[Html,UnicodeText],|_,_| panic!("read"),||true,permit).err(),Some(Error::NeedsCodec(Html)));
    let clip = capture(consent(),allow,&[UnicodeText, FileDrop],|fmt,_| {
        assert_eq!(fmt, UnicodeText); Ok(text_block("SYNTHETIC_PRIVATE companion"))
    },||true,permit);
    assert_eq!(clip.err(),Some(Error::Sensitive));
    let mut checks=0;
    let clip=capture(consent(),allow,&[FileDrop],|_,_|Ok(drop_block(&[r"C:\fixture.txt"],true)),||{
        checks+=1; checks<3
    },permit);
    assert_eq!(clip.err(),Some(Error::Changed));
}

#[test]
fn storage_minimizes_metadata_and_hashes_original_payload() {
    use capy_clipboard::{storage::prepare, MAX_PAYLOAD, MAX_PNG};
    let old = br#"["C:\\PrivateFixtureDirectory\\Cr\u00e8me.txt","D:/Orange.txt"]"#;
    let record = prepare(Kind::Files,"file copy",Some(old),Some("private title"),true,permit).unwrap();
    assert_eq!(record.text,"Crème.txt\nOrange.txt");
    assert_eq!(record.title,None);
    assert_eq!(record.payload,Some(old.as_slice()));
    assert_eq!(record.digest,storage_digest(Kind::Files,&record.text,old).unwrap());
    assert_eq!(prepare(Kind::Text,"note",None,Some("window"),true,permit).unwrap().title,Some("window"));
    assert!(prepare(Kind::Text,"note",Some(b""),None,true,permit).is_err());
    assert!(prepare(Kind::Files,"note",Some(br#"["C:\\SYNTHETIC_PRIVATE\\x"]"#),None,true,permit).is_err());
    assert!(prepare(Kind::Rich,"note",Some(&vec![0;MAX_PAYLOAD+1]),None,true,permit).is_err());
    assert!(prepare(Kind::Image,"image",Some(b"X"),None,true,permit).is_err());
    let mut image=vec![0;MAX_PNG+1];
    image[..8].copy_from_slice(b"\x89PNG\r\n\x1a\n");
    assert!(prepare(Kind::Image,"image",Some(&image),None,true,permit).is_err());
    assert!(prepare(Kind::Image,"image",Some(&image[..MAX_PAYLOAD+1]),None,true,permit).is_ok());
}

#[test]
fn retention_counts_new_rows_only_and_includes_protected_bytes() {
    let row=Row{id:1,ts:8.0,pinned:false,legacy:false,cost:10,protected_bytes:5};
    let rows=[row,Row{id:2,..row},Row{id:3,ts:7.0,..row},Row{id:4,legacy:true,..row},
        Row{id:5,pinned:true,..row}];
    assert_eq!(retention::prune(&rows,3,30).unwrap(),vec![3]);
    assert_eq!(retention::prune(&rows,1,100).unwrap(),vec![1,3]);
    assert_eq!(retention::prune(&rows,9,14).unwrap(),vec![2,1,3]);
    assert_eq!(retention::expire(&rows,8.0).unwrap(),vec![3]);
    assert_eq!(retention::expire(&rows,9.0).unwrap(),vec![1,2,3,4]);
    assert!(retention::prune(&[Row{ts:f64::NAN,..row}],1,0).is_err());
    assert_eq!(retention::row_cost(Kind::Text,"🎨","x\n🎨",Some("X"),None),3152+4+6+1);
    assert!(valid_image_dimensions(16384,1536));
    assert!(!valid_image_dimensions(16384,1537));
    assert!(!valid_image_dimensions(u32::MAX,u32::MAX));
}
