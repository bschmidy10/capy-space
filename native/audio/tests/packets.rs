use capy_audio::{run_with, Encoding, Error, Format, Packet, PacketSource, Source, Wake};
use std::{cell::Cell, collections::VecDeque, rc::Rc, time::Duration};

enum Step { Audio(Packet), Idle(u64), Error, Revoke, Stop }
struct Fixture {
    format: Format, steps: VecDeque<Step>, live: Rc<Cell<bool>>, dropped: Rc<Cell<bool>>,
}
impl Drop for Fixture {
    fn drop(&mut self) { self.dropped.set(true); }
}
impl PacketSource for Fixture {
    fn format(&self) -> Format { self.format }
    fn next_packet(&mut self, active: &mut dyn FnMut() -> bool) -> Result<Option<Packet>, Error> {
        match self.steps.front() {
            Some(Step::Idle(_)) | Some(Step::Stop) => Ok(None),
            Some(Step::Error) => Err(Error::Stream),
            _ => match self.steps.pop_front() {
                Some(Step::Audio(p)) => Ok(Some(p)),
                Some(Step::Revoke) => {
                    self.live.set(false);
                    assert!(!active());
                    self.live.set(true);
                    Ok(Some(Packet { frames: 1600, data: None, position: None, discontinuity: false }))
                }
                _ => panic!("unexpected read past fixture"),
            },
        }
    }
    fn wait(&mut self, maximum: Duration) -> Result<Wake, Error> {
        assert!(maximum <= Duration::from_millis(50));
        match self.steps.pop_front() {
            Some(Step::Idle(ms)) => Ok(Wake::Idle(Duration::from_millis(ms))),
            Some(Step::Stop) => { self.live.set(false); Ok(Wake::Ready) }
            _ => panic!("unexpected fixture wait"),
        }
    }
}

fn format(rate: u32) -> Format {
    Format { rate, channels: 1, encoding: Encoding::I16, valid_bits: 16 }
}

fn pcm(frames: usize, val: i16, position: u64, gap: bool) -> Step {
    Step::Audio(Packet { frames, data: Some(val.to_le_bytes().repeat(frames)), position: Some(position), discontinuity: gap })
}

fn exercise(source: Source, format: Format, mut steps: Vec<Step>) -> (Result<(), Error>, Vec<(Vec<i16>, bool)>) {
    steps.push(Step::Stop);
    let live = Rc::new(Cell::new(true));
    let dropped = Rc::new(Cell::new(false));
    let mut out = Vec::new();
    let result = run_with(source, || live.get(), |v, gap| { out.push((v.to_vec(), gap)); true },
        |_| Ok(Some(Fixture { format, steps: steps.into(), live: live.clone(), dropped: dropped.clone() })));
    assert!(dropped.get(), "session teardown must run on every exit");
    (result, out)
}

#[test]
fn denied_session_never_opens_an_endpoint() {
    assert_eq!(run_with::<Fixture>(Source::Microphone, || false, |_, _| panic!("unexpected audio"),
        |_| panic!("unexpected open")), Ok(()));
}

#[test]
fn revoked_owner_cannot_deliver_or_resume_a_buffered_packet() {
    let (result, out) = exercise(Source::Microphone, format(16000), vec![Step::Revoke, Step::Error]);
    result.unwrap();
    assert!(out.is_empty());
}

#[test]
fn packed_pcm_and_nonfinite_stereo_samples_are_handled() {
    let run = |encoding, channels, valid_bits, frame: &[u8], expected| {
        let f = Format { rate: 16000, channels, encoding, valid_bits };
        let p = Packet { frames: 1600, data: Some(frame.repeat(1600)), position: None, discontinuity: false };
        let (result, out) = exercise(Source::Loopback, f, vec![Step::Audio(p)]);
        result.unwrap();
        assert_eq!(out, vec![(vec![expected; 1600], false)]);
    };
    run(Encoding::U8, 1, 8, &[128], 0);
    run(Encoding::I24, 1, 24, &[0, 0, 128], -32768);
    run(Encoding::I32, 1, 24, &[255, 0, 0, 64], 16384);
    run(Encoding::F64, 2, 64, &[f64::NAN.to_le_bytes(), 1f64.to_le_bytes()].concat(), 16384);
}

