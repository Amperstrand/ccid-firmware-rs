package org.amperstrand.gp;

import java.io.ByteArrayOutputStream;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Random;

import javax.smartcardio.CommandAPDU;
import javax.smartcardio.ResponseAPDU;

/**
 * The card manager of the simulated card: GP 2.3.1 chapter 11 over an
 * SCP02 or SCP03 C-MAC channel.
 *
 * It is the default-selected application and answers under the card
 * manager AID(s). It owns the registry (the ISD, Executable Load Files and
 * application instances), the authentication retry counter and the secure
 * channel; the executable content behind LOAD, INSTALL and DELETE belongs
 * to the {@link ExecutionBackend}. Commands that are not its own (a SELECT
 * of an applet, anything said to a selected applet) go to the
 * {@link AppletRouter}.
 *
 * Two reference clients shaped the behaviour and are what it is proven
 * with: GlobalPlatformPro and the card client of specter-diy
 * (keystore.javacard.gp). Where they differ from each other the card
 * manager takes both forms; that is noted at the command.
 *
 * Where this stands against the two specifications, clause by clause, is
 * docs/VJAVACARD_GP_SPEC_AUDIT.md.
 */
public final class CardManager {
    /** What a registry entry is. */
    public enum Kind { ISD, APP, LOADFILE }

    /** One registry entry, as GET STATUS reports it. */
    public static final class Entry {
        public final byte[] aid;
        public final Kind kind;
        public int lifecycle;
        public byte[] privileges = new byte[0];
        /** APP: the security domain the instance belongs to. */
        public byte[] sdAid;
        /** APP: the Executable Load File the instance was installed from. */
        public byte[] packageAid;
        /** APP: the applet AID the package declares. */
        public byte[] appletAid;
        /** LOADFILE: the applet AIDs the package declares. */
        public final List<byte[]> appletAids = new ArrayList<>();
        /** LOADFILE: Executable Load File version, major and minor. */
        public int versionMajor;
        public int versionMinor;
        /** LOADFILE: size of the image that was loaded. */
        public int imageLength;

        Entry(byte[] aid, Kind kind, int lifecycle) {
            this.aid = aid.clone();
            this.kind = kind;
            this.lifecycle = lifecycle;
        }

        @Override
        public String toString() {
            return kind + " " + Ber.hex(aid);
        }
    }

    /** Routes what is not the card manager's: applets. */
    public interface AppletRouter {
        ResponseAPDU route(CommandAPDU command);
    }

    /** A card with no applet: every command it does not own is unsupported. */
    public static final AppletRouter NO_APPLETS = command -> sw(GpException.SW_INS_NOT_SUPPORTED);

    // Life cycle status byte: b3 installed, b2 selectable, b1 loaded.
    public static final int LC_LOADED = 0x01;
    public static final int LC_INSTALLED = 0x03;
    public static final int LC_SELECTABLE = 0x07;
    /** The Issuer Security Domain inherits the card Life Cycle State (GP 2.3.1, Table 11-6). */
    public static final int LC_OP_READY = 0x01;

    private static final int INS_SELECT = 0xA4;
    private static final int INS_GET_DATA = 0xCA;
    private static final int INS_GET_STATUS = 0xF2;
    private static final int INS_INITIALIZE_UPDATE = 0x50;
    private static final int INS_EXTERNAL_AUTHENTICATE = 0x82;
    private static final int INS_INSTALL = 0xE6;
    private static final int INS_LOAD = 0xE8;
    private static final int INS_DELETE = 0xE4;

    private static final int P1_INSTALL_FOR_LOAD = 0x02;
    private static final int P1_INSTALL_AND_MAKE_SELECTABLE = 0x0C;

    /** A LOAD in progress. */
    private static final class Loading {
        final byte[] packageAid;
        final ByteArrayOutputStream image = new ByteArrayOutputStream();
        int lastBlock = -1;

        Loading(byte[] packageAid) {
            this.packageAid = packageAid;
        }
    }

    /** Reads the length-value fields of an INSTALL data field. */
    private static final class Cursor {
        final byte[] data;
        int pos;

