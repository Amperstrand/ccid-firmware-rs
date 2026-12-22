//! STM32F469 CCID Smartcard Reader Firmware
//!
//! This firmware implements a USB CCID class smartcard reader with:
//! - USART2 in smartcard mode for ISO 7816-3 communication
//! - USB OTG FS for CCID protocol communication with host
//! - Touchscreen PIN entry (when display feature enabled)
//!
//! Pin assignments:
//! - PA2: Smartcard IO (USART2_TX, AF7, open-drain)
//! - PA4: Smartcard CLK (USART2_CK, AF7, push-pull)
//! - PG10: Smartcard RST (GPIO output, active LOW)
//! - PC2: Smartcard PRES (GPIO input, HIGH = card present)
//! - PC5: Smartcard PWR (GPIO output, LOW = power ON)
//! - PA11: USB DM
//! - PA12: USB DP
//!
//! Display/Touch (when display feature enabled):
//! - PH7: LCD reset
//! - PB8/PB9: Touch I2C (I2C1)
//! - PC1: Touch interrupt
//! - SDRAM: Framebuffer via FMC

// Entire file is ARM-only firmware code
// For x86_64, cargo test runs against lib.rs instead
#![cfg_attr(all(target_arch = "arm", target_os = "none"), no_std)]
#![cfg_attr(all(target_arch = "arm", target_os = "none"), no_main)]
#![cfg_attr(all(target_arch = "arm", target_os = "none"), allow(unused_mut))]
#![cfg_attr(all(target_arch = "arm", target_os = "none"), allow(unused_variables))]
#![cfg_attr(all(target_arch = "arm", target_os = "none"), allow(static_mut_refs))]

#[cfg(all(target_arch = "arm", target_os = "none"))]
use defmt_rtt as _;
#[cfg(all(target_arch = "arm", target_os = "none"))]
use panic_probe as _;

#[cfg(all(target_arch = "arm", target_os = "none"))]
mod board_config;
#[cfg(all(target_arch = "arm", target_os = "none"))]
mod ccid;
#[cfg(all(target_arch = "arm", target_os = "none"))]
mod pps_fsm;
#[cfg(all(feature = "stm32f469", target_arch = "arm", target_os = "none"))]
mod smartcard;
#[cfg(all(feature = "stm32f746", target_arch = "arm", target_os = "none"))]
mod smartcard_bitbang;
#[cfg(all(target_arch = "arm", target_os = "none"))]
mod smartcard_common;
#[cfg(all(target_arch = "arm", target_os = "none"))]
mod t1_engine;
#[cfg(all(target_arch = "arm", target_os = "none"))]
mod usb_identity;

#[cfg(all(target_arch = "arm", target_os = "none"))]
use cortex_m_rt::entry;

#[cfg(all(feature = "stm32f469", target_arch = "arm", target_os = "none"))]
use stm32f4xx_hal::otg_fs::{UsbBus, USB};
#[cfg(all(feature = "stm32f469", target_arch = "arm", target_os = "none"))]
use stm32f4xx_hal::pac;
#[cfg(all(feature = "stm32f469", target_arch = "arm", target_os = "none"))]
use stm32f4xx_hal::prelude::*;
#[cfg(all(feature = "stm32f469", target_arch = "arm", target_os = "none"))]
use stm32f4xx_hal::rcc::Config;

#[cfg(all(feature = "stm32f746", target_arch = "arm", target_os = "none"))]
use stm32f7xx_hal::otg_fs::{UsbBus, USB};
#[cfg(all(feature = "stm32f746", target_arch = "arm", target_os = "none"))]
use stm32f7xx_hal::pac;
#[cfg(all(feature = "stm32f746", target_arch = "arm", target_os = "none"))]
use stm32f7xx_hal::prelude::*;
#[cfg(all(feature = "stm32f746", target_arch = "arm", target_os = "none"))]
use stm32f7xx_hal::rcc::{HSEClock, HSEClockMode};

#[cfg(all(target_arch = "arm", target_os = "none"))]
use usb_device::endpoint::In;
#[cfg(all(target_arch = "arm", target_os = "none"))]
use usb_device::prelude::*;

#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
use board::hal::ltdc::{Layer, PixelFormat};
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
use board::lcd;
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
use board::sdram::{alt, sdram_pins, Sdram};
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
use board::touch;
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
use ccid_firmware_rs::pinpad::ui::{
    ButtonId, Keypad, TouchHandler, BUTTON_SIZE, COLOR_ACCENT, COLOR_BG, COLOR_TEXT,
};
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
use ccid_firmware_rs::pinpad::{PinEntryContext, PinModifyContext, PinModifyStep};
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
use embedded_graphics::{
    mono_font::{ascii::FONT_10X20, MonoTextStyle},
    pixelcolor::Rgb565,
    prelude::*,
    primitives::{PrimitiveStyleBuilder, Rectangle},
    text::Text,
    Drawable,
};
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
use stm32f469i_disc as board;

#[cfg(all(
    any(feature = "stm32f469", feature = "stm32f746"),
    target_arch = "arm",
    target_os = "none"
))]
use ccid::{CcidClass, SmartcardDriver as CcidSmartcardDriver};
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
#[cfg(feature = "display")]
use ccid_firmware_rs::app_enum::AppEnumerationState;
#[cfg(all(target_arch = "arm", target_os = "none"))]
use ccid_firmware_rs::dwt_watchdog;
#[cfg(all(feature = "stm32f469", target_arch = "arm", target_os = "none"))]
use smartcard::SmartcardUart;
#[cfg(all(feature = "stm32f746", target_arch = "arm", target_os = "none"))]
use smartcard_bitbang::SmartcardBitbang;
#[cfg(all(feature = "stm32f469", target_arch = "arm", target_os = "none"))]
use smartcard_common::SmartcardError;
#[cfg(all(feature = "stm32f746", target_arch = "arm", target_os = "none"))]
use smartcard_common::SmartcardError as BitbangError;
#[cfg(all(target_arch = "arm", target_os = "none"))]
use usb_identity::{
    USB_MANUFACTURER, USB_PRODUCT, USB_PRODUCT_ID, USB_SERIAL_NUMBER, USB_VENDOR_ID,
};

