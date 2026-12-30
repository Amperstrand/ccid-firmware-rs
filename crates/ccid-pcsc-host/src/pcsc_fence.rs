//! The D-98 executing fence (`ccid-firmware-rs#171`; D-98 on
//! Amperstrand/amperstrand-ops#291, option b: keep both transports, fence
//! them, no source crossing).
//!
//! One synthetic corpus of PC/SC protocol facts — reader selection, the
//! APDU case forms, the R-APDU split, the status map, the transport-error
//! map — is committed byte-identical here (`tests/pcsc-vectors.json`) and
//! in micronuts-satocash (`micronuts-satocash/pcsc-vectors.json`). The
//! corpus is data and it is the only thing the two repositories share;
//! each drives its own implementation through the same cases, so a
//! divergence fails the fence on the side that moved. The cross-repo pin
//! is the file's sha256: a change in one repository must be mirrored, byte
//! for byte, into the other.
//!
//! Host-only: the `pcsc` crate is never asked for a context. The card is a
//! scripted fake behind [`RawCard`], so the real `transmit`, `exchange`
//! and `atr` bodies run end to end. `connect_by_name`'s own three PC/SC
//! steps (context, list readers, connect) need pcscd and are not driven;
//! the corpus marks their messages `host_only: false`, and this module
//! fails if a `host_only: true` step has no driver here.

use super::*;
use serde_json::Value;
use std::cell::RefCell;
use std::collections::VecDeque;
use std::rc::Rc;

const CORPUS_PATH: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/pcsc-vectors.json");
const CORPUS_SHA256_PATH: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/pcsc-vectors.sha256");
/// sha256 of `tests/pcsc-vectors.json` — the cross-repo pin. The twin
/// fence in micronuts-satocash carries the same constant beside the same
/// bytes; change the corpus in one place, mirror it into the other.
const CORPUS_SHA256: &str = "b4c2fb79e1a50fad26ddb85d4f7ce0c5b27fa43f67653ba80d66b2a2c6752985";
const SCHEMA: &str = "amperstrand.pcsc-vectors/1";
const SCHEMA_VERSION: u64 = 1;
const TWIN_PATH: &str = "crates/ccid-pcsc-host/tests/pcsc-vectors.json";

// ---- helpers ---------------------------------------------------------------

fn unhex(s: &str) -> Vec<u8> {
    assert!(s.len().is_multiple_of(2), "odd hex length: {s:?}");
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).expect("valid hex in corpus"))
        .collect()
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn byte(v: &Value, key: &str) -> u8 {
    u8::from_str_radix(
        v[key]
            .as_str()
            .unwrap_or_else(|| panic!("missing hex field {key}")),
        16,
    )
    .unwrap_or_else(|e| panic!("field {key} is not a hex byte: {e}"))
}

fn sw_u16(v: &Value, key: &str) -> u16 {
    let b = unhex(
        v[key]
            .as_str()
            .unwrap_or_else(|| panic!("missing sw field {key}")),
    );
    assert_eq!(b.len(), 2, "field {key} must be two status bytes");
    u16::from_be_bytes([b[0], b[1]])
}

/// The corpus's `data_hex` or `data_repeat` as bytes.
fn data_of(v: &Value) -> Vec<u8> {
    if let Some(rep) = v.get("data_repeat") {
        let byte = unhex(rep["byte"].as_str().expect("data_repeat.byte"))[0];
        return vec![byte; rep["count"].as_u64().expect("data_repeat.count") as usize];
    }
    unhex(
        v["data_hex"]
            .as_str()
            .unwrap_or_else(|| panic!("missing data_hex")),
    )
}

fn cases(section: &str) -> Vec<Value> {
    corpus()[section]["cases"]
        .as_array()
        .unwrap_or_else(|| panic!("corpus section {section} has no cases array"))
        .to_vec()
}

