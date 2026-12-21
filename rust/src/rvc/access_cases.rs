//! Dedicated Access Bank test calls only. Model arguments never select a caller or endpoint.
use super::{
    actions::{ActionResult, Call},
    identity::VerifiedSession,
    profiles::AgentContext,
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{env, time::Duration};

const BUSINESS: &str = "ad81356943b14898a8a78f93cf3843e3";
const AGENT: &str = "9da5bde3f27b462b8dacc0a7642e14f2";
const TOOLS: [(&str, &str); 7] = [
    (
        "create_complaint_case",
        "Record a complaint with the amount, affected account and incident time.",
    ),
    (
        "case_status",
        "Check an existing complaint after the caller supplies four digits.",
    ),
    (
        "update_complaint_case",
        "Correct only the stated fields of the existing complaint.",
    ),
    (
        "get_case_comments",
        "Retrieve customer-safe progress notes.",
    ),
    (
        "get_case_closure",
        "Retrieve closure details and approved reason.",
    ),
    (
        "close_complaint_case",
        "Close only a resolved complaint with explicit permission.",
    ),
    (
        "get_current_time",
        "Get Nigerian time to interpret relative dates.",
    ),
];
const DETAILS: [&str; 7] = [
    "reason",
    "complaint_type",
    "amount",
    "account_number",
    "incident_time",
    "transaction_reference",
    "channel",
];

pub(super) fn asks_time(text: &str) -> bool {
    let t = text.to_lowercase();
    [
        "current time",
        "time is it",
        "what time is",
        "today's date",
        "date today",
    ]
    .iter()
    .any(|phrase| t.contains(phrase))
}
pub(super) fn asks_for_human(text: &str) -> bool {
    let t = text.to_lowercase().replace('’', "'");
    if [
        "don't",
        "do not",
        "not transfer",
        "no transfer",
        "don't want",
        "not a human",
        "no need",
        "never transfer",
    ]
    .iter()
    .any(|p| t.contains(p))
    {
        return false;
    }
    regex::Regex::new(r"\b(talk|speak|connect|transfer|put me through|want|need|get me)\b.{0,45}\b(human|agent|person|representative|staff|adviser|advisor|customer service)\b|^(please )?(human|live agent|human agent|operator)( please)?[.!?]*$").unwrap().is_match(&t)
}
pub(super) fn known(name: &str) -> bool {
    TOOLS.iter().any(|(n, _)| *n == name)
}
fn tenant(b: &str, a: &str) -> bool {
    b.replace('-', "") == BUSINESS && a.replace('-', "") == AGENT
}
fn caller(s: &VerifiedSession) -> Option<String> {
    let claims = s.claims();
    let trunk = env::var("ACCESS_TEST_TRUNK").ok()?;
    let phone = super::sip::phone(claims["caller_phone"].as_str()?);
    (tenant(s.business_id(), s.agent_id())
        && s.room().starts_with("access-teni-")
        && trunk.starts_with("ST_")
        && claims["sip_trunk_id"] == trunk
        && claims["entry_surface"] == "aicc_inbound"
        && claims["sip_caller_verified"] == true
        && env::var("RVC_LAB_LIVEKIT_AGENT_NAME").as_deref() == Ok("access-bank-teni-inbound")
        && !phone.is_empty()
        && env::var("ACCESS_TEST_LINES")
            .ok()?
            .split(',')
            .any(|p| p == phone))
    .then_some(phone)
}
pub(super) fn install(s: &VerifiedSession, c: &mut AgentContext) -> Result<(), String> {
    if caller(s).is_none() {
        return Ok(());
    }
    if !tenant(&c.business_id, &c.agent_id)
        || !c.loaded
        || env::var("ACCESS_CASE_TOKEN").unwrap_or_default().len() < 32
    {
        return Err("invalid Access Bank test scope".into());
    }
    let prompt = std::fs::read_to_string("/run/access-cases/v22.txt")
        .map_err(|_| "missing Access Bank test prompt")?;
    if format!("{:x}", Sha256::digest(prompt.as_bytes()))
        != "a77cfa627099f4b4d8631cf9679a5b349d7c6d7230004a591c30149ecfd6e11c"
    {
        return Err("unrecognized case prompt".into());
    }
    c.instructions = prompt;
    c.instructions.push_str("\nNever repeat an account or phone number. Say 'the number you provided'. Once the caller supplies four case digits and requests a lookup, immediately invoke the requested tool. The application handles confirmation. Do not ask for confirmation yourself.");
    c.tts_voice_id = "nneka".into();
    for (name, _) in TOOLS {
        c.tools
            .push(json!({"name":name,"url":"internal://access-cases"}));
    }
    Ok(())
}
pub(super) fn enabled(c: &AgentContext, n: &str) -> bool {
    c.loaded
        && tenant(&c.business_id, &c.agent_id)
        && known(n)
        && c.tools.iter().any(|t| {
            t["name"] == n && t["url"] == "internal://access-cases" && t["is_active"] != false
        })
}
fn fields(name: &str) -> (Vec<&'static str>, Vec<&'static str>) {
    match name {
        "get_current_time" => (vec![], vec![]),
        "create_complaint_case" => (
            DETAILS.to_vec(),
            vec!["reason", "amount", "account_number", "incident_time"],
        ),
        "update_complaint_case" => (
            DETAILS.into_iter().chain(["case_number"]).collect(),
            vec!["case_number"],
        ),
        _ => (vec!["case_number"], vec!["case_number"]),
    }
}
pub(super) fn definitions(c: &AgentContext) -> Vec<Value> {
    TOOLS.iter().filter(|(n,_)|enabled(c,n)).map(|(n,desc)|{
 let (keys,required)=fields(n);
 let mut props=json!({});
 for k in keys {props[k]=if k=="case_number"{json!({"type":"string","pattern":"^[0-9]{4}$"})}else{json!({"type":"string"})};}
 json!({"type":"function","function":{"name":n,"description":desc,"parameters":{"type":"object","properties":props,"required":required,"additionalProperties":false}}})
 }).collect()
}
pub(super) fn validate(call: &Call) -> Result<(), String> {
    let (keys, required) = fields(&call.name);
    let a = call.arguments.as_object().ok_or("Missing case details.")?;
    if a.iter().any(|(k, v)| {
        !keys.contains(&k.as_str())
            || v.as_str()
                .is_none_or(|s| s.len() > 512 || s.trim().is_empty())
    }) || required.iter().any(|k| !a.contains_key(*k))
        || (call.name == "update_complaint_case" && a.len() < 2)
    {
        return Err("Please confirm the missing complaint details.".into());
    }
    if let Some(n) = a.get("case_number") {
        let d = n.as_str().unwrap_or_default();
        if d.len() != 4 || !d.bytes().all(|b| b.is_ascii_digit()) {
            return Err("Please give just the last four digits of the case number.".into());
        }
    }
    Ok(())
}
pub(super) fn question(call: &Call) -> String {
    let digits = call.arguments["case_number"]
        .as_str()
        .unwrap_or_default()
        .chars()
        .map(|d| d.to_string())
        .collect::<Vec<_>>()
        .join(", ");
    match call.name.as_str() {
        "create_complaint_case" => "May I log this complaint with the details you provided?".into(),
        "close_complaint_case" => {
            format!("Is the issue resolved and may I close the case ending {digits}?")
        }
        "update_complaint_case" => {
            format!("May I apply your correction to the case ending {digits}?")
        }
        "get_current_time" => "Shall I check the current time in Nigeria?".into(),
        _ => format!("Just to confirm, may I check the case ending {digits}?"),
    }
}
pub(super) async fn execute(s: &VerifiedSession, call: &Call) -> ActionResult {
    let fail = || ActionResult::failed("I can't access that case service right now.");
    let Some(phone) = caller(s) else {
        return fail();
    };
    let Ok(token) = env::var("ACCESS_CASE_TOKEN") else {
        return fail();
    };
    let Ok(client) = reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(15))
        .build()
    else {
        return fail();
    };
    let result=client.post("http://127.0.0.1:18205/action").bearer_auth(token)
 .json(&json!({"business":BUSINESS,"agent":AGENT,"caller":phone,"name":call.name,"args":call.arguments,"request":format!("{:x}",Sha256::digest(format!("{}:{}",s.room(),call.id).as_bytes()))})).send().await;
    if let Ok(r) = result {
        if r.status().is_success() {
            if let Ok(body) = r.json::<Value>().await {
                return ActionResult::from_body(body);
            }
        }
    }
    ActionResult::unknown()
}
// Apply across model chunks before publishing tokens or synthesizing speech.
pub(super) fn safe_speech(text: &str) -> String {
    static LONG: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    LONG.get_or_init(||regex::Regex::new(r"(?i)\b(?:[0-9]|zero|oh|one|two|three|four|five|six|seven|eight|nine)(?:[\s,.:–—-]*(?:[0-9]|zero|oh|one|two|three|four|five|six|seven|eight|nine)){8,}\b").unwrap())
        .replace_all(text, "the number you provided").into_owned()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn case_priority() {
        assert!(!asks_for_human(
            "I have a failed transfer. Please file a case."
        ));
        assert!(!asks_for_human("Don't transfer me to an agent."));
        assert!(asks_for_human("Please connect me to a human agent."));
        assert!(!asks_time("It was yesterday at noon"));
        assert!(asks_time("What time is it?"));
    }
    #[test]
    fn private_speech() {
        for sample in [
            "1234567890",
            "1, 2, 3, 4, 5, 6, 7, 8, 9, 0",
            "one two three four five six seven eight nine zero",
            "123-456 7890",
        ] {
            assert_eq!(safe_speech(sample), "the number you provided");
        }
        let short = "7,000 naira. Case ending 2, 1, 1, 3.";
        assert_eq!(safe_speech(short), short);
    }
    #[test]
    fn scopes_and_references() {
        let mut c = AgentContext {
            business_id: BUSINESS.into(),
            agent_id: AGENT.into(),
            loaded: true,
            ..Default::default()
        };
        assert!(definitions(&c).is_empty());
        for (n, _) in TOOLS {
            c.tools
                .push(json!({"name":n,"url":"internal://access-cases"}));
        }
        assert_eq!(definitions(&c).len(), 7);
        c.agent_id = "other".into();
        assert!(definitions(&c).is_empty());
        c.agent_id = AGENT.into();
        c.business_id = "other".into();
        assert!(definitions(&c).is_empty());
        let mut call = Call {
            id: "test".into(),
            name: "case_status".into(),
            arguments: json!({"case_number":"0042"}),
            context: None,
        };
        assert!(validate(&call).is_ok());
        assert!(question(&call).contains("0, 0, 4, 2"));
        for args in [
            json!({"case_number":"42"}),
            json!({"case_number":"0042","caller":"other"}),
            json!({"case_number":"12345"}),
        ] {
            call.arguments = args;
            assert!(validate(&call).is_err());
        }
    }
}