/// USB endpoint memory buffer (required by USB OTG driver)
#[cfg(all(target_arch = "arm", target_os = "none"))]
static mut USB_EP_MEMORY: [u32; 1024] = [0; 1024];

/// Tick counter for timeout handling (milliseconds since boot)
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
static mut TICK_COUNT: u32 = 0;

/// Get current tick count in milliseconds
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
fn get_tick_ms() -> u32 {
    unsafe { TICK_COUNT }
}

/// SysTick exception handler - increments tick counter every 1ms
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
#[cortex_m_rt::exception]
fn SysTick() {
    unsafe {
        TICK_COUNT = TICK_COUNT.wrapping_add(1);
    }
}

/// Application mode state machine
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
enum AppMode {
    /// Normal CCID operation - USB polling, idle screen
    Normal,
    /// PIN entry active - poll USB + touch, render keypad
    PinEntry {
        context: PinEntryContext,
        keypad: Keypad,
        touch_handler: TouchHandler,
        seq: u8,
    },
    /// PIN modification active - multi-step: old PIN → new PIN → confirm (CCID Rev 1.1 §6.1.12)
    PinModify {
        context: PinModifyContext,
        keypad: Keypad,
        touch_handler: TouchHandler,
        seq: u8,
    },
}

#[cfg(all(feature = "stm32f469", target_arch = "arm", target_os = "none"))]
struct SmartcardWrapper {
    uart: SmartcardUart,
    heal: ccid_firmware_rs::selfhealing::FailureTracker,
    /// #583 phantom-ICC validation: the bare-DISCO card-detect pin
    /// floats HIGH when the slot shield is absent, exposing an
    /// unresponsive card to pcscd (~4 s activation timeout per
    /// SCardConnect, bench-measured). The validator latches ABSENT
    /// after PHANTOM_THRESHOLD consecutive failed activations while
    /// the pin stays asserted; any pin-low observation (shield/card
    /// motion toggles the switch) resets it. Cell because
    /// `is_card_present` takes &self.
    presence: core::cell::Cell<ccid_core::presence::PresenceValidator>,
}

/// Consecutive failed activations before a floating/absent slot is
/// reported empty. 3 keeps a slow-starting real card (one or two ATR
/// misses) visible while killing the phantom inside three connects.
// f469-only consumer (the F746 bitbang wrapper has no validator yet) —
// without the gate pass-2 clippy (-D warnings) sees it as dead code.
#[cfg(all(feature = "stm32f469", target_arch = "arm", target_os = "none"))]
const PHANTOM_THRESHOLD: u8 = 3;

#[cfg(all(feature = "stm32f469", target_arch = "arm", target_os = "none"))]
impl SmartcardWrapper {
    fn new(uart: SmartcardUart) -> Self {
        Self {
            uart,
            heal: ccid_firmware_rs::selfhealing::FailureTracker::new(),
            presence: core::cell::Cell::new(ccid_core::presence::PresenceValidator::new(
                PHANTOM_THRESHOLD,
            )),
        }
    }

    /// Record one transmit outcome in the self-healing streak and run
    /// the threshold action when it fires (power cycle + re-activation).
    /// #342: `Ok(0)` is failure-class — a mute exchange must accumulate
    /// the streak, never reset it — and is reported to the CCID layer
    /// as an honest error (the #132/H1 contract: an empty "success"
    /// once handed libccid a DataBlock while the card's legal answer
    /// was still in flight).
    fn track_transmit(
        &mut self,
        result: core::result::Result<usize, SmartcardError>,
    ) -> core::result::Result<usize, SmartcardError> {
        use ccid_firmware_rs::selfhealing::Outcome;

        let outcome = match &result {
            Ok(0) => Outcome::Mute,
            Ok(_) => Outcome::Success,
            Err(_) => Outcome::Failure,
        };
        if self.heal.record(outcome) {
            defmt::warn!(
                "SmartcardWrapper: re-init triggered (reinit_count={})",
                self.heal.reinit_count()
            );
            self.uart.power_off();
            let _ = self.uart.power_on();
        }
        match result {
            Ok(0) => Err(SmartcardError::Timeout),
            other => other,
        }
    }
}

#[cfg(all(feature = "stm32f469", target_arch = "arm", target_os = "none"))]
impl CcidSmartcardDriver for SmartcardWrapper {
    type Error = SmartcardError;

    fn power_on(&mut self) -> core::result::Result<&[u8], Self::Error> {
        // A fresh card session must not inherit the previous session's
        // failure streak (Codex review #36: one early failure in a new
        // session would otherwise trigger a hidden cold reset). The
        // pending re-init latch survives — only the CCID layer's
        // take_reinit_pending consumes it (#342).
        self.heal.session_start();
        // #583: sample the detect pin BEFORE power_on (its result holds a
        // mutable-derived borrow of the frontend), then feed the
        // activation outcome to the presence validator — the bench
        // phantom never answers; three strikes latch absent.
        let pin_asserted = self.uart.is_card_present();
        let result = self.uart.power_on();
        let obs: Option<Result<(), ()>> = if result.is_ok() {
            Some(Ok(()))
        } else {
            Some(Err(()))
        };
        self.presence.get_mut().observe(pin_asserted, obs);
        let atr = result?;
        Ok(&atr.raw[..atr.len])
    }

    fn power_off(&mut self) {
        self.heal.session_start();
        self.uart.power_off()
    }

    fn is_card_present(&self) -> bool {
        // #583: validated view — see the field docs. With the threshold
        // default this is raw-pin behavior until activations fail.
        let mut v = self.presence.get();
        let out = v.observe(self.uart.is_card_present(), None);
        self.presence.set(v);
        out
    }

