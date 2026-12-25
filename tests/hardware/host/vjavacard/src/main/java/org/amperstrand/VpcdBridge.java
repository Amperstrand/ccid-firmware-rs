package org.amperstrand;

import java.io.FileWriter;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.PrintWriter;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import javax.smartcardio.CommandAPDU;
import javax.smartcardio.ResponseAPDU;

import com.licel.jcardsim.io.JavaxSmartCardInterface;

import org.amperstrand.gp.CapBundle;
import org.amperstrand.gp.CardManager;
import org.amperstrand.gp.CardManagerConfig;
import org.amperstrand.gp.JcsExecutionBackend;

import javacard.framework.AID;
import javacard.framework.APDU;
import javacard.framework.Applet;
import javacard.framework.ISO7816;
import javacard.framework.ISOException;
import javacard.framework.Util;

/**
 * vjavacard — a REAL virtual JavaCard behind vpcd (#261 tier b).
 *
 * Bridges jcardsim (Java Card 3.0.5 simulator on a host JVM) to a vpcd
 * listener so pcscd sees a reader whose card EXECUTES applet code —
 * real SELECT/AID dispatch, real applet logic, real CAP loading — with
 * zero hardware.
 *
 * Wire protocol mirrors the firmware client (vpcd.rs) and the tier-a
 * table card (tests/hardware/nfc/vpicc_table.py): every message is a
 * 2-byte big-endian length + payload; controls are 1 byte (OFF/ON
 * fire-and-forget — NO reply, an empty ack de-syncs the driver's next
 * probe); ATR/RESET answer the ATR; longer payloads are C-APDUs.
 */
public final class VpcdBridge {
    static final byte[] ATR = hex("3B858131FE458073C8211084"); // J3R180 shape
    static final byte[] SELF_MARK = hex("564A41564143415244"); // "VJAVACARD"

    /**
     * The FCI a JCRE answers a successful applet SELECT with:
     * {@code 6F [ 84 <aid> 90 <self-mark> ]} + SW 9000. EchoApplet returns
     * exactly these bytes from its own process(); the bridge re-uses the
     * builder to answer the SELECT on behalf of applets that do not
     * implement INS=A4 themselves (JCRE semantics — e.g. a physical
     * J3R180 answers SmartPGP's SELECT with an FCI + 9000 while the
     * applet itself never sees the INS).
     */
    static byte[] selectFci(byte[] aid) {
        int body = (2 + aid.length) + (2 + SELF_MARK.length);
        byte[] out = new byte[2 + body + 2];
        int p = 0;
        out[p++] = (byte) 0x6F;
        out[p++] = (byte) body;
        out[p++] = (byte) 0x84; // DF name
        out[p++] = (byte) aid.length;
        System.arraycopy(aid, 0, out, p, aid.length);
        p += aid.length;
        out[p++] = (byte) 0x90; // proprietary tag: the marker
        out[p++] = (byte) SELF_MARK.length;
        System.arraycopy(SELF_MARK, 0, out, p, SELF_MARK.length);
        p += SELF_MARK.length;
        out[p++] = (byte) 0x90; // SW 9000
        out[p] = 0x00;
        return out;
    }

    /**
     * A self-marking echo applet: SELECT answers a FCI carrying the
     * VJAVACARD marker; any other INS echoes the INF back with SW 9000
     * (never card data — everything it returns is either the marker,
     * the caller's own bytes, or a status word).
     */
    public static class EchoApplet extends Applet {
        public static final byte[] AID_BYTES = hex("A00000015145434F01");
        public static void install(byte[] b, short off, byte len) {
            new EchoApplet().register(); // under the install AID (jcardsim convention)
        }

        public void process(APDU apdu) {
            byte[] buf = apdu.getBuffer();
            switch (buf[ISO7816.OFFSET_INS]) {
                case (byte) 0xA4: { // SELECT
                    short lc = (short) (buf[ISO7816.OFFSET_LC] & 0xFF);
                    byte[] aid = Arrays.copyOfRange(buf, ISO7816.OFFSET_CDATA,
                            ISO7816.OFFSET_CDATA + lc);
                    if (!Arrays.equals(aid, AID_BYTES)) {
                        ISOException.throwIt(ISO7816.SW_FILE_NOT_FOUND);
                    }
                    // FCI: 6F [ 84 <aid> 90 <marker> ] + 9000 (self-marked)
                    byte[] resp = selectFci(AID_BYTES);
                    System.arraycopy(resp, 0, buf, 0, resp.length);
                    apdu.setOutgoingAndSend((short) 0, (short) resp.length);
                    return;
                }
                default: {
                    short lc = (short) (buf[ISO7816.OFFSET_LC] & 0xFF);
                    byte[] resp = new byte[lc + 2];
                    Util.arrayCopyNonAtomic(buf, ISO7816.OFFSET_CDATA, resp, (short) 0, lc);
                    resp[lc] = (byte) 0x90;
                    resp[lc + 1] = 0x00;
                    System.arraycopy(resp, 0, buf, 0, resp.length);
                    apdu.setOutgoingAndSend((short) 0, (short) resp.length);
                }
            }
        }
    }

