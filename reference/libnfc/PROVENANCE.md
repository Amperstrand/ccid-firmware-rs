# reference/libnfc — quote-only excerpts (PROVENANCE)

Upstream: [github.com/nfc-tools/libnfc](https://github.com/nfc-tools/libnfc)
— the free/libre NFC library, this repo's ISO 14443-A framing reference
(issue #142's named source for the ISO 14443-3/4 quote-locks).

Pin: repository HEAD `3fa0751ad58fb0053d3de2e61bbbd4066259104c`
(2025-03-05) — the commit this copy was made from (2026-12-23); the
last commit touching each file at that HEAD:

| File | Last commit touching it |
|---|---|
| `libnfc/nfc.c` | `9dc65e4` (2024-02-16, "Refactor HAL macro using gcc statement expressions…") |
| `libnfc/target-subr.c` | `a07d879` (2020-05-11, "rework NMT_END_ENUM") |
| `libnfc/iso14443-subr.c` | `04ef5ca` (2017-02-18, "Reduce variables scopes") |
| `include/nfc/nfc-types.h` | `5c3c468` (2020-05-22, "Restore nfc_modulation_type order of v1.7.1") |

Verify: `git ls-remote https://github.com/nfc-tools/libnfc.git HEAD`.

License: **LGPL-3.0-or-later** (the COPYING file is the GNU LGPL v3;
every kept file carries the LGPL notice verbatim in its header). A
GPL-compatible license — the same quote-only class as the GPL-2.0
kernel NCI excerpts and the GPL-3.0 iso14443-rs excerpt already in
`reference/` (AGENTS.md "Vendoring policy" class 1: quote-only
reference copies, never compiled, never linked, license headers kept,
trimmed to what we quote).

## Files

| File | Original path | Kept | What we quote |
|---|---|---|---|
| `nfc.c` | `libnfc/nfc.c` | trimmed (the `nfc_initiator_transceive_bits` doc block + body) | The REQA (0x26) 7-bit short-frame contract — the quote behind `crates/mfrc522-pcd`'s `Frame::Short` (`transceive::<2>(…, 7, 0)`): a full 8-bit byte with REQA's value gets no answer, the command must be 7 bits + parity |
| `target-subr.c` | `libnfc/target-subr.c` | trimmed (the verbose ATS decode) | The FSD/FSDI table (`iMaxFrameSizes[] = {16, 24, 32, 40, 48, 64, 96, 128, 256}`, indexed `abtAts[0] & 0x0F` — T0's FSCI nibble), the TA(1)/TB(1)/TC(1) presence bits in T0, the historical-bytes length |
| `iso14443-subr.c` | `libnfc/iso14443-subr.c` | trimmed (`iso14443a_locate_historical_bytes`) | The T0 interface-byte presence walk (`@see ISO/IEC 14443-4 (5.2.7 Historical bytes)`) that `crates/pn7160-nci`'s `ats_to_atr` mirrors |
| `nfc-types.h` | `include/nfc/nfc-types.h` | trimmed (`nfc_iso14443a_info`) | `abtAts[254]` and the FSD-2 / FSD=256-for-FSDI=8-in-RATS note — the ATS size ceiling |

## What is deliberately NOT here

The PN532 user manual (UM0701) and the MFRC522 datasheet — the other
two sources issue #142 named for this task. NXP's terms grant no
license to redistribute their text: the manuals are "© NXP B.V. … All
rights reserved", and NXP's Terms and Conditions of Commercial Sale §4
license documentation only "with the Product … only 1 copy for each
unit" (research 2026-12-23, recorded on issue #142). The constants
those PDFs would have carried are cross-cited instead: the S-block/WTX
half is already held by `reference/iso14443-rs` (`ISODEP`), and
REQA/WUPA/FSDI/ATS are quoted from libnfc here. (The UM11495 lane —
`docs/quote-sources/um11495-quotes.md` — predates this reading and is
the owner's standing decision, untouched by this copy.)

## Maintenance

On a re-pin, re-copy the kept regions at the new commit and update this
file in the same commit — the spec-quote-drift CI leg re-verifies every
`// LIBNFC*:` marker against the new revision (sources:
`[sources.LIBNFC]`, `[sources.LIBNFC_ATS]`, `[sources.LIBNFC_HIST]`,
`[sources.LIBNFC_TYPES]` in `specquotes.toml`).
