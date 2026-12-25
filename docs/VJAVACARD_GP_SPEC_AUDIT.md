# vjavacard card manager against the GlobalPlatform specifications (amperstrand-ops#236)

**Method**: clause-by-clause comparison of the simulated card's card
manager — `tests/hardware/host/vjavacard/src/main/java/org/amperstrand/gp/`
(`CardManager`, `SecureChannel`, `GpCrypto`, `LoadFile`, `CapBundle`, `Ber`)
and the SELECT answering in `VpcdBridge` — against:

- **GP 2.3.1** — GlobalPlatform Card Specification 2.3.1, public release,
  March 2018 (GPC_SPE_034). Section and table numbers below are its own.
- **SCP03** — GlobalPlatform Secure Channel Protocol '03', v1.1.2 (2019).
- **The fleet's answers, where they are on record** — the card ledger,
  issue #127. The simulator's charter (amperstrand-ops, session H8) is to
  answer like the bench J3R180s: where the text leaves a choice, the fleet's
  answer is taken; where the charter itself names an answer, the charter's.

Date: 2026-12-25. Author: the amperstrand-ops#236 session. No hardware in the
loop beyond the vJavaCard seat itself for this change (§6); the fleet's card
was asked the same day, and its answers are quoted where they are known (§4,
§5).

**Scope.** What the card manager implements: SELECT of the ISD, GET DATA
(CPLC, Card Data), GET STATUS, INSTALL [for load] and INSTALL [for install
and make selectable], LOAD, DELETE [card content], and the initiation of an
SCP02 or SCP03 channel (INITIALIZE UPDATE, EXTERNAL AUTHENTICATE, C-MAC).
Not implemented, therefore not audited: PUT KEY, STORE DATA, SET STATUS,
MANAGE CHANNEL, card and application life cycle management, delegated
management, DAP verification, R-MAC, and the other secure channel protocols.

## 1. Summary

Eight deviations, all fixed in this change (§2). The one with teeth was F1:
the Card Recognition Data named wrong tags and wrong protocol identifiers, so
a client that trusted it would have been told the card speaks protocols it
does not. It survived #680 because nothing on the bench parses that data —
GlobalPlatformPro only looks for the ISD in it.

F2, F3 and F7 came from reading the response-message clauses against the
code; F3 also from the fleet's own listing, which is on record: the ISD's
life cycle and privileges are now the bench card's, not a guess.

Three lenient and three strict habits are kept on purpose and recorded (§4).
One of them was left open there, the session abort rules; the card settled
it on 2026-12-25 and the follow-up of the same session implemented it (§4,
last item). Four questions only a real card can settle were listed for the
physical-card session (§5); two of them are answered there now.

## 2. Fixed in this change

### F1 — Card Recognition Data: wrong tags, wrong identifiers

*The text.* Annex H, Table H-1 (Format 1) puts three things under tag `'73'`:
tag `'60'` with `{globalPlatform 2 v}`, "OID for Card Management Type and
Version"; tag `'63'` with `{globalPlatform 3}`, "OID for Card Identification
Scheme"; and tag `'64'` with `{globalPlatform 4 scp i}`, "OID for Secure
Channel Protocol of the Issuer Security Domain and its implementation".
Note 3: "Tag '63': The OID {globalPlatform 3} indicates a GlobalPlatform card
that is uniquely identified by the Issuer Identification Number (IIN) and Card
Image Number (CIN)". Note 4: "'i' identifies the eventual implementation."
The GlobalPlatform arc is '2A864886FC6B' (H.1.1). The implementation value
is '15' for this card's SCP02 (E.1.1: "'i' = '15': Initiation mode explicit,
C-MAC on modified APDU, ICV set to zero, ICV encryption for C-MAC session, 3
Secure Channel Keys, unspecified card challenge generation method, no R-MAC")
and '00' for its SCP03 in the default configuration (SCP03 Table 5-1: random
card challenge, no R-MAC, no R-ENCRYPTION).

*As it was.* Both protocol OIDs sat under tag `'63'` with the subidentifiers
`.4.2.2` and `.4.3.3`; there was no `{globalPlatform 3}` and no tag `'64'`.

*Now.* `CardManager.recognitionData()`: `'63' 09 06 07 2A864886FC6B03`; one
`'64' 0B 06 09 2A864886FC6B040215` for SCP02 and `'64' 0B 06 09
2A864886FC6B040300` for SCP03, each once, for whichever protocols the
configuration has keys for.