        Cursor(byte[] data) {
            this.data = data;
        }

        int remaining() {
            return data.length - pos;
        }

        byte[] vec8() throws GpException {
            if (remaining() < 1) {
                throw bad();
            }
            int len = data[pos++] & 0xFF;
            return take(len);
        }

        byte[] aid() throws GpException {
            byte[] aid = vec8();
            if (!Ber.aidOk(aid)) {
                throw bad();
            }
            return aid;
        }

        /** A BER length in front of the value, as GlobalPlatformPro writes the install parameters. */
        byte[] vecBer() throws GpException {
            if (remaining() < 1) {
                throw bad();
            }
            int first = data[pos++] & 0xFF;
            int len = first;
            if ((first & 0x80) != 0) {
                int n = first & 0x7F;
                if (n == 0 || n > 2 || remaining() < n) {
                    throw bad();
                }
                len = 0;
                for (int i = 0; i < n; i++) {
                    len = (len << 8) | (data[pos++] & 0xFF);
                }
            }
            return take(len);
        }

        byte[] take(int len) throws GpException {
            if (len > remaining()) {
                throw bad();
            }
            byte[] out = Arrays.copyOfRange(data, pos, pos + len);
            pos += len;
            return out;
        }

        void atEnd() throws GpException {
            if (remaining() != 0) {
                throw bad();
            }
        }

        GpException bad() {
            return GpException.of(GpException.SW_WRONG_DATA);
        }
    }

    private final CardManagerConfig cfg;
    private final ExecutionBackend backend;
    private final AppletRouter router;
    private final Random rng;
    private final LinkedHashMap<String, Entry> registry = new LinkedHashMap<>();

    private int retriesLeft;
    private int sequenceCounter;
    private SecureChannel pending;
    private SecureChannel session;
    /** A command aborted the session in this application session, and nothing ended it yet (GP 2.3.1, E.1.6). */
    private boolean sessionAborted;
    private Loading loading;
    private boolean selected;
    private byte[] statusResponse;
    private Kind statusKind;
    private byte[] statusSearch;
    private int statusNext;

    public CardManager(CardManagerConfig cfg, ExecutionBackend backend, AppletRouter router, Random rng) {
        this.cfg = cfg;
        this.backend = backend;
        this.router = router;
        this.rng = rng;
        this.retriesLeft = cfg.maxRetries;
        this.sequenceCounter = cfg.sequenceCounter;
        // OP_READY, and the privileges the fleet's J3R180 lists for its ISD (Table 11-7 to 11-9):
        // byte 1, Security Domain, Card Lock, Card Terminate, Card Reset and CVM Management; byte 2,
        // all seven but Global Service; byte 3, Receipt Generation. Both as the bench card
        // 50942720/6782 answered one authenticated listing (issue #127 ledger, 2026-12-24).
        Entry isd = new Entry(cfg.primaryIsdAid(), Kind.ISD, LC_OP_READY);
        isd.sdAid = cfg.primaryIsdAid().clone();
        isd.privileges = new byte[]{(byte) 0x9E, (byte) 0xFE, (byte) 0x80};
        registry.put(Ber.hex(isd.aid), isd);
    }

    /** The one entry point: what a selected card manager does with a command. */
    public ResponseAPDU process(CommandAPDU command) {
        int ins = command.getINS() & 0xFF;
        int p1 = command.getP1() & 0xFF;
        int p2 = command.getP2() & 0xFF;
        try {
            if (ins == INS_SELECT) {
                int cla = command.getCLA() & 0xFF;
                byte[] name = command.getData();
                if (session != null && cla == 0x84) {
                    // GP 2.3.1, E.1.6: with a session active the security of every command is
                    // checked, so a MAC'd SELECT carries a MAC, verified here
                    try {
                        name = session.unwrap(cla, ins, p1, p2, name);
                    } catch (GpException e) {
                        abortSession();
                        throw e;
                    }
                }
                // GP 2.3.1, E.1.6: a new selection ends the application session, and with it the
                // secure channel session, aborted or still open. The fleet's card was not asked
                // what a selection does to its channel; a real reader's reset clears it anyway
                // between two clients, and this is what does the same here.
                session = null;
                sessionAborted = false;
                if (p1 == 0x04) {
                    // An empty name selects the default application: this one.
                    if (name.length == 0 || cfg.isIsd(name)) {
                        selected = true;
                        return ok(isdFci());
                    }
                }
                selected = false;
                if (name != command.getData()) {
                    command = new CommandAPDU(0x00, INS_SELECT, p1, p2, name, 256);
                }
                return router.route(command);
            }
            if (!selected) {
                return router.route(command);
            }
            return manager(command.getCLA() & 0xFF, ins, p1, p2, command.getData());
        } catch (GpException e) {
            return sw(e.sw);
        }
    }