/// Load the corpus; refuses unpinned bytes so no case ever runs against a
/// file that is not the one both repositories agreed on.
fn corpus() -> Value {
    let bytes =
        std::fs::read(CORPUS_PATH).expect("tests/pcsc-vectors.json committed beside the crate");
    assert_eq!(
        hex(&sha256(&bytes)),
        CORPUS_SHA256,
        "tests/pcsc-vectors.json is not the pinned corpus; mirror the twin (micronuts-satocash/pcsc-vectors.json) and both constants"
    );
    serde_json::from_slice(&bytes).expect("valid JSON")
}

/// The corpus's reader names as pcscd hands them over: NUL-terminated.
fn cstrs(case: &Value) -> Vec<std::ffi::CString> {
    case["readers"]
        .as_array()
        .expect("readers")
        .iter()
        .map(|r| std::ffi::CString::new(r.as_str().expect("reader name")).expect("no interior NUL"))
        .collect()
}

// ---- the scripted card -----------------------------------------------------

enum Reply {
    /// Bytes the card puts on the wire (data || SW).
    Bytes(Vec<u8>),
    /// A PC/SC failure at the `Card::transmit` / `Card::status` call.
    Fail(pcsc::Error),
}

#[derive(Default)]
struct FakeState {
    replies: VecDeque<Reply>,
    seen: Vec<Vec<u8>>,
}

/// A card with a script: one reply per transmit, in order; every command
/// byte it receives is recorded. Shared by handle so the test can read
/// `seen` back while the card sits inside a `PcscCard`.
#[derive(Clone, Default)]
struct FakeCard(Rc<RefCell<FakeState>>);

impl FakeCard {
    fn new(replies: Vec<Reply>) -> Self {
        Self(Rc::new(RefCell::new(FakeState {
            replies: replies.into(),
            seen: Vec::new(),
        })))
    }

    fn seen(&self) -> Vec<Vec<u8>> {
        self.0.borrow().seen.clone()
    }

    fn next(&self) -> Reply {
        self.0
            .borrow_mut()
            .replies
            .pop_front()
            .expect("fake card: no scripted reply left")
    }
}

impl RawCard for FakeCard {
    fn transmit<'buf>(
        &self,
        send_buffer: &[u8],
        receive_buffer: &'buf mut [u8],
    ) -> Result<&'buf [u8], pcsc::Error> {
        self.0.borrow_mut().seen.push(send_buffer.to_vec());
        match self.next() {
            Reply::Fail(e) => Err(e),
            Reply::Bytes(b) => {
                if b.len() > receive_buffer.len() {
                    // what pcsclite does when the response does not fit
                    return Err(pcsc::Error::InsufficientBuffer);
                }
                receive_buffer[..b.len()].copy_from_slice(&b);
                Ok(&receive_buffer[..b.len()])
            }
        }
    }

    fn status2_owned(&self) -> Result<pcsc::CardStatusOwned, pcsc::Error> {
        match self.next() {
            Reply::Fail(e) => Err(e),
            Reply::Bytes(_) => panic!("fake card: atr() is not driven by the corpus"),
        }
    }
}

fn card_over(fake: &FakeCard) -> PcscCard {
    PcscCard {
        card: Box::new(fake.clone()),
    }
}

fn pcsc_error(name: &str) -> pcsc::Error {
    match name {
        "CommError" => pcsc::Error::CommError,
        "Timeout" => pcsc::Error::Timeout,
        "ReaderUnavailable" => pcsc::Error::ReaderUnavailable,
        "NoSmartcard" => pcsc::Error::NoSmartcard,
        "NotTransacted" => pcsc::Error::NotTransacted,
        other => panic!("corpus names a pcsc error this fence cannot build: {other}"),
    }
}

// ---- the pin ---------------------------------------------------------------