*Checked by:* "GET DATA 0066 answers the card recognition data" (structure,
not a byte string: the tags and the OIDs, parsed).

### F2 — the ISD's FCI lacked a mandatory data object

*The text.* Table 11-82 (File Control Information): `'6F'` Mandatory,
`'84'` Mandatory, `'A5'` Mandatory, `'73'` Optional, `'9F6E'` Optional,
`'9F65'` "Maximum length of data field in command message" **Mandatory**.

*As it was.* `'6F' ['84' AID] ['A5' ['73' …]]` and no `'9F65'`.

*Now.* `'6F' ['84' AID] ['A5' ['9F65' 01 FF] ['73' …]]`. The value is the
fleet's: the bench card answers its SELECT with
`6F10 8408 A000000151000000 A504 9F6501FF 9000` (issue #127, 2026-12-25).
That FCI carries no `'73'`; this card keeps giving it (optional, and the
one place a client can read the protocols without a GET DATA).

### F3 — the ISD's registry entry: life cycle, privileges, and a missing tag

*The text.* 11.1.1: "The Issuer Security Domain inherits the card Life Cycle
State" (Table 11-6: OP_READY is `'01'`; INITIALIZED is `'07'`). 11.4.3.1:
"For the Issuer Security Domain (P1.b1=1) and for Applications (including
Security Domains) (P1.b2=1), the AID (tag '4F'), the Life Cycle State (tag
'9F70') and Privileges (tag 'C5') shall be present". Table 11-36 codes `'C5'`
on three bytes. The fleet (issue #127, 2026-12-24, one authenticated listing
of card 50942720/6782): "ISD `A000000151000000` OP_READY, privileges
`9EFE80`".

*As it was.* Life cycle `07` (GlobalPlatformPro printed
`ISD: A000000151000000 (INITIALIZED)`), no `'C5'`, and an instance's `'C5'`
was echoed at whatever length the client had sent — zero bytes for the
specter client.

*Now.* Life cycle `01`, `'C5' 03 9EFE80` — Table 11-7 to 11-9: byte 1
Security Domain, Card Lock, Card Terminate, Card Reset and CVM Management;
byte 2 all but Global Service; byte 3 Receipt Generation — and every `'C5'`
padded to three bytes, byte 1 first. GlobalPlatformPro now prints
`ISD: A000000151000000 (OP_READY)` and the thirteen privileges, as it does
on the bench cards.

*Checked by:* "authenticated: GET STATUS lists the ISD alone", "GET STATUS
lists the load file and the instances", and by hand with `gp -l` under SCP02
and SCP03 (§6).

### F4 — GET STATUS answered before any authentication

*The text.* Table 11-2 (Minimum Security Level): GET STATUS — AUTHENTICATED.

*As it was.* A plain GET STATUS was answered; only once a channel was open
was it required to come MAC'd.

*Now.* `requireChannel` as for INSTALL, LOAD and DELETE: `6982` without an
authenticated channel.

*Checked by:* "before any authentication: GET STATUS is refused (6982);
Table 11-2 wants AUTHENTICATED".

### F5 — GET STATUS [get next] accepted for the ISD alone

*The text.* 11.4.2.2: "When retrieving the status of the Issuer Security
Domain only, the get next occurrence indicator shall be rejected."

