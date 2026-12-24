package org.amperstrand.gp;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.Arrays;
import java.util.List;
import java.util.Map;

/**
 * What a simulated card is personalised with: its card manager AIDs, its
 * key sets, the CPLC it reports and the limits of its card manager.
 *
 * The defaults are synthetic test values (the public test keys of the
 * fleet's KAT set) and belong to no real card.
 */
public final class CardManagerConfig {
    /** One key set: the SCP it is used with and its two base keys. */
    public static final class KeySet {
        public final int scp;
        public final byte[] enc;
        public final byte[] mac;

        public KeySet(int scp, byte[] enc, byte[] mac) {
            if (scp != 2 && scp != 3) {
                throw new IllegalArgumentException("scp must be 2 or 3");
            }
            if (enc.length != 16 || mac.length != 16) {
                throw new IllegalArgumentException("SCP0" + scp + " keys must be 16 bytes");
            }
            this.scp = scp;
            this.enc = enc.clone();
            this.mac = mac.clone();
        }
    }

    public static final String DEFAULT_ISD = "A000000151000000";
    public static final int DEFAULT_KEY_VERSION_SCP02 = 0x11;
    public static final int DEFAULT_KEY_VERSION_SCP03 = 0x21;
    /** Synthetic: ICS 5349/4D30, ICF serial 53494D30, batch 3031, the rest zero. */
    public static final String DEFAULT_CPLC =
            "53494D30000000000100" + "00" + "00" + "53494D30" + "3031" + "000000000000000000000000000000000000000000000000000000000000";

    public final List<byte[]> isdAids = new ArrayList<>();
    /** In "first available" order (INITIALIZE UPDATE P1 = 00 takes the first). */
    public final LinkedHashMap<Integer, KeySet> keySets = new LinkedHashMap<>();
    public byte[] cplc = Ber.unhex(DEFAULT_CPLC);
    public int maxRetries = 3;
    /** 0: answer S8 to an 8-byte challenge and S16 to a 16-byte one. */
    public int challengeLength = 0;
    /** 0: GET STATUS answers in one block. */
    public int statusBlockSize = 0;
    public int maxLoadSize = LoadFile.MAX_IMAGE;
    /** Starting value of the SCP02 sequence counter (INITIALIZE UPDATE uses the next one). */
    public int sequenceCounter = 0;

    public static CardManagerConfig defaults() {
        CardManagerConfig c = new CardManagerConfig();
        c.isdAids.add(Ber.unhex(DEFAULT_ISD));
        c.keySets.put(DEFAULT_KEY_VERSION_SCP02, new KeySet(2,
                Ber.unhex("101112131415161718191A1B1C1D1E1F"), Ber.unhex("202122232425262728292A2B2C2D2E2F")));
        c.keySets.put(DEFAULT_KEY_VERSION_SCP03, new KeySet(3,
                Ber.unhex("000102030405060708090A0B0C0D0E0F"), Ber.unhex("101112131415161718191A1B1C1D1E1F")));
        return c;
    }

    /** The AID the card manager answers SELECT by name with; the first of the list. */
    public byte[] primaryIsdAid() {
        return isdAids.get(0).clone();
    }

    boolean isIsd(byte[] aid) {
        for (byte[] isd : isdAids) {
            if (Arrays.equals(isd, aid)) {
                return true;
            }
        }
        return false;
    }

    /** The key set for an INITIALIZE UPDATE key version; 00 = the first available. */
    KeySet keySet(int keyVersion) {
        if (keyVersion == 0) {
            for (KeySet ks : keySets.values()) {
                return ks;
            }
            return null;
        }
        return keySets.get(keyVersion);
    }

    /** The key version a key set is filed under. */
    int versionOf(KeySet ks) {
        for (Map.Entry<Integer, KeySet> e : keySets.entrySet()) {
            if (e.getValue() == ks) {
                return e.getKey();
            }
        }
        return 0;
    }

    /**
     * Configuration from {@code --gp} flags of the bridge command line.
     * Each flag is name=value: isd=AID[,AID] (the card manager AIDs, first
     * one is the primary), keys=scp:version:encHex:macHex (repeatable),
     * retries=N, challenge=8|16|any, statusblock=N, cplc=hex, seq=N.
     */
    public static CardManagerConfig fromFlags(CardManagerConfig base, List<String> flags) {
        for (String flag : flags) {
            int eq = flag.indexOf('=');
            if (eq < 0) {
                throw new IllegalArgumentException("--gp expects name=value, got " + flag);
            }
            String name = flag.substring(0, eq);
            String value = flag.substring(eq + 1);
            switch (name) {
                case "isd":
                    base.isdAids.clear();
                    for (String part : value.split(",")) {
                        byte[] aid = Ber.unhex(part);
                        if (!Ber.aidOk(aid)) {
                            throw new IllegalArgumentException("--gp isd: AID must be 5..16 bytes: " + part);
                        }
                        base.isdAids.add(aid);
                    }
                    break;
                case "keys":
                    String[] f = value.split(":");
                    if (f.length != 4) {
                        throw new IllegalArgumentException("--gp keys expects scp:version:enc:mac");
                    }
                    base.keySets.put(Integer.decode(f[1]),
                            new KeySet(Integer.parseInt(f[0]), Ber.unhex(f[2]), Ber.unhex(f[3])));
                    break;
                case "retries":
                    base.maxRetries = Integer.parseInt(value);
                    if (base.maxRetries < 1 || base.maxRetries > 15) {
                        throw new IllegalArgumentException("--gp retries must be 1..15");
                    }
                    break;
                case "challenge":
                    base.challengeLength = "any".equals(value) ? 0 : Integer.parseInt(value);
                    if (base.challengeLength != 0 && base.challengeLength != 8 && base.challengeLength != 16) {
                        throw new IllegalArgumentException("--gp challenge must be 8, 16 or any");
                    }
                    break;
                case "statusblock":
                    base.statusBlockSize = Integer.parseInt(value);
                    if (base.statusBlockSize < 0 || base.statusBlockSize > 255) {
                        throw new IllegalArgumentException("--gp statusblock must be 0..255");
                    }
                    break;
                case "cplc":
                    base.cplc = Ber.unhex(value);
                    if (base.cplc.length < 18 || base.cplc.length > 250) {
                        throw new IllegalArgumentException("--gp cplc must be 18..250 bytes");
                    }
                    break;
                case "seq":
                    base.sequenceCounter = Integer.parseInt(value);
                    break;
                default:
                    throw new IllegalArgumentException("unknown --gp option: " + name);
            }
        }
        if (base.isdAids.isEmpty() || base.keySets.isEmpty()) {
            throw new IllegalArgumentException("--gp needs at least one isd and one keys entry");
        }
        return base;
    }
}