#[test]
fn stereo_float_downmix_and_fractional_resampling_are_packet_independent() {
    let format = Format { rate: 44_100, channels: 2, encoding: Encoding::F32, valid_bits: 32 };
    let frames = (0..4410).map(|i| {
        let sample = if i % 7 < 3 { 0.75f32 } else { -0.25 };
        [sample.to_le_bytes(), 0.25f32.to_le_bytes()].concat()
    }).collect::<Vec<_>>();
    let from = |chunk| {
        let mut pos = 0;
        let packets = frames.chunks(chunk).map(|v| {
            let p = Packet { data: Some(v.concat()), frames: v.len(), position: Some(pos), discontinuity: false };
            pos += v.len() as u64;
            Step::Audio(p)
        }).collect();
        let (result, out) = exercise(Source::Loopback, format, packets);
        result.unwrap();
        assert_eq!((out.len(), out[0].0.len(), out[0].1), (1, 1600, false));
        out[0].0.clone()
    };
    let whole = from(4410);
    assert_eq!(from(73), whole);
    assert!(whole.iter().all(|x| (0..=16384).contains(x)));
    assert!(whole.iter().any(|x| *x != whole[0]));
}

#[test]
fn gap_flushes_prior_segment_and_resets_upsampling_history() {
    let (result, out) = exercise(Source::Microphone, format(8000),
        vec![pcm(100, -2000, 0, false), pcm(800, 2000, 400, false), pcm(800, 6000, 1200, true)]);
    result.unwrap();
    assert_eq!(out, vec![(vec![-2000; 200], false), (vec![2000; 1600], true), (vec![6000; 1600], true)]);
}

#[test]
fn silent_data_idle_loopback_and_resumed_segment() {
    let silent = Step::Audio(Packet { frames: 1600, data: None, position: Some(0), discontinuity: false });
    let (result, out) = exercise(Source::Loopback, format(16000),
        vec![silent, Step::Idle(50), Step::Idle(50), pcm(1600, 100, 3200, false)]);
    result.unwrap();
    assert_eq!(out, vec![(vec![0; 1600], false), (vec![0; 1600], false), (vec![100; 1600], true)]);
    assert!(exercise(Source::Microphone, format(16000), vec![Step::Idle(250)]).1.is_empty());
}

#[test]
fn malformed_packets_formats_and_device_loss_release_the_session() {
    let malformed = Packet { frames: 10, data: Some(vec![3]), position: None, discontinuity: false };
    assert_eq!(exercise(Source::Microphone, format(16000), vec![Step::Audio(malformed)]).0, Err(Error::Packet));
    assert_eq!(exercise(Source::Loopback, format(0), vec![]).0, Err(Error::Format));
    let (result, out) = exercise(Source::Microphone, format(16000), vec![pcm(32, 21, 0, false), Step::Error]);
    assert_eq!(result, Err(Error::Stream));
    assert!(out.is_empty());
}

#[test]
fn stop_on_first_callback_discards_remaining_samples_in_the_same_packet() {
    let dropped = Rc::new(Cell::new(false));
    let live = Rc::new(Cell::new(true));
    let mut calls = 0;
    run_with(Source::Microphone, || true, |v, _| { calls += 1; assert_eq!(v.len(), 1600); false },
        |_| Ok(Some(Fixture { format: format(16000), steps: vec![pcm(4800, 7, 0, false)].into(),
                              dropped: dropped.clone(), live }))).unwrap();
    assert!(dropped.get());
    assert_eq!(calls, 1);
}
