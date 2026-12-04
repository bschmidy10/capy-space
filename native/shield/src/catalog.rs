use crate::{Error, Route};
use serde::{Deserialize, Serialize};

const DECISION: &str = "Give a short checklist for comparing options and documenting a decision.";

fn worksheet(plugin: &str, request: &str) -> Result<&'static str, Error> {
    Ok(match (plugin, request) {
        ("decision-review", "checklist") => DECISION,
        ("decision-review", "brief") => concat!(
            "Create a one-page decision brief template for an individual reviewer. Include the decision, ",
            "deadline, alternatives, weighted criteria, evidence, uncertainty, and a review date. ",
            "Show how to fill one criterion using a fictional choice between two meeting formats."
        ),
        ("decision-review", "workshop") => concat!(
            "Design a 30-minute workshop for choosing between alternatives. Give timed activities, ",
            "a silent scoring sheet, a way to record dissent, and a decision log with an owner and ",
            "review date. Use a fictional meeting-format decision to illustrate one scoring disagreement."
        ),
        ("data-reconciliation", "counts") => concat!(
            "Create a reconciliation worksheet for two fictional event tables. Include table grain, ",
            "unique keys, counts by date, duplicate keys, missing rows on each side, and acceptance ",
            "criteria. Give a three-row example that catches a duplicate hidden by equal total counts."
        ),
        ("data-reconciliation", "amounts") => concat!(
            "Create an amount reconciliation worksheet for two fictional order exports. Include currency, ",
            "units, rounding, refunds, joins, signed differences and an unexplained residual. ",
            "Work through one invented order where line-level and order-level rounding differ."
        ),
        ("quote-compare", "checklist") => concat!(
            "Give a short checklist for comparing two vendor quotes. Cover scope, total price and ",
            "currency, exclusions, delivery dates, payment terms, and warranty. Explain how to flag ",
            "missing terms, ambiguous units, and conditional prices. Use no real vendor or buyer."
        ),
        _ => return Err(Error::UnsupportedSelection),
    })
}

#[derive(Clone, Copy)]
pub(crate) enum Destination {
    Chat,
    Responses,
}

impl Destination {
    pub fn model(self) -> &'static str {
        match self {
            Self::Chat => "gpt-4.1-mini",
            Self::Responses => "gpt-5.3-codex",
        }
    }

    pub fn endpoint(self) -> &'static str {
        match self {
            Self::Chat => "https://api.openai.com/v1/chat/completions",
            Self::Responses => "https://api.openai.com/v1/responses",
        }
    }
}

fn default_model() -> String {
    Destination::Chat.model().to_owned()
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct PluginRequest {
    provider: String,
    #[serde(default = "default_model")]
    model: String,
    plugin: String,
    request: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct LibraryRequest {
    provider: String,
    #[serde(default = "default_model")]
    model: String,
    request: String,
}

// Struct field order mirrors capyshield._payload and is part of the visible wire.
#[derive(Serialize)]
struct Message {
    role: &'static str,
    content: &'static str,
}

#[derive(Serialize)]
struct Chat {
    model: &'static str,
    messages: [Message; 1],
    max_completion_tokens: u16,
    store: bool,
}

#[derive(Serialize)]
struct Reasoning {
    effort: &'static str,
}

#[derive(Serialize)]
struct Responses {
    model: &'static str,
    input: &'static str,
    max_output_tokens: u16,
    reasoning: Reasoning,
    store: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    tool_choice: Option<&'static str>,
}

pub(crate) fn prepare(route: Route, json: &[u8]) -> Result<(Destination, String), Error> {
    let (provider, model, prompt) = match route {
        Route::Plugins => {
            let request: PluginRequest = crate::parse(json)?;
            let text = worksheet(&request.plugin, &request.request)?;
            (request.provider, request.model, text)
        }
        Route::Shield => {
            let request: LibraryRequest = crate::parse(json)?;
            if request.request != "decision" {
                return Err(Error::UnsupportedSelection);
            }
            (request.provider, request.model, DECISION)
        }
    };
    if provider != "openai" {
        return Err(Error::UnsupportedSelection);
    }
    let target = match model.as_str() {
        "gpt-4.1-mini" => Destination::Chat,
        "gpt-5.3-codex" => Destination::Responses,
        _ => return Err(Error::UnsupportedSelection),
    };
    let wire = openai_wire(target, prompt, route)?;
    Ok((target, wire))
}

fn openai_wire(target: Destination, prompt: &'static str, route: Route) -> Result<String, Error> {
    match target {
        Destination::Chat => serde_json::to_string(&Chat {
            model: target.model(),
            messages: [Message { role: "user", content: prompt }],
            max_completion_tokens: 512,
            store: false,
        }),
        Destination::Responses => serde_json::to_string(&Responses {
            model: target.model(),
            input: prompt,
            max_output_tokens: 2048,
            reasoning: Reasoning { effort: "low" },
            store: false,
            tool_choice: (route == Route::Shield).then_some("none"),
        }),
    }.map_err(|_| Error::Unavailable)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct PluginSelection {
    plugin: String,
    request: String,
    provider: String,
    model: String,
    expected_prompt: String,
}

#[derive(Serialize)]
struct Claude<'a> {
    model: &'a str,
    messages: [Message; 1],
    max_tokens: u16,
}

#[derive(Serialize)]
struct Grok<'a> {
    model: &'a str,
    messages: [Message; 1],
    max_completion_tokens: u16,
    reasoning_effort: &'static str,
}

#[derive(Serialize)]
struct GeminiPart {
    text: &'static str,
}

#[derive(Serialize)]
struct GeminiContent {
    role: &'static str,
    parts: [GeminiPart; 1],
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct GenerationConfig {
    max_output_tokens: u16,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Gemini {
    contents: [GeminiContent; 1],
    generation_config: GenerationConfig,
}

// This ABI builds only a public plugin body. The app resolves its default model
// and supplies the catalog prompt as a drift check. Only our fixed text is emitted.
pub(crate) fn plugin_wire(json: &[u8]) -> Result<String, Error> {
    let s: PluginSelection = crate::parse(json)?;
    let prompt = worksheet(&s.plugin, &s.request)?;
    if prompt != s.expected_prompt {
        return Err(Error::ReviewMismatch);
    }
    let messages = [Message { role: "user", content: prompt }];
    match (s.provider.as_str(), s.model.as_str()) {
        ("openai", "gpt-4.1-mini") => return openai_wire(Destination::Chat, prompt, Route::Plugins),
        ("openai", "gpt-5.3-codex") => return openai_wire(Destination::Responses, prompt, Route::Plugins),
        ("claude", "claude-haiku-4-5-20251001" | "claude-sonnet-4-6") => {
            serde_json::to_string(&Claude { model: &s.model, messages, max_tokens: 512 })
        }
        ("gemini", "gemini-3.6-flash" | "gemini-4-carbon") => serde_json::to_string(&Gemini {
            contents: [GeminiContent { role: "user", parts: [GeminiPart { text: prompt }] }],
            generation_config: GenerationConfig { max_output_tokens: 1024 },
        }),
        ("xai", "grok-4.3" | "grok-4.7") => serde_json::to_string(&Grok {
            model: &s.model, messages, max_completion_tokens: 512,
            reasoning_effort: if s.model == "grok-4.3" { "none" } else { "low" },
        }),
        _ => return Err(Error::UnsupportedSelection),
    }.map_err(|_| Error::Unavailable)
}