    /** End of the card session (power off, reset): no selection, no secure channel. */
    public void reset() {
        selected = false;
        pending = null;
        session = null;
        sessionAborted = false;
        loading = null;
        statusResponse = null;
    }

    /** The registry in GET STATUS order. */
    public List<Entry> registry() {
        return new ArrayList<>(registry.values());
    }

    /** Authentication attempts left before the card manager refuses with 6983. */
    public int retriesLeft() {
        return retriesLeft;
    }

    public boolean isLocked() {
        return retriesLeft <= 0;
    }

    public boolean hasSecureChannel() {
        return session != null;
    }

    /** True from the command that aborted the session until a new INITIALIZE UPDATE or the end of the card session. */
    public boolean isSessionAborted() {
        return sessionAborted;
    }

    private ResponseAPDU manager(int cla, int ins, int p1, int p2, byte[] data) throws GpException {
        if (ins == INS_INITIALIZE_UPDATE) {
            // GP 2.3.1, E.1.6: the attempt to initiate a new session terminates the current one, aborted or not
            sessionAborted = false;
            return initializeUpdate(p1, data);
        }
        if (sessionAborted) {
            // GP 2.3.1, E.1.6: an aborted session is not terminated, and until it is every command
            // of this application session is "rejected with a security error". The fleet's J3R180
            // answers so (ccid-firmware-rs#127, 2026-12-25: a plain CPLC read, then a MAC'd
            // GET STATUS, both 6982).
            throw GpException.of(GpException.SW_SEC_STATUS_NOT_SATISFIED);
        }
        if (ins == INS_EXTERNAL_AUTHENTICATE) {
            return externalAuthenticate(p1, p2, data);
        }
        byte[] payload;
        if (cla == 0x84) {
            if (session == null) {
                throw GpException.of(GpException.SW_SEC_STATUS_NOT_SATISFIED);
            }
            try {
                payload = session.unwrap(cla, ins, p1, p2, data);
            } catch (GpException e) {
                // GP 2.3.1, E.1.6: the first command with an erroneous protection aborts the session
                abortSession();
                throw e;
            }
        } else {
            if (session != null) {
                // GP 2.3.1, E.1.6: a command without the protection the session requires is "rejected
                // with a security error, the Secure Channel Session aborted", whatever its CLA says.
                // SELECT is not seen here: it is answered before this point and keeps the channel.
                abortSession();
                throw GpException.of(GpException.SW_SEC_STATUS_NOT_SATISFIED);
            }
            payload = data;
        }
        boolean authenticated = session != null;
        switch (ins) {
            case INS_GET_DATA:
                return getData(p1, p2, payload, authenticated);
            case INS_GET_STATUS:
                // GP 2.3.1, Table 11-2: the minimum security level of GET STATUS is AUTHENTICATED.
                requireChannel(authenticated, cla);
                return getStatus(p1, p2, payload);
            case INS_INSTALL:
            case INS_LOAD:
            case INS_DELETE:
                requireChannel(authenticated, cla);
                if (ins == INS_INSTALL) {
                    return install(p1, payload);
                }
                return ins == INS_LOAD ? load(p1, p2, payload) : delete(p1, p2, payload);
            default:
                throw GpException.of(GpException.SW_INS_NOT_SUPPORTED);
        }
    }

    private static void requireChannel(boolean authenticated, int cla) throws GpException {
        if (!authenticated || cla != 0x84) {
            throw GpException.of(GpException.SW_SEC_STATUS_NOT_SATISFIED);
        }
    }