    fn transmit_apdu(
        &mut self,
        command: &[u8],
        response: &mut [u8],
    ) -> core::result::Result<usize, Self::Error> {
        let result = self.uart.transmit_apdu(command, response);
        self.track_transmit(result)
    }

    fn transmit_raw(
        &mut self,
        data: &[u8],
        response: &mut [u8],
    ) -> core::result::Result<usize, Self::Error> {
        let result = self.uart.transmit_raw(data, response);
        self.track_transmit(result)
    }

    fn set_protocol(&mut self, protocol: u8) {
        self.uart.set_protocol(protocol)
    }

    /// #122 AUTO_BAUD: forward the accepted SetParameters wire timing to
    /// the USART frontend (guarded application inside `SmartcardUart`).
    fn set_wire_timing(&mut self, fi: u16, di: u8, guard_time_n: u8) {
        self.uart.set_wire_timing(fi, di, guard_time_n)
    }

    fn set_clock(&mut self, enable: bool) {
        self.uart.set_clock(enable)
    }

    fn set_clock_and_rate(
        &mut self,
        clock_hz: u32,
        rate_bps: u32,
    ) -> core::result::Result<(u32, u32), Self::Error> {
        self.uart.set_clock_and_rate(clock_hz, rate_bps)
    }

    fn xfr_error_class(&self, err: &Self::Error) -> card_interface::XfrErrorKind {
        smartcard_common::smartcard_error_class(err)
    }

    fn reinit_count(&self) -> u32 {
        self.heal.reinit_count()
    }

    /// #342: the inline re-init event — consumed by the CCID layer
    /// after command dispatch (ccid_core.rs handle_message), which
    /// refreshes the 0xD0 reinit word immediately instead of waiting
    /// for the next presence poll.
    fn take_reinit_pending(&mut self) -> bool {
        self.heal.take_reinit_pending()
    }
}

#[cfg(all(feature = "stm32f746", target_arch = "arm", target_os = "none"))]
struct SmartcardWrapper {
    bitbang: SmartcardBitbang,
}

#[cfg(all(feature = "stm32f746", target_arch = "arm", target_os = "none"))]
impl SmartcardWrapper {
    fn new(bitbang: SmartcardBitbang) -> Self {
        Self { bitbang }
    }
}

#[cfg(all(feature = "stm32f746", target_arch = "arm", target_os = "none"))]
impl CcidSmartcardDriver for SmartcardWrapper {
    type Error = BitbangError;

    fn power_on(&mut self) -> core::result::Result<&[u8], Self::Error> {
        self.bitbang.power_on()
    }

    fn power_off(&mut self) {
        self.bitbang.power_off()
    }

    fn is_card_present(&self) -> bool {
        self.bitbang.is_card_present()
    }

    fn transmit_apdu(
        &mut self,
        command: &[u8],
        response: &mut [u8],
    ) -> core::result::Result<usize, Self::Error> {
        self.bitbang.transmit_apdu(command, response)
    }

    fn transmit_raw(
        &mut self,
        data: &[u8],
        response: &mut [u8],
    ) -> core::result::Result<usize, Self::Error> {
        self.bitbang.transmit_raw(data, response)
    }

    fn set_protocol(&mut self, protocol: u8) {
        self.bitbang.set_protocol(protocol)
    }

    fn get_protocol(&self) -> u8 {
        self.bitbang.protocol()
    }

    fn set_clock(&mut self, enable: bool) {
        self.bitbang.set_clock(enable)
    }

    fn set_clock_and_rate(
        &mut self,
        clock_hz: u32,
        rate_bps: u32,
    ) -> core::result::Result<(u32, u32), Self::Error> {
        self.bitbang.set_clock_and_rate(clock_hz, rate_bps)
    }

    fn xfr_error_class(&self, err: &Self::Error) -> card_interface::XfrErrorKind {
        smartcard_common::smartcard_error_class(err)
    }

    /// #344: the Escape 0xD0 answer backed by the bit-bang state —
    /// `card_present` is read from the presence pin LIVE here, so the
    /// snapshot can never be the fabricated all-zero default with a
    /// card inserted (the core's cached value only refreshes when the
    /// serve loop runs a presence poll; a 0xD0 between polls must
    /// still see the card). Counters (apdu/nak/error/uptime) stay
    /// core-owned — #268 proved the driver cannot fabricate those.
    fn diagnostics(&self, base: &mut ccid_core::Diagnostics) {
        base.card_present = self.bitbang.is_card_present();
    }
}

/// Framebuffer draw target for embedded-graphics
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
struct FrameBufferDrawTarget {
    framebuffer: &'static mut [u16],
    width: u32,
    height: u32,
}

#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
impl FrameBufferDrawTarget {
    fn new(framebuffer: &'static mut [u16]) -> Self {
        Self {
            framebuffer,
            width: lcd::WIDTH as u32,
            height: lcd::HEIGHT as u32,
        }
    }

    fn clear(&mut self, color: Rgb565) {
        let color_raw: u16 = color.into_storage();
        for pixel in self.framebuffer.iter_mut() {
            *pixel = color_raw;
        }
    }
}

#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
impl Dimensions for FrameBufferDrawTarget {
    fn bounding_box(&self) -> Rectangle {
        Rectangle::new(Point::zero(), Size::new(self.width, self.height))
    }
}
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
impl DrawTarget for FrameBufferDrawTarget {
    type Color = Rgb565;
    type Error = core::convert::Infallible;

    fn draw_iter<I>(&mut self, pixels: I) -> Result<(), Self::Error>
    where
        I: IntoIterator<Item = Pixel<Self::Color>>,
    {
        for Pixel(point, color) in pixels {
            if point.x >= 0 && point.y >= 0 {
                let x = point.x as u32;
                let y = point.y as u32;
                if x < self.width && y < self.height {
                    let idx = (y * self.width + x) as usize;
                    if idx < self.framebuffer.len() {
                        self.framebuffer[idx] = color.into_storage();
                    }
                }
            }
        }
        Ok(())
    }
}

