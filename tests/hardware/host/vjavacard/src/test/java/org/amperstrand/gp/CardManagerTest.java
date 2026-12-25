package org.amperstrand.gp;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.Set;
import java.util.zip.ZipEntry;
import java.util.stream.Stream;
import java.util.zip.ZipOutputStream;

import javax.smartcardio.CommandAPDU;
import javax.smartcardio.ResponseAPDU;

import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.DynamicTest;
import org.junit.jupiter.api.TestFactory;

import com.licel.jcardsim.io.JavaxSmartCardInterface;

import javacard.framework.AID;

/**
 * The card manager against a scripted off-card entity, in-process: every
 * command of the charter, the two wire forms the reference clients use, and
 * the refusals. Run it with:
 *
 * <pre>
 * java -cp target/classes:target/test-classes:&lt;jcardsim jar&gt; org.amperstrand.gp.CardManagerTest [--cap applet.cap]
 * </pre>
 *
 * With {@code --cap} the last part loads, installs, talks to, and deletes
 * the real applet of that CAP file through jCardSim.
 */
public final class CardManagerTest {
    static final byte[] ISD = h("A000000151000000");
    static final byte[] PKG = h("A000000001");
    static final byte[] APPLET = h("A00000000101");
    static final byte[] ENC2 = h("101112131415161718191A1B1C1D1E1F");
    static final byte[] MAC2 = h("202122232425262728292A2B2C2D2E2F");
    static final byte[] ENC3 = h("000102030405060708090A0B0C0D0E0F");
    static final byte[] MAC3 = h("101112131415161718191A1B1C1D1E1F");
    static final byte[] CH8 = h("0011223344556677");
    static final byte[] CH16 = h("00112233445566778899AABBCCDDEEFF");

    /** One scripted check: what it does. */
    interface Body {
        void run() throws Exception;
    }

    /** The checks of one flow, in the order the script means them to run. */
    static final class Checks {
        private final List<DynamicTest> tests = new ArrayList<>();

        void check(String name, Body body) {
            tests.add(DynamicTest.dynamicTest(name, () -> {
                try {
                    body.run();
                } catch (AssertionError e) {
                    throw new AssertionError(e.getMessage() + where(), e);
                } catch (Exception e) {
                    throw new IllegalStateException(String.valueOf(e.getMessage()) + where(), e);
                }
            }));
        }

        void expect(String name, Body body) {
            check(name, body);
        }

        void eq(String name, String expectedHex, byte[] actual) {
            check(name, () -> expectBytes(Ber.unhex(expectedHex), actual));
        }

        Stream<DynamicTest> stream() {
            return tests.stream();
        }

        private static String where() {
            return Host.last.isEmpty() ? "" : " (last command " + Host.last + ")";
        }
    }

    @TestFactory
    Stream<DynamicTest> knownAnswers() throws Exception {
        Checks c = new Checks();
        CryptoKat.knownAnswers(c);
        return c.stream();
    }

    @TestFactory
    Stream<DynamicTest> protocol() throws Exception {
        Checks c = new Checks();
        protocol(c);
        return c.stream();
    }

    /** MemoryCardApplet, when -Dvjavacard.cap names its CAP file (40 load blocks of 255). */
    @TestFactory
    Stream<DynamicTest> memoryCard() throws Exception {
        String cap = System.getProperty("vjavacard.cap");
        if (cap == null) {
            return Stream.of(DynamicTest.dynamicTest("end to end, MemoryCardApplet: load, install, select, delete",
                    () -> Assumptions.assumeTrue(false, "-Dvjavacard.cap=<MemoryCardApplet.cap> not given")));
        }
        Checks c = new Checks();
        endToEnd(c, Files.readAllBytes(Paths.get(cap)), 40, false);
        return c.stream();
    }

    /** {@link TestApplet} in a CAP file built in memory: the same life cycle without any file. */
    @TestFactory
    Stream<DynamicTest> testApplet() throws Exception {
        Checks c = new Checks();
        endToEnd(c, testAppletCapFile(), 1, true);
        return c.stream();
    }

    static void expectSw(ResponseAPDU r, int sw) {
        if (r.getSW() != sw) {
            throw new AssertionError("expected SW " + String.format("%04X", sw) + ", got " + hex(r.getBytes()));
        }
    }

    static void expectBytes(byte[] expected, byte[] actual) {
        if (!Arrays.equals(expected, actual)) {
            throw new AssertionError("expected " + hex(expected) + ", got " + hex(actual));
        }
    }

    /** A card challenge the KAT knows: 8899AABBCCDDEEFF, cut to the length asked for. */
    static Random fixedRandom() {
        return new Random() {
            @Override
            public void nextBytes(byte[] out) {
                byte[] pattern = h("8899AABBCCDDEEFF");
                for (int i = 0; i < out.length; i++) {
                    out[i] = pattern[i % pattern.length];
                }
            }
        };
    }

    /** What the simulated loader and runtime are asked to do. */
    static final class FakeBackend implements ExecutionBackend {
        final List<String> calls = new ArrayList<>();
        final Set<String> installed = new HashSet<>();

        @Override
        public void link(LoadFile file) {
            calls.add("link " + hex(file.packageAid) + " " + file.image.length + " " + file.appletAids.size());
        }

        @Override
        public void install(byte[] instance, byte[] applet, byte[] buffer) throws GpException {
            calls.add("install " + hex(instance) + " " + hex(applet) + " " + hex(buffer));
            if (!installed.add(hex(instance))) {
                throw GpException.of(GpException.SW_ALREADY_EXISTS);
            }
        }

        @Override
        public void remove(byte[] instance) throws GpException {
            calls.add("remove " + hex(instance));
            if (!installed.remove(hex(instance))) {
                throw GpException.of(GpException.SW_REF_DATA_NOT_FOUND);
            }
        }

        @Override
        public void unlink(byte[] pkg, List<byte[]> applets) {
            calls.add("unlink " + hex(pkg) + " " + applets.size());
        }
    }

    static int[] routed = {0};

    /** A card with no applet: SELECT misses, nothing else is supported. */
    static CardManager.AppletRouter noApplets() {
        return cmd -> {
            routed[0]++;
            return CardManager.sw(cmd.getINS() == 0xA4 ? 0x6A82 : 0x6D00);
        };
    }

    /** The off-card entity: derives its own keys and signs its own commands. */
    static final class Host {
        /** The last command sent, for the failure message. */
        static String last = "";
        final CardManager card;
        int scp;
        byte[] sEnc;
        byte[] sMac;
        byte[] chain;
        byte[] lastChain;
        byte[] scp02Card;
        byte[] hostChallenge;
        byte[] cardChallenge;

        Host(CardManager card) {
            this.card = card;
        }

        ResponseAPDU selectIsd() {
            return plain(0x00, 0xA4, 0x04, 0x00, new byte[0]);
        }

        ResponseAPDU plain(int cla, int ins, int p1, int p2, byte[] data) {
            last = hex(new CommandAPDU(cla, ins, p1, p2, data, 256).getBytes());
            return card.process(new CommandAPDU(cla, ins, p1, p2, data, 256));
        }

        int macLen() {
            return scp == 2 || hostChallenge.length == 8 ? 8 : 16;
        }

        byte[] mac(byte[] chaining, byte[] header, byte[] payload) {
            byte[] calc;
            if (scp == 2) {
                calc = GpCrypto.retailMac(sMac, cat(header, payload), chaining);
            } else {
                calc = GpCrypto.aesCmac(sMac, cat(chaining, header, payload));
            }
            return calc;
        }