    // ---- SELECT and GET DATA ------------------------------------------------

    byte[] recognitionData() {
        // Card Recognition Data, GP 2.3.1 Annex H, Table H-1 (Format 1). The OIDs sit under
        // 1.2.840.114283: .1 GlobalPlatform card; tag 60 with .2.2.3.1, the card specification
        // version; tag 63 with .3, a card identified by IIN and CIN (Note 3); tag 64 per secure
        // channel protocol with .4.scp.i (Note 4). "i" is the implementation bitmap of the channel
        // this card manager runs: SCP02 '15' (Annex E, Table E-1: explicit initiation, C-MAC on the
        // modified APDU, ICV zero, ICV encryption, three session keys, no R-MAC); SCP03 '00'
        // (SCP03 v1.1.2, Table 5-1: random card challenge, no R-MAC, no R-ENCRYPTION).
        byte[] card = Ber.tlv(0x06, Ber.unhex("2A864886FC6B01"));
        byte[] version = Ber.tlv(0x60, Ber.tlv(0x06, Ber.unhex("2A864886FC6B02020301")));
        byte[] identification = Ber.tlv(0x63, Ber.tlv(0x06, Ber.unhex("2A864886FC6B03")));
        ByteArrayOutputStream scps = new ByteArrayOutputStream();
        boolean[] seen = new boolean[2];
        for (CardManagerConfig.KeySet ks : cfg.keySets.values()) {
            if (seen[ks.scp - 2]) {
                continue;
            }
            seen[ks.scp - 2] = true;
            scps.writeBytes(Ber.tlv(0x64, Ber.tlv(0x06,
                    Ber.unhex(ks.scp == 2 ? "2A864886FC6B040215" : "2A864886FC6B040300"))));
        }
        return Ber.cat(card, version, identification, scps.toByteArray());
    }

    private byte[] isdFci() {
        // GP 2.3.1, Table 11-82: 84 and A5 are mandatory, so is 9F65 inside A5 (the most data a
        // command may carry: 255 bytes, as the fleet's J3R180 answers it). 73 is optional there; this
        // card also gives it, which the fleet's card does not (6F10 8408 A000000151000000 A504
        // 9F6501FF, issue #127 ledger, 2026-12-25).
        byte[] management = Ber.cat(Ber.tlv2(0x9F65, new byte[]{0x01, (byte) 0xFF}), Ber.tlv(0x73, recognitionData()));
        return Ber.tlv(0x6F, Ber.cat(Ber.tlv(0x84, cfg.primaryIsdAid()), Ber.tlv(0xA5, management)));
    }

    private ResponseAPDU getData(int p1, int p2, byte[] payload, boolean authenticated)
            throws GpException {
        if (payload.length != 0) {
            throw GpException.of(GpException.SW_WRONG_LENGTH);
        }
        int tag = (p1 << 8) | p2;
        if (tag == 0x9F7F) {
            // Card Production Life Cycle: a pure read, no security state
            return ok(Ber.tlv2(0x9F7F, cfg.cplc));
        }
        if (tag == 0x0066) {
            return ok(Ber.tlv(0x66, Ber.tlv(0x73, recognitionData())));
        }
        if (tag == 0x00E0 || tag == 0x00C1 || tag == 0x00CF) {
            // key information, SSC, KDD: secure channel data
            if (!authenticated) {
                throw GpException.of(GpException.SW_SEC_STATUS_NOT_SATISFIED);
            }
        }
        throw GpException.of(GpException.SW_REF_DATA_NOT_FOUND);
    }

    // ---- INITIALIZE UPDATE and EXTERNAL AUTHENTICATE -------------------------

