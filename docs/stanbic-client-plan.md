# Stanbic client requests and acceptance plan

1. Warn the receiving operator after two distinct, completed foreground mismatches on this call. Keep the history visible if a later check passes. Report the latest outcome, never label the customer. Attach only the count and outcome to the successful human handoff. Check protected and unprotected views, unrelated calls, and failure paths.
2. Evaluate voice classification offline. Compare held-out voices and channel changes. Exclude inferred gender from routing, authentication, risk and customer records. Measure errors before considering any other use.
3. Explain cosine scoring and the difference between research benchmarks and measured performance. Benchmark the actual model with synthetic audio, then request consented Nigerian speaker data for calibration and a separate blind evaluation.
4. Pending bank integration. Design dynamic challenges with a bank-owned service, short-lived challenge IDs, answer checking on the bank side, attempt limits and a fallback. Do not expose statement data to the model.
5. Rehearse browser enrollment, return, wrong speaker, silence, interruption, replay, downtime, recovery and a simulated handoff. Validate with a sandbox operator before any live transfer. Keep live SIP disabled.

## Evidence for the bank

The current pipeline takes 16 kHz mono speech, applies Demucs denoising and extracts a 512-number representation with speaker_embedding.onnx. It compares the live vector x with each enrollment y using cos(x,y) = (x · y) / (‖x‖ ‖y‖). The highest of three scores must reach 0.55. A background mismatch in the last 15 seconds raises the required score to 0.72. A score is a measure of direction similarity. It has no percentage interpretation. The exact training paper and data behind this ONNX export have not been established. Ask the model supplier for a model card tied to its weights.

[Desplanques, Thienpondt and Demuynck, Interspeech 2020, section 3 and table 1](https://www.isca-archive.org/interspeech_2020/desplanques20_interspeech.pdf) describe cosine scoring with additional adaptive score normalization. Their larger ECAPA-TDNN system reported 0.87% equal error rate on VoxCeleb1 and 2.12% on VoxCeleb1-H. Equal error rate uses the operating point at which accepting a different speaker and rejecting the genuine speaker are equally frequent. Neither result measures the bank model or its thresholds.

### Offline diagnostic

Run python3 -m scripts.stanbic_benchmark on macOS with VOICE_AUTH_MODEL_DIR pointing to the approved model pair and VOICE_AUTH_ONNX_THREADS=2. Model tag b8a54649287f766f. Seven English synthetic presets, three enrollment renditions at different speaking rates, three different account questions, clean and 8 kHz band-limited (300–3400 Hz, returned to 16 kHz). Duration parity checked within four samples. This simulates bandwidth only. No actual carrier, human, replay attack or background monitor was included. The second run retained 69/84 clips after speech-quality screening. Four clean profiles and seven band-limited profiles had all three enrollment clips.

| Enrollment / test | False accepts at 0.55 | False rejects at 0.55 | False accepts at 0.65 | False rejects at 0.65 |
|---|---:|---:|---:|---:|
| Clean / clean | 0/39 | 0/9 | 0/39 | 4/9 |
| Clean / narrow | 0/72 | 12/12 | 0/72 | 12/12 |
| Narrow / narrow | 2/126 | 0/21 | 0/126 | 7/21 |

An earlier run had five complete clean profiles and rejected 15/15 genuine narrow probes after clean enrollment. Synthesis and screening varied. The channel effect repeated. Trials reuse speakers and clips. Zero observed mistakes do not imply zero risk. At 0.72 the matched narrow condition rejected 20/21 genuine trials. Do not change production thresholds from this diagnostic. Escalate to another factor after repeated failures. Channel mismatch alone could explain the warning.

### Voice labels

One similarity score compares two utterances. It cannot identify a person's gender. The exploratory classifier compares the live embedding to separate averages from other presets with Apple male and female labels. It excludes the test preset from both averages. It matched 11/12 clean labels, 16/21 across bandwidths and 21/21 matched narrow labels in run two. These are vendor labels on seven artificial voices. They cannot establish sex or gender identity, or validate treatment of customers. Keep this offline. [Burkhardt et al., figure 4](https://hagenw.github.io/pubs/burkhardt_et_al-2023-speech-based-age-and-gender-prediction-with-transformers.pdf) documents errors across datasets. The [audEERING model](https://huggingface.co/audeering/wav2vec2-large-robust-24-ft-age-gender) has a noncommercial license. It was reviewed only. Ask for preferred form of address if needed.

### Acceptance before customer use

Use consenting speakers with separate enrollment and test days, split by speaker into development and held-out cohorts. Cover Nigerian accents, languages, devices, background noise, illness, interruptions, browsers, actual carrier paths and channel changes. Predefine tolerable false accepts and rejects with the bank. Lock thresholds on development data. Report trial and caller counts, enrollment failures, insufficient audio, false accepts per impostor attempt, false rejects per genuine attempt, confidence intervals clustered by speaker, and eventual acceptance across allowed retries. Separate replay, voice cloning and injected audio results. Test the full three-print and recent-mismatch policy. Require independent confirmation for sensitive operations. [NIST SP 800-63B-4](https://pages.nist.gov/800-63-4/sp800-63b/authenticators/) disallows voice comparisons for authentication under its framework. This is a reference standard, not a determination of local bank obligations.

Dynamic questions remain pending. A possible prompt asks the caller to state the amount of a recent settled debit they made. Require a bank-approved source and an authorized account role. Never read candidate answers, reveal other signatories' transactions, request PINs or OTPs, or store answers in transcripts. Use a secure bank input channel with short expiry, one-use validation and limited attempts. The worker should receive only an opaque challenge ID and outcome. Use app approval or a passkey for actual authentication. Test no eligible activity, ambiguous amounts, stale data, retries, expiry, concurrent challenges and outages.