#[test]
fn corpus_is_pinned_by_sha256_and_schema() {
    let bytes = std::fs::read(CORPUS_PATH).expect("committed beside the crate");
    assert_eq!(
        hex(&sha256(&bytes)),
        CORPUS_SHA256,
        "tests/pcsc-vectors.json changed: mirror the same bytes into micronuts-satocash/pcsc-vectors.json and both constants"
    );
    let sidecar = std::fs::read_to_string(CORPUS_SHA256_PATH).expect("committed beside the corpus");
    assert_eq!(
        sidecar.split_whitespace().next(),
        Some(CORPUS_SHA256),
        "tests/pcsc-vectors.sha256 drifted from the constant"
    );
    let v: Value = serde_json::from_slice(&bytes).expect("valid JSON");
    assert_eq!(v["schema"], SCHEMA);
    assert_eq!(v["version"], SCHEMA_VERSION);
    let twins = v["provenance"]["twins"]
        .as_array()
        .expect("provenance.twins");
    assert!(
        twins
            .iter()
            .any(|t| t.as_str().unwrap_or("").contains(TWIN_PATH)),
        "the corpus must name this repository's copy ({TWIN_PATH})"
    );
}

/// The pin is only as good as its hash: FIPS 180-4 known answers.
#[test]
fn sha256_known_answers() {
    assert_eq!(
        hex(&sha256(b"")),
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    );
    assert_eq!(
        hex(&sha256(b"abc")),
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    );
    assert_eq!(
        hex(&sha256(
            b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"
        )),
        "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"
    );
}

// ---- reader selection ------------------------------------------------------

#[test]
fn reader_selection_takes_the_first_name_containing_the_substring() {
    let mut ran = 0;
    for case in cases("reader_selection") {
        let Some(want) = case["expect_reader"].as_str() else {
            continue;
        };
        let names: Vec<std::ffi::CString> = cstrs(&case);
        let got = pick_reader(
            names.iter().map(|n| n.as_c_str()),
            case["substring"].as_str().expect("substring"),
        );
        assert_eq!(
            got.as_deref(),
            Ok(want),
            "case {}",
            case["id"].as_str().unwrap_or("?")
        );
        ran += 1;
    }
    assert!(ran > 0, "no reader-selection match cases in the corpus");
}

#[test]
fn reader_selection_with_no_containing_name_is_a_typed_transport_error() {
    let mut ran = 0;
    for case in cases("reader_selection") {
        let Some(err) = case["expect_error"].as_str() else {
            continue;
        };
        let names: Vec<std::ffi::CString> = cstrs(&case);
        let got = pick_reader(
            names.iter().map(|n| n.as_c_str()),
            case["substring"].as_str().expect("substring"),
        );
        match (err, got) {
            ("no_matching_reader", Err(Error::Transport(m))) => assert_eq!(m, "no matching reader"),
            (_, other) => panic!(
                "case {}: expected {err}, got {other:?}",
                case["id"].as_str().unwrap_or("?")
            ),
        }
        ran += 1;
    }
    assert!(ran > 0, "no reader-selection error cases in the corpus");
}

// ---- APDU build ------------------------------------------------------------

fn build(case: &Value) -> Result<Vec<u8>, Error> {
    let data = data_of(case);
    apdu(
        byte(case, "cla"),
        byte(case, "ins"),
        byte(case, "p1"),
        byte(case, "p2"),
        &data,
    )
}

#[test]
fn apdu_build_cases_are_byte_exact() {
    let mut ran = 0;
    for case in cases("apdu_build") {
        let Some(want) = case["expect_hex"].as_str() else {
            continue;
        };
        let got = build(&case)
            .unwrap_or_else(|e| panic!("case {}: {e}", case["id"].as_str().unwrap_or("?")));
        assert_eq!(
            hex(&got),
            want,
            "case {}",
            case["id"].as_str().unwrap_or("?")
        );
        ran += 1;
    }
    assert!(ran > 0, "no byte-exact apdu cases in the corpus");
}