    public static void main(String[] args) throws Exception {
        String host = args.length > 0 ? args[0] : "127.0.0.1";
        int port = args.length > 1 ? Integer.parseInt(args[1]) : 35972;

        JavaxSmartCardInterface sim = new JavaxSmartCardInterface();
        int next = 2;
        if (args.length >= 5 && "--applet".equals(args[2])) {
            // --applet <fqcn> <aidHex>: load a REAL applet class through the
            // jcardsim loadApplet path (installApplet = load + create +
            // register). For SmartPGP the classes ship inside the CAP
            // artifact (APPLET-INF/classes in the ant-javacard JAR); install
            // params follow the Java Card convention [aidLen][aid] and the
            // applet registers itself under that AID.
            String fqcn = args[3];
            byte[] aidBytes = hex(args[4]);
            AID aid = new AID(aidBytes, (short) 0, (byte) aidBytes.length);
            byte[] params = new byte[1 + aidBytes.length];
            params[0] = (byte) aidBytes.length;
            System.arraycopy(aidBytes, 0, params, 1, aidBytes.length);
            sim.installApplet(aid, Class.forName(fqcn), params, (short) 0,
                    (byte) params.length);
            System.out.println("vjavacard: applet " + fqcn + " installed, AID="
                    + hexStr(aidBytes));
            next = 5;
        } else {
            AID aid = new AID(EchoApplet.AID_BYTES, (short) 0,
                    (byte) EchoApplet.AID_BYTES.length);
            sim.installApplet(aid, EchoApplet.class);
            System.out.println("vjavacard: echo applet installed, AID="
                    + hexStr(EchoApplet.AID_BYTES));
        }
        CardManager card = cardManager(sim, args, next);
        String apduLog = System.getProperty("vjc.apdulog");
        if (apduLog != null && !apduLog.isEmpty()) {
            apduTrace = new PrintWriter(new FileWriter(apduLog, true), true);
        }

        while (true) {
            try (Socket sock = new Socket(host, port)) {
                System.out.println("vjavacard: connected to " + host + ":" + port);
                serve(sim, card, sock);
            } catch (Exception e) {
                Thread.sleep(500); // reconnect loop (firmware pattern)
            }
        }
    }

    /**
     * The card manager, from the command line. After the applet arguments
     * any number of {@code --gp <name=value>} flags configure it (see
     * {@link CardManagerConfig#fromFlags}); {@code --gp off} leaves the
     * card without one, as before the card manager existed. A
     * {@code --gp bundle=<packageAID>=<file.cap>} flag registers the
     * executable of a package, the thing LOAD links.
     */
    static CardManager cardManager(JavaxSmartCardInterface sim, String[] args, int first)
            throws Exception {
        List<String> flags = new ArrayList<>();
        Map<String, CapBundle> bundles = new LinkedHashMap<>();
        boolean on = true;
        for (int i = first; i < args.length; i++) {
            if (!"--gp".equals(args[i]) || i + 1 >= args.length) {
                throw new IllegalArgumentException("expected --gp <name=value>, got " + args[i]);
            }
            String flag = args[++i];
            if ("off".equals(flag)) {
                on = false;
            } else if (flag.startsWith("bundle=")) {
                String spec = flag.substring("bundle=".length());
                int eq = spec.indexOf('=');
                if (eq < 0) {
                    throw new IllegalArgumentException("--gp bundle expects <packageAID>=<file.cap>");
                }
                byte[] aid = hex(spec.substring(0, eq));
                CapBundle bundle = CapBundle.read(Files.readAllBytes(Paths.get(spec.substring(eq + 1))));
                if (!Arrays.equals(aid, bundle.packageAid)) {
                    throw new IllegalArgumentException("--gp bundle: " + hexStr(aid)
                            + " is not the package in that file (" + hexStr(bundle.packageAid) + ")");
                }
                bundles.put(hexStr(aid), bundle);
            } else {
                flags.add(flag);
            }
        }
        if (!on) {
            System.out.println("vjavacard: card manager off");
            return null;
        }
        CardManagerConfig cfg = CardManagerConfig.fromFlags(CardManagerConfig.defaults(), flags);
        StringBuilder keySets = new StringBuilder();
        for (Map.Entry<Integer, CardManagerConfig.KeySet> e : cfg.keySets.entrySet()) {
            keySets.append(String.format(" %02X:SCP0%d", e.getKey(), e.getValue().scp));
        }
        for (Map.Entry<String, CapBundle> e : bundles.entrySet()) {
            System.out.println("vjavacard: executable of package " + e.getKey() + ": " + e.getValue().applets
                    + " (" + e.getValue().image.length + " byte load image)");
        }
        System.out.println("vjavacard: card manager " + hexStr(cfg.primaryIsdAid()) + ", key sets"
                + keySets + ", retries " + cfg.maxRetries + ", CPLC "
                + hexStr(Arrays.copyOfRange(cfg.cplc, 12, 18)));
        JcsExecutionBackend backend = new JcsExecutionBackend(sim, bundles, System.out);
        return new CardManager(cfg, backend, cmd -> routeToApplets(sim, cmd), new SecureRandom());
    }

