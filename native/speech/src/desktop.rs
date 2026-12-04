use crate::{append_phrase, identity::{wide, Inbox, ENGINE, TOKEN}, Failure, MAX_TEXT};
use std::{ffi::OsStr, ptr};
use windows::{
    core::{w, GUID, HRESULT, Interface, IUnknown, PCWSTR, PWSTR},
    Win32::{
        Foundation::HGLOBAL,
        Media::{Audio::WAVEFORMATEX, Speech::*},
        System::Com::{
            CoGetTreatAsClass, CoInitializeEx, CoTaskMemFree, CoUninitialize, StructuredStorage::CreateStreamOnHGlobal,
            COINIT_MULTITHREADED, STREAM_SEEK_SET,
        },
    },
};

const WAVE_FORMAT_ID: GUID = GUID::from_u128(0xc31adbae_527f_4ff5_a230_f62bb61ff70c);

struct Apartment;
impl Drop for Apartment {
    fn drop(&mut self) { unsafe { CoUninitialize() } }
}

struct ComText(PWSTR);
impl ComText {
    fn string(&self, limit: usize) -> Result<String, Failure> {
        if self.0.is_null() { return Err(Failure::Failed); }
        // SAPI returns a NUL-terminated CoTaskMem string. Read only through the first NUL or bound.
        for length in 0..=limit {
            if unsafe { *self.0.0.add(length) } == 0 {
                return String::from_utf16(unsafe { std::slice::from_raw_parts(self.0.0, length) })
                    .map_err(|_| Failure::Failed);
            }
        }
        Err(Failure::Failed)
    }
}
impl Drop for ComText {
    fn drop(&mut self) { unsafe { CoTaskMemFree(Some(self.0.0.cast())); } }
}

fn audio_stream(inbox: &Inbox, pcm: &[u8]) -> Result<ISpStream, Failure> {
    let memory = unsafe { CreateStreamOnHGlobal(HGLOBAL::default(), true) }.map_err(|_| Failure::Failed)?;
    let mut written = 0;
    unsafe {
        memory.Write(pcm.as_ptr().cast(), pcm.len() as u32, Some(&mut written)).ok()
            .map_err(|_| Failure::Failed)?;
        if written as usize != pcm.len() { return Err(Failure::Failed); }
        memory.Seek(0, STREAM_SEEK_SET, None).map_err(|_| Failure::Failed)?;
    }
    let format = WAVEFORMATEX { wFormatTag: 1, nChannels: 1, nSamplesPerSec: 16_000,
                                nAvgBytesPerSec: 32_000, nBlockAlign: 2, wBitsPerSample: 16, cbSize: 0 };
    let stream: ISpStream = inbox.sapi_class(&SpStream)?;
    unsafe { stream.SetBaseStream(&memory, &WAVE_FORMAT_ID, &format) }.map_err(|_| Failure::Failed)?;
    Ok(stream)
}

fn bind(inbox: &Inbox, recognizer: &ISpRecognizer) -> Result<(), Failure> {
    let id = format!(r"HKEY_LOCAL_MACHINE\{TOKEN}");
    let id_w = wide(OsStr::new(&id));
    let token: ISpObjectToken = inbox.sapi_class(&SpObjectToken)?;
    unsafe {
        token.SetId(PCWSTR::null(), PCWSTR(id_w.as_ptr()), false).map_err(|_| Failure::Unavailable)?;
        inbox.verify_engine()?;
        let mut effective = GUID::zeroed();
        CoGetTreatAsClass(&ENGINE, &mut effective).ok().map_err(|_| Failure::Unavailable)?;
        if effective != ENGINE { return Err(Failure::Unavailable); }
        recognizer.SetRecognizer(&token).map_err(|_| Failure::Unavailable)?;
        let selected = recognizer.GetRecognizer().map_err(|_| Failure::Unavailable)?;
        let selected_id = ComText(selected.GetId().map_err(|_| Failure::Unavailable)?);
        if !selected_id.string(1024)?.eq_ignore_ascii_case(&id) { return Err(Failure::Unavailable); }
        // Instance property only. Verify that the selected engine accepts adaptation being disabled.
        recognizer.SetPropertyNum(w!("AdaptationOn"), 0).map_err(|_| Failure::Unavailable)?;
        let mut adaptation = -1;
        recognizer.GetPropertyNum(w!("AdaptationOn"), &mut adaptation).map_err(|_| Failure::Unavailable)?;
        if adaptation != 0 { return Err(Failure::Unavailable); }
    }
    Ok(())
}