        /** CLA 84 | INS | P1 | P2 | Lc | payload | MAC, chained from the last MAC. */
        ResponseAPDU macd(int ins, int p1, int p2, byte[] payload) {
            byte[] header = {(byte) 0x84, (byte) ins, (byte) p1, (byte) p2, (byte) (payload.length + macLen())};
            byte[] calc = mac(chain, header, payload);
            lastChain = chain;
            chain = scp == 2 ? GpCrypto.desEcb(calc, Arrays.copyOf(sMac, 8)) : calc;
            CommandAPDU command = new CommandAPDU(0x84, ins, p1, p2, cat(payload, Arrays.copyOf(calc, macLen())));
            last = hex(command.getBytes());
            return card.process(command);
        }

        ResponseAPDU initializeUpdate(int version, int scp, byte[] enc, byte[] mac, byte[] challenge) {
            this.scp = scp;
            this.hostChallenge = challenge;
            ResponseAPDU r = plain(0x80, 0x50, version, 0x00, challenge);
            if (r.getSW() != 0x9000) {
                return r;
            }
            byte[] d = r.getData();
            int n = scp == 2 ? 6 : challenge.length;
            if (d.length != (scp == 2 ? 28 : 13 + 2 * n)) {
                throw new AssertionError("INITIALIZE UPDATE answer " + hex(r.getBytes()));
            }
            expectBytes(new byte[10], Arrays.copyOf(d, 10)); // no key diversification data
            if ((d[10] & 0xFF) != version || (d[11] & 0xFF) != scp) {
                throw new AssertionError("key version or SCP not echoed: " + hex(d));
            }
            byte[] cardCrypto;
            if (scp == 2) {
                byte[] seq = Arrays.copyOfRange(d, 12, 14);
                cardChallenge = Arrays.copyOfRange(d, 14, 20);
                cardCrypto = Arrays.copyOfRange(d, 20, 28);
                sEnc = GpCrypto.scp02Derive(enc, 0x01, 0x82, seq);
                sMac = GpCrypto.scp02Derive(mac, 0x01, 0x01, seq);
                chain = new byte[8];
                // as GlobalPlatformPro reads it: the card challenge is the sequence counter too
                scp02Card = cat(seq, cardChallenge);
                expectBytes(SecureChannel.scp02CardCryptogram(sEnc, hostChallenge, scp02Card), cardCrypto);
            } else {
                if ((d[12] & 0xFF) != (n == 16 ? 0x01 : 0x00)) {
                    throw new AssertionError("i is not the challenge size in use: " + hex(d));
                }
                cardChallenge = Arrays.copyOfRange(d, 13, 13 + n);
                cardCrypto = Arrays.copyOfRange(d, 13 + n, 13 + 2 * n);
                byte[] ctx = cat(hostChallenge, cardChallenge);
                sEnc = GpCrypto.scp03Kdf(enc, 0x04, ctx, 128);
                sMac = GpCrypto.scp03Kdf(mac, 0x06, ctx, 128);
                chain = new byte[16];
                expectBytes(GpCrypto.scp03Kdf(sMac, 0x00, ctx, n * 8), cardCrypto);
            }
            return r;
        }

        byte[] hostCryptogram() {
            if (scp == 2) {
                return GpCrypto.fullMac(cat(scp02Card, hostChallenge), sEnc, new byte[8]);
            }
            return GpCrypto.scp03Kdf(sMac, 0x01, cat(hostChallenge, cardChallenge), cardChallenge.length * 8);
        }

        ResponseAPDU externalAuthenticate() {
            return externalAuthenticate(0x01, 0x00, hostCryptogram());
        }

        ResponseAPDU externalAuthenticate(int p1, int p2, byte[] cryptogram) {
            byte[] header = {(byte) 0x84, (byte) 0x82, (byte) p1, (byte) p2, (byte) (cryptogram.length + macLen())};
            byte[] calc = mac(new byte[scp == 2 ? 8 : 16], header, cryptogram);
            chain = scp == 2 ? GpCrypto.desEcb(calc, Arrays.copyOf(sMac, 8)) : calc;
            return card.process(new CommandAPDU(0x84, 0x82, p1, p2, cat(cryptogram, Arrays.copyOf(calc, macLen()))));
        }

        /** Opens a channel and authenticates with the default keys of a key set. */
        ResponseAPDU open(int version) {
            return open(version, CH8);
        }

        ResponseAPDU open(int version, byte[] challenge) {
            boolean two = version == CardManagerConfig.DEFAULT_KEY_VERSION_SCP02;
            ResponseAPDU r = initializeUpdate(version, two ? 2 : 3, two ? ENC2 : ENC3, two ? MAC2 : MAC3, challenge);
            if (r.getSW() != 0x9000) {
                return r;
            }
            return externalAuthenticate();
        }

        /** After a MAC'd command went to an applet instead: the card never saw it. */
        void rechainAfterRouted() {
            chain = lastChain;
        }

        ResponseAPDU getStatus(int p1, int p2) {
            return macd(0xF2, p1, p2, h("4F00"));
        }

        /** An INSTALL data field out of its length-value fields. */
        ResponseAPDU install(int p1, byte[]... fields) {
            return macd(0xE6, p1, 0x00, lv(fields));
        }

        ResponseAPDU delete(byte[] aid, int p2) {
            return macd(0xE4, 0x00, p2, Ber.tlv(0x4F, aid));
        }
    }