    private ResponseAPDU initializeUpdate(int keyVersion, byte[] hostChallenge) throws GpException {
        CardManagerConfig.KeySet ks = cfg.keySet(keyVersion);
        if (ks == null) {
            throw GpException.of(GpException.SW_REF_DATA_NOT_FOUND);
        }
        if (isLocked()) {
            throw GpException.of(GpException.SW_AUTH_BLOCKED);
        }
        int n = hostChallenge.length;
        if ((n != 8 && n != 16) || (cfg.challengeLength != 0 && n != cfg.challengeLength)
                || (ks.scp == 2 && n != 8)) {
            throw GpException.of(GpException.SW_WRONG_LENGTH);
        }
        byte[] cardChallenge = new byte[ks.scp == 2 ? 6 : n];
        rng.nextBytes(cardChallenge);
        int version = cfg.versionOf(ks);
        byte[] response;
        SecureChannel channel;
        if (ks.scp == 2) {
            sequenceCounter = (sequenceCounter + 1) & 0xFFFF;
            byte[] sequence = {(byte) (sequenceCounter >> 8), (byte) sequenceCounter};
            channel = SecureChannel.scp02(version, ks.enc, ks.mac, sequence, hostChallenge, cardChallenge);
            response = new byte[28];
            response[10] = (byte) version;
            response[11] = 0x02;
            response[12] = sequence[0];
            response[13] = sequence[1];
            System.arraycopy(cardChallenge, 0, response, 14, 6);
            System.arraycopy(channel.cardCryptogram, 0, response, 20, 8);
        } else {
            channel = SecureChannel.scp03(version, ks.enc, ks.mac, hostChallenge, cardChallenge);
            response = new byte[13 + 2 * n];
            response[10] = (byte) version;
            response[11] = 0x03;
            response[12] = (byte) (n == 16 ? 0x01 : 0x00); // i: S16 in use
            System.arraycopy(cardChallenge, 0, response, 13, n);
            System.arraycopy(channel.cardCryptogram, 0, response, 13 + n, n);
        }
        // A new secure channel ends the previous one.
        session = null;
        pending = channel;
        return ok(response);
    }

    /**
     * GP 2.3.1, E.1.6: an aborted session is "still considered not terminated"; the error condition
     * persists until a new INITIALIZE UPDATE or the end of the card session. No retry is spent.
     */
    private void abortSession() {
        session = null;
        sessionAborted = true;
    }

    private ResponseAPDU externalAuthenticate(int p1, int p2, byte[] data) throws GpException {
        if (pending == null) {
            throw GpException.of(GpException.SW_NO_PRECEDING_INIT_UPDATE);
        }
        SecureChannel channel = pending;
        pending = null;
        try {
            byte[] claimed = channel.unwrap(0x84, INS_EXTERNAL_AUTHENTICATE, p1, p2, data);
            if (!channel.verifiesHostCryptogram(claimed)) {
                return authenticationFailed();
            }
            // The level is in P1 and P2 is 00: the form both specifications
            // define (GP 2.3.1 E.5.2.2 and E.5.2.4; SCP03 v1.1.2 7.1.2.2 to
            // 7.1.2.4), the form GlobalPlatformPro and the specter client send,
            // and the one the fleet's J3R180 takes (ccid-firmware-rs#127).
            // Anything else in P1 or in P2 is refused, and nothing is spent.
            if (p2 != 0x00 || p1 != SecureChannel.LEVEL_C_MAC) {
                throw GpException.of(GpException.SW_WRONG_P1P2);
            }
        } catch (GpException e) {
            if (e.sw != GpException.SW_SEC_STATUS_NOT_SATISFIED) {
                throw e;
            }
            // A MAC that does not verify is as failed an authentication as a
            // wrong cryptogram: the card cannot tell a wrong key from corruption.
            return authenticationFailed();
        }
        channel.authenticated = true;
        session = channel;
        retriesLeft = cfg.maxRetries;
        return ok(new byte[0]);
    }

    private ResponseAPDU authenticationFailed() {
        retriesLeft--;
        if (retriesLeft > 0) {
            return sw(GpException.SW_VERIFICATION_FAILED | retriesLeft);
        }
        return sw(GpException.SW_AUTH_BLOCKED);
    }

    // ---- GET STATUS ----------------------------------------------------------