#[test]
fn apdu_build_refuses_more_than_255_bytes_without_wrapping() {
    let mut ran = 0;
    for case in cases("apdu_build") {
        let Some(err) = case["expect_error"].as_str() else {
            continue;
        };
        let id = case["id"].as_str().unwrap_or("?");
        let n = case["refused_len"].as_u64().expect("refused_len") as usize;
        assert_eq!(err, "data_too_long", "case {id}: unknown refusal kind");
        assert_eq!(build(&case), Err(Error::DataTooLong(n)), "case {id}");
        assert_eq!(
            data_of(&case).len(),
            n,
            "case {id}: refused_len must be the data length"
        );
        ran += 1;
    }
    assert!(ran > 0, "no refusal cases in the corpus");
}

/// The 6700 Le rule's consequence, executed: whatever the corpus lists
/// under `invariants` is checked on every built case, by name. A new
/// invariant name without a check here fails the fence instead of being
/// ignored.
#[test]
fn apdu_build_invariants_hold_on_every_built_case() {
    let invariants: Vec<String> = corpus()["apdu_build"]["invariants"]
        .as_array()
        .expect("invariants")
        .iter()
        .map(|v| v.as_str().expect("invariant name").to_string())
        .collect();
    assert!(!invariants.is_empty());
    let mut built = 0;
    for case in cases("apdu_build") {
        if case["expect_hex"].is_null() {
            continue;
        }
        let id = case["id"].as_str().unwrap_or("?");
        let cmd = build(&case).unwrap();
        let data_len = data_of(&case).len();
        for inv in &invariants {
            let holds = match inv.as_str() {
                "case2_is_5_bytes_with_le_00" => {
                    data_len != 0 || (cmd.len() == 5 && cmd[4] == 0x00)
                }
                "case3_is_5_plus_lc_with_lc_equal_to_data_len" => {
                    data_len == 0 || (cmd.len() == 5 + data_len && cmd[4] as usize == data_len)
                }
                "never_case1" => cmd.len() != 4,
                "never_six_byte_zero_data_form" => {
                    !(data_len == 0 && cmd.len() == 6 && cmd[4] == 0x00)
                }
                "never_trailing_le" => data_len == 0 || cmd.len() == 5 + data_len,
                "never_extended" => data_len == 0 || (cmd[4] != 0x00 && cmd.len() < 7 + data_len),
                other => panic!("corpus invariant `{other}` has no check in this fence"),
            };
            assert!(
                holds,
                "case {id}: invariant {inv} does not hold on {}",
                hex(&cmd)
            );
        }
        built += 1;
    }
    assert!(built > 0);
}

// ---- R-APDU split (through the real transmit) -------------------------------

fn any_card() -> PcscCard {
    card_over(&FakeCard::new(vec![]))
}

#[test]
fn response_split_runs_through_the_real_transmit() {
    let mut split = 0;
    let mut short = 0;
    for case in cases("response_split") {
        let id = case["id"].as_str().unwrap_or("?");
        let raw = unhex(case["raw_hex"].as_str().expect("raw_hex"));
        let fake = FakeCard::new(vec![Reply::Bytes(raw)]);
        let card = card_over(&fake);
        let got = card.transmit(&[0x00, 0xC0, 0x00, 0x00, 0x00]);
        if let Some(err) = case["expect_error"].as_str() {
            assert_eq!(err, "short_response", "case {id}");
            assert_eq!(got, Err(Error::Transport("short response")), "case {id}");
            short += 1;
        } else {
            let want = (
                unhex(case["expect_data_hex"].as_str().expect("expect_data_hex")),
                sw_u16(&case, "expect_sw"),
            );
            assert_eq!(got, Ok(want), "case {id}");
            split += 1;
        }
        assert_eq!(fake.seen().len(), 1, "case {id}: one transmit");
    }
    assert!(
        split > 0 && short > 0,
        "corpus must carry both split and short-response cases"
    );
}

// ---- status map ------------------------------------------------------------

