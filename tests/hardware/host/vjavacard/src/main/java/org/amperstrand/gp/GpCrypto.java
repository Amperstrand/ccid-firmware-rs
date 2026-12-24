package org.amperstrand.gp;

import java.security.GeneralSecurityException;
import java.util.Arrays;

import javax.crypto.Cipher;
import javax.crypto.spec.IvParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/**
 * The card-side primitives of SCP02 and SCP03, on the JVM's own ciphers.
 *
 * Composition follows the reference implementation the fleet's cards were
 * proven with (GlobalPlatformPro @ 5d8b0960: GPCrypto.mac_3des,
 * GPCrypto.mac_des_3des, SCP02Wrapper.wrap, GPCrypto.scp03_kdf,
 * SCP03Wrapper.wrap). The values are locked by {@link CardManagerSelfCheck}
 * against test/tools/gp_kat.txt of specter-diy PR #61, which a generator
 * composed from that code path.
 */
public final class GpCrypto {
    private GpCrypto() {
    }

    /** 0x80 then zeros up to a block boundary (ISO 7816-4 / GP padding). */
    static byte[] pad80(byte[] data, int blockSize) {
        int rem = data.length % blockSize;
        int pad = rem == 0 ? blockSize : blockSize - rem;
        byte[] out = Arrays.copyOf(data, data.length + pad);
        out[data.length] = (byte) 0x80;
        return out;
    }

    private static SecretKeySpec des3Key(byte[] key16) {
        if (key16.length == 24) {
            return new SecretKeySpec(key16.clone(), "DESede");
        }
        if (key16.length != 16) {
            throw new IllegalArgumentException("SCP02 key must be 16 bytes");
        }
        byte[] k = Arrays.copyOf(key16, 24);
        System.arraycopy(key16, 0, k, 16, 8); // K1 K2 K1
        return new SecretKeySpec(k, "DESede");
    }

    private static SecretKeySpec desKey(byte[] key8) {
        return new SecretKeySpec(Arrays.copyOf(key8, 8), "DES");
    }

    static byte[] des3Cbc(byte[] data, byte[] key16, byte[] iv8) {
        try {
            Cipher c = Cipher.getInstance("DESede/CBC/NoPadding");
            c.init(Cipher.ENCRYPT_MODE, des3Key(key16), new IvParameterSpec(iv8));
            return c.doFinal(data);
        } catch (GeneralSecurityException e) {
            throw new IllegalStateException(e);
        }
    }

    static byte[] desCbc(byte[] data, byte[] key8, byte[] iv8) {
        try {
            Cipher c = Cipher.getInstance("DES/CBC/NoPadding");
            c.init(Cipher.ENCRYPT_MODE, desKey(key8), new IvParameterSpec(iv8));
            return c.doFinal(data);
        } catch (GeneralSecurityException e) {
            throw new IllegalStateException(e);
        }
    }

    static byte[] desEcb(byte[] block8, byte[] key8) {
        try {
            Cipher c = Cipher.getInstance("DES/ECB/NoPadding");
            c.init(Cipher.ENCRYPT_MODE, desKey(key8));
            return c.doFinal(block8);
        } catch (GeneralSecurityException e) {
            throw new IllegalStateException(e);
        }
    }

    static byte[] aesEcb(byte[] block16, byte[] key16) {
        try {
            Cipher c = Cipher.getInstance("AES/ECB/NoPadding");
            c.init(Cipher.ENCRYPT_MODE, new SecretKeySpec(key16, "AES"));
            return c.doFinal(block16);
        } catch (GeneralSecurityException e) {
            throw new IllegalStateException(e);
        }
    }

    /** 3DES-CBC-MAC (full 3DES on every block) from the given IV. */
    static byte[] fullMac(byte[] data, byte[] key16, byte[] iv8) {
        byte[] out = des3Cbc(pad80(data, 8), key16, iv8);
        return Arrays.copyOfRange(out, out.length - 8, out.length);
    }

    /**
     * The SCP02 C-MAC: retail MAC. All blocks but the last are single-DES,
     * the last one is 3DES; the IV is the chaining value.
     */
    static byte[] retailMac(byte[] key16, byte[] data, byte[] icv8) {
        byte[] padded = pad80(data, 8);
        byte[] iv = icv8;
        if (padded.length > 8) {
            byte[] head = desCbc(Arrays.copyOf(padded, padded.length - 8), key16, iv);
            iv = Arrays.copyOfRange(head, head.length - 8, head.length);
        }
        byte[] last = des3Cbc(Arrays.copyOfRange(padded, padded.length - 8, padded.length), key16, iv);
        return Arrays.copyOfRange(last, last.length - 8, last.length);
    }

    /** AES-CMAC per RFC 4493. */
    static byte[] aesCmac(byte[] key16, byte[] message) {
        byte[] l = aesEcb(new byte[16], key16);
        byte[] k1 = dbl(l);
        byte[] k2 = dbl(k1);
        int n = (message.length + 15) / 16;
        boolean complete = message.length > 0 && message.length % 16 == 0;
        int lastLen = complete ? 16 : message.length - 16 * (n - 1 > 0 ? n - 1 : 0);
        if (n == 0) {
            n = 1;
            lastLen = 0;
        }
        byte[] last = new byte[16];
        System.arraycopy(message, 16 * (n - 1), last, 0, lastLen);
        byte[] sub = complete ? k1 : k2;
        if (!complete) {
            last[lastLen] = (byte) 0x80;
        }
        for (int i = 0; i < 16; i++) {
            last[i] ^= sub[i];
        }
        byte[] x = new byte[16];
        for (int i = 0; i < n - 1; i++) {
            for (int j = 0; j < 16; j++) {
                x[j] ^= message[16 * i + j];
            }
            x = aesEcb(x, key16);
        }
        for (int j = 0; j < 16; j++) {
            x[j] ^= last[j];
        }
        return aesEcb(x, key16);
    }

    private static byte[] dbl(byte[] block) {
        byte[] out = new byte[16];
        int carry = 0;
        for (int i = 15; i >= 0; i--) {
            int v = (block[i] & 0xFF) << 1 | carry;
            out[i] = (byte) v;
            carry = v >> 8;
        }
        if (carry != 0) {
            out[15] ^= (byte) 0x87;
        }
        return out;
    }

    /** The SCP03 key derivation function (counter between label and context). */
    static byte[] scp03Kdf(byte[] key16, int constant, byte[] context, int bits) {
        byte[] a = new byte[15];
        a[11] = (byte) constant;
        a[13] = (byte) (bits >> 8);
        a[14] = (byte) bits;
        int blocks = (bits + 127) / 128;
        byte[] out = new byte[blocks * 16];
        for (int i = 1; i <= blocks; i++) {
            byte[] in = Arrays.copyOf(a, a.length + 1 + context.length);
            in[15] = (byte) i;
            System.arraycopy(context, 0, in, 16, context.length);
            System.arraycopy(aesCmac(key16, in), 0, out, (i - 1) * 16, 16);
        }
        return Arrays.copyOf(out, bits / 8);
    }

    /** An SCP02 session key: 3DES-CBC from a zero IV over constant | sequence | zeros. */
    static byte[] scp02Derive(byte[] master16, int c1, int c2, byte[] sequence2) {
        byte[] in = new byte[16];
        in[0] = (byte) c1;
        in[1] = (byte) c2;
        in[2] = sequence2[0];
        in[3] = sequence2[1];
        return des3Cbc(in, master16, new byte[8]);
    }
}