    private ResponseAPDU getStatus(int p1, int p2, byte[] tagList) throws GpException {
        Kind kind;
        if (p1 == 0x80) {
            kind = Kind.ISD;
        } else if (p1 == 0x40) {
            kind = Kind.APP;
        } else if (p1 == 0x20 || p1 == 0x10) {
            // modules are not reported separately
            kind = Kind.LOADFILE;
        } else {
            throw GpException.of(GpException.SW_WRONG_P1P2);
        }
        if (kind == Kind.ISD && (p2 & 0x01) != 0) {
            // GP 2.3.1, 11.4.2.2: asked for the Issuer Security Domain alone, the card
            // rejects the next-occurrence indicator
            throw GpException.of(GpException.SW_WRONG_P1P2);
        }
        // GP 2.3.1, 11.4.2.3: the AID (tag '4F') is the search qualifier that shall be there. Empty,
        // it lists every entry of the kind; a RID or a whole AID selects the entries whose AID starts
        // with it. Other search criteria and a tag list (tag '5C') are not supported here and are
        // ignored, which is what the specification asks of a card that does not support them. Asked
        // for the Issuer Security Domain alone (11.4.2.1), the search criteria is ignored altogether.
        byte[] search = new byte[0];
        if (kind != Kind.ISD) {
            search = null;
            List<Object[]> tags = Ber.parse(tagList);
            if (tags != null) {
                for (Object[] t : tags) {
                    if ((Integer) t[0] == 0x4F && search == null) {
                        search = (byte[]) t[1];
                    }
                }
            }
            if (search == null) {
                throw GpException.of(GpException.SW_WRONG_DATA);
            }
        }
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        for (Entry e : registry.values()) {
            if (e.kind == kind && startsWith(e.aid, search)) {
                out.writeBytes(entryTlv(e));
            }
        }
        byte[] response = out.toByteArray();
        if (cfg.statusBlockSize <= 0) {
            // One block holds the whole answer: there is no next occurrence to ask for. The fleet's
            // J3R180 answers 6A86 to that ask (ccid-firmware-rs#127, 2026-12-25), as the block mode
            // below does at the end of its last block.
            if ((p2 & 0x01) != 0) {
                throw GpException.of(GpException.SW_WRONG_P1P2);
            }
            return ok(response);
        }
        int offset;
        if ((p2 & 0x01) != 0) {
            if (statusResponse == null || statusKind != kind || !Arrays.equals(statusSearch, search)) {
                throw GpException.of(GpException.SW_WRONG_P1P2);
            }
            offset = statusNext;
        } else {
            statusResponse = response;
            statusKind = kind;
            statusSearch = search;
            offset = 0;
        }
        if (offset >= response.length && offset > 0) {
            throw GpException.of(GpException.SW_WRONG_P1P2);
        }
        int end = Math.min(offset + cfg.statusBlockSize, response.length);
        statusNext = end;
        boolean last = end >= response.length;
        int sw = last ? GpException.SW_OK : GpException.SW_MORE;
        byte[] apdu = new byte[end - offset + 2];
        System.arraycopy(response, offset, apdu, 0, end - offset);
        apdu[apdu.length - 2] = (byte) (sw >> 8);
        apdu[apdu.length - 1] = (byte) sw;
        return new ResponseAPDU(apdu);
    }

    /** True if {@code aid} begins with {@code prefix}; an empty prefix matches every AID. */
    private static boolean startsWith(byte[] aid, byte[] prefix) {
        return aid.length >= prefix.length && Arrays.equals(aid, 0, prefix.length, prefix, 0, prefix.length);
    }

    private byte[] entryTlv(Entry e) {
        ByteArrayOutputStream body = new ByteArrayOutputStream();
        body.writeBytes(Ber.tlv(0x4F, e.aid));
        body.writeBytes(Ber.tlv2(0x9F70, new byte[]{(byte) e.lifecycle}));
        if (e.kind == Kind.APP || e.kind == Kind.ISD) {
            // GP 2.3.1, 11.4.3.1: without a tag list, the privileges shall be present for the Issuer
            // Security Domain and for applications, on three bytes (Table 11-36). A client may have
            // sent fewer: the value is padded, byte 1 first.
            body.writeBytes(Ber.tlv(0xC5, Arrays.copyOf(e.privileges, 3)));
        }
        if (e.kind == Kind.APP && !cfg.isIsd(e.sdAid)) {
            // only an instance that lives in a supplementary security domain says which
            body.writeBytes(Ber.tlv(0xCC, e.sdAid));
        }
        if (e.kind == Kind.LOADFILE) {
            body.writeBytes(Ber.tlv(0xCE, new byte[]{(byte) e.versionMajor, (byte) e.versionMinor}));
        }
        return Ber.tlv(0xE3, body.toByteArray());
    }

