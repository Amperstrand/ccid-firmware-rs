//! #547 rf-dark, m5stick half: MFRC522 boards have no VEN line — the
//! RF-quiet equivalent is "never issue a transceive". This main brings
//! the frontend up (so the board state is the known-good one) but
//! never enters a discovery/serve loop: the MFRC522's field stays
//! command-gated off (no REQA/anticollision ever sent — the PCD only
//! energizes the field during a transceive, and we issue none).
//!
//! Reset = resume, same as the nucula's rfdark: this main never marks
//! OTA-valid, so the bootloader's rollback returns the serving image.
//! Console heartbeat once a minute, FWID-marked, never serves.
//! Feature: `m5stick-idle` (build.sh board `m5stick-idle`).

use esp_idf_hal::delay::FreeRtos;

pub fn run() -> ! {
    esp_idf_sys::link_patches();
    esp_idf_hal::sys::link_patches();
    esp_idf_svc::log::EspLogger::initialize_default();
    log::warn!(
        "FWID m5stick-idle rev={} build={}",
        env!("FW_GIT_REV"),
        env!("FW_BUILD_TS")
    );
    log::warn!("idle: frontend up, no transceive will be issued — field stays off");

    let mut tick: u32 = 0;
    loop {
        FreeRtos::delay_ms(60_000);
        tick += 1;
        log::warn!("idle: hb {} — no RF (reset = resume)", tick);
    }
}