    static volatile boolean appletSelected = false;
    /** Every C-APDU and R-APDU is written here when -Dvjc.apdulog=<file> is set. */
    static volatile PrintWriter apduTrace;

    static void trace(String direction, byte[] apdu) {
        PrintWriter w = apduTrace;
        if (w != null) {
            w.println(direction + " " + hexStr(apdu));
        }
    }

    /**
     * What the card does when the card manager is not addressed: the
     * applet path. jcardsim 2.2.2 does not auto-dispatch SELECT: the card
     * runtime needs the applet selected before transmit.
     */
    static ResponseAPDU routeToApplets(JavaxSmartCardInterface sim, CommandAPDU capdu) {
        byte[] selectedAid = null;
        if (capdu.getINS() == 0xA4 && capdu.getP1() == 0x04
                && capdu.getData().length > 0) {
            byte[] aidBytes = capdu.getData();
            if (aidBytes.length > 16 || aidBytes.length < 5) {
                return new ResponseAPDU(new byte[]{(byte) 0x6A, (byte) 0x82});
            }
            AID sel = new AID(aidBytes, (short) 0, (byte) aidBytes.length);
            boolean ok = sim.selectApplet(sel);
            appletSelected = ok;
            if (!ok) {
                return new ResponseAPDU(new byte[]{(byte) 0x6A, (byte) 0x82});
            }
            selectedAid = aidBytes;
        } else if (capdu.getINS() != 0xA4 && !appletSelected) {
            // no SELECT yet this session — mirror a card with no
            // current applet
            return new ResponseAPDU(new byte[]{(byte) 0x6D, 0x00});
        }
        // On a card the JCRE delivers the SELECT to the applet with
        // selectingApplet() set; jCardSim 2.2.2 raises that flag only inside
        // select(), so the bridge raises it for the re-delivered command.
        ResponseAPDU rapdu = selectedAid != null ? JcsExecutionBackend.deliverSelect(sim, capdu)
                : sim.transmitCommand(capdu);
        byte[] resp = rapdu.getBytes();
        // JCRE-style SELECT answering: the applet is selected and gave no FCI of
        // its own (SmartPGP: 6D00, it does not implement INS=A4; an applet that
        // only returns from process(): bare 9000). A real JCRE (physical J3R180)
        // answers with the applet's FCI + 9000, so FCI-checking clients (gp -c,
        // wallets) see a sane answer. An applet that answers its own SELECT keeps
        // it: the FCI (EchoApplet), or the status word it chose (6985, 6A82, ...).
        boolean noFciOfItsOwn = rapdu.getSW() == 0x6D00
                || (rapdu.getSW() == 0x9000 && rapdu.getData().length == 0);
        if (selectedAid != null && noFciOfItsOwn) {
            resp = selectFci(selectedAid);
        }
        return new ResponseAPDU(resp);
    }

