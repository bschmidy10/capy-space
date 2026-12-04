use capy_shield::{text::{detect_structured, redact_for_review, MAX_CHARS, MAX_EXTRA_SPANS}, Error};
use serde::Deserialize;
use serde_json::{to_value, Value};

#[derive(Deserialize)]
struct Vector {
    case: String,
    text: String,
    hits: Value,
    extra: Vec<(usize, usize)>,
    result: Value,
}

#[test]
fn structured_source_spans_and_merged_output_match_python() {
    let cases: Vec<Vector> = serde_json::from_str(include_str!("text_spans.json")).unwrap();
    for v in cases {
        let hits = detect_structured(&v.text).unwrap();
        assert_eq!(to_value(hits).unwrap(), v.hits, "source offsets: {}", v.case);
        let redacted = redact_for_review(&v.text, &v.extra).unwrap();
        assert_eq!(to_value(redacted).unwrap(), v.result, "masked output: {}", v.case);
    }
}

#[derive(Deserialize)]
struct Corpus {
    case: String,
    text: String,
    spans: Vec<(usize,usize)>,
    expected: Value,
}

#[test]
fn all_detectors_match_actual_project_corpus_including_overlapping_offsets() {
    let cases: Vec<Corpus> = serde_json::from_str(include_str!("full_text_corpus.json")).unwrap();
    for case in cases {
        let mut spans: Vec<_> = capy_shield::text::detect_all(&case.text).unwrap().into_iter().map(|d|(d.start,d.end)).collect();
        spans.sort_unstable();
        assert_eq!(spans,case.spans,"source spans: {}",case.case);
        let masked=capy_shield::text::review_text(&case.text).unwrap();
        assert_eq!(to_value(masked).unwrap(),case.expected,"reviewed text: {}",case.case);
    }
}

#[test]
fn validates_character_limits_content_and_external_span_bounds() {
    let input = "🧭".repeat(MAX_CHARS);
    assert!(detect_structured(&input).unwrap().is_empty());
    let masked = redact_for_review(&input, &[(0, 1), (MAX_CHARS - 1, MAX_CHARS)]).unwrap();
    assert_eq!(masked.count, 2);
    assert_eq!(masked.text, format!("[redacted]{}[redacted]", "🧭".repeat(MAX_CHARS - 2)));
    for bad in [input + "x", "a\u{202e}b".into(), "x\u{85}y".into(),
                "🧩 DATA:application/test;x=y,hello".into(), "data:,x".into()] {
        assert_eq!(detect_structured(&bad), Err(Error::InvalidRequest));
    }
    for spans in [vec![(0, 3)], vec![(2, 1)], vec![(0, 0); MAX_EXTRA_SPANS + 1]] {
        assert_eq!(redact_for_review("🦦a", &spans), Err(Error::InvalidRequest));
    }
    assert_eq!(redact_for_review("[redacted]!?", &[(0, 12)]).unwrap().count, 0);
    for allowed in ["notdata:,x", "data:;,x", "public data:science"] {
        assert_eq!(redact_for_review(allowed, &[]).unwrap().text, allowed);
    }
}