/// Draw the PIN entry keypad screen
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
fn draw_pin_screen(
    display: &mut FrameBufferDrawTarget,
    context: &PinEntryContext,
    keypad: &Keypad,
    pressed_button: Option<ButtonId>,
) {
    // Clear screen
    display.clear(COLOR_BG);

    // Draw title
    let title_style = MonoTextStyle::new(&FONT_10X20, COLOR_TEXT);
    let title = "Enter PIN";
    let title_x = (display.width as i32 / 2).saturating_sub((title.len() as i32 * 10) / 2);
    let _ = Text::new(title, Point::new(title_x, 50), title_style).draw(display);

    // Draw PIN mask (centered)
    let pin_len = context.buffer.len();
    let mut mask_buf = [b'*'; 16];
    let mask_str = core::str::from_utf8(&mask_buf[..pin_len.min(16)]).unwrap_or("****");
    let pin_style = MonoTextStyle::new(&FONT_10X20, COLOR_ACCENT);
    let pin_x = (display.width as i32 / 2).saturating_sub((pin_len.min(16) as i32 * 10) / 2);
    let _ = Text::new(mask_str, Point::new(pin_x, 130), pin_style).draw(display);

    // Draw keypad buttons
    for button in keypad.buttons() {
        let color = if pressed_button == Some(button.id) {
            Rgb565::CSS_SLATE_GRAY
        } else {
            button.color
        };

        // Draw button background
        let style = PrimitiveStyleBuilder::new()
            .fill_color(color)
            .stroke_color(COLOR_TEXT)
            .stroke_width(2)
            .build();

        let _ = button.bounds.into_styled(style).draw(display);

        // Draw button label (centered)
        let label_style = MonoTextStyle::new(&FONT_10X20, COLOR_TEXT);
        let label_x =
            button.bounds.top_left.x + (BUTTON_SIZE as i32 / 2) - (button.label.len() as i32 * 5);
        let label_y = button.bounds.top_left.y + (BUTTON_SIZE as i32 / 2) + 10;
        let _ = Text::new(button.label, Point::new(label_x, label_y), label_style).draw(display);
    }
}

/// Draw the PIN modification keypad screen with step-aware prompts (CCID Rev 1.1 §6.1.12)
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
fn draw_pin_modify_screen(
    display: &mut FrameBufferDrawTarget,
    context: &PinModifyContext,
    keypad: &Keypad,
    pressed_button: Option<ButtonId>,
) {
    display.clear(COLOR_BG);

    let title_style = MonoTextStyle::new(&FONT_10X20, COLOR_TEXT);

    let (title, subtitle) = match context.step {
        PinModifyStep::OldPin => ("Change PIN", "Enter current PIN"),
        PinModifyStep::NewPin => ("Change PIN", "Enter new PIN"),
        PinModifyStep::ConfirmPin => ("Change PIN", "Confirm new PIN"),
        PinModifyStep::Completed => ("Change PIN", "Done!"),
        PinModifyStep::Cancelled => ("Change PIN", "Cancelled"),
        PinModifyStep::Timeout => ("Change PIN", "Timeout"),
        PinModifyStep::Mismatch => ("Change PIN", "PINs don't match"),
        PinModifyStep::InvalidLength => ("Change PIN", "Invalid length"),
        PinModifyStep::Idle => ("Change PIN", ""),
    };

    let title_x = (display.width as i32 / 2).saturating_sub((title.len() as i32 * 10) / 2);
    let _ = Text::new(title, Point::new(title_x, 30), title_style).draw(display);

    let subtitle_style = MonoTextStyle::new(&FONT_10X20, COLOR_ACCENT);
    let subtitle_x = (display.width as i32 / 2).saturating_sub((subtitle.len() as i32 * 10) / 2);
    let _ = Text::new(subtitle, Point::new(subtitle_x, 60), subtitle_style).draw(display);

    let pin_len = context.current_buffer_len();
    let mut mask_buf = [b'*'; 16];
    let mask_str = core::str::from_utf8(&mask_buf[..pin_len.min(16)]).unwrap_or("****");
    let pin_style = MonoTextStyle::new(&FONT_10X20, COLOR_ACCENT);
    let pin_x = (display.width as i32 / 2).saturating_sub((pin_len.min(16) as i32 * 10) / 2);
    let _ = Text::new(mask_str, Point::new(pin_x, 130), pin_style).draw(display);

    for button in keypad.buttons() {
        let color = if pressed_button == Some(button.id) {
            Rgb565::CSS_SLATE_GRAY
        } else {
            button.color
        };

        let style = PrimitiveStyleBuilder::new()
            .fill_color(color)
            .stroke_color(COLOR_TEXT)
            .stroke_width(2)
            .build();

        let _ = button.bounds.into_styled(style).draw(display);

        let label_style = MonoTextStyle::new(&FONT_10X20, COLOR_TEXT);
        let label_x =
            button.bounds.top_left.x + (BUTTON_SIZE as i32 / 2) - (button.label.len() as i32 * 5);
        let label_y = button.bounds.top_left.y + (BUTTON_SIZE as i32 / 2) + 10;
        let _ = Text::new(button.label, Point::new(label_x, label_y), label_style).draw(display);
    }
}

/// Draw idle/status screen
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
fn draw_idle_screen(
    display: &mut FrameBufferDrawTarget,
    card_present: bool,
    detected_apps: &[&str],
) {
    display.clear(COLOR_BG);

    let title_style = MonoTextStyle::new(&FONT_10X20, COLOR_TEXT);
    let status_style = MonoTextStyle::new(&FONT_10X20, COLOR_ACCENT);

    let _ = Text::new("CCID Reader", Point::new(150, 60), title_style).draw(display);
    let _ = Text::new("Idle", Point::new(220, 120), status_style).draw(display);

    let card_text = if card_present {
        "Card: present"
    } else {
        "Card: absent"
    };
    let _ = Text::new(card_text, Point::new(130, 220), title_style).draw(display);

    // Display detected apps below card status
    let small_style = MonoTextStyle::new(&FONT_10X20, Rgb565::CSS_GRAY);
    let mut y = 260;
    for app_name in detected_apps {
        let _ = Text::new(app_name, Point::new(150, y), small_style).draw(display);
        y += 40;
    }

    // USB status below apps (or at 260 if no apps)
    let usb_y = if detected_apps.is_empty() { 260 } else { y };
    let _ = Text::new("USB: ready", Point::new(130, usb_y), title_style).draw(display);

    let version = option_env!("GIT_VERSION").unwrap_or("unknown");
    let _ = Text::new(version, Point::new(10, 750), small_style).draw(display);
}