    static void serve(JavaxSmartCardInterface sim, CardManager card, Socket sock) throws Exception {
        sock.setSoTimeout(5000);
        InputStream in = sock.getInputStream();
        OutputStream out = sock.getOutputStream();
        byte[] hdr = new byte[2];
        while (true) {
            if (readFully(in, hdr) < 2) return;
            int len = ((hdr[0] & 0xFF) << 8) | (hdr[1] & 0xFF);
            byte[] msg = new byte[len];
            if (len > 0 && readFully(in, msg) < len) return;
            if (len == 1) {
                // vpcd protocol table (frankmorgner.github.io/vsmartcard,
                // "Creating a Virtual Smart Card"): ONLY Get ATR (0x04) is
                // answered. RESET (0x02) is a one-way announcement — pcscd
                // follows it unconditionally with Get ATR, so answering here
                // queues an extra ATR that desyncs the next transmit's
                // status word (same SW=1084 class as bolty-rs #226; Codex
                // P1 on #509 — sibling fixed with the firmware).
                if (msg[0] == 0x04) {
                    send(out, ATR);
                }
                if (msg[0] == 0x00) {
                    // power-off deselects — real-card semantics; the next
                    // session must SELECT again before applet commands.
                    appletSelected = false;
                    // NOTE: do NOT call sim.reset() here — jcardsim 2.2.2's
                    // reset() leaves the runtime so a subsequent
                    // selectApplet()+transmitCommand throws the
                    // no-current-applet SystemException (bench-verified
                    // 2026-10-22: every post-reset SELECT 6F00). Flag-only
                    // matches observed 2.2.2 power-cycle behavior.
                    if (card != null) {
                        // and a card session ends its secure channel; what
                        // the card holds (registry, retry counter) stays
                        card.reset();
                    }
                }
                // OFF/ON: no reply (see class doc)
                continue;
            }
            CommandAPDU capdu = new CommandAPDU(msg);
            trace(">>", msg);
            if (Boolean.getBoolean("vjc.debug")) {
                System.out.println("vjc: >> " + Integer.toHexString(capdu.getCLA()) + " "
                        + Integer.toHexString(capdu.getINS()) + " " + capdu.getP1()
                        + " " + capdu.getP2() + " lc=" + capdu.getData().length);
            }
            try {
                // With a card manager every command is its to route: its
                // own when it is addressed, an applet's otherwise.
                ResponseAPDU rapdu = card != null ? card.process(capdu)
                        : routeToApplets(sim, capdu);
                byte[] resp = rapdu.getBytes();
                if (Boolean.getBoolean("vjc.debug")) {
                    System.out.println("vjc: << " + Integer.toHexString(rapdu.getSW()));
                }
                trace("<<", resp);
                send(out, resp);
            } catch (Throwable t) {
                System.out.println("vjavacard: applet threw: " + t);
                t.printStackTrace();
                byte[] failure = {(byte) 0x6F, 0x00}; // ISO 6F00: no diagnosis
                trace("<<", failure);
                send(out, failure);
            }
        }
    }

    static int readFully(InputStream in, byte[] buf) throws Exception {
        int off = 0;
        while (off < buf.length) {
            int r;
            try {
                r = in.read(buf, off, buf.length - off);
            } catch (SocketTimeoutException e) {
                // Transmit-dead-window mitigation (see TRANSMIT_DEAD_WINDOW.md):
                // a quiet socket is NOT a dead VICC. The old behavior let the
                // 5 s SO_TIMEOUT abort serve(), close the connection and
                // reconnect every idle period — the bridge churned
                // connect/probe/timeout/reconnect for the whole ~2 min
                // post-pcscd-restart window, giving the single-client vpcd
                // listener a moving target and re-triggering the driver's
                // VICC-arrival logic on every cycle. A real card stays
                // attached while silent; so do we — only a real EOF/error
                // ends the session.
                continue;
            }
            if (r < 0) return off;
            off += r;
        }
        return off;
    }

    static byte[] hex(String h) {
        byte[] out = new byte[h.length() / 2];
        for (int i = 0; i < out.length; i++) {
            out[i] = (byte) Integer.parseInt(h.substring(2 * i, 2 * i + 2), 16);
        }
        return out;
    }

    static String hexStr(byte[] b) {
        StringBuilder sb = new StringBuilder();
        for (byte x : b) sb.append(String.format("%02X", x));
        return sb.toString();
    }

    static void send(OutputStream out, byte[] payload) throws Exception {
        int len = payload.length;
        out.write((len >> 8) & 0xFF);
        out.write(len & 0xFF);
        out.write(payload);
        out.flush();
    }
}
