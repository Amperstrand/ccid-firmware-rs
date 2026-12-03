//! The firmware's real `T1Endpoint` behind a line protocol on stdio.
//!
//! `tests/hardware/host/gempc_sim.py --t1 rust` drives this instead of the
//! Python twin (`gempc_t1_sim.py`), so a pcscd-lane test exercises the
//! firmware's T=1 code itself. The twin agreed with this code while both
//! were wrong (#628, #631): a port can only be as right as its source.
//!
//! Request (one line)  Meaning                    Reply (one line)
//!   `F <hex block>`    host block -> endpoint     `I <hex>` immediate | `A <hex>` assembled APDU
//!   `R <took_ms> <hex>` card answer -> endpoint   `B <hex>` block for the host
//!   `T <bwi> <ifsc>`   SetParameters timing       `K`
//!   `X`                reset                      `K`
//!   `Q`                sequence counters          `S <ns> <host_ns>`
//! Anything malformed answers `E <message>`.

use std::io::{self, BufRead, Write};

use ccid_service::t1::{FeedResult, T1Endpoint};

fn unhex(s: &str) -> Option<Vec<u8>> {
    if !s.len().is_multiple_of(2) {
        return None;
    }
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).ok())
        .collect()
}

fn hex(v: &[u8]) -> String {
    v.iter().map(|b| format!("{b:02x}")).collect()
}

fn handle(ep: &mut T1Endpoint, line: &str, out: &mut impl Write) -> io::Result<()> {
    let (cmd, rest) = line.split_once(' ').unwrap_or((line, ""));
    let reply = match cmd {
        "F" => match unhex(rest.trim()) {
            Some(bytes) => match ep.feed(&bytes) {
                FeedResult::Immediate(b) => format!("I {}", hex(&b)),
                FeedResult::Apdu(a) => format!("A {}", hex(&a)),
            },
            None => "E bad hex".to_string(),
        },
        "R" => {
            // Split on whitespace without trimming: an EMPTY card answer is
            // `R <took_ms> ` and must parse as took_ms with no body.
            let mut parts = rest.split_whitespace();
            let took = parts.next().unwrap_or("0");
            let body = parts.next().unwrap_or("");
            match (took.parse::<u32>(), unhex(body)) {
                (Ok(ms), Some(bytes)) => format!("B {}", hex(&ep.card_response(&bytes, ms))),
                _ => "E usage: R <took_ms> <hex>".to_string(),
            }
        }
        "T" => {
            let mut nums = rest.split(' ').filter_map(|n| n.parse::<u8>().ok());
            match (nums.next(), nums.next()) {
                (Some(bwi), Some(ifsc)) => {
                    ep.set_host_timing(bwi, ifsc);
                    "K".to_string()
                }
                _ => "E usage: T <bwi> <ifsc>".to_string(),
            }
        }
        "X" => {
            ep.reset();
            "K".to_string()
        }
        "Q" => {
            let (ns, host_ns) = ep.debug_ns();
            format!("S {ns} {host_ns}")
        }
        "" => return Ok(()),
        other => format!("E unknown command {other}"),
    };
    writeln!(out, "{reply}")
}

fn main() -> io::Result<()> {
    let stdin = io::stdin();
    let mut out = io::BufWriter::new(io::stdout());
    let mut ep = T1Endpoint::new();
    for line in stdin.lock().lines() {
        handle(&mut ep, &(line?), &mut out)?;
        out.flush()?;
    }
    Ok(())
}