fn events(context: &ISpRecoContext, mut recognized: impl FnMut(ISpRecoResult) -> Result<(), Failure>) -> Result<(), Failure> {
    loop {
        unsafe { context.WaitForNotifyEvent(1000) }.map_err(|_| Failure::Failed)?;
        loop {
            let mut event = SPEVENT::default();
            let mut fetched = 0;
            unsafe { context.GetEvents(1, &mut event, &mut fetched) }.map_err(|_| Failure::Failed)?;
            if fetched == 0 { break; }
            let kind = event._bitfield & 0xffff;
            let parameter = (event._bitfield as u32 >> 16) as i32;
            // GetEvents transfers the reference stored in an object-valued event.
            let object = if parameter == SPET_LPARAM_IS_OBJECT.0 && event.lParam.0 != 0 {
                Some(unsafe { IUnknown::from_raw(event.lParam.0 as *mut _) })
            } else { None };
            if kind == SPEI_RECOGNITION.0 {
                let result: ISpRecoResult = object.ok_or(Failure::Failed)?.cast().map_err(|_| Failure::Failed)?;
                recognized(result)?;
            } else if kind == SPEI_END_SR_STREAM.0 {
                HRESULT(event.lParam.0 as i32).ok().map_err(|_| Failure::Failed)?;
                return Ok(());
            }
        }
    }
}

pub struct Session<'a> {
    recognizer: ISpRecognizer,
    inbox: &'a Inbox,
    _apartment: Apartment, // Drop COM interfaces before uninitializing the worker apartment.
}

impl<'a> Session<'a> {
    pub fn open(inbox: &'a Inbox) -> Result<Self, Failure> {
        unsafe { CoInitializeEx(None, COINIT_MULTITHREADED).ok() }.map_err(|_| Failure::Unavailable)?;
        let apartment = Apartment;
        let recognizer: ISpRecognizer = inbox.sapi_class(&SpInprocRecognizer)?;
        bind(inbox, &recognizer)?;
        unsafe { recognizer.SetRecoState(SPRST_INACTIVE) }.map_err(|_| Failure::Failed)?;
        Ok(Self { recognizer, inbox, _apartment: apartment })
    }

    pub fn recognize(&self, pcm: &[u8]) -> Result<String, Failure> {
        let stream = audio_stream(self.inbox, pcm)?;
        unsafe { self.recognizer.SetInput(&stream, false) }.map_err(|_| Failure::Failed)?;
        let context = unsafe { self.recognizer.CreateRecoContext() }.map_err(|_| Failure::Unavailable)?;
        let grammar = configure(&context)?;
        unsafe { self.recognizer.SetRecoState(SPRST_ACTIVE_ALWAYS) }.map_err(|_| Failure::Failed)?;
        let mut text = String::new();
        events(&context, |result| append_phrase(&mut text, &result_text(&result, MAX_TEXT)?))?;
        drop(grammar);
        Ok(text)
    }
}

fn notifications(context: &ISpRecoContext) -> Result<(), Failure> {
    unsafe {
        context.SetAudioOptions(SPAO_NONE, ptr::null(), ptr::null()).map_err(|_| Failure::Failed)?;
        context.SetNotifyWin32Event().map_err(|_| Failure::Failed)?;
        // SPFEI includes both mandatory SAPI interest-mask check bits.
        let interest = (1u64 << SPEI_RESERVED1.0) | (1u64 << SPEI_RESERVED2.0)
            | (1u64 << SPEI_RECOGNITION.0) | (1u64 << SPEI_END_SR_STREAM.0);
        context.SetInterest(interest, interest).map_err(|_| Failure::Failed)?;
        Ok(())
    }
}

fn configure(context: &ISpRecoContext) -> Result<ISpRecoGrammar, Failure> {
    notifications(context)?;
    unsafe {
        let grammar = context.CreateGrammar(1).map_err(|_| Failure::Unavailable)?;
        grammar.LoadDictation(PCWSTR::null(), SPLO_STATIC).map_err(|_| Failure::Unavailable)?;
        grammar.SetDictationState(SPRS_ACTIVE).map_err(|_| Failure::Failed)?;
        Ok(grammar)
    }
}


fn result_text(result: &ISpRecoResult, limit: usize) -> Result<String, Failure> {
    let mut phrase = ComText(PWSTR::null());
    unsafe { result.GetText(u32::MAX, u32::MAX, true, &mut phrase.0, None) }.map_err(|_| Failure::Failed)?;
    phrase.string(limit)
}

mod wake;