*As it was.* `80 03` was taken (and answered `6A86` later, as "nothing
left", or returned the entry again in the no-blocks configuration).

*Now.* `6A86`.

### F6 — GET STATUS search criteria refused instead of searched or ignored

*The text.* 11.4.2.3: "The GET STATUS command message data field shall
contain at least one TLV coded search qualifier: the AID (tag '4F'). It
shall be possible to search for all the occurrences that match the selection
criteria according to the reference control parameter P1 using a search
criteria of '4F' '00'. It shall be possible to search for all occurrences
with the same RID. Other search criteria may be added. … When not supported
by the card, additional search criteria shall be ignored." And of the tag
list: "When not supported by the card, the tag list shall be ignored."
11.4.2.1, of P1 `'80'`: "In this case the search criteria is ignored and the
Issuer Security Domain information is returned." Table 11-39: `'6A88'`
Referenced data not found, `'6A80'` Incorrect values in command data.

*As it was.* Any non-empty value in the data field — a search AID, a tag
list, anything — was `6700`.

*Now.* An empty `'4F'` lists the kind, as before. A non-empty `'4F'` selects
the entries whose AID starts with it (a RID, a whole AID). Other search
criteria and a tag list are ignored. A data field without `'4F'`, or not
TLV, is `6A80` for the load-file and application kinds; for the ISD alone the
search criteria is ignored altogether.

*Checked by:* "GET STATUS: a search AID selects the entries whose AID start
with it; what the card does not support is ignored".

### F7 — INSTALL, LOAD and DELETE answered with no data field

*The text.* 11.5.3: "A data field shall always be returned in the response
message. Confirmation data or a single byte of '00' may be returned."
11.5.3.1: "If an INSTALL [for load] command … is being issued, a single byte
of '00' shall be returned indicating that no additional data is present."
11.6.3.1: "If the LOAD command does not contain the last block in the
sequence, a single byte of '00' shall be returned … If the Issuer Security
Domain processes the LOAD command containing the last block in the sequence,
a single byte of '00' shall be returned." 11.2.3: "A data field shall always
be returned", with the length byte of the Delete Confirmation mandatory
(Table 11-25).

*As it was.* `9000` and nothing else, on all three commands.

*Now.* `00 9000` (`noConfirmation()`).

*Checked by:* byte-for-byte in "INSTALL [for load] then LOAD", "DELETE: an
instance goes …", and by hand through GlobalPlatformPro's install and delete
(§6). The firmware client's install-and-delete host test passes over it.

### F8 — cosmetic, found on the way

The comment and the test name at EXTERNAL AUTHENTICATE had the two forms
the wrong way round: the level in P1 with P2 `'00'` is the form both
specifications define (E.5.2.2 to E.5.2.4; SCP03 7.1.2.2 to 7.1.2.4); a
level in P2 is the form no GP 2.3 text defines. Both forms were taken when
this audit merged; the follow-up (amperstrand-ops#236) pinned the card to
the defined one. Also in this change, not from the specification:
`CapBundle.aidFromUri` threw away the first characters of an `<applet-AID>`
element that was a bare AID instead of an `//aid/` URI — the applet would
have been registered under a mangled AID — and now says so; and the bridge's
JCRE stand-in replaces only an applet's *absent* SELECT answer (`6D00`, or a
bare `9000`) with an FCI, and leaves it an answer the applet chose (`6985`,
`6A82`, …).

## 3. Checked and conformant

| Clause | What the text asks | What the card does |
|---|---|---|
| 11.1.4.1, Table 11-11 | GP commands on CLA `'80'`; proprietary secure messaging on CLA `'84'` | plain on `80`, MAC'd on `84`, anything else refused |
| Table 11-2 | DELETE, INSTALL, LOAD: AUTHENTICATED; GET DATA: None | `6982` outside a channel for the three; CPLC and Card Data read before any authentication |
| 11.1.3, Table 11-10 | the general error conditions | used with their meanings: `6700`, `6982`, `6985`, `6A86`, `6D00` |
| E.5.1.4, E.5.1.5, Table E-9 | SCP02 INITIALIZE UPDATE: P2 `'00'`, 8-byte challenge, `6A88` for a key version the card does not have | so |
| Table E-8 | SCP02 response: 10 bytes diversification data, key version, `'02'`, 2-byte sequence counter, **6**-byte card challenge, 8-byte card cryptogram | 28 bytes, in that order |
| SCP03 7.1.1, Tables 7-2 to 7-4 | P2 `'00'`; response 10 + 3 (version, `'03'`, `'i'`) + challenge + cryptogram; `6A88` | so, 29 bytes with the 8-byte challenge |
| E.5.2.2 to E.5.2.7; SCP03 7.1.2.2 to 7.1.2.7 | EXTERNAL AUTHENTICATE: level in P1, P2 `'00'`, no response data, `9000` | so; any other P1 or P2 is `6A86` and spends nothing |
| E.4.4 (SCP02), 6.2.4 (SCP03) | C-MAC: the verified MAC is the next ICV; SCP03 MAC is 8 bytes of AES-CMAC | so; known-answer tests in `CryptoKat` |
| Table E-1, SCP03 Table 5-1 | `'i'` of the channel actually run | `15` / `00`, in the Card Recognition Data (F1) |
| Tables E-4, 7-1 | INITIALIZE UPDATE and EXTERNAL AUTHENTICATE mandatory; R-MAC session commands optional | the first two only |
| 11.4.2.1, Table 11-33 | P1 `'80'`, `'40'`, `'20'`, `'10'` "shall be supported" | exactly these four; others `6A86` |
| 11.4.2.2 | a get-next without a preceding get-first is rejected | `6A86` |
| Tables 11-36, 11-37, 11-38 | `'E3'` per entry; `4F`, `9F70`, `C5` for ISD and applications; `4F`, `9F70`, `CE` for load files, `CE` the 2-byte major.minor of the CAP; `63 10` while more follows | so (F3, F8 aside) |
| Table 11-41, Table 11-42 | INSTALL [for load], P1 `'02'`: five length-prefixed fields | so, with the load-file data block hash length |
| Table 11-41, Table 11-43 | INSTALL [for install and make selectable], P1 `'0C'`: ELF AID, module AID, application AID, privileges, install parameters, application parameters | so |
| Table 11-55, Table 11-60 | INSTALL: `6A80`, `6A84`, `6A88`; LOAD: `6A84` | so |
| 11.6.2.1, 11.6.2.2, Table 11-58 | LOAD: P1 b8 marks the last block, the rest RFU; P2 the block number "from '00'", strictly sequential; the image in `'C4'` | so; `6A86` for a wrong block number or a set RFU bit |
| Tables 11-21 to 11-23, 11-26 | DELETE: P1 `'00'`, P2 b8 "delete object and related object", one `'4F'`; `6A88` when not found | so; the ISD is never deleted (`6A88`); a load file with instances on it needs b8, else `6985` |
| 11.1.1, Tables 11-3, 11-4 | load file LOADED `'01'`; application SELECTABLE `'07'` | so |
| 11.9.2.3 | SELECT of the ISD with an empty data field is a case 2 command | taken with or without Le |

## 4. Kept: deliberate departures

**A failed authentication answers `63 Cn`, then `6983`.** The
specifications have no retry counter: E.5.2.7 and Table 7-7 give one answer
for a wrong host cryptogram, `'63' '00'` "Authentication of host cryptogram
failed", and 9.6.7 makes velocity checking optional ("Velocity checking may
be implemented"). The simulator counts down instead (`63 02`, `63 01`) and
locks the card manager (`6983`). That is the charter's instruction — the
fleet's J3R180 is said to answer so — and it is what the firmware client's
retry handling is developed against. Caveat on the record: the ledger holds
no observed `63 CX` from a real card (§5).

**INSTALL takes a zero-length privileges field.** Table 11-43 says the
length is `'01'` or `'03'`, mandatory. The specter client sends none; it is
taken, and listed as three zero bytes.

**Only the C-MAC security level is entered.** EXTERNAL AUTHENTICATE with any
P1 but `'01'` is `6A86`. Table 11-11 and Table 7-6 define the other levels;
the card does not offer C-DECRYPTION or R-MAC. GlobalPlatformPro's default
level is `'01'` and the specter client sends `'01'`, so neither reference
client meets the refusal.

**SCP03 beyond the default configuration.** With a 16-byte challenge
configured (the S16 mode of GP Amendment D), 16-byte challenges and
cryptograms and both MAC lengths are taken, and the key information's `'i'`
is `'01'` where SCP03 v1.1.2 Table 5-1 has RFU bits there. The Card
Recognition Data still says `'00'`. Amendment D is not among the texts this
audit was read against; this configuration is not the default and is not
proven against a real card.

**Status words from ISO 7816-4 that the GP tables do not list.** `6A89`
(already exists), `6A81` (function not supported), `6A82` (application not
found), `6986` (no preceding INITIALIZE UPDATE), `6F00` (an applet's
`install()` threw). All legal under 11.1.3's reference to ISO 7816-4; none
is a GP-defined answer. A malformed DELETE data field answers `6700` where
Table 11-26 would say `6A80`.

**Small interpretations.** P1 `'10'` (load files *and their modules*) is
answered like `'20'`: Java Card packages are not reported as separate
modules. The fleet's card lists them, under `'84'`; the simulator's answer
is kept, a known difference. A get-next on an exhausted list answers `6A86`;
Table 11-39 offers `6A88`. The fleet's card answers `6A86` too (2026-12-25),
and it answers `6A86` to a get-next when nothing was cut into blocks; the
simulator does the same since the follow-up of amperstrand-ops#236. The
get-next cursor lives until the card session ends, not until the card
manager is deselected.

**Seen on the fleet's card on 2026-12-25, not copied (ccid-firmware-rs#127).**
It honours a tag list: with `5C 03 4F 9F70` the entry has those two tags
only (the simulator ignores the tag list, as 11.4.3.1 allows). Without one,
every entry carries more than 11-36 and 11-37 ask: the ISD `4F 9F70 C5 C4
A0000001515350 CC A000000151000000`, an application `4F 9F70 C5 000000 C4
<load file> CC <ISD>`, a load file `4F 9F70 CE <version> CC <ISD>`; the
simulator sends the mandatory tags. A listing is cut at 239 bytes, in the
middle of an entry (the simulator cuts at `statusblock`, off by default).
INITIALIZE UPDATE with `'FF'` in P1 is `6A86` on the card (`6A88` here);
`'00'` brings the card's own version on both.

**The session abort rules (left open by the first change, implemented in its
follow-up).** Chapter 10 and the protocol rules (E.1.6 for SCP02, 5.5 for
SCP03) say that a command with the wrong or failed protection "shall be
rejected with a security error, the Secure Channel Session aborted and the
Current Security Level reset to NO_SECURITY_LEVEL", and that from then on
every command of that application session is "rejected with a security
error" until the session is terminated. The fleet's card keeps the rule: on
2026-12-25 a plain CPLC read inside an authenticated session was refused
`6982`, and the MAC'd GET STATUS after it `6982` (ccid-firmware-rs#127). The
first change refused the offending command and kept the channel, so a client
that slipped one plain command into an authenticated session passed on the
simulator and failed on the card. The simulator now aborts the session on a
plain command and on a MAC that does not verify alike — the same sentence of
E.1.6 covers both; the card was asked the first only — and refuses every
command with `6982` until a new INITIALIZE UPDATE or the end of the card
session. A selection ends both, as E.1.6's list says ("Termination of the
Application Session (e.g. new Application selection)"): a plain SELECT is
answered and the channel is gone, a MAC'd SELECT has its MAC verified first
(it used to be routed with its MAC still in the name). The fleet's card was
not asked what a selection does to its channel. Before, the channel outlived
a selection, so one client left it open for the next; with the abort rules
that made the next client's plain CPLC read `6982`. E.4.4's point is moot
after an abort: there is no next ICV to retain. No retry is spent by an abort.

## 5. Open: what only the bench card can settle

1. **Does the fleet's J3R180 answer `63 CX` and `6983` to a wrong host
   cryptogram?** The charter says so; the ledger has no observation. One
   deliberate failed EXTERNAL AUTHENTICATE would settle it and is
   budget-bearing (one retry spent, refunded by a later success per the
   ledger): the owner's call.
2. **Does a plain command, or a failed MAC, inside an authenticated session
   abort it?** A plain command does: `6982`, then `6982` to the next MAC'd
   command (2026-12-25; §4, last item). A failed MAC was not sent to the
   card; the simulator follows E.1.6 for it.
3. **What is the fleet's Card Recognition Data?** Table 11-2 gives GET DATA
   no minimum security level, so `80 CA 00 66 00` is in the zero-risk set.
   It would give the fleet's card-specification OID, its SCP list and its
   `'i'` values — the three things F1 had wrong for lack of a source.
   Read on 2026-12-25; it is in the ledger verbatim. Its shape differs from
   F1's: no key version after the SCP02 OID, no version after the SCP03 OID,
   two more OIDs after them. The simulator's answer is left as F1 set it; a
   reading for a later change.
4. **Is the ISD's FCI the same by AID as by empty name?** The ledger holds
   the empty-name form only.

Read on the card on 2026-12-25: a real entry's `'C5'` is three bytes, as F3
set, and `'CC'` appears on every entry of the card, naming the ISD as the
associated security domain (it does not here).

## 6. How this was checked

- **JUnit**, `CardManagerTest`: 82 tests, 0 failures (77 before this work,
  79 after the first change; the follow-up adds the session abort rules, the
  selection that ends the channel, and the get-next check). Each finding has
  its check named above.
- **The host tests on the vJavaCard seat**, by hand, with this change's jar
  on a bridge started for the purpose: `tests/hardware/host/test_vjavacard.py`
  — 9 of 13 pass (ATR shape, SELECT answers, `gp -l` on the card manager,
  the plain INSTALL refusal, the firmware client's install-and-delete, …);
  4 are `TestEstabProbe`, pure `/proc/net/tcp` parsing that needs the
  repository root as the working directory and passes from there; 2
  smartpgp tests were deselected (they need a different bridge).
- **GlobalPlatformPro** 26.11.29-SNAPSHOT, on the same bridge: `--install`
  over SCP03, `-l` over SCP02 and over SCP03, `--delete` of the instance
  then of the package — all exit 0, and `-l` prints
  `ISD: A000000151000000 (OP_READY)` with the fleet's privileges.

What this does not prove: that any of it is what the fleet's card does,
beyond the three answers quoted from the ledger.
