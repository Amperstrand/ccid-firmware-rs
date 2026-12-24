package org.amperstrand.gp;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/**
 * Known-answer tests of the card-side crypto, pinned to
 * specter-diy PR #61 test/tools/gp_kat.txt (a generator composed of
 * GlobalPlatformPro @ 5d8b0960 primitives) and to RFC 4493 / FIPS 81.
 */
public final class CryptoKat {
    private CryptoKat() {
    }

    public static List<String> run() {
        List<String> failures = new ArrayList<>();
        try {
            kat(failures);
        } catch (Exception e) {
            failures.add("crypto KAT threw " + e);
        }
        return failures;
    }

    interface Check {
        void run() throws Exception;
    }

    static void kat(List<String> failures) throws Exception {
        byte[] enc = h("101112131415161718191A1B1C1D1E1F");
        byte[] mac = h("202122232425262728292A2B2C2D2E2F");
        byte[] host = h("0011223344556677");
        byte[] card = h("8899AABBCCDDEEFF");
        for (String[] v : new String[][]{{"0001", "57bb5291e538b541a771e6693732d676", "18f31e8adb5d1e9557793d8948393f0c",
            "8bb6643cd897066b", "6fe7b4376c18dfd8", "08968cd2f26bf9b3", "bb1a2f52b1a12a76", "f0d1568e46411fd2"},
            {"1234", "7b71f05d555dbad0ab4367956234dec4", "7b0c4e9c8c7eb28aa95661eae73f93d2",
                "2acededa5bd5035d", "d8b40977a1366349", "9ff733796aacad87", "659bb7d017a726e9", "fd99dcc86ca94d7c"}}) {
            byte[] seq = h(v[0]);
            eq(failures, "scp02." + v[0] + ".s_enc", v[1], GpCrypto.scp02Derive(enc, 0x01, 0x82, seq));
            eq(failures, "scp02." + v[0] + ".s_mac", v[2], GpCrypto.scp02Derive(mac, 0x01, 0x01, seq));
            // the session object with the KAT's (8-byte) card challenge
            SecureChannel ch = SecureChannel.scp02(0x11, enc, mac, seq, host, card);
            eq(failures, "scp02." + v[0] + ".card_cryptogram", v[3], ch.cardCryptogram);
            eq(failures, "scp02." + v[0] + ".host_cryptogram", v[4], hostCryptoOf(ch));
            // EXTERNAL AUTHENTICATE: MAC over 84 82 01 00 10 | host cryptogram, ICV zero
            eq(failures, "scp02." + v[0] + ".cmac_ext_auth", v[5],
                    GpCrypto.retailMac(GpCrypto.scp02Derive(mac, 0x01, 0x01, seq), h("8482010010" + v[4]), new byte[8]));
            expect(failures, "scp02." + v[0] + ".ext_auth accepted", () -> ch.unwrap(0x84, 0x82, 0x01, 0x00,
                    Ber.cat(hostCryptoOf(ch), h(v[5]))));
            expect(failures, "scp02." + v[0] + ".ext_auth wrong MAC refused 6982", () -> {
                byte[] bad = Ber.cat(hostCryptoOf(ch), h(v[5]));
                bad[bad.length - 1] ^= 1;
                mustFail(0x6982, () -> ch.unwrap(0x84, 0x82, 0x01, 0x00, bad));
            });
            eq(failures, "scp02." + v[0] + ".icv1", v[6], GpCrypto.desEcb(h(v[5]), GpCrypto.scp02Derive(mac, 0x01, 0x01, seq)));
            // GET STATUS: 84 F2 40 02 0A 4F 00, chained from the EXT AUTH MAC
            eq(failures, "scp02." + v[0] + ".cmac_get_status", v[7],
                    GpCrypto.retailMac(GpCrypto.scp02Derive(mac, 0x01, 0x01, seq), h("84F240020A4F00"), h(v[6])));
        }
        byte[] aenc = h("000102030405060708090A0B0C0D0E0F");
        byte[] amac = h("101112131415161718191A1B1C1D1E1F");
        byte[] ctx = Ber.cat(host, card);
        eq(failures, "scp03.s_enc", "1771157962a029c5435a1ac81d0b9806", GpCrypto.scp03Kdf(aenc, 0x04, ctx, 128));
        eq(failures, "scp03.s_mac", "3e994a1f2eaf7182282b2e5ed3870b83", GpCrypto.scp03Kdf(amac, 0x06, ctx, 128));
        eq(failures, "scp03.s_rmac", "bc6e0ea54d1dcba33e661f1cd384c2bc", GpCrypto.scp03Kdf(h("202122232425262728292A2B2C2D2E2F"), 0x07, ctx, 128));
        SecureChannel s3 = SecureChannel.scp03(0x21, aenc, amac, host, card);
        eq(failures, "scp03.card_cryptogram", "d71a889efcf709e8", s3.cardCryptogram);
        eq(failures, "scp03.host_cryptogram", "75a94e14d36602f1", hostCryptoOf(s3));
        byte[] smac = h("3e994a1f2eaf7182282b2e5ed3870b83");
        byte[] c1 = GpCrypto.aesCmac(smac, Ber.cat(new byte[16], h("8482010010"), h("75a94e14d36602f1")));
        eq(failures, "scp03.cmac_ext_auth16", "59b4b602d900d6b3d9f59e2311ba25be", c1);
        byte[] c2 = GpCrypto.aesCmac(smac, Ber.cat(c1, h("84F240020A4F00")));
        eq(failures, "scp03.cmac_get_status16", "ea5ade88e2c4af29d2b621422e663c24", c2);
        // an 8-byte MAC verifies, and the chaining value is the whole 16-byte CMAC
        expect(failures, "scp03.ext_auth with an 8-byte MAC accepted",
                () -> s3.unwrap(0x84, 0x82, 0x01, 0x00, Ber.cat(h("75a94e14d36602f1"), Arrays.copyOf(c1, 8))));
        expect(failures, "scp03.get_status with an 8-byte MAC accepted",
                () -> s3.unwrap(0x84, 0xF2, 0x40, 0x02, Ber.cat(h("4F00"), Arrays.copyOf(c2, 8))));
        // next command: chained from c2 (whole), and the Lc in the header counts payload and MAC
        byte[] c3 = GpCrypto.aesCmac(smac, Ber.cat(c2, h("84F240020A4F00")));
        expect(failures, "scp03.chaining value is the whole CMAC of the last command",
                () -> s3.unwrap(0x84, 0xF2, 0x40, 0x02, Ber.cat(h("4F00"), Arrays.copyOf(c3, 8))));
        byte[] c3full = GpCrypto.aesCmac(smac, Ber.cat(c3, h("84F24002124F00")));
        expect(failures, "scp03.a 16-byte MAC verifies in the S16 form (Lc counts 16)",
                () -> s3.unwrap(0x84, 0xF2, 0x40, 0x02, Ber.cat(h("4F00"), c3full)));
        byte[] c4 = GpCrypto.aesCmac(smac, Ber.cat(c3full, h("84F240020A4F00")));
        expect(failures, "scp03.16 MAC bytes computed under the S8 header do not verify", () ->
                mustFail(0x6982, () -> s3.unwrap(0x84, 0xF2, 0x40, 0x02, Ber.cat(h("4F00"), c4))));

        byte[] k = h("2B7E151628AED2A6ABF7158809CF4F3C");
        eq(failures, "cmac.rfc4493.empty", "bb1d6929e95937287fa37d129b756746", GpCrypto.aesCmac(k, new byte[0]));
        eq(failures, "cmac.rfc4493.msg16", "070a16b46b4d4144f79bdd9dd04a287c", GpCrypto.aesCmac(k, h("6BC1BEE22E409F96E93D7E117393172A")));
        eq(failures, "cmac.rfc4493.msg40", "dfa66747de9ae63030ca32611497c827",
                GpCrypto.aesCmac(k, h("6BC1BEE22E409F96E93D7E117393172AAE2D8A571E03AC9C9EB76FAC45AF8E5130C81C46A35CE411")));
        eq(failures, "cmac.rfc4493.msg64", "51f0bebf7e3b9d92fc49741779363cfe",
                GpCrypto.aesCmac(k, h("6BC1BEE22E409F96E93D7E117393172AAE2D8A571E03AC9C9EB76FAC45AF8E51"
                        + "30C81C46A35CE411E5FBC1191A0A52EFF69F2445DF4F9B17AD2B417BE66C3710")));

        eq(failures, "des.fips81.k1p1", "85e813540f0ab405", GpCrypto.desEcb(h("0123456789ABCDEF"), h("133457799BBCDFF1")));
        eq(failures, "des.fips81.k2p2", "80a43903bfaa2e7c", GpCrypto.desEcb(h("1122334455667788"), h("0E329232EA6D0D73")));
        eq(failures, "3des.kat.q", "f5fbaaf6fc24c952", GpCrypto.des3Cbc(h("5468652071756665"), h("0123456789ABCDEF23456789ABCDEF01456789ABCDEF0123"), new byte[8]));
    }

    static byte[] hostCryptoOf(SecureChannel ch) throws Exception {
        java.lang.reflect.Field f = SecureChannel.class.getDeclaredField("hostCryptogram");
        f.setAccessible(true);
        return (byte[]) f.get(ch);
    }

    interface Body {
        void run() throws Exception;
    }

    static void expect(List<String> failures, String name, Body body) {
        try {
            body.run();
        } catch (Exception e) {
            failures.add(name + ": threw " + e);
        }
    }

    static void mustFail(int sw, Body body) throws Exception {
        try {
            body.run();
        } catch (GpException e) {
            if (e.sw != sw) {
                throw new AssertionError("expected " + String.format("%04X", sw) + ", got " + String.format("%04X", e.sw));
            }
            return;
        }
        throw new AssertionError("expected " + String.format("%04X", sw) + ", command was accepted");
    }

    static byte[] h(String hex) {
        return Ber.unhex(hex);
    }

    static void eq(List<String> failures, String name, String expected, byte[] actual) {
        if (!Arrays.equals(Ber.unhex(expected), actual)) {
            failures.add(name + ": expected " + expected + ", got " + Ber.hex(actual));
        }
    }
}