#[test]
fn status_map_transport_returns_data_and_sw_verbatim() {
    let cmd = &corpus()["status_map"]["command"];
    let wire = unhex(cmd["wire_hex"].as_str().expect("wire_hex"));
    let mut ran = 0;
    for case in cases("status_map") {
        let id = case["id"].as_str().unwrap_or("?");
        let mut raw = unhex(case["data_hex"].as_str().expect("data_hex"));
        raw.extend_from_slice(&sw_u16(&case, "sw").to_be_bytes());
        let fake = FakeCard::new(vec![Reply::Bytes(raw)]);
        let card = card_over(&fake);
        let got = card.transmit(&wire);
        assert_eq!(
            got,
            Ok((
                unhex(case["data_hex"].as_str().unwrap()),
                sw_u16(&case, "sw")
            )),
            "case {id}: the transport returns (data, sw) and does not judge the SW"
        );
        assert_eq!(fake.seen(), vec![wire.clone()], "case {id}");
        ran += 1;
    }
    assert!(ran > 0);
}

#[test]
fn status_map_caller_treats_9000_as_ok_and_any_other_sw_as_a_typed_error() {
    let cmd = &corpus()["status_map"]["command"];
    let (cla, ins, p1, p2) = (
        byte(cmd, "cla"),
        byte(cmd, "ins"),
        byte(cmd, "p1"),
        byte(cmd, "p2"),
    );
    let data = data_of(cmd);
    let wire = unhex(cmd["wire_hex"].as_str().expect("wire_hex"));
    let mut ok = 0;
    let mut not_ok = 0;
    for case in cases("status_map") {
        let id = case["id"].as_str().unwrap_or("?");
        let sw = sw_u16(&case, "sw");
        let resp_data = unhex(case["data_hex"].as_str().expect("data_hex"));
        let mut raw = resp_data.clone();
        raw.extend_from_slice(&sw.to_be_bytes());
        let fake = FakeCard::new(vec![Reply::Bytes(raw)]);
        let card = card_over(&fake);
        let got = card.exchange(cla, ins, p1, p2, &data);
        if case["ok"].as_bool() == Some(true) {
            assert_eq!(sw, SW_OK, "case {id}: only 9000 is OK");
            assert_eq!(got, Ok(resp_data), "case {id}");
            ok += 1;
        } else {
            assert_ne!(sw, SW_OK, "case {id}");
            assert_eq!(got, Err(Error::Sw(sw)), "case {id}");
            assert_eq!(
                Error::Sw(sw).to_string(),
                format!("card status word {sw:04X}")
            );
            not_ok += 1;
        }
        assert_eq!(
            fake.seen(),
            vec![wire.clone()],
            "case {id}: the wire bytes are the corpus command"
        );
    }
    assert!(ok > 0 && not_ok > 0);
}

// ---- transport errors ------------------------------------------------------

