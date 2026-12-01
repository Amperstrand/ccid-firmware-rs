//! #547 rf-dark, m5stick half: MFRC522 boards have no VEN line, so the
//! RF-quiet equivalent is "never talk to the frontend". This main
//! initializes NOTHING on the MFRC522 — it never enters a discovery or
//! serve loop and never issues a command, so no REQA/anticollision or
//! transceive is ever sent. Console heartbeat once a minute,
//! FWID-marked, never serves CCID.
//! Feature: `m5stick-idle` (build.sh board `m5stick-idle`).
//!
//! TWO CLAIMS THIS FILE DOES NOT MAKE (corrected 2026-12-01; the first
//! version of this docstring asserted both without evidence):
//!
//! - "The field is off" is UNVERIFIED. The argument is that an
//!   untouched MFRC522 sits in its power-on command state (Idle, no
//!   transmitter activity) — an inference from the datasheet's reset
//!   state, never observed on a board. Prove it on the bench before
//!   relying on it for a neighbour's RF-sensitive leg (e.g. an
//!   ISO-DEP listener or the nucula seeing zero polls while this
//!   image runs).
//!
//! - "Reset = resume" is FALSE for a serial (esptool) flash. The IDF
//!   bootloader only rolls back a slot whose otadata state is
//!   ESP_OTA_IMG_NEW or ESP_OTA_IMG_PENDING_VERIFY
//!   (bootloader_utility.c: PENDING_VERIFY -> ABORTED at boot; NEW ->
//!   PENDING_VERIFY). Those states are written by the OTA update path
//!   (esp_ota_begin/end), NOT by esptool: a serial write at 0x40000
//!   leaves the slot marked VALID and the board keeps booting this
//!   image until the serving image is flashed back by hand. Resume is
//!   automatic ONLY when this image is deployed with ota_push.py; a
//!   serial flash must be undone with a serial flash.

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
    log::warn!("idle: frontend untouched, no command will be issued");
    log::warn!("idle: field-off UNVERIFIED; resume needs OTA deploy or a serial reflash");

    let mut tick: u32 = 0;
    loop {
        FreeRtos::delay_ms(60_000);
        tick += 1;
        log::warn!("idle: hb {} — no frontend commands issued", tick);
    }
}