    // ---- INSTALL and LOAD ----------------------------------------------------

    private ResponseAPDU install(int p1, byte[] data) throws GpException {
        Cursor c = new Cursor(data);
        byte[] pkg = c.aid();
        if (p1 == P1_INSTALL_FOR_LOAD) {
            byte[] sd = c.aid();
            int loadFileDataBlockLength = c.vec8().length;
            if (loadFileDataBlockLength != 0) {
                // a load file that needs its data block verified: not this card
                throw GpException.of(GpException.SW_FUNC_NOT_SUPPORTED);
            }
            byte[] rest = c.take(c.remaining());
            if (rest.length < 1 || rest[rest.length - 1] != 0) {
                // load parameters: must be present and empty
                throw c.bad();
            }
            for (int i = 0; i < rest.length - 1; i++) {
                if (rest[i] != 0) {
                    throw c.bad();
                }
            }
            if (!cfg.isIsd(sd)) {
                throw c.bad();
            }
            if (find(pkg) != null || loading != null) {
                throw GpException.of(GpException.SW_ALREADY_EXISTS);
            }
            loading = new Loading(pkg);
            return noConfirmation();
        }
        if (p1 == P1_INSTALL_AND_MAKE_SELECTABLE) {
            byte[] applet = c.aid();
            byte[] instance = c.aid();
            byte[] privileges = c.vec8();
            byte[] params = c.vecBer();
            if (c.remaining() == 1 && c.take(1)[0] == 0) {
                // GlobalPlatformPro closes the data field with one zero byte (its --install, 2026-12-24)
            }
            c.atEnd();
            if (privileges.length > 3) {
                throw c.bad();
            }
            Entry lf = find(pkg);
            if (lf == null || lf.kind != Kind.LOADFILE || !contains(lf.appletAids, applet)) {
                throw GpException.of(GpException.SW_REF_DATA_NOT_FOUND);
            }
            if (find(instance) != null) {
                throw GpException.of(GpException.SW_ALREADY_EXISTS);
            }
            // what an applet's install() receives: [AID][privileges][application parameters]
            byte[] buffer = new byte[1 + instance.length + 1 + privileges.length + 1 + params.length];
            int p = 0;
            buffer[p++] = (byte) instance.length;
            System.arraycopy(instance, 0, buffer, p, instance.length);
            p += instance.length;
            buffer[p++] = (byte) privileges.length;
            System.arraycopy(privileges, 0, buffer, p, privileges.length);
            p += privileges.length;
            buffer[p++] = (byte) (params.length + 1);
            System.arraycopy(params, 0, buffer, p, params.length);
            backend.install(instance, applet, buffer);
            Entry entry = new Entry(instance, Kind.APP, LC_SELECTABLE);
            entry.privileges = privileges;
            entry.packageAid = pkg.clone();
            entry.appletAid = applet.clone();
            entry.sdAid = cfg.primaryIsdAid().clone();
            entry.versionMajor = lf.versionMajor;
            entry.versionMinor = lf.versionMinor;
            registry.put(Ber.hex(instance), entry);
            return noConfirmation();
        }
        throw GpException.of(GpException.SW_FUNC_NOT_SUPPORTED);
    }