#[test]
fn transport_errors_host_only_steps_become_typed_errors_never_panics() {
    let steps: Vec<Value> = corpus()["transport_errors"]["steps"]
        .as_array()
        .expect("steps")
        .to_vec();
    let host_only: Vec<&Value> = steps.iter().filter(|s| s["host_only"] == true).collect();
    assert!(
        !host_only.is_empty(),
        "corpus carries no host-only transport-error steps"
    );
    let mut driven = 0;
    for step in &host_only {
        let id = step["id"].as_str().unwrap_or("?");
        let message = step["message"].as_str().unwrap_or("?");
        let err = match id {
            "no_matching_reader" => {
                pick_reader(std::iter::empty::<&std::ffi::CStr>(), "nothing listed").unwrap_err()
            }
            "card_status" => {
                let e = pcsc_error(step["pcsc_error"].as_str().expect("pcsc_error"));
                card_over(&FakeCard::new(vec![Reply::Fail(e)]))
                    .atr()
                    .unwrap_err()
            }
            id if id.starts_with("transmit_") => {
                let e = pcsc_error(step["pcsc_error"].as_str().expect("pcsc_error"));
                let card = card_over(&FakeCard::new(vec![Reply::Fail(e)]));
                // a transmit error surfaces as a typed error; a panic here
                // fails this test — the fake's reply IS the pcscd failure
                match card.transmit(&[0x00, 0xA4, 0x04, 0x00, 0x00]) {
                    Err(e) => e,
                    Ok(_) => panic!("step {id}: a failed transmit came back Ok"),
                }
            }
            id if id.starts_with("short_response_") => {
                let raw = unhex(step["raw_hex"].as_str().expect("raw_hex"));
                assert!(raw.len() < 2, "step {id}: not a short response");
                let card = card_over(&FakeCard::new(vec![Reply::Bytes(raw)]));
                card.transmit(&[0x00, 0xA4, 0x04, 0x00, 0x00]).unwrap_err()
            }
            other => {
                panic!("corpus step `{other}` is host_only but this fence has no driver for it")
            }
        };
        match &err {
            Error::Transport(m) => assert_eq!(*m, message, "step {id}"),
            other => panic!("step {id}: expected a transport error, got {other:?}"),
        }
        assert!(err.to_string().ends_with(message), "step {id}: {}", err);
        driven += 1;
    }
    assert_eq!(driven, host_only.len());
    let _: PcscCard = any_card();
}

/// Explicit form of the fence's negative: the card's transmit fails, the
/// caller gets `Transport("transmit")` — no panic, no partial data.
#[test]
fn a_transmit_failure_is_a_typed_transport_error() {
    for name in [
        "CommError",
        "Timeout",
        "ReaderUnavailable",
        "NoSmartcard",
        "NotTransacted",
    ] {
        let card = card_over(&FakeCard::new(vec![Reply::Fail(pcsc_error(name))]));
        assert_eq!(
            card.transmit(&apdu(0xB0, 0xB0, 0, 0, &[]).unwrap()),
            Err(Error::Transport("transmit")),
            "{name}"
        );
        let card = card_over(&FakeCard::new(vec![Reply::Fail(pcsc_error(name))]));
        assert_eq!(
            card.exchange(0xB0, 0xB0, 0, 0, &[]),
            Err(Error::Transport("transmit")),
            "{name}"
        );
    }
}

// ---- SHA-256 (test-only pin; no dependency) ---------------------------------

/// FIPS 180-4 SHA-256, the minimum the pin needs. Known answers above are
/// checked against `sha256sum` in the PR evidence.
fn sha256(data: &[u8]) -> [u8; 32] {
    const K: [u32; 64] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4,
        0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe,
        0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f,
        0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
        0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
        0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
        0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116,
        0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
        0xc67178f2,
    ];
    let mut h: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
        0x5be0cd19,
    ];
    let mut msg = data.to_vec();
    msg.push(0x80);
    while msg.len() % 64 != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&(data.len() as u64).wrapping_mul(8).to_be_bytes());
    let (blocks, _tail) = msg.as_chunks::<64>();
    for block in blocks {
        let mut w = [0u32; 64];
        for (i, word) in block.as_chunks::<4>().0.iter().enumerate() {
            w[i] = u32::from_be_bytes(*word);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut hh] = h;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ (!e & g);
            let t1 = hh
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(K[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let t2 = s0.wrapping_add(maj);
            hh = g;
            g = f;
            f = e;
            e = d.wrapping_add(t1);
            d = c;
            c = b;
            b = a;
            a = t1.wrapping_add(t2);
        }
        for (slot, v) in h.iter_mut().zip([a, b, c, d, e, f, g, hh]) {
            *slot = slot.wrapping_add(v);
        }
    }
    let mut out = [0u8; 32];
    for (chunk, v) in out.as_chunks_mut::<4>().0.iter_mut().zip(h) {
        *chunk = v.to_be_bytes();
    }
    out
}