/// The idle screen for the card as it is now, listing the apps found on it.
/// Every draw of it goes through here: one that passed an empty list showed a
/// card with no apps, until the card was taken out and put back.
#[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
fn draw_idle_screen_now(
    display: &mut FrameBufferDrawTarget,
    card_present: bool,
    app_enum_state: &AppEnumerationState,
) {
    let (names, count) = app_enum_state.detected_names_rows();
    draw_idle_screen(display, card_present, &names[..count]);
}

#[cfg(all(target_arch = "arm", target_os = "none"))]
#[entry]
fn main() -> ! {
    defmt::info!("CCID Reader starting...");

    let dp = pac::Peripherals::take().unwrap();

    defmt::info!("Configuring clocks...");

    #[cfg(all(feature = "stm32f469", feature = "display"))]
    let (mut rcc, mut delay) = {
        use cortex_m::peripheral::Peripherals;
        let cp = Peripherals::take().unwrap();
        let rcc = dp.RCC.freeze(
            Config::hse(8.MHz())
                .pclk1(42.MHz())
                .pclk2(84.MHz())
                .sysclk(168.MHz())
                .require_pll48clk(),
        );
        let delay = cp.SYST.delay(&rcc.clocks);
        (rcc, delay)
    };

    #[cfg(all(feature = "stm32f469", not(feature = "display")))]
    let mut rcc = dp.RCC.freeze(
        Config::hse(8.MHz())
            .sysclk(168.MHz())
            .pclk1(42.MHz())
            .pclk2(84.MHz())
            .require_pll48clk(),
    );

    #[cfg(feature = "stm32f746")]
    let clocks = {
        let rcc = dp.RCC.constrain();
        rcc.cfgr
            .hse(HSEClock::new(25.MHz(), HSEClockMode::Oscillator))
            .sysclk(216.MHz())
            .pclk1(54.MHz())
            .pclk2(108.MHz())
            .use_pll48clk(stm32f7xx_hal::rcc::PLL48CLK::Pllq)
            .freeze()
    };
    #[cfg(feature = "stm32f746")]
    defmt::info!("PLL48CLK valid: {}", clocks.is_pll48clk_valid());

    defmt::info!("Clocks OK");

    // =========================================================================
    // GPIO + Smartcard driver (target-specific)
    // =========================================================================

    #[cfg(feature = "stm32f469")]
    let hw = board_config::f469::setup(dp.GPIOA, dp.GPIOC, dp.GPIOG, dp.USART2, &mut rcc);

    #[cfg(feature = "stm32f746")]
    let hw = board_config::f746::setup(dp.GPIOA, dp.GPIOF, dp.GPIOI, dp.GPIOK, &clocks);

    let smartcard_wrapper = hw.wrapper;
    let usb_dm = hw.usb_dm;
    let usb_dp = hw.usb_dp;

    // =========================================================================
    // USB OTG FS PHY reset (fix for issue #22)
    // =========================================================================
    // After a soft reset (SYSRESETREQ from st-flash), the USB OTG FS peripheral
    // can retain stale PHY state that prevents re-enumeration. This sequence
    // (clock disable, peripheral reset, core soft reset, PHY power-cycle) ensures
    // a clean start regardless of how we got here. Pattern from microfips project.
    // Kept inline deliberately (amp-embedded-common dissolved 2026-08-31 per necessity audit; see .omo/evidence/amp-necessity-audit.md).

    #[cfg(feature = "stm32f469")]
    {
        unsafe {
            // Access RCC via PAC for clock and reset control
            let rcc = &*stm32f4xx_hal::pac::RCC::ptr();

            // Disable then re-enable USB OTG FS clock (AHB2ENR.OTGFSEN)
            rcc.ahb2enr().modify(|_, w| w.otgfsen().clear_bit());
            cortex_m::asm::delay(100);
            rcc.ahb2enr().modify(|_, w| w.otgfsen().set_bit());

            // Reset the USB OTG FS peripheral (AHB2RSTR.OTGFSRST)
            rcc.ahb2rstr().modify(|_, w| w.otgfsrst().set_bit());
            cortex_m::asm::delay(100);
            rcc.ahb2rstr().modify(|_, w| w.otgfsrst().clear_bit());
            cortex_m::asm::delay(100);

            // USB_OTG_FS_GLOBAL base: 0x5000_0000
            // GRSTCTL offset: 0x010, GCCFG offset: 0x038
            let otg_global = 0x5000_0000usize as *mut u32;

            // Wait for AHB idle (GRSTCTL.AHBIDL, bit 31)
            let mut timeout = 100_000u32;
            while otg_global.add(0x010 / 4).read_volatile() & (1 << 31) == 0 {
                timeout -= 1;
                if timeout == 0 {
                    break;
                }
            }

            // Core soft reset (GRSTCTL.CSRST, bit 0, self-clearing)
            otg_global.add(0x010 / 4).write_volatile(1);
            timeout = 100_000u32;
            while otg_global.add(0x010 / 4).read_volatile() & 1 != 0 {
                timeout -= 1;
                if timeout == 0 {
                    break;
                }
            }

            // PHY power cycle (GCCFG.PWRDWN, bit 16)
            otg_global.add(0x038 / 4).write_volatile(0);
            cortex_m::asm::delay(100);
            otg_global.add(0x038 / 4).write_volatile(1 << 16);
        }

        defmt::info!("USB PHY pre-init reset");
    }

    // =========================================================================
    // USB OTG FS
    // =========================================================================

    // After a soft reset (SYSRESETREQ from st-flash), the USB OTG FS peripheral
    // can be left in an inconsistent state where the PHY doesn't re-enumerate.
    // Cycling the RCC clock + core soft reset + PHY power cycle ensures a clean
    // start regardless of how we got here. See GitHub issue #15.
    // Kept inline deliberately (amp-embedded-common dissolved 2026-08-31 per necessity audit; see .omo/evidence/amp-necessity-audit.md).
    #[cfg(feature = "stm32f746")]
    {
        let rcc = unsafe { &*stm32f7xx_hal::pac::RCC::ptr() };

        rcc.ahb2enr.modify(|_, w| w.otgfsen().clear_bit());
        cortex_m::asm::delay(100);
        rcc.ahb2enr.modify(|_, w| w.otgfsen().set_bit());

        rcc.ahb2rstr.modify(|_, w| w.otgfsrst().set_bit());
        cortex_m::asm::delay(100);
        rcc.ahb2rstr.modify(|_, w| w.otgfsrst().clear_bit());
        cortex_m::asm::delay(100);

        // USB_OTG_FS_GLOBAL base: 0x5000_0000
        // GRSTCTL offset: 0x010, GCCFG offset: 0x038
        let otg_global = 0x5000_0000usize as *mut u32;
        unsafe {
            // GRSTCTL.AHBIDL (bit 31) — wait for AHB idle before reset
            let mut timeout = 100_000u32;
            while otg_global.add(0x010 / 4).read_volatile() & (1 << 31) == 0 {
                timeout -= 1;
                if timeout == 0 {
                    break;
                }
            }

            // GRSTCTL.CSRST (bit 0) — core soft reset, self-clearing
            otg_global.add(0x010 / 4).write_volatile(1);
            timeout = 100_000u32;
            while otg_global.add(0x010 / 4).read_volatile() & 1 != 0 {
                timeout -= 1;
                if timeout == 0 {
                    break;
                }
            }

            // GCCFG.PWRDWN (bit 16) — PHY power cycle
            otg_global.add(0x038 / 4).write_volatile(0);
            cortex_m::asm::delay(100);
            otg_global.add(0x038 / 4).write_volatile(1 << 16);
        }

        defmt::info!("USB PHY pre-init reset");
    }

    unsafe {
        dwt_watchdog::init();
    }
    defmt::info!("DWT CYCCNT initialized");

    #[cfg(feature = "stm32f469")]
    let usb_otg = USB::new(
        (dp.OTG_FS_GLOBAL, dp.OTG_FS_DEVICE, dp.OTG_FS_PWRCLK),
        (usb_dm, usb_dp),
        &rcc.clocks,
    );
    #[cfg(feature = "stm32f746")]
    let usb_otg = USB::new(
        dp.OTG_FS_GLOBAL,
        dp.OTG_FS_DEVICE,
        dp.OTG_FS_PWRCLK,
        (usb_dm, usb_dp),
        &clocks,
    );
    let usb_bus = UsbBus::new(usb_otg, unsafe { &mut USB_EP_MEMORY });
    defmt::info!("USB bus OK");

    // =========================================================================
    // Step 6: CCID class
    // =========================================================================
    let ep_int = usb_bus.interrupt::<In>(8, 10);
    let mut ccid_class = CcidClass::new(&usb_bus, smartcard_wrapper, ep_int);
    defmt::info!("CCID class OK");

    let mut usb_device = UsbDeviceBuilder::new(&usb_bus, UsbVidPid(USB_VENDOR_ID, USB_PRODUCT_ID))
        .strings(&[StringDescriptors::default()
            .manufacturer(USB_MANUFACTURER)
            .product(USB_PRODUCT)
            .serial_number(USB_SERIAL_NUMBER)])
        .unwrap()
        .device_class(0x00)
        .build();

    defmt::info!("USB device OK");

    // =========================================================================
    // Step 7: Display/Touch initialization (feature-gated)
    // =========================================================================
    #[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
    let mut display_state = {
        defmt::info!("Initializing display/touch...");

        // GPIO splits for display
        // GPIOC/GPIOG were split inside board_config::f469::setup (smartcard
        // pins); their display-relevant leftovers come back on Hardware.
        let gpiob = dp.GPIOB.split(&mut rcc);
        let gpiod = dp.GPIOD.split(&mut rcc);
        let gpioe = dp.GPIOE.split(&mut rcc);
        let gpiof = dp.GPIOF.split(&mut rcc);
        let gpioh = dp.GPIOH.split(&mut rcc);
        let gpioi = dp.GPIOI.split(&mut rcc);
        let display_pins = hw.display;

        // LCD reset
        let mut lcd_reset = gpioh.ph7.into_push_pull_output();
        lcd_reset.set_low();
        delay.delay_ms(20u32);
        lcd_reset.set_high();
        delay.delay_ms(10u32);

        // Touch I2C - MUST extract ts_int BEFORE sdram_pins!
        defmt::info!("Initializing touch I2C...");
        let mut i2c = touch::init_i2c(dp.I2C1, gpiob.pb8, gpiob.pb9, &mut rcc);
        let ts_int = display_pins.pc1.into_pull_down_input();

        // SDRAM for framebuffer
        defmt::info!("Initializing SDRAM...");
        let sdram = Sdram::new(
            dp.FMC,
            // The macro wants port-shaped values; display_pins carries the
            // leftover GPIOC (pc0) and GPIOG (pg*) SDRAM pins
            sdram_pins! {display_pins, gpiod, gpioe, gpiof, display_pins, gpioh, gpioi},
            &rcc.clocks,
            &mut delay,
        );

        // Framebuffer pointer
        let fb_ptr: *mut u16 = sdram.mem as *mut u16;

        // Display init
        defmt::info!("Initializing display...");
        let (mut display_ctrl, _) = lcd::init_display_full(
            dp.DSI,
            dp.LTDC,
            dp.DMA2D,
            &mut rcc,
            &mut delay,
            lcd::BoardHint::Unknown,
            PixelFormat::RGB565,
        );

        // Create static framebuffer slice for config_layer
        let framebuffer: &'static mut [u16] =
            unsafe { core::slice::from_raw_parts_mut(fb_ptr, lcd::FB_SIZE) };
        display_ctrl.config_layer(Layer::L1, framebuffer, PixelFormat::RGB565);
        display_ctrl.enable_layer(Layer::L1);
        display_ctrl.reload();

        // Touch controller
        defmt::info!("Initializing touch controller...");
        let touch_ctrl = touch::init_ft6x06(&i2c, ts_int);
        if touch_ctrl.is_some() {
            defmt::info!("FT6X06 touch controller initialized");
        } else {
            defmt::warn!("FT6X06 touch controller not detected");
        }

        // Create draw target from the same SDRAM memory (new slice from raw pointer)
        // This is safe because SDRAM is static memory
        let draw_target_framebuffer: &'static mut [u16] =
            unsafe { core::slice::from_raw_parts_mut(fb_ptr, lcd::FB_SIZE) };
        let mut draw_target = FrameBufferDrawTarget::new(draw_target_framebuffer);
        // The idle screen, once, before the loop. The loop draws it only when the
        // card's presence changes, and at boot nothing has: until a card came and
        // went, the layer scanned the SDRAM as it found it. On the board
        // (2026-12-21, STM32F469I-DISCO) that was the previous image's last picture,
        // still in the SDRAM after the reset; from a cold start it is whatever the
        // uninitialised memory holds.
        draw_idle_screen_now(&mut draw_target, false, &AppEnumerationState::new());

        Some((draw_target, touch_ctrl, i2c))
    };

    #[cfg(not(feature = "display"))]
    let display_state: Option<()> = None;

    // The millisecond tick. SysTick's exception handler (above) increments TICK_COUNT, and nothing
    // had started SysTick for it: the bring-up used it only as a blocking delay, which stops the
    // counter when it is done and never arms its interrupt. On the board (2026-12-22, F469I-DISCO):
    // CSR 0x00000000 and get_tick_ms() 0, seconds into a run — so no PIN entry could time out,
    // and a host that had asked for one waited for an answer that never came. SysTick is started
    // here, after the delay's last use; nothing uses it as a delay after this point.
    #[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
    {
        let mut syst = unsafe { cortex_m::peripheral::Peripherals::steal().SYST };
        // The firmware's own clock, as its diagnostics count DWT cycles with it.
        let hclk = ccid_firmware_rs::ccid_core::UPTIME_CLOCK_HZ;
        syst.set_clock_source(cortex_m::peripheral::syst::SystClkSource::Core);
        syst.set_reload(hclk / 1000 - 1); // 1 ms; the reload register takes 24 bits: any clock up to 16.7 GHz
        syst.clear_current();
        syst.enable_interrupt();
        syst.enable_counter();
        defmt::info!(
            "SysTick started as the millisecond tick: {} cycles per tick",
            hclk / 1000
        );
    }
    defmt::info!("Entering main loop");

    // =========================================================================
    // Step 8: Main loop
    // =========================================================================
    #[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
    let mut mode = AppMode::Normal;

    #[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
    let mut last_card_present = false;

    #[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
    let mut app_enum_state = AppEnumerationState::new();

    loop {
        // Always poll USB - required for both normal CCID and PIN entry modes
        usb_device.poll(&mut [&mut ccid_class]);

        #[cfg(all(feature = "display", target_arch = "arm", target_os = "none"))]
        {
            match &mut mode {
                AppMode::Normal => {
                    if ccid_class.is_pin_entry_active() {
                        if let Some((seq, params)) = ccid_class.take_secure_params() {
                            defmt::info!("Entering PIN mode, seq={}", seq);
                            let mut context = PinEntryContext::new(params);
                            context.start(get_tick_ms());
                            let keypad = Keypad::new();
                            let touch_handler = TouchHandler::new();
                            mode = AppMode::PinEntry {
                                context,
                                keypad,
                                touch_handler,
                                seq,
                            };
                        }
                    } else if ccid_class.is_pin_modify_active() {
                        // Check for PIN modify (CCID Rev 1.1 §6.1.12)
                        if let Some((seq, params)) = ccid_class.take_secure_modify_params() {
                            defmt::info!("Entering PIN modify mode, seq={}", seq);
                            let mut context = PinModifyContext::new(params);
                            context.start(get_tick_ms());
                            let keypad = Keypad::new();
                            let touch_handler = TouchHandler::new();
                            mode = AppMode::PinModify {
                                context,
                                keypad,
                                touch_handler,
                                seq,
                            };
                        }
                    } else if let Some((ref mut draw_target, _, _)) = display_state {
                        let card_present = ccid_class.is_card_present();
                        let card_active = ccid_class.is_card_active();
                        if card_present != last_card_present {
                            if !card_present {
                                app_enum_state.reset();
                            }
                            draw_idle_screen_now(draw_target, card_present, &app_enum_state);
                            last_card_present = card_present;
                        } else if card_active && !app_enum_state.is_enumerated() {
                            app_enum_state
                                .enumerate_if_needed(ccid_class.handler_mut(), card_active);
                            draw_idle_screen_now(draw_target, card_present, &app_enum_state);
                        }
                    }
                }
                AppMode::PinEntry {
                    context,
                    keypad,
                    touch_handler,
                    seq,
                } => {
                    // Poll touch
                    let touch_point =
                        if let Some((_, ref mut touch_ctrl, ref mut i2c)) = display_state {
                            if let Some(ref mut t) = touch_ctrl {
                                // td_status, not detect_touch: that one loops until something touches the panel. A PIN pad with
                                // nobody at it would never reach its timeout, its next redraw, or -- since USB is polled at the
                                // top of this loop -- its host again. On the board (2026-12-22, F469I-DISCO): the first turn
                                // entered it and never returned. The count of fingers is the register's low nibble.
                                if let Ok(num) = t.td_status(i2c).map(|status| status & 0x0F) {
                                    if num > 0 {
                                        if let Ok(point) = t.get_touch(i2c, 1) {
                                            Some(Point::new(point.x as i32, point.y as i32))
                                        } else {
                                            None
                                        }
                                    } else {
                                        None
                                    }
                                } else {
                                    None
                                }
                            } else {
                                None
                            }
                        } else {
                            None
                        };

                    // Process through TouchHandler
                    let button = touch_handler.process(keypad, touch_point);

                    // Handle button press
                    if let Some(btn) = button {
                        match btn {
                            ButtonId::Digit(d) => {
                                context.add_digit(d);
                                defmt::debug!("PIN digit: {}", d);
                            }
                            ButtonId::Backspace => {
                                context.backspace();
                            }
                            ButtonId::Ok => {
                                context.submit();
                                defmt::info!("PIN submitted, len={}", context.buffer.len());
                            }
                            ButtonId::Cancel => {
                                context.cancel();
                                defmt::info!("PIN cancelled");
                            }
                            ButtonId::None => {}
                        }
                    }

                    // Check timeout
                    if context.check_timeout(get_tick_ms(), 1000) {
                        defmt::warn!("PIN entry timeout");
                    }

                    // Redraw screen
                    if let Some((ref mut draw_target, _, _)) = display_state {
                        draw_pin_screen(draw_target, context, keypad, touch_handler.pressed());
                    }

                    // Check if complete
                    if context.is_complete() {
                        if let Some(result) = context.result() {
                            defmt::info!("PIN entry complete: {}", result.as_str());
                            let params = context.params;
                            let buffer = context.buffer.clone();
                            ccid_class.set_pin_result(*seq, result, buffer, params);
                        }
                        mode = AppMode::Normal;
                        last_card_present = ccid_class.is_card_present();
                        // The idle screen again. The assignment above keeps the loop from seeing a change of
                        // the card, and so from redrawing: without this the keypad stayed up after the entry
                        // had ended (on the board, 2026-12-22, after an entry timed out: #669).
                        // It is the loop's own screen, the apps found on the card included; and a
                        // card that went while the keypad was up takes its apps with it, as the
                        // loop drops them when it sees a card go.
                        if !last_card_present {
                            app_enum_state.reset();
                        }
                        if let Some((ref mut draw_target, _, _)) = display_state {
                            draw_idle_screen_now(draw_target, last_card_present, &app_enum_state);
                        }
                        defmt::debug!(
                            "Returned to Normal mode, card_present={}",
                            last_card_present
                        );
                    }
                }
                AppMode::PinModify {
                    context,
                    keypad,
                    touch_handler,
                    seq,
                } => {
                    let touch_point =
                        if let Some((_, ref mut touch_ctrl, ref mut i2c)) = display_state {
                            if let Some(ref mut t) = touch_ctrl {
                                if let Ok(num) = t.td_status(i2c).map(|status| status & 0x0F) {
                                    if num > 0 {
                                        if let Ok(point) = t.get_touch(i2c, 1) {
                                            Some(Point::new(point.x as i32, point.y as i32))
                                        } else {
                                            None
                                        }
                                    } else {
                                        None
                                    }
                                } else {
                                    None
                                }
                            } else {
                                None
                            }
                        } else {
                            None
                        };

                    let button = touch_handler.process(keypad, touch_point);

                    if let Some(btn) = button {
                        match btn {
                            ButtonId::Digit(d) => {
                                context.add_digit(d);
                                defmt::debug!("PIN modify digit: {}", d);
                            }
                            ButtonId::Backspace => {
                                context.backspace();
                            }
                            ButtonId::Ok => {
                                let result = context.submit();
                                defmt::info!(
                                    "PIN modify step submitted, result={}",
                                    result.as_str()
                                );
                            }
                            ButtonId::Cancel => {
                                context.cancel();
                                defmt::info!("PIN modify cancelled");
                            }
                            ButtonId::None => {}
                        }
                    }

                    if context.check_timeout(get_tick_ms(), 1000) {
                        defmt::warn!("PIN modify timeout");
                    }

                    if let Some((ref mut draw_target, _, _)) = display_state {
                        draw_pin_modify_screen(
                            draw_target,
                            context,
                            keypad,
                            touch_handler.pressed(),
                        );
                    }

                    if context.is_complete() {
                        if let Some(result) = context.result() {
                            defmt::info!("PIN modify complete: {}", result.as_str());
                            ccid_class.set_pin_modify_result(
                                *seq,
                                result,
                                context.old_buffer.clone(),
                                context.new_buffer.clone(),
                                context.params,
                            );
                        }
                        mode = AppMode::Normal;
                        last_card_present = ccid_class.is_card_present();
                        // The idle screen again. The assignment above keeps the loop from seeing a change of
                        // the card, and so from redrawing: without this the keypad stayed up after the entry
                        // had ended (on the board, 2026-12-22, after an entry timed out: #669).
                        // It is the loop's own screen, the apps found on the card included; and a
                        // card that went while the keypad was up takes its apps with it, as the
                        // loop drops them when it sees a card go.
                        if !last_card_present {
                            app_enum_state.reset();
                        }
                        if let Some((ref mut draw_target, _, _)) = display_state {
                            draw_idle_screen_now(draw_target, last_card_present, &app_enum_state);
                        }
                        defmt::debug!(
                            "Returned to Normal mode, card_present={}",
                            last_card_present
                        );
                    }
                }
            }

            ccid_class.process_pin_result();
            ccid_class.process_pin_modify_result();
        }

        #[cfg(not(feature = "display"))]
        {
            // No display - nothing else to do
        }
    }
}

// Stub main for host compilation (tests, docs, etc.)
// The firmware binary only runs on ARM targets, but cargo test
// on CI needs a valid main() for the x86_64 host.
#[cfg(not(all(target_arch = "arm", target_os = "none")))]
fn main() {
    // This binary is only meaningful on ARM embedded targets
}