    /** Length-value: one length byte in front of every field. */
    static byte[] lv(byte[]... fields) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        for (byte[] f : fields) {
            out.write(f.length);
            out.writeBytes(f);
        }
        return out.toByteArray();
    }

    static byte[] loadBlock(byte[] image) {
        return cat(new byte[]{(byte) 0xC4}, Ber.length(image.length), image);
    }

    static byte[] isdEntry() {
        // OP_READY, the privileges of the fleet's card (issue #127 ledger, 2026-12-24)
        return Ber.tlv(0xE3, cat(Ber.tlv(0x4F, ISD), Ber.tlv2(0x9F70, new byte[]{1}), Ber.tlv(0xC5, new byte[]{(byte) 0x9E, (byte) 0xFE, (byte) 0x80})));
    }

    static void protocol(Checks checks) throws Exception {
        CardManagerConfig cfg = CardManagerConfig.defaults();
        FakeBackend backend = new FakeBackend();
        CardManager cm = new CardManager(cfg, backend, noApplets(), fixedRandom());
        Host host = new Host(cm);

        checks.check("SELECT by an empty name answers the card manager FCI", () -> {
            ResponseAPDU r = host.selectIsd();
            expectSw(r, 0x9000);
            // Table 11-82: 84, A5 and inside it 9F65 are mandatory; 73 is this card's addition
            byte[] fci = Ber.tlv(0x6F, cat(Ber.tlv(0x84, ISD),
                    Ber.tlv(0xA5, cat(Ber.tlv2(0x9F65, new byte[]{0x01, (byte) 0xFF}), Ber.tlv(0x73, cm.recognitionData())))));
            expectBytes(fci, r.getData());
            // the FCI carries the GlobalPlatform OIDs, each under its own tag (GP 2.3.1,
            // Table H-1): the card, the specification version, the identification scheme,
            // then one tag 64 per SCP the card has keys for, with the implementation bitmap
            String oids = hex(cm.recognitionData());
            String head = "06072A864886FC6B01" + "600C060A2A864886FC6B02020301" + "630906072A864886FC6B03";
            if (!oids.startsWith(head) || !oids.contains("640B06092A864886FC6B040215")
                    || !oids.contains("640B06092A864886FC6B040300") || oids.length() != head.length() + 52) {
                throw new AssertionError("recognition data " + oids);
            }
        });
        checks.check("SELECT by the card manager AID (specter form, case 3 short) answers the same FCI", () -> {
            expectSw(host.selectIsd(), 0x9000);
            expectBytes(host.selectIsd().getData(), host.plain(0x00, 0xA4, 0x04, 0x00, ISD).getData());
        });
        checks.check("GET DATA CPLC answers the synthesised 9F7F object", () -> {
            ResponseAPDU r = host.plain(0x80, 0xCA, 0x9F, 0x7F, new byte[0]);
            expectSw(r, 0x9000);
            expectBytes(Ber.tlv2(0x9F7F, cfg.cplc), r.getData());
            // ICF serial number and batch number: the registry key
            expectBytes(h("53494D303031"), Arrays.copyOfRange(r.getData(), 15, 21));
            expectBytes(r.getData(), host.plain(0x00, 0xCA, 0x9F, 0x7F, new byte[0]).getData());
        });
        checks.check("GET DATA 0066 answers the card recognition data", () -> {
            ResponseAPDU r = host.plain(0x80, 0xCA, 0x00, 0x66, new byte[0]);
            expectSw(r, 0x9000);
            expectBytes(Ber.tlv(0x66, Ber.tlv(0x73, cm.recognitionData())), r.getData());
        });
        checks.check("GET DATA of something the card does not have is 6A88", () ->
                expectSw(host.plain(0x80, 0xCA, 0x9F, 0x7E, new byte[0]), 0x6A88));
        checks.check("before any authentication: GET STATUS is refused (6982); Table 11-2 wants AUTHENTICATED", () ->
            expectSw(host.plain(0x80, 0xF2, 0x80, 0x02, h("4F00")), 0x6982));
        checks.check("authenticated: GET STATUS lists the ISD alone", () -> {
            CardManager m = new CardManager(CardManagerConfig.defaults(), new FakeBackend(), noApplets(), fixedRandom());
            Host listed = new Host(m);
            expectSw(listed.selectIsd(), 0x9000);
            expectSw(listed.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP02), 0x9000);
            ResponseAPDU r = listed.getStatus(0x80, 0x02);
            expectSw(r, 0x9000);
            expectBytes(isdEntry(), r.getData());
            r = listed.getStatus(0x40, 0x02);
            expectSw(r, 0x9000);
            expectBytes(new byte[0], r.getData());
        });
        checks.check("GET STATUS: a search AID selects the entries whose AID start with it; what the card does not support is ignored", () -> {
            CardManager m = new CardManager(CardManagerConfig.defaults(), new FakeBackend(), noApplets(), fixedRandom());
            Host h8 = new Host(m);
            expectSw(h8.selectIsd(), 0x9000);
            expectSw(h8.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP02), 0x9000);
            expectSw(h8.install(0x02, PKG, ISD, new byte[0], new byte[0]), 0x9000);
            expectSw(h8.macd(0xE8, 0x80, 0x00, loadBlock(testImage(PKG, APPLET))), 0x9000);
            expectSw(h8.install(0x0C, PKG, APPLET, APPLET, new byte[0], new byte[0]), 0x9000);
            byte[] apps = h8.getStatus(0x40, 0x02).getData();
            byte[] files = h8.getStatus(0x20, 0x02).getData();
            // GP 2.3.1, 11.4.2.3: the same RID shall be searchable ('4F' '00' lists all of the kind)
            expectBytes(apps, h8.macd(0xF2, 0x40, 0x02, h("4F05A000000001")).getData());
            expectBytes(apps, h8.macd(0xF2, 0x40, 0x02, h("4F06A00000000101")).getData());
            expectBytes(files, h8.macd(0xF2, 0x20, 0x02, h("4F05A000000001")).getData());
            expectBytes(new byte[0], h8.macd(0xF2, 0x40, 0x02, h("4F05A000000002")).getData());
            // a tag list and another search criterion: not supported, "shall be ignored"
            byte[] extra = cat(h("4F00"), h("5C034F9F70"), h("4200"));
            expectBytes(apps, h8.macd(0xF2, 0x40, 0x02, extra).getData());
            // no AID search qualifier at all is incorrect command data (Table 11-39), not a length problem
            expectSw(h8.macd(0xF2, 0x40, 0x02, h("5C034F9F70")), 0x6A80);
            expectSw(h8.macd(0xF2, 0x40, 0x02, new byte[0]), 0x6A80);
            expectSw(h8.macd(0xF2, 0x40, 0x02, h("4F")), 0x6A80);
            // asked for the Issuer Security Domain alone, the search criteria is ignored (11.4.2.1)
            expectBytes(h8.getStatus(0x80, 0x02).getData(), h8.macd(0xF2, 0x80, 0x02, h("4F05A000000002")).getData());
            expectBytes(h8.getStatus(0x80, 0x02).getData(), h8.macd(0xF2, 0x80, 0x02, new byte[0]).getData());
        });
        checks.check("INSTALL, LOAD and DELETE are refused outside a secure channel (6982)", () -> {
            expectSw(host.plain(0x80, 0xE6, 0x02, 0x00, lv(PKG, ISD, new byte[]{0}, new byte[]{0})), 0x6982);
            expectSw(host.plain(0x80, 0xE8, 0x80, 0x00, loadBlock(testImage(PKG, APPLET))), 0x6982);
            expectSw(host.plain(0x80, 0xE4, 0x00, 0x80, Ber.tlv(0x4F, PKG)), 0x6982);
        });
        checks.check("INITIALIZE UPDATE with an unknown key version is 6A88", () ->
                expectSw(host.plain(0x80, 0x50, 0x7F, 0x00, CH8), 0x6A88));
        checks.check("INITIALIZE UPDATE with a challenge of the wrong length is 6700", () -> {
            expectSw(host.plain(0x80, 0x50, 0x11, 0x00, h("00112233")), 0x6700);
            expectSw(host.plain(0x80, 0x50, 0x11, 0x00, CH16), 0x6700); // SCP02 is S8 only
            expectSw(host.plain(0x80, 0x50, 0x21, 0x00, h("00112233")), 0x6700);
        });
        checks.check("INITIALIZE UPDATE does not spend a retry", () -> {
            expectSw(host.plain(0x80, 0x50, 0x11, 0x00, CH8), 0x9000);
            expectSw(host.plain(0x80, 0x50, 0x11, 0x00, CH8), 0x9000);
            if (cm.retriesLeft() != 3) {
                throw new AssertionError("retries left " + cm.retriesLeft());
            }
        });
        checks.check("EXTERNAL AUTHENTICATE without a preceding INITIALIZE UPDATE is 6986", () -> {
            CardManager m = new CardManager(CardManagerConfig.defaults(), new FakeBackend(), noApplets(), fixedRandom());
            Host h1 = new Host(m);
            expectSw(h1.selectIsd(), 0x9000);
            expectSw(h1.plain(0x84, 0x82, 0x01, 0x00, h("00112233445566778899AABBCCDDEEFF")), 0x6986);
            if (m.retriesLeft() != 3) {
                throw new AssertionError("retries left " + m.retriesLeft());
            }
        });
        checks.check("a MAC'd command without a secure channel is 6982", () ->
                expectSw(host.plain(0x84, 0xF2, 0x80, 0x02, h("4F000000000000000000000000000000")), 0x6982));
        checks.check("a command the card manager does not have is 6D00", () ->
                expectSw(host.plain(0x80, 0xC0, 0x00, 0x00, new byte[0]), 0x6D00));

        checks.check("SCP02: INITIALIZE UPDATE and EXTERNAL AUTHENTICATE open the channel", () -> {
            ResponseAPDU r = host.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP02);
            expectSw(r, 0x9000);
            if (!cm.hasSecureChannel()) {
                throw new AssertionError("no secure channel");
            }
        });
        checks.check("SCP02: GET STATUS comes MAC'd and chained", () -> {
            expectSw(host.getStatus(0x80, 0x02), 0x9000);
            expectSw(host.getStatus(0x80, 0x02), 0x9000);
        });
        checks.check("with the channel open a plain command is refused (6982) and aborts the session; "
                + "a new INITIALIZE UPDATE starts one", () -> {
            expectSw(host.plain(0x80, 0xF2, 0x80, 0x02, h("4F00")), 0x6982);
            // GP 2.3.1, E.1.6: aborted, not terminated: everything is refused until the session ends
            if (cm.hasSecureChannel() || !cm.isSessionAborted()) {
                throw new AssertionError("a plain command did not abort the session");
            }
            expectSw(host.plain(0x80, 0xCA, 0x9F, 0x7F, new byte[0]), 0x6982);
            expectSw(host.getStatus(0x80, 0x02), 0x6982);
            expectSw(host.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP02), 0x9000);
            expectSw(host.getStatus(0x80, 0x02), 0x9000);
        });
        checks.check("a MAC that does not verify is refused (6982), aborts the session and does not spend a retry", () -> {
            int before = cm.retriesLeft();
            host.hostCryptogram();
            byte[] header = {(byte) 0x84, (byte) 0xF2, (byte) 0x80, 0x02, 0x0A};
            byte[] calc = host.mac(host.chain, header, h("4F00"));
            byte[] corrupted = Arrays.copyOf(calc, 8);
            corrupted[0] ^= 1;
            expectSw(cm.process(new CommandAPDU(0x84, 0xF2, 0x80, 0x02, cat(h("4F00"), corrupted))), 0x6982);
            // GP 2.3.1, E.1.6: the first command with an erroneous protection aborts the session
            expectSw(host.getStatus(0x80, 0x02), 0x6982);
            expectSw(host.plain(0x80, 0xCA, 0x9F, 0x7F, new byte[0]), 0x6982);
            if (cm.retriesLeft() != before) {
                throw new AssertionError("a bad MAC spent a retry");
            }
            expectSw(host.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP02), 0x9000);
            expectSw(host.getStatus(0x80, 0x02), 0x9000);
        });
        checks.check("INSTALL [for load] then LOAD: the package is in the registry", () -> {
            expectSw(host.install(0x02, PKG, ISD, new byte[0], new byte[0]), 0x9000);
            expectSw(host.install(0x02, PKG, ISD, new byte[0], new byte[0]), 0x6A89); // already being loaded
            expectSw(host.macd(0xE8, 0x00, 0x01, loadBlock(testImage(PKG, APPLET))), 0x6A86); // wrong block number
            expectSw(host.macd(0xE8, 0x80, 0x00, loadBlock(h("504B0304A0000000000000000000000000000000000000000"))), 0x6A80); // a ZIP, not an image
            // GP 2.3.1, 11.5.3.1 and 11.6.3.1: one byte of data, '00': no confirmation follows
            expectBytes(new byte[]{0}, host.install(0x02, PKG, ISD, new byte[0], new byte[0]).getData());
            expectBytes(new byte[]{0}, host.macd(0xE8, 0x80, 0x00, loadBlock(testImage(PKG, APPLET))).getData());
            expectBytes(host.getStatus(0x10, 0x02).getData(), host.getStatus(0x20, 0x02).getData()); // modules fold into the load file
            expectSw(host.macd(0xE8, 0x80, 0x01, new byte[0]), 0x6A86); // no empty final block
        });
        checks.check("INSTALL [for install and make selectable] instantiates the applet with its install buffer", () -> {
            expectSw(host.install(0x0C, h("A000000002"), APPLET, APPLET, new byte[0], h("C900")), 0x6A88); // package not loaded
            expectSw(host.install(0x0C, PKG, h("A00000000102"), APPLET, new byte[0], h("C900")), 0x6A88); // not an applet of it
            // GlobalPlatformPro's form (its --install on the bench, 2026-12-24): three privilege
            // bytes, the install parameters behind one length byte, one zero byte at the end
            byte[] gpp = cat(lv(PKG, APPLET, APPLET, new byte[3]), h("02C90000"));
            expectSw(host.macd(0xE6, 0x0C, 0x00, gpp), 0x9000);
            if (!backend.calls.contains("install " + hex(APPLET) + " " + hex(APPLET) + " 06A0000000010103" + "00000003C900")) {
                throw new AssertionError("backend calls: " + backend.calls);
            }
            expectSw(host.macd(0xE6, 0x0C, 0x00, gpp), 0x6A89);
            // the specter client's form: its own instance AID, one length byte
            expectSw(host.install(0x0C, PKG, APPLET, h("A00000000102"), new byte[0], h("C900")), 0x9000);
            if (!backend.calls.contains("install " + hex(h("A00000000102")) + " " + hex(APPLET) + " 06A000000001020003C900")) {
                throw new AssertionError("backend calls: " + backend.calls);
            }
        });
        checks.check("GET STATUS lists the load file and the instances", () -> {
            ResponseAPDU r = host.getStatus(0x20, 0x02);
            expectSw(r, 0x9000);
            expectBytes(Ber.tlv(0xE3, cat(Ber.tlv(0x4F, PKG), Ber.tlv2(0x9F70, new byte[]{1}), Ber.tlv(0xCE, new byte[]{1, 0}))), r.getData());
            r = host.getStatus(0x40, 0x02);
            // GlobalPlatformPro sent three empty privilege bytes, the specter client none: both
            // instances list three (GP 2.3.1, Table 11-36: tag 'C5' is three bytes)
            byte[] app = Ber.tlv(0xE3, cat(Ber.tlv(0x4F, APPLET), Ber.tlv2(0x9F70, new byte[]{7}), Ber.tlv(0xC5, new byte[3])));
            expectBytes(cat(app, Ber.tlv(0xE3, cat(Ber.tlv(0x4F, h("A00000000102")), Ber.tlv2(0x9F70, new byte[]{7}),
                    Ber.tlv(0xC5, new byte[3])))), r.getData());
        });
        checks.check("DELETE: an instance goes, a load file with instances on it needs 80 in P2", () -> {
            expectSw(host.delete(PKG, 0x00), 0x6985);
            expectBytes(new byte[]{0}, host.delete(h("A00000000102"), 0x80).getData()); // 11.2.3.1: '00', no confirmation
            expectSw(host.delete(PKG, 0x80), 0x9000);
            expectSw(host.delete(PKG, 0x80), 0x6A88);
            expectSw(host.delete(ISD, 0x80), 0x6A88);
            if (!backend.calls.contains("remove " + hex(APPLET)) || !backend.calls.contains("unlink " + hex(PKG) + " 1")) {
                throw new AssertionError("backend calls: " + backend.calls);
            }
            expectBytes(new byte[0], host.getStatus(0x40, 0x02).getData());
            expectBytes(new byte[0], host.getStatus(0x20, 0x02).getData());
        });
        checks.check("a load file whose Header names another package is refused (6A80)", () -> {
            expectSw(host.install(0x02, PKG, ISD, new byte[0], new byte[0]), 0x9000);
            expectSw(host.macd(0xE8, 0x80, 0x00, loadBlock(testImage(h("A000000009"), APPLET))), 0x6A80);
            expectSw(host.install(0x02, PKG, ISD, new byte[0], new byte[0]), 0x9000); // the refused LOAD is over
        });
        checks.check("a new INITIALIZE UPDATE ends the open channel", () -> {
            expectSw(host.plain(0x80, 0x50, 0x11, 0x00, CH8), 0x9000);
            expectSw(host.getStatus(0x80, 0x02), 0x6982);
        });
        checks.check("session abort rules (E.1.6), in the order of the card probe of 2026-12-25: a plain CPLC "
                + "read, then a MAC'd GET STATUS", () -> {
            CardManager m = new CardManager(CardManagerConfig.defaults(), new FakeBackend(), noApplets(), fixedRandom());
            Host h9 = new Host(m);
            expectSw(h9.selectIsd(), 0x9000);
            expectSw(h9.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP03), 0x9000);
            expectSw(h9.getStatus(0x80, 0x02), 0x9000);
            expectSw(h9.plain(0x80, 0xCA, 0x9F, 0x7F, new byte[0]), 0x6982); // the card: 6982, no data
            expectSw(h9.getStatus(0x80, 0x02), 0x6982); // the card: 6982
            // a selection terminates the aborted session: no channel, and no abort either
            expectSw(h9.selectIsd(), 0x9000);
            expectSw(h9.plain(0x80, 0xCA, 0x9F, 0x7F, new byte[0]), 0x9000);
            if (m.isSessionAborted() || m.hasSecureChannel()) {
                throw new AssertionError("the selection did not terminate the aborted session");
            }
            expectSw(h9.getStatus(0x80, 0x02), 0x6982); // no channel: it ended with the selection
            m.reset();
            expectSw(h9.selectIsd(), 0x9000);
            expectSw(h9.plain(0x80, 0xCA, 0x9F, 0x7F, new byte[0]), 0x9000);
            if (m.isSessionAborted() || m.hasSecureChannel()) {
                throw new AssertionError("the end of the card session kept the abort");
            }
            expectSw(h9.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP03), 0x9000);
            expectSw(h9.getStatus(0x80, 0x02), 0x9000);
            if (m.retriesLeft() != 3) {
                throw new AssertionError("an abort spent a retry");
            }
        });
        checks.check("a selection ends the channel (E.1.6): a plain one is answered, a MAC'd one has its MAC "
                + "verified first; the next MAC'd command is 6982 either way", () -> {
            CardManager m = new CardManager(CardManagerConfig.defaults(), new FakeBackend(), noApplets(), fixedRandom());
            Host h11 = new Host(m);
            expectSw(h11.selectIsd(), 0x9000);
            expectSw(h11.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP02), 0x9000);
            expectSw(h11.plain(0x00, 0xA4, 0x04, 0x00, h("A000000001")), 0x6A82); // no such applet; the channel ends
            expectSw(h11.getStatus(0x80, 0x02), 0x6D00); // nothing is selected: routed
            expectSw(h11.selectIsd(), 0x9000);
            expectSw(h11.getStatus(0x80, 0x02), 0x6982); // the channel ended with the selection
            expectSw(h11.plain(0x80, 0xCA, 0x9F, 0x7F, new byte[0]), 0x9000); // and nothing is aborted
            expectSw(h11.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP02), 0x9000);
            // a MAC'd SELECT of the card manager itself: the MAC verifies, the answer is the FCI
            ResponseAPDU r = h11.macd(0xA4, 0x04, 0x00, ISD);
            expectSw(r, 0x9000);
            if (r.getData().length == 0) {
                throw new AssertionError("no FCI for the MAC'd SELECT: " + hex(r.getBytes()));
            }
            expectSw(h11.getStatus(0x80, 0x02), 0x6982);
            // a MAC'd SELECT whose MAC does not verify: refused, the session aborted
            expectSw(h11.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP02), 0x9000);
            byte[] header = {(byte) 0x84, (byte) 0xA4, 0x04, 0x00, (byte) (ISD.length + 8)};
            byte[] mac = h11.mac(h11.chain, header, ISD);
            mac[0] ^= 1;
            expectSw(m.process(new CommandAPDU(0x84, 0xA4, 0x04, 0x00, cat(ISD, mac))), 0x6982);
            if (!m.isSessionAborted()) {
                throw new AssertionError("a bad MAC on a SELECT did not abort the session");
            }
            expectSw(h11.plain(0x80, 0xCA, 0x9F, 0x7F, new byte[0]), 0x6982);
        });
        checks.check("without block mode there is no next occurrence: [next] answers 6A86, as on the fleet's card", () -> {
            CardManager m = new CardManager(CardManagerConfig.defaults(), new FakeBackend(), noApplets(), fixedRandom());
            Host h10 = new Host(m);
            expectSw(h10.selectIsd(), 0x9000);
            expectSw(h10.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP02), 0x9000);
            for (int p1 : new int[] {0x80, 0x40, 0x20, 0x10}) {
                expectSw(h10.macd(0xF2, p1, 0x02, h("4F00")), 0x9000);
                expectSw(h10.macd(0xF2, p1, 0x03, h("4F00")), 0x6A86);
            }
        });
        checks.check("a wrong cryptogram spends a retry: 63 02, 63 01, then the card manager locks (69 83)", () -> {
            CardManagerConfig c = CardManagerConfig.defaults();
            CardManager m = new CardManager(c, new FakeBackend(), noApplets(), fixedRandom());
            Host wrong = new Host(m);
            expectSw(wrong.selectIsd(), 0x9000);
            for (int left = 2; left >= 1; left--) {
                expectSw(wrong.initializeUpdate(0x11, 2, ENC2, MAC2, CH8), 0x9000);
                byte[] bad = wrong.hostCryptogram();
                bad[0] ^= 1;
                expectSw(wrong.externalAuthenticate(0x01, 0x00, bad), 0x6300 | left);
                if (m.retriesLeft() != left) {
                    throw new AssertionError("retries left " + m.retriesLeft());
                }
            }
            expectSw(wrong.initializeUpdate(0x11, 2, ENC2, MAC2, CH8), 0x9000);
            byte[] bad = wrong.hostCryptogram();
            bad[0] ^= 1;
            expectSw(wrong.externalAuthenticate(0x01, 0x00, bad), 0x6983);
            expectSw(wrong.plain(0x80, 0x50, 0x11, 0x00, CH8), 0x6983); // locked: not even a challenge
            expectSw(wrong.plain(0x80, 0x50, 0x21, 0x00, CH8), 0x6983); // every key set
            expectSw(wrong.plain(0x80, 0xCA, 0x9F, 0x7F, new byte[0]), 0x9000); // the zero-risk read still answers
        });
        checks.check("an EXTERNAL AUTHENTICATE whose MAC does not verify spends a retry too", () -> {
            CardManager m = new CardManager(CardManagerConfig.defaults(), new FakeBackend(), noApplets(), fixedRandom());
            Host h2 = new Host(m);
            expectSw(h2.selectIsd(), 0x9000);
            expectSw(h2.initializeUpdate(0x11, 2, ENC2, MAC2, CH8), 0x9000);
            byte[] cryptogram = h2.hostCryptogram();
            byte[] header = {(byte) 0x84, (byte) 0x82, 0x01, 0x00, 0x10};
            byte[] calc = h2.mac(new byte[8], header, cryptogram);
            calc[7] ^= 1;
            expectSw(m.process(new CommandAPDU(0x84, 0x82, 0x01, 0x00, cat(cryptogram, calc))), 0x6302);
        });
        checks.check("a good authentication puts the retries back", () -> {
            CardManager m = new CardManager(CardManagerConfig.defaults(), new FakeBackend(), noApplets(), fixedRandom());
            Host h2 = new Host(m);
            expectSw(h2.selectIsd(), 0x9000);
            expectSw(h2.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP02, CH8), 0x9000);
            expectSw(h2.initializeUpdate(0x11, 2, ENC2, MAC2, CH8), 0x9000);
            byte[] bad = h2.hostCryptogram();
            bad[0] ^= 1;
            expectSw(h2.externalAuthenticate(0x01, 0x00, bad), 0x6302);
            expectSw(h2.initializeUpdate(0x11, 2, ENC2, MAC2, CH8), 0x9000);
            expectSw(h2.externalAuthenticate(), 0x9000);
            if (m.retriesLeft() != 3) {
                throw new AssertionError("retries left " + m.retriesLeft());
            }
        });
        checks.check("SCP03: an 8-byte challenge, 8-byte cryptograms and MACs", () -> {
            CardManager m = new CardManager(CardManagerConfig.defaults(), new FakeBackend(), noApplets(), fixedRandom());
            Host h3 = new Host(m);
            expectSw(h3.selectIsd(), 0x9000);
            ResponseAPDU r = h3.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP03);
            expectSw(r, 0x9000);
            expectBytes(h("8899AABBCCDDEEFF"), h3.cardChallenge);
            expectSw(h3.getStatus(0x80, 0x02), 0x9000);
            expectSw(h3.install(0x02, PKG, ISD, new byte[0], new byte[0]), 0x9000);
            expectSw(h3.delete(PKG, 0x80), 0x6A88); // not a load file until LOAD has delivered it
            expectSw(h3.macd(0xE8, 0x80, 0x00, loadBlock(testImage(PKG, APPLET))), 0x9000);
            expectBytes(h("8899AABBCCDDEEFF"), h3.cardChallenge); // unchanged by the commands in between
        });
        checks.check("SCP03: S16, 16-byte challenges and cryptograms; 16-byte and 8-byte MACs both verify", () -> {
            CardManager m = new CardManager(CardManagerConfig.defaults(), new FakeBackend(), noApplets(), fixedRandom());
            Host h3 = new Host(m);
            expectSw(h3.selectIsd(), 0x9000);
            ResponseAPDU r = h3.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP03, CH16);
            expectSw(r, 0x9000);
            expectSw(h3.getStatus(0x80, 0x02), 0x9000); // 16-byte MAC, as GlobalPlatformPro sends in S16
            if (h3.cardChallenge.length != 16) {
                throw new AssertionError("card challenge " + hex(h3.cardChallenge));
            }
        });
        checks.check("key version 00 asks for the first available key set", () -> {
            CardManager m = new CardManager(CardManagerConfig.defaults(), new FakeBackend(), noApplets(), fixedRandom());
            Host h4 = new Host(m);
            expectSw(h4.selectIsd(), 0x9000);
            // the card names the key set it used in its answer
            ResponseAPDU r = h4.plain(0x80, 0x50, 0x00, 0x00, CH8);
            expectSw(r, 0x9000);
            if ((r.getData()[10] & 0xFF) != 0x11 || (r.getData()[11] & 0xFF) != 0x02) {
                throw new AssertionError("key set " + hex(r.getData()));
            }
            // and the specter client's form: key version 0 in P1, a full session on the first key set
            h4.scp = 0;
            expectSw(h4.initializeUpdate(0x11, 2, ENC2, MAC2, CH8), 0x9000);
            expectSw(h4.externalAuthenticate(), 0x9000);
        });
        checks.check("EXTERNAL AUTHENTICATE takes the level in P1 with P2 00 only, the form both specifications define", () -> {
            CardManager m = new CardManager(CardManagerConfig.defaults(), new FakeBackend(), noApplets(), fixedRandom());
            Host h5 = new Host(m);
            expectSw(h5.selectIsd(), 0x9000);
            // a level in P2, a form no GP 2.3 text defines (E.5.2.2; SCP03 7.1.2.2)
            expectSw(h5.initializeUpdate(0x11, 2, ENC2, MAC2, CH8), 0x9000);
            expectSw(h5.externalAuthenticate(0x00, 0x01, h5.hostCryptogram()), 0x6A86);
            expectSw(h5.getStatus(0x80, 0x02), 0x6982);
            // the same, with a key version or a wrong one in P1
            expectSw(h5.initializeUpdate(0x11, 2, ENC2, MAC2, CH8), 0x9000);
            expectSw(h5.externalAuthenticate(0x11, 0x01, h5.hostCryptogram()), 0x6A86);
            expectSw(h5.initializeUpdate(0x11, 2, ENC2, MAC2, CH8), 0x9000);
            expectSw(h5.externalAuthenticate(0x22, 0x01, h5.hostCryptogram()), 0x6A86);
            // the level the simulator does not implement, in P1 or in P2
            expectSw(h5.initializeUpdate(0x11, 2, ENC2, MAC2, CH8), 0x9000);
            expectSw(h5.externalAuthenticate(0x03, 0x00, h5.hostCryptogram()), 0x6A86);
            expectSw(h5.initializeUpdate(0x11, 2, ENC2, MAC2, CH8), 0x9000);
            expectSw(h5.externalAuthenticate(0x00, 0x03, h5.hostCryptogram()), 0x6A86);
            expectSw(h5.getStatus(0x80, 0x02), 0x6982);
            if (m.retriesLeft() != 3) {
                throw new AssertionError("retries left " + m.retriesLeft());
            }
            // the defined form opens the channel
            expectSw(h5.initializeUpdate(0x11, 2, ENC2, MAC2, CH8), 0x9000);
            expectSw(h5.externalAuthenticate(0x01, 0x00, h5.hostCryptogram()), 0x9000);
            expectSw(h5.getStatus(0x80, 0x02), 0x9000);
        });
        checks.check("the end of the card session ends the channel; what the card holds stays", () -> {
            CardManager m = new CardManager(CardManagerConfig.defaults(), new FakeBackend(), noApplets(), fixedRandom());
            Host h6 = new Host(m);
            expectSw(h6.selectIsd(), 0x9000);
            expectSw(h6.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP03), 0x9000);
            expectSw(h6.install(0x02, PKG, ISD, new byte[0], new byte[0]), 0x9000);
            expectSw(h6.macd(0xE8, 0x80, 0x00, loadBlock(testImage(PKG, APPLET))), 0x9000);
            m.reset();
            // no selection: everything goes the way of a card with no current application
            int before = routed[0];
            expectSw(h6.getStatus(0x80, 0x02), 0x6D00);
            expectSw(h6.plain(0x80, 0xCA, 0x9F, 0x7F, new byte[0]), 0x6D00);
            if (routed[0] != before + 2) {
                throw new AssertionError("after reset the card manager is still selected");
            }
            expectSw(h6.selectIsd(), 0x9000);
            expectSw(h6.getStatus(0x80, 0x02), 0x6982); // and no channel: it ended with the session
            expectSw(h6.plain(0x80, 0xF2, 0x20, 0x02, h("4F00")), 0x6982); // GET STATUS needs a channel
            if (m.registry().size() != 2) {
                throw new AssertionError("registry " + m.registry());
            }
        });
        checks.check("SELECT of an applet hands the card over to it", () -> {
            int before = routed[0];
            expectSw(host.plain(0x00, 0xA4, 0x04, 0x00, APPLET), 0x6A82);
            expectSw(host.plain(0x80, 0xCA, 0x9F, 0x7F, new byte[0]), 0x6D00);
            if (routed[0] != before + 2) {
                throw new AssertionError("not routed: " + routed[0]);
            }
            expectSw(host.selectIsd(), 0x9000);
            expectSw(host.plain(0x80, 0xCA, 0x9F, 0x7F, new byte[0]), 0x9000);
        });
        checks.check("GET STATUS in blocks: 63 10 until the last block, P2 bit 0 asks for the next", () -> {
            CardManagerConfig c = CardManagerConfig.defaults();
            c.statusBlockSize = 8;
            CardManager m = new CardManager(c, new FakeBackend(), noApplets(), fixedRandom());
            Host h7 = new Host(m);
            expectSw(h7.selectIsd(), 0x9000);
            expectSw(h7.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP02), 0x9000);
            ResponseAPDU first = h7.getStatus(0x80, 0x02);
            expectSw(first, 0x6310);
            expectBytes(Arrays.copyOf(isdEntry(), 8), first.getData());
            // GP 2.3.1, 11.4.2.2: asked for the Issuer Security Domain alone, the next-occurrence
            // indicator is rejected, more data signalled or not
            expectSw(h7.getStatus(0x80, 0x03), 0x6A86);
            expectSw(h7.getStatus(0x40, 0x03), 0x6A86); // continuation of what?
            // a list of load files longer than two blocks does continue, a block at a time
            expectSw(h7.install(0x02, PKG, ISD, new byte[0], new byte[0]), 0x9000);
            expectSw(h7.macd(0xE8, 0x80, 0x00, loadBlock(testImage(PKG, APPLET))), 0x9000);
            ByteArrayOutputStream whole = new ByteArrayOutputStream();
            ResponseAPDU block = h7.getStatus(0x20, 0x02);
            int full = 0;
            while (block.getSW() == 0x6310) {
                if (block.getData().length != 8) {
                    throw new AssertionError("a full block is 8 bytes, got " + block.getData().length);
                }
                whole.writeBytes(block.getData());
                full++;
                block = h7.getStatus(0x20, 0x03);
            }
            expectSw(block, 0x9000);
            whole.writeBytes(block.getData());
            byte[] joined = whole.toByteArray();
            if (full != 2 || block.getData().length != 1 || joined[0] != (byte) 0xE3 || !hex(joined).contains(hex(PKG))
                    || (joined[1] & 0xFF) != joined.length - 2) {
                throw new AssertionError("load files in blocks: " + full + " full blocks, " + hex(joined));
            }
            expectSw(h7.getStatus(0x20, 0x03), 0x6A86); // nothing left
        });
        checks.check("a load file over the limit is 6A84", () -> {
            CardManagerConfig c = CardManagerConfig.defaults();
            c.maxLoadSize = 16;
            CardManager m = new CardManager(c, new FakeBackend(), noApplets(), fixedRandom());
            Host h8 = new Host(m);
            expectSw(h8.selectIsd(), 0x9000);
            expectSw(h8.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP02), 0x9000);
            expectSw(h8.install(0x02, PKG, ISD, new byte[0], new byte[0]), 0x9000);
            expectSw(h8.macd(0xE8, 0x80, 0x00, loadBlock(testImage(PKG, APPLET))), 0x6A84);
        });
        checks.check("configuration flags", () -> {
            CardManagerConfig c = CardManagerConfig.fromFlags(CardManagerConfig.defaults(), Arrays.asList(
                    "isd=A000000003000000,A000000151000000", "keys=3:0x22:000102030405060708090A0B0C0D0E0F:101112131415161718191A1B1C1D1E1F",
                    "retries=1", "challenge=16", "statusblock=4", "cplc=" + CardManagerConfig.DEFAULT_CPLC));
            if (!Ber.hex(c.primaryIsdAid()).equals("A000000003000000") || !c.isIsd(h("A000000151000000"))
                    || c.maxRetries != 1 || c.challengeLength != 16 || c.statusBlockSize != 4
                    || c.keySets.get(0x22).scp != 3) {
                throw new AssertionError("flags not taken: " + Ber.hex(c.primaryIsdAid()));
            }
            for (String bad : new String[]{"keys=2:0x11:0001", "isd=AABB", "retries=99", "nonsense=1", "challenge=12"}) {
                try {
                    CardManagerConfig.fromFlags(CardManagerConfig.defaults(), Arrays.asList(bad));
                    throw new AssertionError("accepted " + bad);
                } catch (IllegalArgumentException expected) {
                    // refused
                }
            }
        });
        checks.check("a CAP file (ZIP) becomes a load image and its AID to class map", () -> {
            byte[] zip = testCapFile(PKG, APPLET);
            CapBundle bundle = CapBundle.read(zip);
            // load-file order, Descriptor left out
            byte[] dir = new byte[31];
            expectBytes(cat(component(1, headerBody(PKG)), component(2, dir), component(3, appletBody(APPLET)),
                    component(6, new byte[]{0, 1}), component(7, new byte[]{0, 1, 0})), bundle.image);
            expectBytes(PKG, bundle.packageAid);
            expectBytes(APPLET, LoadFile.parseImage(bundle.image).appletAids.get(0));
            if (!"toys.Test".equals(bundle.className(APPLET))) {
                throw new AssertionError("class " + bundle.className(APPLET));
            }
            if (!"A00000000101".equals(CapBundle.aidFromUri("//aid/A000000001/01"))
                    || !"A00000000101".equals(CapBundle.aidFromUri("//aid/A000000001.01"))) {
                throw new AssertionError(CapBundle.aidFromUri("//aid/A000000001/01"));
            }
            try {
                CapBundle.aidFromUri("A00000000101");
                throw new AssertionError("a bare AID is not an //aid/ URI");
            } catch (IllegalArgumentException expected) {
                // said out loud, instead of a package registered under a mangled AID
            }
        });
    }

    /** A component file as a CAP file holds it: tag, size, body. */
    static byte[] component(int tag, byte[] body) {
        return cat(new byte[]{(byte) tag, (byte) (body.length >> 8), (byte) body.length}, body);
    }

    static byte[] headerBody(byte[] pkg) {
        return cat(h("DECAFFED010204000105"), pkg);
    }

    static byte[] appletBody(byte[] applet) {
        return cat(new byte[]{1, (byte) applet.length}, applet, new byte[]{0, 0});
    }

    static byte[] testImage(byte[] pkg, byte[] applet) {
        return cat(component(1, headerBody(pkg)), component(3, appletBody(applet)));
    }

    /** A CAP file with the test package: what ant-javacard writes, minus real class bytes. */
    static byte[] testCapFile(byte[] pkg, byte[] applet) throws Exception {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        try (ZipOutputStream zip = new ZipOutputStream(out)) {
            zip.putNextEntry(new ZipEntry("toys/javacard/Descriptor.cap"));
            zip.write(component(11, new byte[]{1, 2, 3}));
            zip.closeEntry();
            zip.putNextEntry(new ZipEntry("toys/javacard/Applet.cap"));
            zip.write(component(3, appletBody(applet)));
            zip.closeEntry();
            zip.putNextEntry(new ZipEntry("toys/javacard/Header.cap"));
            zip.write(component(1, headerBody(pkg)));
            zip.closeEntry();
            zip.putNextEntry(new ZipEntry("toys/javacard/Directory.cap"));
            zip.write(component(2, new byte[31]));
            zip.closeEntry();
            zip.putNextEntry(new ZipEntry("toys/javacard/Method.cap"));
            zip.write(component(7, new byte[]{0, 1, 0}));
            zip.closeEntry();
            zip.putNextEntry(new ZipEntry("toys/javacard/Class.cap"));
            zip.write(component(6, new byte[]{0, 1}));
            zip.closeEntry();
            zip.putNextEntry(new ZipEntry("APPLET-INF/applet.xml"));
            zip.write(("<applet-app><applet><applet-class>toys.Test</applet-class>"
                    + "<applet-AID>//aid/A000000001/01</applet-AID></applet></applet-app>").getBytes("UTF-8"));
            zip.closeEntry();
            zip.putNextEntry(new ZipEntry("APPLET-INF/classes/toys/Test.class"));
            zip.write(h("CAFEBABE0000003400000000"));
            zip.closeEntry();
        }
        return out.toByteArray();
    }

    /** The applet path of the bridge, on jCardSim: select, then transmit. */
    static void capComponent(ZipOutputStream zip, String name, int tag, byte[] body) throws Exception {
        zip.putNextEntry(new ZipEntry("toys/javacard/" + name));
        zip.write(component(tag, body));
        zip.closeEntry();
    }

    /** TestApplet as ant-javacard would file it: components, an applet.xml, the class. */
    static byte[] testAppletCapFile() throws Exception {
        String name = "org/amperstrand/gp/TestApplet";
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        try (ZipOutputStream zip = new ZipOutputStream(out)) {
            capComponent(zip, "Header.cap", 1, headerBody(PKG));
            capComponent(zip, "Directory.cap", 2, new byte[31]);
            capComponent(zip, "Class.cap", 6, new byte[]{0, 1});
            capComponent(zip, "Method.cap", 7, new byte[]{0, 1, 0});
            capComponent(zip, "Applet.cap", 3, appletBody(APPLET));
            zip.putNextEntry(new ZipEntry("APPLET-INF/applet.xml"));
            zip.write(("<applet-app><applet><applet-class>org.amperstrand.gp.TestApplet</applet-class>"
                    + "<applet-AID>//aid/A000000001/01</applet-AID></applet></applet-app>").getBytes("UTF-8"));
            zip.closeEntry();
            try (InputStream in = CardManagerTest.class.getResourceAsStream("/" + name + ".class")) {
                zip.putNextEntry(new ZipEntry("APPLET-INF/classes/" + name + ".class"));
                zip.write(in.readAllBytes());
            }
            zip.closeEntry();
        }
        return out.toByteArray();
    }

    static CardManager.AppletRouter jcsRouter(JavaxSmartCardInterface sim) {
        return new CardManager.AppletRouter() {
            boolean selected;

            @Override
            public ResponseAPDU route(CommandAPDU cmd) {
                byte[] selectedAid = null;
                if (cmd.getINS() == 0xA4 && cmd.getP1() == 0x04 && cmd.getData().length > 0) {
                    byte[] aidBytes = cmd.getData();
                    selected = sim.selectApplet(new AID(aidBytes, (short) 0, (byte) aidBytes.length));
                    if (!selected) {
                        return CardManager.sw(0x6A82);
                    }
                    selectedAid = aidBytes;
                } else if (!selected) {
                    return CardManager.sw(0x6D00);
                }
                ResponseAPDU r = selectedAid != null ? JcsExecutionBackend.deliverSelect(sim, cmd)
                        : sim.transmitCommand(cmd);
                if (selectedAid != null && (r.getSW() == 0x6D00 || (r.getSW() == 0x9000 && r.getData().length == 0))) {
                    // the bridge answers with the applet's FCI instead
                    return CardManager.sw(0x9000);
                }
                return r;
            }
        };
    }

    /** The real thing: the applet of a CAP file, loaded, installed, used, deleted, on jCardSim. */
    static void endToEnd(Checks c, byte[] capZip, int expectedBlocks, boolean echoes) throws Exception {
        CapBundle bundle = CapBundle.read(capZip);
        String label = echoes ? "TestApplet" : "MemoryCardApplet";
        // GlobalPlatformPro loads in 255 byte blocks and writes three privilege bytes; the specter
        // client in 240 byte blocks with one empty privilege length
        int blockSize = echoes ? 240 : 255;
        Map<String, CapBundle> bundles = new LinkedHashMap<>();
        bundles.put(hex(bundle.packageAid), bundle);
        byte[] image = bundle.image;
        byte[] block = loadBlock(image);
        String applet = bundle.applets.keySet().iterator().next();
        byte[] appletAid = h(applet);
        byte[] installData = lv(bundle.packageAid, appletAid, appletAid, new byte[echoes ? 0 : 3]);
        System.out.println("end to end, " + label + ": package " + hex(bundle.packageAid) + ", applet " + applet + " = "
                + bundle.className(appletAid) + ", load image " + image.length + " bytes");
        JavaxSmartCardInterface sim = new JavaxSmartCardInterface();
        CardManager cm = new CardManager(CardManagerConfig.defaults(), new JcsExecutionBackend(sim, bundles, System.out),
                jcsRouter(sim), new SecureRandom());
        Host host = new Host(cm);

        c.check("end to end, " + label + ": authenticate, INSTALL for load, LOAD in 240-byte blocks", () -> {
            expectSw(host.selectIsd(), 0x9000);
            expectSw(host.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP02), 0x9000);
            expectSw(host.install(0x02, bundle.packageAid, ISD, new byte[0], new byte[0]), 0x9000);
            int blocks = (block.length + blockSize - 1) / blockSize;
            for (int i = 0; i < blocks; i++) {
                byte[] data = Arrays.copyOfRange(block, i * blockSize, Math.min(block.length, (i + 1) * blockSize));
                expectSw(host.macd(0xE8, i == blocks - 1 ? 0x80 : 0x00, i, data), 0x9000);
            }
            if (blocks != expectedBlocks) {
                throw new AssertionError("blocks " + blocks);
            }
        });
        c.check("end to end, " + label + ": INSTALL [for install and make selectable] with C9 00, then SELECT finds the instance", () -> {
            expectSw(host.macd(0xE6, 0x0C, 0x00, cat(installData, lv(h("C900")), echoes ? new byte[0] : new byte[]{0})),
                    0x9000);
            expectSw(host.plain(0x00, 0xA4, 0x04, 0x00, appletAid), 0x9000);
            // TestApplet refuses a SELECT with P2 other than 00: its own status word is the answer
            if (echoes) {
                expectSw(host.plain(0x00, 0xA4, 0x04, 0x0C, appletAid), 0x6985);
            }
            // the instance answers its own commands: TestApplet round-trips; what
            // MemoryCardApplet can do on jCardSim 2.2.2 is the simulator's matter
            if (echoes) {
                ResponseAPDU r = host.plain(0x00, 0x40, 0x00, 0x00, h("010203"));
                expectSw(r, 0x9000);
                expectBytes(h("010203"), r.getData());
            } else {
                System.out.println("MemoryCardApplet answers its GET PUBLIC KEY with "
                        + hex(host.plain(0x00, 0xB2, 0x00, 0x00, new byte[0]).getBytes()));
            }
        });
        c.check("end to end, " + label + ": GET STATUS lists the instance; DELETE takes it and the package off", () -> {
            // the plain SELECTs above ended the channel (GP 2.3.1, E.1.6): a new one for what follows
            expectSw(host.selectIsd(), 0x9000);
            expectSw(host.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP02), 0x9000);
            ResponseAPDU r = host.getStatus(0x40, 0x02);
            expectSw(r, 0x9000);
            if (Ber.hex(r.getData()).indexOf(hex(appletAid)) < 0) {
                throw new AssertionError("status " + hex(r.getData()));
            }
            expectSw(host.delete(appletAid, 0x00), 0x9000);
            expectSw(host.delete(bundle.packageAid, 0x80), 0x9000);
            expectSw(host.plain(0x00, 0xA4, 0x04, 0x00, appletAid), 0x6A82);
            // a failed SELECT leaves no current application: the card manager has to be
            // selected again before it hears anything, and the selection ended the channel
            expectSw(host.getStatus(0x20, 0x02), 0x6D00);
            expectSw(host.selectIsd(), 0x9000);
            expectSw(host.getStatus(0x20, 0x02), 0x6982); // no channel: it ended with the selection
            expectSw(host.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP02), 0x9000);
            expectBytes(new byte[0], host.getStatus(0x20, 0x02).getData());
        });
        c.check("end to end, " + label + ": the same package loads and installs again", () -> {
            expectSw(host.selectIsd(), 0x9000);
            expectSw(host.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP02), 0x9000);
            expectSw(host.install(0x02, bundle.packageAid, ISD, new byte[0], new byte[0]), 0x9000);
            int blocks = (block.length + blockSize - 1) / blockSize;
            for (int i = 0; i < blocks; i++) {
                byte[] data = Arrays.copyOfRange(block, i * blockSize, Math.min(block.length, (i + 1) * blockSize));
                expectSw(host.macd(0xE8, i == blocks - 1 ? 0x80 : 0x00, i, data), 0x9000);
            }
            expectSw(host.install(0x0C, bundle.packageAid, appletAid, h("A00000000102"), new byte[0], h("C900")), 0x9000); // the specter form
            expectSw(host.plain(0x00, 0xA4, 0x04, 0x00, h("A00000000102")), 0x9000);
            expectSw(host.selectIsd(), 0x9000);
            expectSw(host.open(CardManagerConfig.DEFAULT_KEY_VERSION_SCP02), 0x9000);
            expectSw(host.delete(bundle.packageAid, 0x80), 0x9000);
        });
    }

    static byte[] cat(byte[]... parts) {
        return Ber.cat(parts);
    }

    static byte[] h(String hex) {
        return Ber.unhex(hex);
    }

    static String hex(byte[] b) {
        return Ber.hex(b);
    }
}
