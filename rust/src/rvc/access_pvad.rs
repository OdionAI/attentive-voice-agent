//! Session-only caller profile. No recording, cross-call IDs or speech in telemetry.
use super::{profiles::AgentContext, Trace};
use serde_json::json;
use std::time::Duration;
use tokio::sync::oneshot;

const SEED: usize = 64000;
const WINDOW: usize = 12800;
const STEP: usize = 2560;
pub(super) struct Gate {
    client: reqwest::Client,
    token: String,
    sample: Vec<i16>,
    pending: Vec<i16>,
    profile: Option<Vec<u8>>,
    enrollment: Option<oneshot::Receiver<Option<Vec<u8>>>>,
    quiet: usize,
    next: usize,
    decision: Option<oneshot::Receiver<Option<bool>>>,
    run: Option<u64>,
}
impl Gate {
    pub fn new(c: &AgentContext) -> Option<Self> {
        if !super::access_cases::enabled(c, "case_status") {
            return None;
        }
        let token = std::env::var("ACCESS_PVAD_TOKEN").ok()?;
        if token.len() != 64 {
            return None;
        }
        let client = reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_millis(350))
            .build()
            .ok()?;
        Some(Self::init(client, token))
    }
    fn init(client: reqwest::Client, token: String) -> Self {
        Self {
            client,
            token,
            sample: Vec::new(),
            pending: Vec::new(),
            profile: None,
            enrollment: None,
            quiet: 0,
            next: STEP * 2,
            decision: None,
            run: None,
        }
    }
    // Learn only from finalized, non-overlapping utterances, never from a noise candidate.
    pub fn learn(&mut self, pcm: &[i16]) -> bool {
        if self.sample.len() >= SEED {
            return false;
        }
        for frame in pcm.chunks_exact(160) {
            if frame.iter().map(|s| i64::from(*s).pow(2)).sum::<i64>() >= 160 * 80 * 80 {
                self.sample.extend_from_slice(frame);
                if self.sample.len() == SEED {
                    if !self.token.is_empty() {
                        let body: Vec<u8> =
                            self.sample.iter().flat_map(|v| v.to_le_bytes()).collect();
                        let request = self
                            .client
                            .post("http://127.0.0.1:18208/enroll")
                            .timeout(Duration::from_secs(3))
                            .bearer_auth(&self.token)
                            .body(body);
                        let (tx, rx) = oneshot::channel();
                        self.enrollment = Some(rx);
                        tokio::spawn(async move {
                            let profile = async {
                                let resp = request.send().await.ok()?.error_for_status().ok()?;
                                let data = resp.bytes().await.ok()?;
                                (1..=8192).contains(&data.len()).then(|| data.to_vec())
                            }
                            .await;
                            let _ = tx.send(profile);
                        });
                        self.sample.fill(0);
                    }
                    return true;
                }
            }
        }
        false
    }
    fn reset(&mut self) {
        self.pending.clear();
        self.quiet = 0;
        self.next = STEP * 2;
        self.decision = None;
    }
    pub fn filter(
        &mut self,
        pcm: Vec<i16>,
        overlap: Option<u64>,
        floor: f64,
        trace: &Trace,
        turn: u64,
    ) -> Option<Vec<i16>> {
        if let Some(rx) = self.enrollment.as_mut() {
            match rx.try_recv() {
                Err(oneshot::error::TryRecvError::Empty) => {}
                outcome => {
                    self.enrollment = None;
                    self.profile = outcome.ok().flatten();
                    trace.emit(
                        if self.profile.is_some() {
                            "access_pvad_profile_ready"
                        } else {
                            "access_pvad_unavailable"
                        },
                        turn,
                        0,
                        json!({}),
                    );
                }
            }
        }
        if overlap != self.run {
            self.reset();
            self.run = overlap;
        }
        let Some(id) = overlap else { return Some(pcm) };
        if self.profile.is_none() {
            return None;
        }
        let loud = pcm.iter().map(|s| f64::from(*s).powi(2)).sum::<f64>()
            >= floor * floor * pcm.len() as f64;
        if !loud && self.pending.is_empty() {
            return None;
        }
        self.quiet = if loud { 0 } else { self.quiet + pcm.len() };
        self.pending.extend(pcm);
        if self.pending.len() > WINDOW {
            self.pending.drain(..self.pending.len() - WINDOW);
        }
        if let Some(rx) = self.decision.as_mut() {
            match rx.try_recv() {
                Ok(Some(true)) => {
                    trace.emit("access_pvad_match", turn, id, json!({}));
                    let accepted = std::mem::take(&mut self.pending);
                    self.reset();
                    return Some(accepted);
                }
                Err(oneshot::error::TryRecvError::Empty) => {}
                outcome => {
                    trace.emit(
                        if matches!(outcome, Ok(Some(false))) {
                            "access_pvad_reject"
                        } else {
                            "access_pvad_unavailable"
                        },
                        turn,
                        id,
                        json!({}),
                    );
                    self.decision = None;
                }
            }
        }
        if self.quiet >= 3200 {
            self.reset();
            return None;
        }
        if loud && self.decision.is_none() && self.pending.len() >= self.next {
            let (tx, rx) = oneshot::channel();
            self.decision = Some(rx);
            self.next = (self.pending.len() + STEP).min(WINDOW);
            let profile = self.profile.as_ref()?;
            let mut body = (profile.len() as u32).to_le_bytes().to_vec();
            body.extend_from_slice(profile);
            body.extend(self.pending.iter().flat_map(|v| v.to_le_bytes()));
            let request = self
                .client
                .post("http://127.0.0.1:18208/match")
                .bearer_auth(&self.token)
                .body(body);
            tokio::spawn(async move {
                let answer = async {
                    let response = request.send().await.ok()?.error_for_status().ok()?;
                    response.json::<bool>().await.ok()
                }
                .await;
                let _ = tx.send(answer);
            });
        }
        None
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn enrollment_is_per_call_and_excludes_silence() {
        let mut gate = Gate::init(reqwest::Client::new(), String::new());
        assert!(!gate.learn(&vec![0; SEED]));
        assert!(!gate.learn(&vec![500; SEED / 2]));
        assert!(gate.learn(&vec![500; SEED / 2]));
        assert!(!gate.learn(&vec![600; SEED]));
        let (tx, rx) = oneshot::channel();
        gate.decision = Some(rx);
        gate.reset();
        assert!(tx.send(Some(true)).is_err());
        assert_eq!(gate.sample.len(), SEED);
    }
}