    private ResponseAPDU load(int p1, int p2, byte[] data) throws GpException {
        if (loading == null || data.length == 0) {
            throw GpException.of(GpException.SW_WRONG_P1P2);
        }
        byte[] loadingPackageAid = loading.packageAid;
        // Both reference clients number the first block 00 (GlobalPlatformPro: P2 = block index).
        int expected = loading.lastBlock < 0 ? 0 : loading.lastBlock + 1;
        if (p2 != expected) {
            throw GpException.of(GpException.SW_WRONG_P1P2);
        }
        loading.lastBlock = p2;
        if ((p1 & 0x7F) != 0) {
            throw GpException.of(GpException.SW_WRONG_P1P2);
        }
        if (loading.image.size() + (long) data.length > cfg.maxLoadSize + 5L) {
            throw GpException.of(GpException.SW_NOT_ENOUGH_MEMORY);
        }
        loading.image.write(data, 0, data.length);
        if ((p1 & 0x80) == 0) {
            return noConfirmation();
        }
        byte[] block = loading.image.toByteArray();
        // the last block decides: a refused image ends this LOAD, the package starts over
        loading = null;
        LoadFile file = LoadFile.parseBlock(block, cfg.maxLoadSize);
        if (!Arrays.equals(file.packageAid, loadingPackageAid)) {
            throw GpException.of(GpException.SW_WRONG_DATA);
        }
        backend.link(file);
        Entry entry = new Entry(file.packageAid, Kind.LOADFILE, LC_LOADED);
        entry.appletAids.addAll(file.appletAids);
        entry.versionMajor = file.packageVersionMajor;
        entry.versionMinor = file.packageVersionMinor;
        entry.imageLength = file.image.length;
        registry.put(Ber.hex(entry.aid), entry);
        loading = null;
        return noConfirmation();
    }

    // ---- DELETE ---------------------------------------------------------------

    private ResponseAPDU delete(int p1, int p2, byte[] data) throws GpException {
        if (p1 != 0x00) {
            throw GpException.of(GpException.SW_WRONG_P1P2);
        }
        List<Object[]> aidList = Ber.parse(data);
        if (aidList == null || aidList.size() != 1 || ((Integer) aidList.get(0)[0]) != 0x4F) {
            throw GpException.of(GpException.SW_WRONG_LENGTH);
        }
        byte[] aid = (byte[]) aidList.get(0)[1];
        if (!Ber.aidOk(aid)) {
            throw GpException.of(GpException.SW_WRONG_DATA);
        }
        Entry target = find(aid);
        if (target == null || target.kind == Kind.ISD) {
            throw GpException.of(GpException.SW_REF_DATA_NOT_FOUND);
        }
        boolean withDependencies = (p2 & 0x80) != 0;
        List<Entry> instances = new ArrayList<>();
        if (target.kind == Kind.LOADFILE) {
            for (Entry e : registry.values()) {
                if (e.kind == Kind.APP && Arrays.equals(e.packageAid, aid)) {
                    instances.add(e);
                }
            }
            if (!instances.isEmpty() && !withDependencies) {
                throw GpException.of(GpException.SW_CONDITIONS_NOT_SATISFIED);
            }
        }
        for (Entry e : instances) {
            backend.remove(e.aid);
            registry.remove(Ber.hex(e.aid));
        }
        if (target.kind == Kind.APP) {
            backend.remove(target.aid);
        } else {
            backend.unlink(target.aid, target.appletAids);
        }
        registry.remove(Ber.hex(target.aid));
        return noConfirmation();
    }

    // ---- helpers --------------------------------------------------------------

    private Entry find(byte[] aid) {
        return registry.get(Ber.hex(aid));
    }

    private static boolean contains(List<byte[]> list, byte[] aid) {
        for (byte[] b : list) {
            if (Arrays.equals(b, aid)) {
                return true;
            }
        }
        return false;
    }

    /**
     * What INSTALL, LOAD and DELETE answer: a data field of one byte, '00', no
     * confirmation following it (GP 2.3.1, 11.2.3.1, 11.5.3.1 and 11.6.3.1).
     */
    private static ResponseAPDU noConfirmation() {
        return ok(new byte[]{0});
    }

    private static ResponseAPDU ok(byte[] data) {
        return new ResponseAPDU(Ber.cat(data, new byte[]{(byte) 0x90, 0x00}));
    }

    static ResponseAPDU sw(int sw) {
        return new ResponseAPDU(new byte[]{(byte) (sw >> 8), (byte) sw});
    }
}
