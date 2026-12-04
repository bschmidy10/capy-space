use super::*;
use std::io::Write;

const PHRASES: [&str; 10] = [
    "hey cappy", "hey capy", "hey cappy space", "hey capy space", "hi cappy",
    "okay cappy", "hey recall", "hey my recall", "okay recall", "hi recall",
];
const WAKE_ID: u64 = 2;
const THRESHOLD: f32 = 0.80;
const INPUT_CATEGORY: &str = r"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech\AudioInput";

fn inbox_input_token(id: &str) -> bool {
    let Some((prefix, name)) = id.rsplit_once('\\') else { return false };
    // Legacy System.Speech requests this category's default token. Never choose a
    // different microphone when the selected token cannot be bound by inbox SAPI.
    !name.is_empty() && !name.contains(['/', '\\']) && name != "." && name != ".."
        && (prefix.eq_ignore_ascii_case(&format!(r"{INPUT_CATEGORY}\TokenEnums\MMAudioIn"))
            || prefix.eq_ignore_ascii_case(&format!(r"{INPUT_CATEGORY}\Tokens")))
}

fn input(inbox: &Inbox) -> Result<ISpMMSysAudio, Failure> {
    let category: ISpObjectTokenCategory = inbox.sapi_class(&SpObjectTokenCategory)?;
    let key = wide(OsStr::new(INPUT_CATEGORY));
    unsafe {
        category.SetId(PCWSTR(key.as_ptr()), false).map_err(|_| Failure::Unavailable)?;
        let default = ComText(category.GetDefaultTokenId().map_err(|_| Failure::Unavailable)?);
        if !inbox_input_token(&default.string(2048)?) { return Err(Failure::Unavailable); }
        let token: ISpObjectToken = inbox.sapi_class(&SpObjectToken)?;
        token.SetId(PCWSTR::null(), PCWSTR(default.0.0), false).map_err(|_| Failure::Unavailable)?;
        let class = ComText(token.GetStringValue(w!("CLSID")).map_err(|_| Failure::Unavailable)?);
        if !class.string(64)?.eq_ignore_ascii_case("{CF3D2E50-53F2-11D2-960C-00C04F8EE628}") {
            return Err(Failure::Unavailable);
        }
        let audio: ISpMMSysAudio = inbox.sapi_class(&SpMMAudioIn)?;
        let binding: ISpObjectWithToken = audio.cast().map_err(|_| Failure::Unavailable)?;
        binding.SetObjectToken(&token).map_err(|_| Failure::Unavailable)?;
        Ok(audio)
    }
}

fn fixed_grammar(context: &ISpRecoContext) -> windows::core::Result<ISpRecoGrammar> {
    unsafe {
        let grammar = context.CreateGrammar(WAKE_ID)?;
        grammar.ResetGrammar(0x0409)?;
        let mut root = SPSTATEHANDLE::default();
        grammar.GetRule(w!("wake"), 1, (SPRAF_TopLevel.0 | SPRAF_Dynamic.0) as u32, true, &mut root)?;
        for phrase in PHRASES {
            let words = wide(OsStr::new(phrase));
            grammar.AddWordTransition(root, SPSTATEHANDLE::default(), PCWSTR(words.as_ptr()), w!(" "),
                                      SPWT_LEXICAL, 1.0, ptr::null())?;
        }
        grammar.Commit(0)?;
        grammar.SetRuleIdState(1, SPRS_ACTIVE)?;
        Ok(grammar)
    }
}

struct Phrase(*mut SPPHRASE);
impl Drop for Phrase {
    fn drop(&mut self) { unsafe { CoTaskMemFree(Some(self.0.cast())); } }
}

fn accepts(grammar: u64, confidence: f32) -> bool {
    grammar == WAKE_ID && (THRESHOLD..=1.0).contains(&confidence)
}

impl Session<'_> {
    /// Some(pcm) uses a finite in-memory stream and never looks up a physical device.
    pub fn listen(&self, pcm: Option<&[u8]>, mut out: impl Write) -> Result<(), Failure> {
        let source: IUnknown = if let Some(bytes) = pcm {
            audio_stream(self.inbox, bytes)?.into()
        } else {
            input(self.inbox)?.into()
        };
        unsafe { self.recognizer.SetInput(&source, pcm.is_none()) }.map_err(|_| Failure::Unavailable)?;
        let context = unsafe { self.recognizer.CreateRecoContext() }.map_err(|_| Failure::Unavailable)?;
        let other = configure(&context)?;
        let weighted: ISpRecoGrammar2 = other.cast().map_err(|_| Failure::Unavailable)?;
        unsafe { weighted.SetDictationWeight(0.3) }.map_err(|_| Failure::Unavailable)?;
        let _wake = fixed_grammar(&context).map_err(|_| Failure::Unavailable)?;
        unsafe { self.recognizer.SetRecoState(SPRST_ACTIVE_ALWAYS) }.map_err(|_| Failure::Failed)?;
        out.write_all(b"READY\n").and_then(|_| out.flush()).map_err(|_| Failure::Failed)?;
        events(&context, |result| {
            let phrase = Phrase(unsafe { result.GetPhrase() }.map_err(|_| Failure::Failed)?);
            let header = unsafe { phrase.0.as_ref() }.ok_or(Failure::Failed)?;
            let confidence = header.Base.Rule.SREngineConfidence;
            if accepts(header.Base.ullGrammarID, confidence) {
                let words = result_text(&result, 64)?;
                if let Some(known) = PHRASES.iter().find(|p| words.eq_ignore_ascii_case(p)) {
                    writeln!(out, "WAKE {confidence:.2} {known}").and_then(|_| out.flush()).map_err(|_| Failure::Failed)?;
                }
            }
            Ok(())
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requires_wake_grammar_and_finite_threshold_before_reading_words() {
        assert!(!accepts(1, 1.0));
        for score in [0.79999, 1.01, f32::NAN, f32::INFINITY] { assert!(!accepts(WAKE_ID, score)); }
        assert!(accepts(WAKE_ID, 0.80));
        assert!(accepts(WAKE_ID, 1.0));
    }

    #[test]
    fn requires_a_machine_audio_input_token() {
        assert!(inbox_input_token(&format!(r"{INPUT_CATEGORY}\TokenEnums\MMAudioIn\0")));
        for suffix in [r"Tokens\..", r"Tokens\a\b", r"TokenEnums\other\0", r"Tokens\"] {
            assert!(!inbox_input_token(&format!(r"{INPUT_CATEGORY}\{suffix}")));
        }
        assert!(!inbox_input_token(r"HKEY_CURRENT_USER\SOFTWARE\Microsoft\Speech\AudioInput\Tokens\mic"));
    }
}
